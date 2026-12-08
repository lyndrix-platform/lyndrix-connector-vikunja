"""Two core instances in one process: two connectors, two buses, one database, one secret store."""

import asyncio

import httpx
import pytest

from app.api.router import PERM_MANAGE
from tests.conftest import identity
from tests.support.api_app import build_app
from tests.support.ctx import Cluster
from tests.support.data import seed
from tests.support.stack import make_stack


@pytest.fixture()
async def pair(db):
    cluster, secrets = Cluster(), {}
    a = await make_stack(cluster=cluster, secrets=secrets, name="a")
    b = await make_stack(cluster=cluster, secrets=secrets, name="b")
    yield a, b
    await a.stop()
    await b.stop()


def client(stack):
    app = build_app(stack.service.accounts, identity(PERM_MANAGE, username="admin"))
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def listed(stack):
    return [a["id"] for a in stack.ctx.bus.topics("dash:accounts")[-1]["accounts"]]


async def test_an_account_change_on_a_is_visible_on_b(pair, vk, token):
    a, b = pair
    seed(vk)
    assert listed(a) == listed(b) == []
    async with client(a) as api:
        r = await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token, "groups": ["x"]})
        assert r.status_code == 201
    await b.host.until(lambda: listed(b) == ["house"])
    assert b.ctx.bus.topics("dash:accounts")[-1]["accounts"][0] == {
        "id": "house",
        "label": "House",
        "scope": "shared",
        "groups": ["x"],
        "default": False,
    }
    # B received the cluster event with the origin set, A's own announcement did not re-trigger A
    assert [t for t, _p in a.ctx.cluster_emits] == ["dash:accounts_changed"]
    changed = [p for p in b.ctx.bus.topics("dash:accounts_changed")]
    assert len(changed) == 1 and changed[0]["_origin"] == "a" and changed[0]["connector"] == "vikunja"
    assert len(a.ctx.bus.topics("dash:accounts")) == 2, "A announced once (start + once for the change)"
    # B can use the account at once: the row from the shared database, the token from the shared store
    reply = await b.host.query("house", "todo", {"entity_id": "todo.project_1"})
    assert reply["ok"] and len(reply["result"]) == 3
    # and A never read anything on B's behalf
    assert {r.authorization for r in vk.requests} == {f"Bearer {token}"} and a.ctx.bus.topics("dash:status") == []


async def test_update_and_delete_on_a_reach_b(pair, vk, token):
    a, b = pair
    async with client(a) as api:
        await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
        await b.host.until(lambda: listed(b) == ["house"])
        await api.put("/accounts/house", json={"label": "Home"})
        await b.host.until(lambda: b.ctx.bus.topics("dash:accounts")[-1]["accounts"][0]["label"] == "Home")
        await api.delete("/accounts/house")
        await b.host.until(lambda: listed(b) == [])
    reply = await b.host.query("house", "todo", {"entity_id": "todo.project_1"})
    assert reply["error"]["code"] == "unknown_account"


async def test_new_credentials_on_a_make_b_stop_and_report_idle(pair, vk, token):
    a, b = pair
    seed(vk)
    async with client(a) as api:
        await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
        await b.host.until(lambda: listed(b) == ["house"])
        b.host.want("house", ["todo.project_1"])
        await b.host.until(lambda: b.host.full_states("house"))
        # a rejected token on B, then a fix on A
        await api.put("/accounts/house", json={"token": "wrong-token-dummy"})
        await b.host.until(lambda: b.ctx.bus.phases("house")[-1] == "auth_failed", timeout=4)
        await api.put("/accounts/house", json={"token": token})
        await b.host.until(
            lambda: "idle" in b.ctx.bus.phases("house")[b.ctx.bus.phases("house").index("auth_failed") :]
        )
        # still wanted on B: it polls again with the new token by itself and sends a fresh full state
        await b.host.until(lambda: len(b.host.full_states("house")) >= 2, timeout=4)
        assert b.ctx.bus.phases("house")[-1] == "connected"


async def test_a_label_change_does_not_cost_b_its_state(pair, vk, token):
    a, b = pair
    seed(vk)
    async with client(a) as api:
        await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
        await b.host.until(lambda: listed(b) == ["house"])
        b.host.want("house", ["todo.project_1"])
        await b.host.until(lambda: b.host.full_states("house"))
        await api.put("/accounts/house", json={"label": "Renamed", "groups": ["g"]})
        await b.host.until(lambda: b.ctx.bus.topics("dash:accounts")[-1]["accounts"][0]["label"] == "Renamed")
        await asyncio.sleep(0.2)
    assert len(b.host.full_states("house")) == 1
    assert b.ctx.bus.phases("house") == ["connecting", "connected"]


async def test_only_the_instance_with_demand_polls(pair, vk, token):
    a, b = pair
    seed(vk)
    async with client(a) as api:
        await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
    await b.host.until(lambda: listed(b) == ["house"])
    b.host.want("house", ["todo.project_1"])
    await b.host.until(lambda: b.host.full_states("house"))
    await asyncio.sleep(0.3)
    assert a.ctx.bus.topics("dash:status") == [] and not a.host.states("house")
    assert vk.requests, "B polls"


async def test_a_peer_event_for_another_connector_is_ignored(pair):
    _a, b = pair
    before = len(b.ctx.bus.topics("dash:accounts"))
    b.ctx.bus.emit("dash:accounts_changed", {"connector": "other", "_origin": "x"})
    b.ctx.bus.emit("dash:accounts_changed", {"connector": "vikunja"})  # our own announcement: no _origin
    await asyncio.sleep(0.1)
    assert len(b.ctx.bus.topics("dash:accounts")) == before


async def test_a_database_hiccup_keeps_the_known_list(pair, vk, token, monkeypatch):
    a, b = pair
    async with client(a) as api:
        await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
    await b.host.until(lambda: listed(b) == ["house"])
    from app.logic import repository

    def broken():
        raise RuntimeError("database gone")

    monkeypatch.setattr(repository, "list_accounts", broken)
    await b.connector.reload()
    assert listed(b) == ["house"], "a failed read must not drop every account"
