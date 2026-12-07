"""A fake clock for the connector's tuning: time moves only when a test says so.

``Tuning(clock=fc.now, wall=fc.wall, wait=fc.wait)`` makes every pause of the link (poll interval, backoff, auth hold,
linger) wait for ``advance``, so no assertion depends on how fast the machine runs. Real I/O (the fake Vikunja on
127.0.0.1) still takes real time; tests wait for *conditions* on it with generous deadlines.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import replace

from app.logic.link import Tuning


class FakeClock:
    def __init__(self, start: float = 1000.0, wall_start: float = 1_800_000_000.0) -> None:
        self._now = start
        self._wall0 = wall_start - start
        self._tick = asyncio.Event()
        self._sleepers = 0
        self._slept = asyncio.Event()

    def now(self) -> float:
        return self._now

    def wall(self) -> float:
        return self._now + self._wall0

    async def wait(self, event: asyncio.Event, seconds: float) -> None:
        deadline = self._now + seconds
        self._sleepers += 1
        self._slept.set()
        try:
            await self._sleep_until(event, deadline)
        finally:
            self._sleepers -= 1

    async def _sleep_until(self, event: asyncio.Event, deadline: float) -> None:
        while not event.is_set() and self._now < deadline:
            tick = self._tick
            waiters = [asyncio.ensure_future(event.wait()), asyncio.ensure_future(tick.wait())]
            try:
                await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in waiters:
                    waiter.cancel()

    async def advance(self, seconds: float) -> None:
        """Move time forward and give every sleeper the chance to run.

        A link that is in the middle of a (real) request stamps its next due time from the clock when the request
        ends; advancing before it sleeps again would push that time out. So wait (bounded) until something sleeps."""
        if not self._sleepers:
            self._slept.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._slept.wait(), 2.0)
        self._now += seconds
        old, self._tick = self._tick, asyncio.Event()
        old.set()
        for _ in range(5):
            await asyncio.sleep(0)

    async def drive(self, done: Callable[[], object], *, step: float = 1.0, timeout: float = 30.0) -> None:
        """Advance in ``step`` until ``done()``: for recoveries that need an unknown number of backoff steps."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while not done():
            if loop.time() > deadline:
                raise AssertionError("condition not reached in time")
            await self.advance(step)
            await asyncio.sleep(0.01)

    def tuning(self, base: Tuning, **fields: object) -> Tuning:
        return replace(base, clock=self.now, wall=self.wall, wait=self.wait, **fields)
