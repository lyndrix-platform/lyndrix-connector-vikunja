"""The ``todo`` and ``states`` queries: shapes, refusals, bounds."""

import asyncio
import importlib
import json

import pytest

from app.model import limits
from tests.support import host_suite
from tests.support.data import seed
from tests.support.stack import make_stack

PROJECT = "todo.project_1"
BOARD = "todo.project_1_view_11"


@pytest.fixture()
async def stack(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    yield stack
    await stack.stop()


async def test_todo_of_a_project(stack, vk):
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["ok"], reply
    assert reply["result"] == [
        {
            "summary": "Test task one",
            "uid": "101",
            "status": "needs_action",
            "due": "2030-01-02T10:00:00Z",
            "priority": 3,
        },
        {"summary": "Test task two", "uid": "102", "status": "needs_action"},
        {"summary": "Test task three", "uid": "103", "status": "needs_action"},
    ]
    assert "dummy description" not in json.dumps(reply)
    assert vk.count(path="/api/v1/projects/1") == 0, "a query does not read the title"


async def test_todo_of_a_board_carries_the_bucket_in_board_order(stack):
    reply = await stack.host.query("main", "todo", {"entity_id": BOARD})
    assert [(i["summary"], i["bucket"]) for i in reply["result"]] == [
        ("Test task one", "Todo"),
        ("Test task two", "Todo"),
        ("Test task three", "Doing"),
    ]


async def test_todo_items_are_capped_and_the_reply_fits_the_budget(db, vk, token):
    vk.add_project(1, "Big Project")
    for index in range(limits.MAX_TODO_ITEMS + 100):
        vk.add_task(1, 1000 + index, "T" * 5000)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["ok"]
    assert 0 < len(reply["result"]) <= limits.MAX_TODO_ITEMS
    assert all(len(item["summary"]) <= limits.MAX_TITLE for item in reply["result"])
    assert len(json.dumps(reply["result"])) <= limits.MAX_RESULT_CHARS
    await stack.stop()


async def test_the_todo_result_passes_the_hosts_check(stack):
    if host_suite.host_path() is None:
        pytest.skip(host_suite.skip_reason())
    _conformance, _bus, protocol = host_suite.load()
    calls = importlib.import_module(f"{host_suite._ALIAS}.logic.connectors.calls")
    for entity in (PROJECT, BOARD, "todo.project_2"):
        reply = await stack.host.query("main", "todo", {"entity_id": entity})
        parsed = protocol.parse_reply(reply)
        assert parsed.ok and calls.check_query_result("todo", parsed.result) == reply["result"]


async def test_states_names_only_known_ids_and_no_attributes(stack):
    ids = [PROJECT, BOARD, "todo.project_2", "todo.project_99", "todo.project_1_view_99", "light.kitchen"]
    reply = await stack.host.query("main", "states", {"entity_ids": ids})
    assert reply["ok"], reply
    assert reply["result"] == {"states": {PROJECT: {"s": "3"}, BOARD: {"s": "3"}, "todo.project_2": {"s": "0"}}}


async def test_states_does_not_poll_and_sends_no_state(stack, vk):
    reply = await stack.host.query("main", "states", {"entity_ids": [PROJECT]})
    assert reply["ok"]
    await asyncio.sleep(0.4)
    assert stack.host.states("main") == []
    assert not stack.connector._links["main"].polling


@pytest.mark.parametrize(
    ("kind", "params", "code"),
    [
        ("history", {"entity_id": PROJECT, "from": 1, "to": 2}, "bad_query"),
        ("calendar", {"entity_id": "calendar.x", "from": 1, "to": 2}, "bad_query"),
        ("image", {"entity_id": "image.x"}, "bad_query"),
        ("registries", {}, "bad_query"),
        (None, {}, "bad_query"),
        ("todo", [], "bad_parameter"),
        ("todo", {}, "bad_parameter"),
        ("todo", {"entity_id": PROJECT, "extra": 1}, "bad_parameter"),
        ("todo", {"entity_id": "light.kitchen"}, "bad_entity"),
        ("todo", {"entity_id": "todo.shopping"}, "bad_entity"),
        ("todo", {"entity_id": "todo.project_01"}, "bad_entity"),
        ("todo", {"entity_id": "todo.project_1/../2"}, "bad_entity"),
        ("todo", {"entity_id": "todo.project_1?x=1"}, "bad_entity"),
        ("todo", {"entity_id": 5}, "bad_entity"),
        ("states", {"entity_ids": []}, "bad_parameter"),
        ("states", {"entity_ids": [PROJECT, PROJECT]}, "bad_parameter"),
        ("states", {"entity_ids": ["Not An Entity"]}, "bad_entity"),
        ("states", {"entity_ids": "todo.project_1"}, "bad_parameter"),
        ("states", {"entity_ids": [f"todo.project_{i}" for i in range(1, 52)]}, "bad_parameter"),
    ],
)
async def test_refused_queries_do_not_touch_vikunja(stack, vk, kind, params, code):
    reply = await stack.host.query("main", kind, params)
    assert reply["ok"] is False and reply["error"]["code"] == code, reply
    assert vk.requests == []
    assert not stack.ctx.bus.topics("dash:status"), "a refused query connects nothing"


async def test_an_unknown_account_is_refused(stack, vk):
    reply = await stack.host.query("nope", "todo", {"entity_id": PROJECT})
    assert reply["error"]["code"] == "unknown_account" and vk.requests == []


async def test_a_missing_list_is_not_found_and_the_account_stays_fine(stack):
    reply = await stack.host.query("main", "todo", {"entity_id": "todo.project_99"})
    assert reply["ok"] is False and reply["error"]["code"] == "not_found"
    assert stack.ctx.bus.phases("main")[-1] == "connected"


async def test_every_reply_echoes_the_request_id(stack):
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["request_id"]


async def test_a_query_connects_on_demand_and_the_account_idles_afterwards(stack):
    assert stack.ctx.bus.phases("main") == []
    await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert stack.ctx.bus.phases("main") == ["connecting", "connected"]
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1] == "idle", timeout=2)


async def test_any_call_is_refused_and_nothing_is_requested(stack, vk):
    for action, data in (("turn_on", {}), ("complete", {"uid": "101"}), ("add_item", {"summary": "x"})):
        reply = await stack.host.call("main", PROJECT, action, data)
        assert reply["ok"] is False and reply["error"]["code"] == "action_not_declared"
    reply = await stack.host.call("nope", PROJECT, "complete")
    assert reply["error"]["code"] == "unknown_account"
    assert vk.requests == [] and not stack.ctx.bus.topics("dash:status")
