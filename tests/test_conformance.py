"""The host's conformance suite, run against this connector with the fake Vikunja behind it.

Needs a checkout of the host plugin: ``EDASH_HOST_PATH=/path/to/lyndrix-plugin-extended-dashboards``.
"""

from dataclasses import replace

import pytest

from tests.support import host_suite
from tests.support.ctx import FakeCtx
from tests.support.data import seed
from tests.support.stack import FAST, make_stack

pytestmark = pytest.mark.skipif(host_suite.host_path() is None, reason=host_suite.skip_reason())

ENTITIES = ["todo.project_1", "todo.project_1_view_11"]

# What the suite cannot exercise on a read-only connector: it drives calls and cap checks through declared
# actions and history/registries queries, of which there are none; and there are no personal accounts.
EXPECTED_SKIPS = {
    "call without want connects on demand",  # no action to call
    "query without want succeeds",  # it uses history/registries; ``states`` does the on-demand check here
    "call: bad parameters refused",  # no declared action
    "call: foreign personal account refused",
    "query: foreign personal account refused",
    "states: foreign personal account refused",
    "call at the connection cap answers not_connected",  # needs an action; own test in test_connection.py
}


async def _run(vk, token, **conformance):
    conformance_mod, bus_mod, _protocol = host_suite.load()
    seed(vk)
    bus = bus_mod.MemoryBus()
    ctx = FakeCtx(name="connector", bus=bus.context("connector"))
    # the connector talks through the host's MemoryBus context; secrets/settings come from the stand-in
    ctx.subscribe, ctx.emit = bus.context("connector").subscribe, bus.context("connector").emit
    stack = await make_stack(ctx=ctx, start=False, tuning=replace(FAST, linger=0.3, max_connections=3))
    stack.service.db_ready = True
    for index in range(4):
        await stack.add_account(f"acc{index}", vk.url, token)
    stack.connector.start()
    report = await conformance_mod.ConnectorConformance(
        bus,
        "vikunja",
        entities=ENTITIES,
        stop=stack.connector.stop,
        remove_entity=lambda _account, _entity: vk.remove_project(1),
        **conformance,
    ).run()
    return report, bus


async def test_conformance_suite_passes(db, vk, token):
    report, bus = await _run(vk, token, linger=0.3, connection_cap=3)
    report.assert_ok()
    assert not bus.errors, bus.errors
    skipped = {c.name for c in report.checks if c.passed is None}
    assert skipped == EXPECTED_SKIPS, skipped
    passed = [c for c in report.checks if c.passed]
    assert len(passed) >= 13, [c.name for c in passed]
    required = {
        "hello",
        "accounts after hello",
        "connects only on demand",
        "states without want succeeds",
        "no state without want",
        "disconnects after the linger without want",
        "full state after first want",
        "status connected after want",
        "null on removal",
        "call: undeclared action refused",
        "bye on stop",
    }
    assert required <= {c.name for c in passed}
