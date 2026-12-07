"""What this connector sends, read by the host's own parsers (from the checkout ``EDASH_HOST_PATH`` points at)."""

import json

import pytest

from app.logic.connector import hello_payload
from tests.support import host_suite
from tests.support.data import seed
from tests.support.stack import make_stack

pytestmark = pytest.mark.skipif(host_suite.host_path() is None, reason=host_suite.skip_reason())


@pytest.fixture()
def host():
    _conformance, _bus, protocol = host_suite.load()
    return protocol


def test_the_hello_is_valid_for_the_host(host):
    hello = host.parse_hello(json.loads(json.dumps(hello_payload())))
    assert hello.connector == "vikunja" and hello.account_schema.personal is False and hello.account_schema.test is True
    assert hello.ignored_capabilities == (), "every capability is one the host knows"
    assert hello.capabilities == {"state", "todo"}
    assert hello.domains == {"todo"} and hello.actions == {}
    assert {f.key: f.type for f in hello.account_schema.fields} == {
        "url": "url",
        "token": "secret",
        "verify_tls": "bool",
    }
    assert [f.key for f in hello.account_schema.fields] == ["url", "token", "verify_tls"]


async def test_accounts_states_and_replies_are_valid_for_the_host(db, vk, token, host):
    seed(vk)
    stack = await make_stack()
    await stack.add_account("main", vk.url, token, groups=["family"], default=True)
    await stack.add_account("shed", vk.url, token)
    await stack.host.until(lambda: len(stack.ctx.bus.topics("dash:accounts")[-1]["accounts"]) == 2)
    accounts = host.parse_accounts(stack.ctx.bus.topics("dash:accounts")[-1], personal_allowed=False)
    assert [(a.id, a.scope, a.default, a.groups) for a in accounts.accounts] == [
        ("main", "shared", True, frozenset({"family"})),
        ("shed", "shared", False, frozenset()),
    ]
    stack.host.want("main", ["todo.project_1", "todo.project_1_view_11"])
    await stack.host.until(lambda: stack.host.full_states("main"))
    batch = host.parse_state_batch(stack.host.full_states("main")[0])
    assert batch.full is True and set(batch.changes) == {"todo.project_1", "todo.project_1_view_11"}
    vk.set_done(1, 101)
    await stack.host.until(lambda: stack.host.states("main")[-1]["full"] is False)
    host.parse_state_batch(stack.host.states("main")[-1])
    reply = await stack.host.query("main", "states", {"entity_ids": ["todo.project_1", "todo.project_9"]})
    wanted = frozenset({"todo.project_1", "todo.project_9"})
    assert set(host.parse_states_result(host.parse_reply(reply).result, wanted)) == {"todo.project_1"}
    reply = await stack.host.call("main", "todo.project_1", "complete")
    parsed = host.parse_reply(reply)
    assert parsed.ok is False and parsed.error_code == "action_not_declared"
    await stack.stop()
