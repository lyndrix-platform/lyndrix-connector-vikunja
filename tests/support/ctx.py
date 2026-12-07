"""A stand-in for the core's ``ModuleContext`` with a bus that behaves like the core's.

* every subscriber of a topic gets the same payload object,
* sync handlers run inline, coroutine handlers become tasks (errors are
  recorded in ``bus.errors`` — the core logs them),
* ``emit(..., cluster=True)`` reaches the other instances of a ``Cluster``
  with ``_origin`` set,
* ``aget_secret`` / ``aset_secret`` work on a dict that several instances can
  share (the "Vault").
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import logging
from typing import Any
from uuid import uuid4


class LocalBus:
    def __init__(self, name: str = "a") -> None:
        self.name = name
        self.subscribers: dict[str, list[Any]] = {}
        self.history: list[tuple[str, dict[str, Any]]] = []
        self.errors: list[BaseException] = []
        self._tasks: set[asyncio.Task[Any]] = set()

    def emit(self, topic: str, payload: dict[str, Any] | None = None) -> None:
        payload = {} if payload is None else payload
        self.history.append((topic, payload))
        for handler in list(self.subscribers.get(topic, ())):
            try:
                if inspect.iscoroutinefunction(handler):
                    task = asyncio.get_running_loop().create_task(handler(payload))
                    self._tasks.add(task)
                    task.add_done_callback(self._done)
                else:
                    handler(payload)
            except Exception as exc:
                self.errors.append(exc)

    def _done(self, task: asyncio.Task[Any]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            self.errors.append(task.exception())  # type: ignore[arg-type]

    def topics(self, topic: str) -> list[dict[str, Any]]:
        return [payload for name, payload in self.history if name == topic]

    def phases(self, account: str) -> list[str]:
        return [p["phase"] for p in self.topics("dash:status") if p.get("account") == account]


class Cluster:
    """Delivers ``cluster=True`` emits to every other instance, like the core's bus bridge."""

    def __init__(self) -> None:
        self.members: list[FakeCtx] = []

    def relay(self, origin: FakeCtx, topic: str, payload: dict[str, Any]) -> None:
        for member in self.members:
            if member is not origin:
                member.bus.emit(topic, {**copy.deepcopy(payload), "_origin": origin.bus.name})


class FakeCtx:
    def __init__(
        self,
        *,
        name: str = "a",
        secrets: dict[str, str] | None = None,
        cluster: Cluster | None = None,
        bus: Any = None,
        settings: dict[str, Any] | None = None,
    ) -> None:
        self.bus = bus or LocalBus(name)
        self.secrets: dict[str, str] = secrets if secrets is not None else {}
        self.secret_store_down = False
        self.settings = dict(settings or {})
        self.cluster = cluster
        self.log = logging.getLogger(f"test.connector_vikunja.{name}")
        self.routers: list[Any] = []
        self.cluster_emits: list[tuple[str, dict[str, Any]]] = []
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._reply_topics: set[str] = set()
        if cluster is not None:
            cluster.members.append(self)

    # bus ------------------------------------------------------------------

    def subscribe(self, topic: str) -> Any:
        def decorator(handler: Any) -> Any:
            self.bus.subscribers.setdefault(topic, []).append(handler)
            return handler

        return decorator

    def emit(self, topic: str, payload: dict[str, Any] | None = None, *, cluster: bool = False) -> None:
        self.bus.emit(topic, payload)
        if cluster:
            self.cluster_emits.append((topic, payload or {}))
            if self.cluster is not None:
                self.cluster.relay(self, topic, payload or {})

    async def request(
        self, topic: str, payload: dict[str, Any] | None = None, *, reply_topic: str, timeout: float = 10.0
    ) -> dict[str, Any] | None:
        if reply_topic not in self._reply_topics:
            self._reply_topics.add(reply_topic)
            self.bus.subscribers.setdefault(reply_topic, []).append(self._on_reply)
        request_id = str(uuid4())
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            self.bus.emit(topic, {**(payload or {}), "request_id": request_id})
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            return None
        finally:
            self._pending.pop(request_id, None)

    def _on_reply(self, payload: dict[str, Any]) -> None:
        future = self._pending.get(payload.get("request_id"))
        if future is not None and not future.done():
            future.set_result(payload)

    # core services ----------------------------------------------------------

    async def aget_secret(self, key: str) -> str | None:
        return None if self.secret_store_down else self.secrets.get(key)

    async def aset_secret(self, key: str, value: str) -> bool:
        if self.secret_store_down:
            return False
        self.secrets[key] = value
        return True

    async def aget_all_settings(self) -> dict[str, Any]:
        return dict(self.settings)

    def register_routes(self, router: Any, public: bool = False) -> None:
        self.routers.append((router, public))
