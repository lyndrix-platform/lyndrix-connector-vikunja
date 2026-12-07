"""``POST /accounts/test``: one authenticated read, a coarse answer, never the upstream body."""

import asyncio
import json

import httpx
import pytest

from app.api.router import PERM_MANAGE
from tests.conftest import identity
from tests.support.api_app import build_app
from tests.support.fake_vikunja import FakeVikunja
from tests.support.stack import make_stack

SECRET = "probe-token-dummy"


@pytest.fixture()
async def api(db):
    stack = await make_stack()
    app = build_app(stack.service.accounts, identity(PERM_MANAGE, username="admin"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        client.stack = stack  # type: ignore[attr-defined]
        yield client
    await stack.stop()


async def test_ok(api, vk, token):
    vk.add_project(1, "Example Project")
    r = await api.post("/accounts/test", json={"url": vk.url, "token": token})
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert [(q.method, q.path, q.query) for q in vk.requests] == [
        ("GET", "/api/v1/projects", {"page": "1", "per_page": "1"})
    ], "one authenticated read, nothing else"


async def test_auth_failed(api, vk):
    r = await api.post("/accounts/test", json={"url": vk.url, "token": "wrong-token-dummy"})
    assert r.json() == {"ok": False, "error": "auth_failed"}
    assert len(vk.requests) == 1 and "wrong-token-dummy" not in r.text


async def test_forbidden_is_auth_failed_too(api, vk, token):
    vk.status = 403
    assert (await api.post("/accounts/test", json={"url": vk.url, "token": token})).json() == {
        "ok": False,
        "error": "auth_failed",
    }


async def test_unreachable(api, vk, token):
    url = vk.url
    await vk.stop()
    r = await api.post("/accounts/test", json={"url": url, "token": token})
    assert r.json() == {"ok": False, "error": "unreachable"}


async def test_a_server_error_is_unreachable(api, vk, token):
    vk.status = 502
    assert (await api.post("/accounts/test", json={"url": vk.url, "token": token})).json()["error"] == "unreachable"


async def test_unreachable_on_a_silent_server_within_the_timeout(api, vk, token, monkeypatch):
    from app.logic import vikunja_client

    real = vikunja_client.probe

    async def quick(url, tok, **kw):
        return await real(url, tok, **{**kw, "timeout": 0.3})

    monkeypatch.setattr(vikunja_client, "probe", quick)
    vk.delay = 3.0
    r = await api.post("/accounts/test", json={"url": vk.url, "token": token})
    assert r.json() == {"ok": False, "error": "unreachable"}


@pytest.mark.parametrize("flag", ["html", "redirect", "not_json", "not_a_list", "not_found"])
async def test_not_vikunja(api, vk, token, flag):
    other = FakeVikunja({token})
    await other.start()
    try:
        if flag == "html":
            vk.html = True
        elif flag == "redirect":
            vk.redirect_to = other.url
        elif flag == "not_json":
            vk.raw_body = b"UPSTREAM TEXT NOT TO SEE"
        elif flag == "not_a_list":
            vk.raw_body = b'{"message": "UPSTREAM TEXT NOT TO SEE"}'
        else:
            vk.status = 404
        r = await api.post("/accounts/test", json={"url": vk.url, "token": token})
        assert r.json() == {"ok": False, "error": "not_vikunja"}
        assert "UPSTREAM" not in r.text and other.requests == []
    finally:
        await other.stop()


async def test_a_plain_web_server_is_not_vikunja(api, token):
    async def serve(reader, writer):
        await reader.read(1024)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 24\r\nContent-Type: text/plain\r\n\r\nUPSTREAM BODY NOT TO SEE"
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        r = await api.post("/accounts/test", json={"url": f"http://127.0.0.1:{port}", "token": token})
    finally:
        server.close()
    assert r.json() == {"ok": False, "error": "not_vikunja"} and "UPSTREAM" not in r.text


async def test_missing_secret_fields_come_from_the_stored_account(api, vk, token):
    await api.put("/accounts/house", json={"label": "House", "url": vk.url, "token": token})
    assert (await api.post("/accounts/test", json={"id": "house"})).json() == {"ok": True}
    # a changed address is probed with the stored token, nothing is saved
    other = FakeVikunja({token})
    await other.start()
    try:
        r = await api.post("/accounts/test", json={"id": "house", "url": other.url})
        assert r.json() == {"ok": True} and len(other.requests) == 1
    finally:
        await other.stop()
    stored = (await api.get("/accounts")).json()["accounts"][0]
    assert stored["url"] == vk.url
    # a wrong token typed into the form overrides the stored one for the probe only
    r = await api.post("/accounts/test", json={"id": "house", "token": "typed-wrong-dummy"})
    assert r.json() == {"ok": False, "error": "auth_failed"}
    assert api.stack.ctx.secrets["vikunja_account_token.house"] == token


@pytest.mark.parametrize(
    ("payload", "status", "code", "field"),
    [
        ({"token": SECRET}, 422, "required", "url"),
        ({"url": "https://vikunja.example"}, 422, "required", "token"),
        ({"url": "https://u:p@vikunja.example", "token": SECRET}, 422, "invalid_url", "url"),
        ({"url": "https://vikunja.example", "token": SECRET, "x": 1}, 422, "unknown_field", "x"),
        ({"id": "ghost"}, 404, "unknown_account", "id"),
        ({"id": "house", "url": "https://vikunja.example"}, 422, "required", "token"),
    ],
)
async def test_errors(api, payload, status, code, field):
    await api.put("/accounts/house", json={"label": "H", "url": "https://vikunja.example", "token": SECRET})
    api.stack.ctx.secrets["vikunja_account_token.house"] = ""
    r = await api.post("/accounts/test", json=payload)
    assert r.status_code == status and r.json()["error"]["code"] == code and r.json()["error"]["field"] == field
    assert SECRET not in json.dumps(r.json())
