"""A dashboard left open must come back by itself: after a rejected token, after an outage, after a query that
found the account working again. Each path ends with polling resumed, a ``full`` state, and a later change on the
bus."""

import asyncio
import itertools
from dataclasses import replace

from tests.support.data import seed
from tests.support.stack import FAST, make_stack

PROJECT = "todo.project_1"
BOARD = "todo.project_1_view_11"
WRONG = "wrong-token-dummy"
HOLD = 0.5


def tuning(**kw):
    return replace(FAST, auth_hold=HOLD, **kw)


async def resumed(stack, vk, *, fulls_before, entities=(PROJECT, BOARD)):
    """Polling is back: a full state arrived, and a task added afterwards reaches the bus."""
    await stack.host.until(lambda: len(stack.host.full_states("main")) > fulls_before, timeout=5)
    # An entity whose read failed in the very round of the full state follows as a change; none may stay missing.
    since = stack.host.states("main")[stack.host.states("main").index(stack.host.full_states("main")[fulls_before]) :]
    await stack.host.until(lambda: {e for p in since for e in p["changes"]} >= set(entities), timeout=3)
    vk.add_task(1, 900 + len(vk.tasks[1]), "Test task added later")
    await stack.host.until(
        lambda: any(
            p["changes"].get(PROJECT, {}).get("s") == str(len(vk.tasks[1]) - 1) for p in stack.host.states("main")
        ),
        timeout=3,
    )
    assert stack.ctx.bus.phases("main")[-1] == "connected"


# ── Finding 2: rejected token with a stream open ─────────────────────────────


async def test_an_open_stream_retries_once_per_hold_and_recovers(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=tuning())
    await stack.add_account("main", vk.url, WRONG)
    stack.host.want("main", [PROJECT, BOARD, "todo.project_2"])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    await asyncio.sleep(0.05)
    burst = len(vk.requests)
    assert burst <= 3
    await asyncio.sleep(HOLD * 3.3)
    later = vk.requests[burst:]
    assert 2 <= len(later) <= 4, "one read per hold period for the whole account, not one per entity"
    stamps = [r.at for r in vk.requests[burst - 1 :]]
    assert all(b - a >= HOLD * 0.9 for a, b in itertools.pairwise(stamps)), "never inside a hold"
    assert stack.ctx.bus.phases("main").count("auth_failed") >= 3 and not stack.host.states("main")
    vk.tokens = {WRONG}  # the server now accepts what is stored
    await resumed(stack, vk, fulls_before=0, entities=(PROJECT, BOARD, "todo.project_2"))
    await stack.stop()


async def test_no_want_no_retry(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=tuning())
    await stack.add_account("main", vk.url, WRONG)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    stack.host.want("main", [])
    await asyncio.sleep(0.1)
    seen = len(vk.requests)
    await asyncio.sleep(HOLD * 2.5)
    assert len(vk.requests) == seen
    await stack.stop()


async def test_a_want_that_returns_during_the_hold_waits_for_the_hold(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=tuning())
    await stack.add_account("main", vk.url, WRONG)
    stack.host.want("main", [PROJECT])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    stack.host.want("main", [])
    await asyncio.sleep(0.05)
    stack.host.want("main", [PROJECT])
    seen = len(vk.requests)
    await asyncio.sleep(HOLD * 0.5)
    assert len(vk.requests) == seen, "still inside the hold"
    vk.tokens = {WRONG}
    await stack.host.until(lambda: stack.host.full_states("main"), timeout=3)
    await stack.stop()


async def test_new_credentials_retry_at_once_with_a_stream_open(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=replace(FAST, auth_hold=60.0))
    await stack.add_account("main", vk.url, WRONG)
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    await stack.service.accounts.put("main", {"token": token})
    await resumed(stack, vk, fulls_before=0)
    await stack.stop()


# ── Finding 3: the recovery is noticed by something other than the poll loop ──


async def test_a_query_that_finds_the_account_working_restarts_the_open_stream(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=replace(FAST, auth_hold=60.0))
    await stack.add_account("main", vk.url, token)
    vk.tokens = {"other-token-dummy"}  # the stored token is rejected for now
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    link = stack.connector._links["main"]
    vk.tokens = {token}
    link._auth_failed_at -= 61  # the hold has passed; the poll loop's own retry is far away in time
    reply = await stack.host.query("main", "todo", {"entity_id": PROJECT})
    assert reply["ok"]
    await resumed(stack, vk, fulls_before=0)
    await stack.stop()


# ── Other recovery paths ─────────────────────────────────────────────────────


async def test_a_server_error_for_a_while_then_recovery(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.host.full_states("main"))
    vk.status = 500
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    await asyncio.sleep(0.4)
    vk.status = None
    await resumed(stack, vk, fulls_before=1)
    await stack.stop()


async def test_a_hanging_server_then_recovery(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=replace(FAST, http_timeout=0.2))
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.host.full_states("main"))
    vk.delay = 2.0
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"], timeout=4)
    vk.delay = 0.0
    await resumed(stack, vk, fulls_before=1)
    await stack.stop()


async def test_a_connection_refused_then_recovery(db, vk, token):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token)
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.host.full_states("main"))
    port = vk.port
    await vk.stop()
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    await asyncio.sleep(0.3)
    server = await asyncio.start_server(vk._handle, "127.0.0.1", port)
    vk._server = server
    await resumed(stack, vk, fulls_before=1)
    await stack.stop()


async def test_an_outage_first_then_a_rejection_then_recovery(db, vk, token):
    seed(vk)
    stack = await make_stack(tuning=tuning())
    await stack.add_account("main", vk.url, token)
    vk.status = 503
    stack.host.want("main", [PROJECT, BOARD])
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["error"])
    vk.status = None
    vk.tokens = {"other-token-dummy"}
    await stack.host.until(lambda: stack.ctx.bus.phases("main")[-1:] == ["auth_failed"])
    vk.tokens = {token}
    await resumed(stack, vk, fulls_before=0)
    await stack.stop()
