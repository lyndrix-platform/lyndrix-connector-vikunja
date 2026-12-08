"""One simulated core instance: context, account service, connector, host simulator."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.logic.connector import VikunjaConnector
from app.logic.link import Tuning
from app.logic.service import ConnectorService
from tests.support.ctx import Cluster, FakeCtx
from tests.support.host_sim import HostSim

FAST = Tuning(
    interval=0.1,
    jitter=0.0,
    linger=0.3,
    query_timeout=3.0,
    http_timeout=2.0,
    batch_interval=0.02,
    backoff_start=0.05,
    backoff_max=0.2,
    auth_hold=0.5,
    title_ttl=600.0,
)


@dataclass
class Stack:
    ctx: FakeCtx
    service: ConnectorService
    connector: VikunjaConnector
    host: HostSim

    async def add_account(self, account_id: str, url: str, token: str, **fields: Any) -> dict[str, Any]:
        _created, view = await self.service.accounts.put(
            account_id, {"label": account_id.title(), "url": url, "token": token, **fields}
        )
        return view

    async def stop(self) -> None:
        await self.connector.stop()


async def make_stack(
    *,
    tuning: Tuning = FAST,
    ctx: FakeCtx | None = None,
    cluster: Cluster | None = None,
    secrets: dict[str, str] | None = None,
    name: str = "a",
    start: bool = True,
) -> Stack:
    ctx = ctx or FakeCtx(name=name, cluster=cluster, secrets=secrets)
    service = ConnectorService(ctx, tuning)
    stack = Stack(ctx, service, service.connector, HostSim(ctx))
    if start:
        service.db_ready = True
        service.connector.start()
        await stack.host.until(lambda: ctx.bus.topics("dash:accounts"))
    return stack
