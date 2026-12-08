"""The account's life: linger, rejected token and its hold, outages, the connection cap, pagination."""

import asyncio
from dataclasses import replace

from app.model import limits
from tests.support.clock import FakeClock
from tests.support.data import seed
from tests.support.fake_vikunja import FakeVikunja
from tests.support.stack import FAST, make_stack

PROJECT = "todo.project_1"
BOARD = "todo.project_1_view_11"


# ── Linger and idle ──────────────────────────────────────────────────────────


async def test_polling_stops_with_the_want_and_the_account_idles_after_the_linger(db, vk, token):
    seed(vk)
    clock = FakeClock()
    stack = await make_stack(tuning=clock.tuning(FAST, linger=60.0, interval=10.0))
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.host.full_states("main"))
    stack.host.want("main", [])
    await stack.host.settle()
    seen = len(vk.requests)
    await clock.advance(59)
    await asyncio.sleep(0.05)
    assert stack.ctx.bus.phases("main")[-1] == "connected", "still connected during the linger"
    assert len(vk.requests) == seen, "no polling once the want is empty"
    await clock.advance(2)
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1] == "idle")
    await clock.advance(500)
    await asyncio.sleep(0.05)
    assert len(vk.requests) == seen
    await stack.stop()


async def test_a_want_that_returns_within_the_linger_keeps_lc_and_sends_full_again(db, vk, token):
    seed(vk)
    clock = FakeClock()
    stack = await make_stack(tuning=clock.tuning(FAST, linger=300.0, interval=1000.0))
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    first = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    stack.host.want("main", [])
    await stack.host.settle()
    await clock.advance(120)  # the wall clock moves: a re-read value would get a new lc
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: len(stack.host.full_states("main")) == 2)
    assert stack.host.full_states("main")[1]["changes"][PROJECT]["lc"] == first["changes"][PROJECT]["lc"]
    assert stack.ctx.bus.phases("main").count("connecting") == 1
    await stack.stop()


async def test_no_state_goes_out_for_an_account_nobody_wants(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["ok"]
    await asyncio.sleep(0.3)
    assert stack.host.states("main") == []
    await stack.stop()


# ── Rejected token ───────────────────────────────────────────────────────────


async def test_a_rejected_token_reports_auth_failed_and_holds(db, vk, token):
    seed(vk)
    clock = FakeClock()
    stack = await make_stack(tuning=clock.tuning(FAST, auth_hold=60.0))
    await stack.add_account("main", vk.url, "wrong-token-dummy")
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "auth_failed"][-1]
    assert status["error"] == "Token abgelehnt" and "wrong-token" not in str(status)
    assert len(vk.requests) == 1, "first contact: one read proves the account, a wrong token costs one request"
    assert stack.ctx.bus.phases("main").count("auth_failed") == 1
    await clock.advance(59)
    await asyncio.sleep(0.05)
    assert len(vk.requests) == 1, "no request during the hold"
    # during the hold queries and wants are refused without a request
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["error"]["code"] == "not_connected" and len(vk.requests) == 1
    stack.host.want("main", [PROJECT])
    await stack.host.settle()
    await asyncio.sleep(0.05)
    assert len(vk.requests) == 1
    # after the hold the open stream retries once, for the whole account, and is rejected again
    await clock.advance(2)
    await stack.host.until(lambda: stack.ctx.bus.phases("main").count("auth_failed") >= 2)
    assert len(vk.requests) == 2, "one read per hold period, not one per entity"
    await stack.stop()


async def test_new_credentials_forget_the_rejection_and_report_idle(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=replace(FAST, auth_hold=60.0))
    await stack.add_account("main", vk.url, "wrong-token-dummy")
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    await stack.service.accounts.put("main", {"token": token})
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=3)
    phases = stack.ctx.bus.phases("main")
    assert "idle" in phases[phases.index("auth_failed") :] and phases[-1] == "connected"
    await stack.stop()


async def test_no_token_stored_is_a_rejection_not_an_outage(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    await stack.service.accounts.put("main", {"token": None})
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    assert vk.requests == []
    await stack.stop()


async def test_vault_away_is_an_outage_not_a_rejection(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.ctx.secret_store_down = True
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    assert "auth_failed" not in stack.ctx.bus.phases("main")
    stack.ctx.secret_store_down = False
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=3)
    await stack.stop()


# ── Outages ──────────────────────────────────────────────────────────────────


async def test_an_outage_backs_off_and_recovers(db, vk, token):
    seed(vk)
    clock = FakeClock()
    stack = await make_stack(tuning=clock.tuning(FAST, backoff_start=1.0, backoff_max=60.0))
    await stack.add_account("main", vk.url, token)
    vk.status = 503
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    status = [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "error"][-1]
    assert status["error"] == "Vikunja nicht erreichbar"
    assert not stack.host.states("main")
    assert len(vk.requests) == 1, "a dead server gets one attempt per backoff step, not one per entity"
    await clock.advance(0.4)  # the shortest first backoff is 0.5 s
    await asyncio.sleep(0.05)
    assert len(vk.requests) == 1
    # each backoff step (1 s, then 2 s, then 4 s at most) yields exactly one more attempt
    for expected, step in ((2, 1.01), (3, 2.01), (4, 4.01)):
        await clock.advance(step)
        await stack.host.until(lambda expected=expected: len(vk.requests) == expected)
    vk.status = None
    await clock.drive(lambda: stack.host.full_states("main"), step=8.0)
    assert stack.ctx.bus.phases("main")[-1] == "connected"
    await stack.stop()


async def test_a_closed_port_is_unreachable(db, vk, token):
    seed(vk)
    stack = await make_stack()
    url = vk.url
    await vk.stop()
    await stack.add_account("main", url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    await stack.stop()


async def test_rate_limiting_is_backed_off_too(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    vk.status = 429
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    assert [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "error"][-1]["error"] == (
        "Vikunja bremst Anfragen"
    )
    await stack.stop()


async def test_an_answer_that_is_not_vikunja(db, vk, token):
    seed(vk)
    vk.html = True
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    assert [p for p in stack.ctx.bus.topics("dash:status") if p["phase"] == "error"][-1]["error"] == (
        "Adresse antwortet nicht wie Vikunja"
    )
    await stack.stop()


async def test_a_slow_vikunja_does_not_stall_a_query_beyond_its_budget(db, vk, token):
    seed(vk)
    vk.delay = 1.0
    stack = await make_stack(tuning=replace(FAST, query_timeout=0.2))
    await stack.add_account("main", vk.url, token)
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["ok"] is False and reply["error"]["code"] == "timeout"
    assert stack.ctx.bus.phases("main")[-1] == "error"
    await stack.stop()


# ── Connection cap ───────────────────────────────────────────────────────────


async def test_the_connection_cap_refuses_one_account_too_many(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=replace(FAST, max_connections=2, linger=5.0))
    for name in ("a1", "a2", "a3"):
        await stack.add_account(name, vk.url, token)
    stack.host.want("a1", [PROJECT])
    stack.host.want("a2", [PROJECT])
    await stack.host.until(lambda: stack.host.full_states("a1") and stack.host.full_states("a2"))
    reply = await stack.host.query("a3", "todo", {"entity_id": PROJECT})
    assert reply["ok"] is False and reply["error"]["code"] == "not_connected"
    stack.host.want("a3", [PROJECT])
    await stack.host.until(lambda: "error" in stack.ctx.bus.phases("a3"))
    assert not stack.host.states("a3")
    await stack.stop()


# ── Pagination ───────────────────────────────────────────────────────────────


def many_tasks(vk: FakeVikunja, project: int, count: int, start: int = 1000) -> None:
    for index in range(count):
        vk.add_task(project, start + index, f"Test task {index}")


async def test_pagination_reads_every_page(db, vk, token):
    vk.add_project(1, "Big Project")
    many_tasks(vk, 1, 120)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    assert full["changes"][PROJECT]["s"] == "120" and "truncated" not in full["changes"][PROJECT]["a"]
    pages = [r.query["page"] for r in vk.requests if r.path.endswith("/tasks")][:3]
    assert pages == ["1", "2", "3"]
    assert {r.query["per_page"] for r in vk.requests if r.path.endswith("/tasks")} == {"50"}
    await stack.stop()


async def test_the_page_cap_is_a_lower_bound_and_says_so(db, vk, token):
    vk.add_project(1, "Huge Project")
    many_tasks(vk, 1, limits.PER_PAGE * limits.MAX_PAGES + 30)
    stack = await make_stack(tuning=replace(FAST, interval=30.0))
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT])
    full = (await stack.host.until(lambda: stack.host.full_states("main"), timeout=5))[0]
    assert full["changes"][PROJECT]["s"] == str(limits.PER_PAGE * limits.MAX_PAGES)
    assert full["changes"][PROJECT]["a"]["truncated"] is True
    assert vk.count(path="/api/v1/projects/1/tasks") == limits.MAX_PAGES
    await stack.stop()


async def test_a_bucket_that_fills_its_page_is_paged_per_bucket(db, vk, token):
    vk.add_project(1, "Board Project")
    many_tasks(vk, 1, 70)
    vk.add_task(1, 5, "Test other task")
    vk.add_view(1, 11, "Board", buckets=[(1, "Big", list(range(1000, 1070))), (2, "Small", [5])])
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [BOARD])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    assert full["changes"][BOARD]["s"] == "71"
    assert full["changes"][BOARD]["a"]["buckets"] == [{"title": "Big", "count": 70}, {"title": "Small", "count": 1}]
    await stack.stop()


async def test_a_view_that_is_not_a_board_is_a_flat_list(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", ["todo.project_1_view_10"])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    entry = full["changes"]["todo.project_1_view_10"]
    assert entry["s"] == "3" and entry["a"]["buckets"] == []
    await stack.stop()


async def test_buckets_are_bounded(db, vk, token):
    vk.add_project(1, "Wide Board")
    vk.add_view(1, 11, "Board", buckets=[(i, f"Bucket {i}", []) for i in range(1, 90)])
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [BOARD])
    full = (await stack.host.until(lambda: stack.host.full_states("main")))[0]
    assert len(full["changes"][BOARD]["a"]["buckets"]) == limits.MAX_BUCKETS
    await stack.stop()
