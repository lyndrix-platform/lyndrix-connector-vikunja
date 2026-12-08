"""One account on this instance: polling on demand, and the requests a query makes.

Vikunja has no push, so "connected" means "the last authenticated read worked". A ``Link`` decides when reads
happen:

* **Demand** is a non-empty want (``set_wanted``) or a running query (``use``). While entities are wanted,
  each one is read every ``tuning.interval`` seconds (±10 % jitter), at most ``tuning.parallel`` reads at the
  same time for the account. Without a want nothing is polled at all.
* When the want turns empty the polling stops at once; the account stays ``connected`` for ``tuning.linger``
  seconds after the *later* of "want went empty" and "last query finished", then reports ``idle`` and forgets
  what it knew. A want that returns during the linger picks up from the remembered values (so ``lc`` stays).
* A rejected token (``auth_failed``) is never retried by the link itself. The next attempt needs fresh demand
  *after* ``tuning.auth_hold`` seconds, or new credentials.
* Network errors, 5xx and 429 are retried with exponential backoff and jitter as long as the want stands;
  the status says ``error`` until a read works again.

State: every wanted entity's last result is kept as ``{s, a, lc}``; ``lc`` moves only when ``s`` or ``a``
changes. The first complete result after the want turned non-empty goes out as ``full``, after that only
changes (``null`` when an entity is gone).
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, TypeVar

from core.api import get_logger

from ..model import limits
from ..model.entities import parse_entity_id
from ..model.tasks import Snapshot, attributes, state_string
from .fetch import fetch_snapshot
from .repository import AccountRecord
from .vikunja_client import AuthRejected, Client, NotFound, VikunjaError

T = TypeVar("T")

log = get_logger("Plugin:ConnectorVikunja:Link")

# What users see in the status line. Short, no addresses, no upstream text.
TEXT_AUTH = "Token abgelehnt"
TEXT_NO_TOKEN = "Kein Token hinterlegt"  # noqa: S105 - a status text, not a password
TEXT_UNREACHABLE = "Vikunja nicht erreichbar"
TEXT_NOT_VIKUNJA = "Adresse antwortet nicht wie Vikunja"
TEXT_RATE = "Vikunja bremst Anfragen"
TEXT_CAP = "Zu viele Verbindungen"
TEXT_SECRET = "Zugangsdaten nicht lesbar"  # noqa: S105 - a status text

_ERROR_TEXT = {
    "unreachable": TEXT_UNREACHABLE,
    "not_vikunja": TEXT_NOT_VIKUNJA,
    "rate_limited": TEXT_RATE,
}


class NotConnected(Exception):
    """The account could not be used right now (rejected token, unreachable, cap, no token). The phase was
    reported already; the caller answers ``not_connected``."""


async def real_wait(event: asyncio.Event, seconds: float) -> None:
    """Wait for ``event`` for at most ``seconds`` (real time)."""
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(event.wait(), seconds)


@dataclass(frozen=True)
class Tuning:
    """Timings and caps. Tests shorten them, and replace the clock: ``clock`` (monotonic seconds), ``wall``
    (epoch seconds, for ``lc``) and ``wait(event, seconds)`` (every pause: poll interval, backoff, hold, linger)
    can be driven by a fake clock that is advanced explicitly."""

    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    wait: Callable[[asyncio.Event, float], Awaitable[None]] = real_wait
    interval: float = limits.DEFAULT_INTERVAL_SECONDS
    jitter: float = limits.INTERVAL_JITTER
    parallel: int = limits.PARALLEL_REQUESTS
    linger: float = limits.CONNECTION_LINGER_SECONDS
    max_connections: int = limits.MAX_CONNECTIONS
    query_timeout: float = limits.QUERY_TIMEOUT_SECONDS
    http_timeout: float = limits.HTTP_TIMEOUT_SECONDS
    batch_interval: float = limits.BATCH_INTERVAL_SECONDS
    backoff_start: float = 1.0
    backoff_max: float = 60.0
    auth_hold: float = limits.AUTH_RETRY_HOLD_SECONDS
    title_ttl: float = limits.TITLE_TTL_SECONDS


class LinkHost(Protocol):
    tuning: Tuning

    def status(self, account: str, phase: str, error: str | None = None) -> None: ...

    def queue_state(self, account: str, changes: dict[str, dict[str, Any] | None], *, full: bool) -> None: ...

    def connection_count(self, exclude: str) -> int: ...

    async def token(self, account: str) -> str | None: ...


class Link:
    def __init__(self, host: LinkHost, record: AccountRecord) -> None:
        self._host = host
        self.record = record
        self.account = record.id
        self.phase = "idle"
        self.error: str | None = None
        self.wanted: frozenset[str] = frozenset()
        self._token: str | None = None
        self._busy = 0
        self._runner: asyncio.Task[None] | None = None
        self._signal = asyncio.Event()
        self._idle: asyncio.Task[None] | None = None
        self._auth_failed_at: float | None = None
        self._closed = False
        self._slots = asyncio.Semaphore(host.tuning.parallel)
        # State
        self._cache: dict[str, dict[str, Any]] = {}  # wire form, ``lc`` included
        self._sent: dict[str, dict[str, Any]] = {}
        self._due: dict[str, float] = {}
        self._titles: dict[str, tuple[str, float]] = {}
        self._need_full = False
        # Which entity proves an unproven account next. Moves on after every failed proof, so one entity that keeps
        # failing on its own (a project whose answer is too large, a broken view) cannot starve the others.
        self._probe = 0
        # A rejection or an outage happened since the last good read: the next success is a recovery. Kept apart
        # from ``phase``, which passes through ``connecting`` on every retry.
        self._degraded = False

    # ── Status ───────────────────────────────────────────────────────────────

    def _set_phase(self, phase: str, error: str | None = None, *, force: bool = False) -> None:
        changed = phase != self.phase or error != self.error
        self.phase, self.error = phase, error
        if phase in ("auth_failed", "error"):
            self._degraded = True
        if changed or force:
            self._host.status(self.account, phase, error)

    @property
    def holds_connection(self) -> bool:
        return self.phase in ("connecting", "connected")

    @property
    def polling(self) -> bool:
        return self._runner is not None and not self._runner.done()

    @property
    def demanded(self) -> bool:
        return bool(self.wanted) or self._busy > 0

    def _now(self) -> float:
        return self._host.tuning.clock()

    def _hold_remaining(self) -> float:
        if self.phase != "auth_failed" or self._auth_failed_at is None:
            return 0.0
        return max(0.0, self._auth_failed_at + self._host.tuning.auth_hold - self._now())

    def _auth_hold_active(self) -> bool:
        return self._hold_remaining() > 0

    # ── Demand ───────────────────────────────────────────────────────────────

    def set_wanted(self, entities: frozenset[str]) -> None:
        """The complete set this instance needs for the account (empty = no demand from the stream)."""
        if self._closed:
            return
        previous = self.wanted
        self.wanted = entities
        if entities:
            # With an empty want the remembered values stay until the account idles: a want that returns
            # within the linger continues with them (``lc`` stays).
            for gone in previous - entities:
                self._forget(gone)
        if not entities:
            self._need_full = False
            self._cancel_idle()  # the linger counts from the later of "want empty" and "last query done"
            self._schedule_idle()
            self._signal.set()
            return
        self._cancel_idle()
        if not previous:
            self._need_full = True  # nothing was forwarded so far: the next state is a full one
        for new in entities - previous:
            self._due[new] = 0.0
        if self.polling:
            self._signal.set()
        else:
            self._ensure_runner()

    def _forget(self, entity_id: str) -> None:
        for table in (self._cache, self._sent, self._due, self._titles):
            table.pop(entity_id, None)

    # ── Idle ─────────────────────────────────────────────────────────────────

    def _cancel_idle(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    async def _linger(self, deadline: float) -> None:
        await self._host.tuning.wait(asyncio.Event(), max(0.0, deadline - self._now()))
        self._on_idle()

    def _schedule_idle(self) -> None:
        if self._closed or self.demanded or self._idle is not None or self.phase == "idle":
            return
        self._idle = asyncio.get_running_loop().create_task(
            self._linger(self._now() + self._host.tuning.linger), name=f"vikunja_linger:{self.account}"
        )

    def _on_idle(self) -> None:
        self._idle = None
        if self.demanded or self._closed:
            return
        self._token = None
        self._cache.clear()
        self._sent.clear()
        self._due.clear()
        self._titles.clear()
        self._degraded = False
        self._set_phase("idle")

    # ── Reads ────────────────────────────────────────────────────────────────

    async def _client(self) -> Client:
        host = self._host
        if not self.holds_connection and host.connection_count(self.account) >= host.tuning.max_connections:
            self._set_phase("error", TEXT_CAP)
            raise NotConnected
        if self._token is None:
            if self.phase == "idle":  # a retry after a rejection or an outage keeps its phase until it works
                self._set_phase("connecting")
            try:
                token = await host.token(self.account)
            except Exception as exc:  # a broken secret store is an outage, not a rejection
                log.warning(f"reading the token of account '{self.account}' failed ({type(exc).__name__})")
                self._set_phase("error", TEXT_SECRET)
                raise NotConnected from None
            if token is None:
                if self.record.has_token:
                    # The account says a token is stored but the store gave none: Vault is away (boot, seal),
                    # not a rejected login. Temporary: must not start the hold.
                    self._set_phase("error", TEXT_SECRET)
                else:
                    self._reject(TEXT_NO_TOKEN)
                raise NotConnected
            self._token = token
        elif self.phase == "idle":
            self._set_phase("connecting")
        return Client(self.record.base_url, self._token, self.record.verify_tls, timeout=host.tuning.http_timeout)

    async def guarded(self, op: Callable[[Client], Awaitable[T]]) -> T:
        """Run one read operation under the account's request slots, with the phase bookkeeping.
        Raises ``NotConnected`` (phase reported), ``NotFound`` (the thing does not exist: the account is fine) or
        another ``VikunjaError`` for an answer that cannot be used."""
        if self._closed or self._auth_hold_active():
            raise NotConnected
        async with self._slots:
            if self._auth_hold_active():
                raise NotConnected  # a sibling read of the same burst was rejected while this one waited
            client = await self._client()
            try:
                result = await op(client)
            except AuthRejected:
                self._reject(TEXT_AUTH)
                raise NotConnected from None
            except NotFound:
                self._ok()
                raise
            except VikunjaError as exc:
                self._set_phase("error", _ERROR_TEXT.get(exc.code, TEXT_UNREACHABLE))
                raise NotConnected from None
            except Exception as exc:
                # Whatever a remote answer does to the code reading it is the remote's misbehaviour, not an
                # internal error: report it like an unusable answer (class name only, no traceback).
                log.warning(f"an answer of account '{self.account}' could not be read ({type(exc).__name__})")
                self._set_phase("error", TEXT_NOT_VIKUNJA)
                raise NotConnected from None
        self._ok()
        return result

    def _ok(self) -> None:
        if self._closed or self.phase == "connected":
            return
        recovered, self._degraded = self._degraded, False
        self._auth_failed_at = None
        self._set_phase("connected")
        if recovered and self.wanted:
            # Back after a rejection or an outage, from whichever read noticed first (a poll, a query): the
            # stream gets a complete picture again and every wanted entity is read at once.
            self._need_full = True
            self._due = dict.fromkeys(self.wanted, 0.0)
            if self.polling:
                self._signal.set()
            else:
                self._ensure_runner()

    def _reject(self, text: str) -> None:
        # Parallel reads of one burst are rejected together: report that once. A rejection after the hold ran
        # out is reported again (that restarts the host's hold too).
        repeated_in_burst = self._auth_hold_active()
        self._auth_failed_at = self._now()
        self._token = None
        self._set_phase("auth_failed", text, force=not repeated_in_burst)

    async def use(self, op: Callable[[Client], Awaitable[T]]) -> T:
        """A query: demand of its own. Raises ``NotConnected`` (answer ``not_connected``), ``NotFound``,
        ``TimeoutError`` or a ``VikunjaError``."""
        self._cancel_idle()
        self._busy += 1
        try:
            return await asyncio.wait_for(self.guarded(op), self._host.tuning.query_timeout)
        except TimeoutError:
            if self.phase == "connecting":
                self._set_phase("error", TEXT_UNREACHABLE)
            raise
        finally:
            self._busy = max(0, self._busy - 1)
            if self._busy == 0:
                self._schedule_idle()

    # ── Polling ──────────────────────────────────────────────────────────────

    def _ensure_runner(self) -> None:
        if self._closed or self.polling:
            return
        self._runner = asyncio.get_running_loop().create_task(self._run(), name=f"vikunja_connector:{self.account}")

    def _next_due(self, now: float) -> float:
        tuning = self._host.tuning
        return now + tuning.interval * (1 + tuning.jitter * (2 * random.random() - 1))

    async def _run(self) -> None:
        tuning = self._host.tuning
        delay = tuning.backoff_start
        try:
            while not self._closed and self.wanted:
                if self.phase == "auth_failed":
                    remaining = self._hold_remaining()
                    if remaining > 0:
                        await self._pause(remaining)  # no request during the hold
                        continue
                    # The hold is over and the stream still wants the account: the round proves the account with
                    # one read (``_poll``), so a rejection costs one request per hold, not one per entity.
                    # Success reads the rest in the same round; a rejection starts the next hold.
                    await self._poll(sorted(self.wanted))
                    continue
                now = self._now()
                # A pending full state needs the whole wanted set read in one round.
                due = [entity for entity in sorted(self.wanted) if self._need_full or self._due.get(entity, 0.0) <= now]
                if due:
                    failed = await self._poll(due)
                    if self.phase == "auth_failed":
                        continue  # the hold starts: the top of the loop waits it out
                    if failed:
                        await self._pause(delay * (0.5 + random.random() / 2))
                        delay = min(delay * 2, tuning.backoff_max)
                        continue
                    delay = tuning.backoff_start
                upcoming = [self._due.get(entity, 0.0) for entity in self.wanted]
                if upcoming:
                    await self._pause(max(0.0, min(upcoming) - self._now()))
        finally:
            self._runner = None
            self._signal.set()

    async def _pause(self, seconds: float) -> None:
        """Sleep, but wake up when the want changes."""
        self._signal.clear()
        await self._host.tuning.wait(self._signal, seconds)

    async def _poll(self, entities: list[str]) -> bool:
        """Read these entities. ``True`` when at least one read failed.

        While the account is not proven (anything but an established ``connected``: first contact, a retry after an
        outage or a rejection) exactly one entity is read first. Only when that read worked are the others read, in
        parallel within the slots. A wrong token or a dead server therefore costs one request per attempt. The
        proving entity rotates after a failed proof (see ``_probe``)."""
        results: list[Any] = []
        if self.phase != "connected" and len(entities) > 1:
            first = self._probe % len(entities)
            entities = entities[first:] + entities[:first]
            results = await self._read(entities[:1])
            if self.phase != "connected":
                self._probe += 1
                entities = entities[:1]  # not proven: the rest waits for the next attempt
            else:
                results += await self._read(entities[1:])
        else:
            results = await self._read(entities)
        failed = False
        changes: dict[str, dict[str, Any] | None] = {}
        for entity, result in zip(entities, results, strict=True):
            if isinstance(result, NotConnected):
                failed = True
            elif isinstance(result, NotFound):
                if entity in self.wanted:
                    self._due[entity] = self._next_due(self._now())
                if entity in self._cache:
                    del self._cache[entity]
                    if self._sent.pop(entity, None) is not None:
                        changes[entity] = None
            elif isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                failed = True  # an answer that cannot be used: handled like an outage, never fatal
            elif entity in self.wanted:
                self._due[entity] = self._next_due(self._now())
                self._store(entity, result, changes)
        self._emit(changes, complete=set(entities) >= self.wanted)
        return failed

    async def _read(self, entities: list[str]) -> list[Any]:
        return list(await asyncio.gather(*(self._poll_one(entity) for entity in entities), return_exceptions=True))

    async def _poll_one(self, entity: str) -> Snapshot:
        ref = parse_entity_id(entity)
        assert ref is not None  # only valid ids are ever wanted
        cached = self._titles.get(entity)
        fresh = cached is not None and self._now() - cached[1] < self._host.tuning.title_ttl

        async def read(client: Client) -> Snapshot:
            return await fetch_snapshot(client, ref, title=cached[0] if fresh and cached else None)

        snapshot = await self.guarded(read)
        if entity in self.wanted and not fresh:
            self._titles[entity] = (snapshot.title, self._now())
        return snapshot

    # ── State ────────────────────────────────────────────────────────────────

    def _store(self, entity: str, snapshot: Snapshot, changes: dict[str, Any]) -> None:
        ref = parse_entity_id(entity)
        assert ref is not None
        wire = {
            "s": state_string(len(snapshot.tasks)),
            "a": attributes(snapshot, snapshot.title, board=ref.view is not None),
        }
        known = self._cache.get(entity)
        if known is None or (known["s"], known["a"]) != (wire["s"], wire["a"]):
            wire["lc"] = int(self._host.tuning.wall())  # when this connector saw the change
        else:
            wire["lc"] = known["lc"]
        self._cache[entity] = wire
        if not self._need_full and self._sent.get(entity) != wire:
            self._sent[entity] = wire
            changes[entity] = wire

    def _emit(self, changes: dict[str, dict[str, Any] | None], *, complete: bool = True) -> None:
        if not self.wanted or self.phase != "connected":
            return
        if self._need_full:
            if not complete:
                return  # a partial round (the single read after a hold): the full state follows with the next one
            self._need_full = False
            full = {entity: self._cache[entity] for entity in sorted(self.wanted) if entity in self._cache}
            self._sent = dict(full)
            self._host.queue_state(self.account, full, full=True)
        elif changes:
            self._host.queue_state(self.account, changes, full=False)

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def reset(self) -> None:
        """New credentials or address: forget everything, including a rejected token. Starts polling again at
        once when the stream still wants the account."""
        self._cancel_idle()
        self._auth_failed_at = None
        self._degraded = False
        self._token = None
        runner = self._runner
        if runner is not None and not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        self._cache.clear()
        self._sent.clear()
        self._titles.clear()
        self._due = dict.fromkeys(self.wanted, 0.0)
        self._set_phase("idle", force=True)
        if self.wanted:
            self._need_full = True
            self._ensure_runner()

    async def close(self) -> None:
        """The account is gone (or the connector stops): end everything quietly."""
        self._closed = True
        self._cancel_idle()
        runner = self._runner
        if runner is not None and not runner.done():
            runner.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        self._token = None
