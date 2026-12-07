"""The host's side of the conversation, for tests that do not use the conformance suite."""

from __future__ import annotations

import asyncio
from typing import Any

from tests.support.ctx import FakeCtx


class HostSim:
    """Plays the Extended Dashboards host on one instance's bus."""

    def __init__(self, ctx: FakeCtx) -> None:
        self.ctx = ctx
        self.bus = ctx.bus

    def discover(self) -> None:
        self.ctx.bus.emit("dash:discover", {})

    def want(self, account: str, entities: list[str]) -> None:
        self.bus.emit("dash:want", {"connector": "vikunja", "account": account, "entities": list(entities)})

    async def call(
        self, account: str, entity_id: str, action: str, data: Any = None, user: str = "tester", timeout: float = 5.0
    ) -> dict[str, Any]:
        payload = {
            "connector": "vikunja",
            "account": account,
            "entity_id": entity_id,
            "action": action,
            "data": data or {},
        }
        reply = await self.ctx.request(
            "dash:call", {**payload, "user": user}, reply_topic="dash:call_result", timeout=timeout
        )
        assert reply is not None, "no reply to dash:call"
        return reply

    async def query(
        self, account: str, kind: str, params: dict[str, Any], user: str = "tester", timeout: float = 5.0
    ) -> dict[str, Any]:
        payload = {"connector": "vikunja", "account": account, "kind": kind, "params": params, "user": user}
        reply = await self.ctx.request("dash:query", payload, reply_topic="dash:query_result", timeout=timeout)
        assert reply is not None, "no reply to dash:query"
        return reply

    async def settle(self) -> None:
        """Wait until every bus handler that is a task (``dash:want`` ...) has run."""
        await self.until(lambda: not self.bus._tasks)

    async def until(self, predicate: Any, timeout: float = 3.0) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(timeout * 5, 15.0)  # generous: a loaded machine must not fail a test
        while True:
            value = predicate()
            if value:
                return value
            if loop.time() > deadline:
                raise AssertionError("condition not reached in time")
            await asyncio.sleep(0.01)

    def states(self, account: str) -> list[dict[str, Any]]:
        return [p for p in self.bus.topics("dash:state") if p["account"] == account]

    def full_states(self, account: str) -> list[dict[str, Any]]:
        return [p for p in self.states(account) if p["full"]]
