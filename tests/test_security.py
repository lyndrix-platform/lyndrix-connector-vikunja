"""Security rules, each with the test that proves it: the token's path, GET only, redirects, size caps, the table,
the logs."""

import json
import logging
import re

import httpx
import pytest
from sqlalchemy import inspect, text

from app.api.router import PERM_MANAGE
from app.logic import vikunja_client as api
from app.logic.accounts import secret_key
from app.model import limits
from tests.conftest import REPO_ROOT, identity
from tests.support.api_app import build_app
from tests.support.data import seed
from tests.support.fake_vikunja import FakeVikunja
from tests.support.stack import make_stack

GOOD = "good-token-dummy-aaaa"
BAD = "bad-token-dummy-bbbb"


async def test_the_token_never_leaves_the_secret_store_path(db, vk, caplog):
    caplog.set_level(logging.DEBUG)
    seed(vk)
    vk.tokens = {GOOD}
    stack = await make_stack()
    app = build_app(stack.service.accounts, identity(PERM_MANAGE, username="admin"))
    responses: list[str] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

        async def put(path, **payload):
            responses.append((await client.put(path, json=payload)).text)

        await put("/accounts/good", label="Good", url=vk.url, token=GOOD)
        await put("/accounts/bad", label="Bad", url=vk.url, token=BAD)
        await put("/accounts/none", label="None", url=vk.url, token=GOOD)
        await put("/accounts/none", token=None)
        for payload in ({"id": "good"}, {"id": "bad"}):
            responses.append((await client.post("/accounts/test", json=payload)).text)
        responses.append((await client.get("/accounts")).text)

    for account in ("good", "bad", "none"):
        stack.host.want(account, ["todo.project_1", "todo.project_1_view_11"])
        await stack.host.query(account, "todo", {"entity_id": "todo.project_1"})
        await stack.host.query(account, "states", {"entity_ids": ["todo.project_1"]})
        await stack.host.call(account, "todo.project_1", "complete")
    await stack.host.until(lambda: stack.host.full_states("good"))
    await stack.host.until(lambda: stack.ctx.bus.phases("bad")[-1:] == ["auth_failed"])
    stack.host.discover()
    await stack.stop()

    # 1. the bus and the API bodies
    visible = json.dumps(stack.ctx.bus.history, default=str) + "\n".join(responses)
    for secret in (GOOD, BAD):
        assert secret not in visible
    # 2. the logs: message, arguments, tracebacks
    log_text = "\n".join(
        f"{r.getMessage()} {r.exc_text or ''} {r.args!r} {r.__dict__.get('exc_info')!r}" for r in caplog.records
    )
    for secret in (GOOD, BAD):
        assert secret not in log_text
    # 3. the table
    with db.engine.connect() as connection:
        dump = json.dumps(
            [list(row) for row in connection.execute(text("SELECT * FROM vikunja_connector_accounts"))], default=str
        )
        columns = {c["name"] for c in inspect(db.engine).get_columns("vikunja_connector_accounts")}
    assert GOOD not in dump and BAD not in dump
    assert "token" not in columns and "secret" not in columns and "has_token" in columns
    # 4. the secret store is the one place it lives
    assert stack.ctx.secrets[secret_key("good")] == GOOD and stack.ctx.secrets[secret_key("bad")] == BAD
    assert stack.ctx.secrets[secret_key("none")] == ""
    # 5. and Vikunja itself was the only peer to receive it, in the Authorization header only
    assert {r.authorization for r in vk.requests} <= {f"Bearer {GOOD}", f"Bearer {BAD}"}
    assert not any(GOOD in json.dumps([r.path, r.query]) for r in vk.requests)


async def test_only_get_is_ever_sent(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    await stack.service.accounts.probe({"id": "main"})
    stack.host.want("main", ["todo.project_1", "todo.project_1_view_11", "todo.project_2"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    await stack.host.query("main", "todo", {"entity_id": "todo.project_1"})
    await stack.host.query("main", "states", {"entity_ids": ["todo.project_1"]})
    for action in ("complete", "add_item", "update_item", "remove_item"):
        await stack.host.call("main", "todo.project_1", action, {"uid": "101"})
    assert len(vk.requests) > 5
    assert vk.methods == {"GET"}
    assert all(r.method == "GET" for r in vk.requests)
    await stack.stop()


async def test_the_helper_refuses_to_send_anything_but_get(vk, token):
    """The helper has no method parameter; and even a request built by other code never leaves it."""
    import urllib.request

    request = urllib.request.Request(vk.url + "/api/v1/projects", data=b"{}", method="POST")
    with pytest.raises(ValueError, match="only reads"):
        api._GetOnly().http_request(request)
    assert not vk.requests


def test_there_is_one_place_that_sends():
    sources = {p: p.read_text(encoding="utf-8") for p in (REPO_ROOT / "app").rglob("*.py")}
    senders = [p.name for p, text in sources.items() if re.search(r"urlopen|opener\.open|\.Request\(", text)]
    assert senders == ["vikunja_client.py"], senders
    client = sources[REPO_ROOT / "app" / "logic" / "vikunja_client.py"]
    assert len(re.findall(r"\.Request\(", client)) == 1 and 'method="GET"' in client
    assert not re.search(r"method\s*=\s*[\"'](?!GET)", client)


async def test_a_redirect_never_carries_the_token_elsewhere(db, vk, token):
    elsewhere = FakeVikunja({token})
    await elsewhere.start()
    seed(elsewhere)
    vk.redirect_to = elsewhere.url
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_1"})
    assert reply["ok"] is False and reply["error"]["code"] == "not_connected"
    assert (await stack.service.accounts.probe({"id": "main"})) == {"ok": False, "error": "not_vikunja"}
    stack.host.want("main", ["todo.project_1"])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    assert elsewhere.requests == [], "the redirect was not followed, so the token went nowhere else"
    assert vk.requests and {r.method for r in vk.requests} == {"GET"}
    await stack.stop()
    await elsewhere.stop()


async def test_the_environments_proxy_is_not_used(db, vk, token, monkeypatch):
    seed(vk)
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    assert (await stack.host.query("main", "todo", {"entity_id": "todo.project_1"}))["ok"]
    await stack.stop()


async def test_ssl_verification_is_on_unless_the_account_says_otherwise(db, vk, token):
    stack = await make_stack()
    view = await stack.add_account("main", vk.url, token)
    assert view["verify_tls"] is True
    view = await stack.add_account("lax", vk.url, token, verify_tls=False)
    assert view["verify_tls"] is False
    await stack.stop()


async def test_an_oversized_answer_is_refused_not_parsed(db, vk, token):
    vk.huge = limits.MAX_HTTP_BODY_BYTES + 4096
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    assert (await stack.service.accounts.probe({"id": "main"})) == {"ok": False, "error": "not_vikunja"}
    reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_1"})
    assert reply["ok"] is False and reply["error"]["code"] == "not_connected"
    assert stack.ctx.bus.phases("main")[-1] == "error"
    await stack.stop()


async def test_the_read_is_capped_at_the_size_limit(vk):
    seed(vk)
    vk.huge = 5000
    client = api.Client(vk.url, "t", max_bytes=1000)
    vk.tokens = {"t"}
    with pytest.raises(api.NotVikunja, match="too large"):
        await client.get_json(api.projects_path())


async def test_text_sizes_are_capped(db, vk, token):
    vk.add_project(1, "P" * 1000)
    vk.add_task(1, 1, "T" * 10_000, due_date="2030-01-02T10:00:00Z")
    vk.add_view(1, 11, "V" * 1000, buckets=[(1, "B" * 1000, [1])])
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", ["todo.project_1", "todo.project_1_view_11"])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    for entry in full["changes"].values():
        assert len(entry["a"]["friendly_name"]) <= limits.MAX_NAME
        for bucket in entry["a"].get("buckets", []):
            assert len(bucket["title"]) <= limits.MAX_BUCKET_TITLE
    reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_1_view_11"})
    assert len(reply["result"][0]["summary"]) == limits.MAX_TITLE
    assert len(reply["result"][0]["bucket"]) == limits.MAX_BUCKET_TITLE
    await stack.stop()


async def test_a_hostile_answer_never_breaks_the_connector(db, vk, token):
    """Whatever the server sends as JSON, the result stays a valid contract message (or an error), never a crash."""
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    for raw in (b"{}", b"[1,2,3]", b'[{"tasks": 5}]', b'[{"id": 1, "title": "x", "done": "no"}]', b"null", b'"text"'):
        vk.raw_body = raw
        reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_1_view_11"})
        assert "request_id" in reply
        reply = await stack.host.query("main", "states", {"entity_ids": ["todo.project_1"]})
        assert "request_id" in reply
    assert stack.ctx.bus.errors == []
    await stack.stop()


async def test_ensure_tables_is_idempotent_and_runs_under_the_bootstrap_lock(db):
    from app.model import database

    db.locks.clear()
    database.ensure_tables()
    database.ensure_tables()
    assert db.locks == ["lyndrix_bootstrap", "lyndrix_bootstrap"]
    assert "vikunja_connector_accounts" in inspect(db.engine).get_table_names()


async def test_ensure_tables_survives_a_lost_race(db, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.model import database
    from app.model.models import _Base

    real = _Base.metadata.create_all
    calls = {"n": 0}

    def racing(engine, checkfirst=True):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("CREATE TABLE", {}, Exception("(1050, \"Table 'x' already exists\")"))
        return real(engine, checkfirst=checkfirst)

    monkeypatch.setattr(_Base.metadata, "create_all", racing)
    database.ensure_tables()
    assert calls["n"] == 2


@pytest.mark.parametrize("code", [1020, 1205, 1213])
def test_retryable_write_errors(code):
    from sqlalchemy.exc import OperationalError

    from app.model.database import is_retryable, retry_write

    attempts = []

    def write():
        attempts.append(1)
        if len(attempts) < 3:
            raise OperationalError("UPDATE", {}, Exception(code, "boom"))
        return "done"

    assert is_retryable(OperationalError("x", {}, Exception(code, "boom")))
    assert retry_write(write, pause=0) == "done" and len(attempts) == 3
