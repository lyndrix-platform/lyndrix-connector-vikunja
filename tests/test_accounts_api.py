"""The account routes: rights, error format, secret semantics, the personal refusal, change events."""

import asyncio
import json

import httpx
import pytest

from app.api.router import PERM_MANAGE
from app.logic.accounts import secret_key
from tests.conftest import identity
from tests.support.api_app import build_app
from tests.support.stack import make_stack

SECRET = "super-secret-token-dummy-value"
ADMIN = identity(PERM_MANAGE, username="admin")
USER = identity("plugin:lyndrix.connector.vikunja:api:read", username="erika")
NOBODY = identity(username="nobody")


@pytest.fixture()
async def stack(db):
    stack = await make_stack()
    yield stack
    await stack.stop()


@pytest.fixture()
async def api(stack):
    app = build_app(stack.service.accounts, ADMIN)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.app = app  # type: ignore[attr-defined]
        client.log = []  # type: ignore[attr-defined]
        yield client


async def send(api, method, path, who=ADMIN, **kwargs):
    api.app.state.identity = who
    response = await api.request(method, path, **kwargs)
    api.log.append(response.text)
    return response


def body(extra=None):
    return {"label": "House", "url": "https://vikunja.example", "token": SECRET, **(extra or {})}


async def test_create_list_update_delete(api, stack):
    created = await send(api, "PUT", "/accounts/house", json=body({"groups": ["family"], "default": True}))
    assert created.status_code == 201
    account = created.json()
    assert account["id"] == "house" and account["scope"] == "shared"
    assert account["has"] == {"token": True} and account["default"] is True and account["groups"] == ["family"]
    assert account["url"] == "https://vikunja.example" and account["verify_tls"] is True
    assert isinstance(account["updated_at"], int) and isinstance(account["created_at"], int)
    assert "token" not in account
    listed = (await send(api, "GET", "/accounts")).json()
    assert listed == {"accounts": [account]}
    updated = await send(api, "PUT", "/accounts/house", json={"label": "Home"})
    assert updated.status_code == 200 and updated.json()["label"] == "Home"
    assert updated.json()["url"] == account["url"] and updated.json()["has"] == {"token": True}
    deleted = await send(api, "DELETE", "/accounts/house")
    assert deleted.status_code == 200 and deleted.json() == {"deleted": "house"}
    assert (await send(api, "GET", "/accounts")).json() == {"accounts": []}
    assert stack.ctx.secrets[secret_key("house")] == "", "the stored token is wiped with the account"


async def test_secret_field_semantics(api, stack):
    await send(api, "PUT", "/accounts/house", json=body())
    key = secret_key("house")
    assert stack.ctx.secrets[key] == SECRET
    first = (await send(api, "GET", "/accounts")).json()["accounts"][0]
    await asyncio.sleep(0)
    # absent = keep
    r = await send(api, "PUT", "/accounts/house", json={"label": "Other"})
    assert r.status_code == 200 and stack.ctx.secrets[key] == SECRET and r.json()["has"] == {"token": True}
    # a new value replaces it
    r = await send(api, "PUT", "/accounts/house", json={"token": "second-token-dummy"})
    assert stack.ctx.secrets[key] == "second-token-dummy" and r.json()["has"] == {"token": True}
    # null = delete
    r = await send(api, "PUT", "/accounts/house", json={"token": None})
    assert r.status_code == 200 and stack.ctx.secrets[key] == "" and r.json()["has"] == {"token": False}
    # deleting nothing is fine
    r = await send(api, "PUT", "/accounts/house", json={"token": None})
    assert r.status_code == 200 and r.json()["has"] == {"token": False}
    assert first["has"] == {"token": True}


async def test_the_token_is_in_no_response(api, stack):
    await send(api, "PUT", "/accounts/house", json=body())
    await send(api, "PUT", "/accounts/house", json={"label": "x"})
    await send(api, "GET", "/accounts")
    await send(api, "GET", "/accounts", who=USER)
    await send(api, "PUT", "/accounts/other", json=body({"url": "ftp://nope"}))  # an error echoes nothing either
    await send(api, "PUT", "/accounts/other", json={"label": "x", "url": "https://h.example", "token": SECRET + " "})
    await send(api, "POST", "/accounts/test", json={"id": "house"})
    assert api.log and all(SECRET not in text for text in api.log)
    announced = json.dumps(stack.ctx.bus.history, default=str)
    assert SECRET not in announced


async def test_rights(api):
    # unauthenticated
    api.app.state.identity = None
    assert (await api.get("/accounts")).status_code == 401
    assert (await api.put("/accounts/house", json=body())).status_code == 401
    assert (await api.post("/accounts/test", json={})).status_code == 401
    assert (await api.get("/accounts/me")).status_code == 401
    await send(api, "PUT", "/accounts/house", json=body({"groups": ["family"]}))
    for who in (USER, NOBODY, identity("plugin:lyndrix.connector.vikunja:api:write")):
        for method, path, payload in (
            ("PUT", "/accounts/house", body()),
            ("PUT", "/accounts/new", body()),
            ("DELETE", "/accounts/house", None),
            ("POST", "/accounts/test", {"id": "house"}),
        ):
            r = await send(api, method, path, who=who, json=payload)
            assert r.status_code == 403, (method, path)
            assert r.json() == {"error": {"code": "forbidden", "message": "accounts.manage is required"}}
    # nothing changed
    account = (await send(api, "GET", "/accounts")).json()["accounts"][0]
    assert account["label"] == "House"
    # api:write or any other permission is not accounts.manage; the exact permission is
    assert (await send(api, "DELETE", "/accounts/house", who=identity(PERM_MANAGE))).status_code == 200


async def test_reading_without_manage_shows_no_groups(api):
    await send(api, "PUT", "/accounts/house", json=body({"groups": ["family", "tech"], "default": True}))
    await send(api, "PUT", "/accounts/shed", json=body({"label": "Shed"}))
    for who in (USER, NOBODY):
        accounts = (await send(api, "GET", "/accounts", who=who)).json()["accounts"]
        assert [a["id"] for a in accounts] == ["house", "shed"]
        for account in accounts:
            assert set(account) == {"id", "label", "scope", "default"}
        assert "family" not in json.dumps(accounts) and "vikunja.example" not in json.dumps(accounts)
    managed = (await send(api, "GET", "/accounts")).json()["accounts"]
    assert managed[0]["groups"] == ["family", "tech"]


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE"])
async def test_personal_accounts_are_refused_clearly(api, stack, method):
    for who in (ADMIN, USER):
        r = await send(api, method, "/accounts/me", who=who, json=body() if method == "PUT" else None)
        assert r.status_code == 404
        assert r.json() == {
            "error": {
                "code": "personal_accounts_not_supported",
                "message": "personal accounts are not supported by this connector",
            }
        }
    assert (await send(api, "GET", "/accounts")).json() == {"accounts": []}
    assert not stack.ctx.secrets, "nothing stored"


async def test_me_and_default_are_not_shared_ids(api):
    r = await send(api, "PUT", "/accounts/default", json=body())
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_id" and r.json()["error"]["field"] == "id"


@pytest.mark.parametrize("account_id", ["UPPER", "-start", "has space", "a" * 41, "dot.dot", "ümlaut", "_x"])
async def test_invalid_ids(api, account_id):
    r = await send(api, "PUT", f"/accounts/{account_id}", json=body())
    assert r.status_code in (404, 422)
    if r.status_code == 422:
        assert r.json()["error"]["code"] == "invalid_id"


ERRORS = [
    ({"label": "x", "url": "https://h.example"}, "required", "token"),
    ({"url": "https://h.example", "token": SECRET}, "required", "label"),
    ({"label": "x", "token": SECRET}, "required", "url"),
    ({"label": "x", "url": None, "token": SECRET}, "required", "url"),
    (body({"surprise": 1}), "unknown_field", "surprise"),
    (body({"label": ""}), "invalid_field", "label"),
    (body({"label": "x" * 81}), "invalid_field", "label"),
    (body({"label": 5}), "invalid_field", "label"),
    (body({"label": "line\nbreak"}), "invalid_field", "label"),
    (body({"token": ""}), "invalid_field", "token"),
    (body({"token": 5}), "invalid_field", "token"),
    (body({"token": "has space"}), "invalid_field", "token"),
    (body({"token": "x" * 5000}), "invalid_field", "token"),
    (body({"verify_tls": "yes"}), "invalid_field", "verify_tls"),
    (body({"default": 1}), "invalid_field", "default"),
    (body({"groups": "family"}), "invalid_field", "groups"),
    (body({"groups": ["a", "a"]}), "invalid_field", "groups"),
    (body({"groups": [""]}), "invalid_field", "groups"),
    (body({"groups": ["g" * 129]}), "invalid_field", "groups"),
    (body({"groups": [f"g{i}" for i in range(65)]}), "invalid_field", "groups"),
    (body({"url": "ftp://h.example"}), "invalid_url", "url"),
    ([1, 2], "invalid_body", None),
    ("text", "invalid_body", None),
    (None, "invalid_body", None),
]


@pytest.mark.parametrize(("payload", "code", "field"), ERRORS)
async def test_error_format(api, payload, code, field):
    r = await send(api, "PUT", "/accounts/new", json=payload)
    assert r.status_code == 422
    error = r.json()["error"]
    assert error["code"] == code and (error.get("field") == field)
    assert set(r.json()) == {"error"} and set(error) <= {"code", "message", "field"}
    assert (await send(api, "GET", "/accounts")).json() == {"accounts": []}


async def test_invalid_json_and_large_bodies(api):
    r = await send(api, "PUT", "/accounts/new", content=b"{not json", headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_json"
    r = await send(api, "PUT", "/accounts/new", content=b"x" * 40_000, headers={"content-type": "application/json"})
    assert r.status_code == 413 and r.json()["error"]["code"] == "body_too_large"


async def test_unknown_account_on_delete(api):
    r = await send(api, "DELETE", "/accounts/ghost")
    assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_account"


async def test_a_failing_secret_store_changes_nothing(api, stack):
    stack.ctx.secret_store_down = True
    r = await send(api, "PUT", "/accounts/house", json=body())
    assert r.status_code == 503 and r.json()["error"] == {
        "code": "secret_store_failed",
        "message": "the token could not be stored (is Vault available?)",
        "field": "token",
    }
    stack.ctx.secret_store_down = False
    assert (await send(api, "GET", "/accounts")).json() == {"accounts": []}
    await send(api, "PUT", "/accounts/house", json=body())
    stack.ctx.secret_store_down = True
    r = await send(api, "PUT", "/accounts/house", json={"token": "x-new-dummy"})
    assert r.status_code == 503
    r = await send(api, "DELETE", "/accounts/house")
    assert r.status_code == 503
    stack.ctx.secret_store_down = False
    assert (
        len((await send(api, "GET", "/accounts")).json()["accounts"]) == 1
    ), "the account is still there, with its token"
    assert stack.ctx.secrets[secret_key("house")] == SECRET


async def test_only_one_default(api):
    await send(api, "PUT", "/accounts/a", json=body({"default": True}))
    await send(api, "PUT", "/accounts/b", json=body({"default": True}))
    accounts = {a["id"]: a for a in (await send(api, "GET", "/accounts")).json()["accounts"]}
    assert accounts["a"]["default"] is False and accounts["b"]["default"] is True


async def test_the_account_limit(api, monkeypatch):
    from app.logic import accounts

    monkeypatch.setattr(accounts, "MAX_ACCOUNTS", 2)
    for name in ("a", "b"):
        assert (await send(api, "PUT", f"/accounts/{name}", json=body())).status_code == 201
    r = await send(api, "PUT", "/accounts/c", json=body())
    assert r.status_code == 409 and r.json()["error"]["code"] == "too_many_accounts"
    assert (await send(api, "PUT", "/accounts/a", json={"label": "ok"})).status_code == 200


# ── events ───────────────────────────────────────────────────────────────────


async def test_every_change_is_announced_locally_and_to_the_cluster(api, stack):
    bus = stack.ctx.bus

    async def settle():
        await stack.host.until(lambda: not bus._tasks)

    start = len(bus.topics("dash:accounts"))
    await send(api, "PUT", "/accounts/house", json=body({"groups": ["family"], "default": True}))
    await settle()
    assert len(bus.topics("dash:accounts")) == start + 1
    announced = bus.topics("dash:accounts")[-1]
    assert announced == {
        "connector": "vikunja",
        "accounts": [{"id": "house", "label": "House", "scope": "shared", "groups": ["family"], "default": True}],
    }
    assert stack.ctx.cluster_emits == [("dash:accounts_changed", {"connector": "vikunja"})]
    await send(api, "PUT", "/accounts/house", json={"label": "Home"})
    await send(api, "DELETE", "/accounts/house")
    await settle()
    assert len(stack.ctx.cluster_emits) == 3 and all(p == {"connector": "vikunja"} for _t, p in stack.ctx.cluster_emits)
    assert bus.topics("dash:accounts")[-1]["accounts"] == []
    # a refused change announces nothing
    before = (len(bus.topics("dash:accounts")), len(stack.ctx.cluster_emits))
    await send(api, "PUT", "/accounts/new", json={"label": "x"})
    await send(api, "PUT", "/accounts/house", who=USER, json=body())
    assert (len(bus.topics("dash:accounts")), len(stack.ctx.cluster_emits)) == before
    # the emit carries cluster=True on the real path: the FakeCtx recorded it from the flag
    assert bus.errors == []
