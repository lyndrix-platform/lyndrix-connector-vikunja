"""Polling on demand: states, entities, change detection, interval, linger."""

import asyncio

from tests.support.data import seed
from tests.support.stack import make_stack

PROJECT = "todo.project_1"
BOARD = "todo.project_1_view_11"


async def test_nothing_is_requested_without_a_want(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    await asyncio.sleep(0.4)
    assert vk.requests == []
    assert not stack.ctx.bus.topics("dash:status")
    await stack.stop()


async def test_project_and_board_entities(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, BOARD, "todo.project_2"])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    changes = full["changes"]
    assert set(changes) == {PROJECT, BOARD, "todo.project_2"}
    assert changes[PROJECT]["s"] == "3"
    assert changes[PROJECT]["a"] == {"friendly_name": "Example Project"}
    assert changes["todo.project_2"]["s"] == "0"
    assert changes[BOARD]["s"] == "3"
    assert changes[BOARD]["a"] == {
        "friendly_name": "Example Project / Board",
        "buckets": [{"title": "Todo", "count": 2}, {"title": "Doing", "count": 1}, {"title": "Done", "count": 0}],
    }
    assert isinstance(changes[PROJECT]["lc"], int)
    assert stack.ctx.bus.phases("main")[:2] == ["connecting", "connected"]
    await stack.stop()


async def test_poll_interval_and_one_request_per_entity(db, vk, token):
    seed(vk)
    stack = await make_stack()  # interval 0.1 s
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.host.full_states("main"))
    await asyncio.sleep(0.55)
    tasks = vk.count(path="/api/v1/projects/1/tasks")
    assert 4 <= tasks <= 8, tasks
    assert vk.count(path="/api/v1/projects/1") == 1, "the title is read once, not on every poll"
    assert {r.query["filter"] for r in vk.requests if r.path.endswith("/tasks")} == {"done = false"}
    await stack.stop()


async def test_at_most_four_reads_at_a_time_per_account(db, vk, token):
    seed(vk)
    for project in range(3, 14):
        vk.add_project(project, f"Test project {project}")
    vk.delay = 0.05
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [f"todo.project_{p}" for p in range(1, 14)])
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=5)
    assert vk.max_inflight == 4
    await stack.stop()


async def test_unchanged_results_send_nothing_and_keep_lc(db, vk, token, monkeypatch):
    seed(vk)
    clock = {"now": 1_800_000_000}
    from app.logic import link as link_module

    monkeypatch.setattr(link_module.time, "time", lambda: clock["now"])
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.host.full_states("main"))
    clock["now"] += 100
    await asyncio.sleep(0.45)  # several polls, nothing changed
    assert len(stack.host.states("main")) == 1
    vk.add_task(1, 105, "Test task four")
    delta = (await stack.host.until(lambda: [p for p in stack.host.states("main") if not p["full"]]))[0]
    assert delta["changes"][PROJECT]["s"] == "4" and delta["changes"][PROJECT]["lc"] == 1_800_000_100
    # a change in the attributes alone (the project is renamed) moves lc as well
    clock["now"] += 50
    vk.projects[1]["title"] = "Renamed Project"
    stack.connector._links["main"]._titles.clear()  # the title is reused for a while; force the re-read
    await stack.host.until(lambda: len(stack.host.states("main")) >= 3)
    last = stack.host.states("main")[-1]["changes"][PROJECT]
    assert last["a"]["friendly_name"] == "Renamed Project" and last["lc"] == 1_800_000_150
    await stack.stop()


async def test_changes_and_removals_follow(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.host.full_states("main"))
    vk.set_done(1, 101)
    await stack.host.until(
        lambda: any(p["changes"].get(PROJECT, {}).get("s") == "2" for p in stack.host.states("main"))
    )
    board_changes = [p["changes"][BOARD] for p in stack.host.states("main") if BOARD in p["changes"] and not p["full"]]
    assert board_changes[-1]["a"]["buckets"][0] == {"title": "Todo", "count": 1}
    vk.remove_project(1)
    await stack.host.until(
        lambda: any(p["changes"].get(PROJECT, 0) is None for p in stack.host.states("main")), timeout=3
    )
    assert any(p["changes"].get(BOARD, 0) is None for p in stack.host.states("main"))
    await stack.stop()


async def test_a_project_that_appears_later_arrives_as_a_change(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, "todo.project_7"])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    assert set(full["changes"]) == {PROJECT}, "an unknown project is missing from the full state"
    vk.add_project(7, "Later Project")
    await stack.host.until(lambda: any("todo.project_7" in p["changes"] for p in stack.host.states("main")))
    await stack.stop()


async def test_a_changed_want_polls_the_new_entity_at_once(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=_slow())
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", [PROJECT, "todo.project_2"])
    delta = (await stack.host.until(lambda: [p for p in stack.host.states("main") if not p["full"]], timeout=2))[0]
    assert set(delta["changes"]) == {"todo.project_2"}
    assert vk.count(path="/api/v1/projects/1/tasks") == 1, "the other entity waits for its own interval"
    await stack.stop()


def _slow():
    from dataclasses import replace

    from tests.support.stack import FAST

    return replace(FAST, interval=30.0)


async def test_foreign_and_malformed_entity_ids_are_not_polled(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want(
        "main",
        ["light.kitchen", "todo.project_01", "todo.project_0", "todo.project_1_view_", "todo.project_1x", "todo.other"],
    )
    await asyncio.sleep(0.4)
    assert vk.requests == [] and not stack.host.states("main")
    await stack.stop()


async def test_the_polled_set_is_bounded(db, vk, token):
    from app.model import limits

    seed(vk)
    stack = await make_stack(tuning=_slow())
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [f"todo.project_{p}" for p in range(1, limits.MAX_POLLED_ENTITIES + 51)])
    await asyncio.sleep(0.5)
    link = stack.connector._links["main"]
    assert len(link.wanted) == limits.MAX_POLLED_ENTITIES
    await stack.stop()
