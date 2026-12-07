"""A remote end that misbehaves on the wire: every variant ends in a coarse answer, never in an exception, never in
a traceback in the log, never with the phase stuck at ``connecting``."""

import logging

import pytest

from app.logic import vikunja_client as api
from tests.support.data import seed
from tests.support.stack import make_stack

WIRE = {
    "ssh_banner": b"SSH-2.0-OpenSSH_9.7\r\n",
    "garbage_status": b"HTTP/1.1 abc OK\r\nContent-Length: 0\r\n\r\n",
    "no_status_at_all": b"\x00\x01\x02 binary rubbish\r\n\r\n",
    "closed_mid_headers": b"HTTP/1.1 200 OK\r\nContent-Le",
    "truncated_body": b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n[1,2",
    "non_utf8_body": b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Type: application/json\r\n\r\n\xff\xfe\xfd\xfc",
    "endless_header_line": b"HTTP/1.1 200 OK\r\nX: " + b"a" * 70_000 + b"\r\n\r\n",
    "empty": b"",
}
BODIES = {
    "wrong_shape_object": b'{"message": "hello"}',
    "wrong_shape_scalar": b"42",
    "null": b"null",
    "deep_nesting": b"[" * 5000 + b"]" * 5000,
}


@pytest.mark.parametrize("name", sorted(WIRE))
async def test_the_helper_is_total_on_the_wire(vk, name):
    vk.raw_wire = WIRE[name]
    client = api.Client(vk.url, "t", timeout=1.0)
    with pytest.raises(api.VikunjaError) as info:
        await client.get_json(api.projects_path())
    assert info.value.code in {"not_vikunja", "unreachable"}


@pytest.mark.parametrize("name", sorted(WIRE))
async def test_probe_answers_not_vikunja_for_something_that_is_no_http(db, vk, token, name):
    vk.raw_wire = WIRE[name]
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    answer = await stack.service.accounts.probe({"id": "main"})
    assert answer["ok"] is False and answer["error"] in {"not_vikunja", "unreachable"}
    if name in {"ssh_banner", "garbage_status", "no_status_at_all"}:
        assert answer["error"] == "not_vikunja"
    await stack.stop()


async def test_a_tls_handshake_with_a_plain_server_is_unreachable(db, vk, token):
    stack = await make_stack()
    await stack.add_account("main", vk.url.replace("http://", "https://"), token)
    assert (await stack.service.accounts.probe({"id": "main"})) == {"ok": False, "error": "unreachable"}
    await stack.stop()


@pytest.mark.parametrize("name", sorted(WIRE) + sorted(BODIES))
async def test_a_query_never_answers_internal_error_nor_stays_connecting(db, vk, token, caplog, name):
    caplog.set_level(logging.DEBUG)
    seed(vk)
    if name in WIRE:
        vk.raw_wire = WIRE[name]
    else:
        vk.raw_body = BODIES[name]
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    for kind, params in (
        ("todo", {"entity_id": "todo.project_1_view_11"}),
        ("states", {"entity_ids": ["todo.project_1"]}),
    ):
        reply = await stack.host.query("main", kind, params)
        assert reply["ok"] is False and reply["error"]["code"] in {"not_connected", "not_found"}, reply
        assert reply["error"]["code"] != "internal_error"
        assert stack.ctx.bus.phases("main")[-1] in {"error", "connected"}, stack.ctx.bus.phases("main")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or r.exc_info], "no traceback in the log"
    assert stack.ctx.bus.errors == []
    await stack.stop()


@pytest.mark.parametrize("name", sorted(WIRE) + sorted(BODIES))
async def test_a_stream_survives_a_misbehaving_remote_and_reports_error(db, vk, token, caplog, name):
    caplog.set_level(logging.DEBUG)
    seed(vk)
    if name in WIRE:
        vk.raw_wire = WIRE[name]
    else:
        vk.raw_body = BODIES[name]
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", ["todo.project_1", "todo.project_1_view_11"])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"], timeout=4)
    assert "connecting" != stack.ctx.bus.phases("main")[-1]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR or r.exc_info]
    # the remote heals: polling resumes and a full state arrives
    vk.raw_wire = vk.raw_body = None
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=4)
    await stack.stop()


async def test_an_unexpected_exception_while_reading_is_reported_like_an_unusable_answer(db, vk, token, monkeypatch):
    seed(vk)
    from app.logic import queries

    async def broken(*_a, **_k):
        raise TypeError("surprise")

    monkeypatch.setattr(queries, "fetch_snapshot", broken)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_1"})
    assert reply["error"]["code"] == "not_connected"
    assert stack.ctx.bus.phases("main")[-1] == "error"
    await stack.stop()
