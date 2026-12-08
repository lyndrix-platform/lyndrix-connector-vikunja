"""entrypoint.py: manifest (read the way the installer reads it), declared topics, setup wiring, health, locales."""

import ast
import importlib
import importlib.util
import json
import logging
import re
import sys
import types

import pytest

from app.logic.connector import EMITS, SUBSCRIBES, hello_payload
from app.version import VERSION
from tests.conftest import HAVE_CORE, REPO_ROOT
from tests.core_stub import FakeIdentity  # noqa: F401  (keeps the stub import explicit)

_PKG = "_connector_vikunja_under_test"


def _get(obj, key):
    return obj[key] if isinstance(obj, dict) else getattr(obj, key)


def _declared(manifest, kind):
    return _get(manifest.permissions, kind)


class SetupCtx:
    """Enough of ``ModuleContext`` for ``setup()``; enforces the manifest's subscribe/emit declarations."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.handlers = {}
        self.routers = []
        self.tasks = []
        self.log = logging.getLogger("test.connector_vikunja.setup")
        self.events = []
        self.secrets = {}

    def subscribe(self, topic):
        assert topic in _declared(self.manifest, "subscribe"), f"undeclared subscribe: {topic}"

        def decorator(fn):
            self.handlers[topic] = fn
            return fn

        return decorator

    def emit(self, topic, payload=None, *, cluster=False):
        assert topic in _declared(self.manifest, "emit"), f"undeclared emit: {topic}"
        self.events.append((topic, payload, cluster))

    def register_routes(self, router, public=False):
        self.routers.append((router, public))

    def create_task(self, coro, *, name=None):
        self.tasks.append((name, coro))

    async def aget_all_settings(self):
        return {"max_connections": "7", "linger_seconds": "90", "interval_seconds": "45"}

    async def aget_secret(self, key):
        return self.secrets.get(key)

    async def aset_secret(self, key, value):
        self.secrets[key] = value
        return True


@pytest.fixture()
def entrypoint(db, monkeypatch):
    """``entrypoint.py`` imported the way the core does - as a member of a package, so its relative imports resolve -
    sharing the test's ``app``."""
    if f"{_PKG}.entrypoint" not in sys.modules:
        for name in ("app.api.router", "app.logic.service", "app.logic.connector"):
            importlib.import_module(name)
        package = types.ModuleType(_PKG)
        package.__path__ = [str(REPO_ROOT)]
        sys.modules[_PKG] = package
        for name in list(sys.modules):
            if name == "app" or name.startswith("app."):
                sys.modules[f"{_PKG}.{name}"] = sys.modules[name]
        spec = importlib.util.spec_from_file_location(f"{_PKG}.entrypoint", REPO_ROOT / "entrypoint.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    module = sys.modules[f"{_PKG}.entrypoint"]
    monkeypatch.setattr(module, "_service", None)
    monkeypatch.setattr(module, "db_instance", db)  # the entrypoint imports it from core.api
    return module


def _manifest_call():
    tree = ast.parse((REPO_ROOT / "entrypoint.py").read_text(encoding="utf-8"))
    return next(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and node.targets[0].id == "manifest"  # type: ignore[attr-defined]
    )


def test_id_and_version_are_string_literals_the_installer_can_read():
    call = _manifest_call()
    literals = {kw.arg: kw.value.value for kw in call.keywords if isinstance(kw.value, ast.Constant)}
    assert literals["id"] == "lyndrix.connector.vikunja"
    assert literals["version"] == "0.1.0" == VERSION
    assert literals["type"] == "PLUGIN" and literals["kind"] == "connector"
    assert literals["min_core_version"] == "1.13.0"
    assert literals["placement"] == "any" and literals["auto_enable_on_install"] is False
    assert literals["repo_url"] == "https://github.com/lyndrix-platform/lyndrix-connector-vikunja"


def test_manifest(entrypoint):
    manifest = entrypoint.manifest
    assert _get(manifest, "tags") == ["tasks", "dashboard"]
    assert [(_get(d, "id"), _get(d, "version_constraint")) for d in _get(manifest, "dependencies")] == [
        ("lyndrix.plugin.extended_dashboards", ">=0.2.0")
    ]
    assert [_get(p, "id") for p in _get(manifest, "custom_permissions")] == ["accounts.manage"]
    assert _get(manifest, "i18n_namespace") == hello_payload()["i18n_namespace"]
    assert not _get(manifest, "react_ui") if hasattr(manifest, "react_ui") or isinstance(manifest, dict) else True
    roles = _get(manifest, "roles")
    assert [_get(r, "permissions") for r in roles] == [["plugin:lyndrix.connector.vikunja:accounts.manage"]]


def test_every_dash_topic_is_declared(entrypoint):
    manifest = entrypoint.manifest
    subscribe, emit = set(_declared(manifest, "subscribe")), set(_declared(manifest, "emit"))
    assert {"dash:discover", "dash:want", "dash:call", "dash:query", "dash:accounts_changed"} <= subscribe
    assert {
        "dash:hello",
        "dash:accounts",
        "dash:bye",
        "dash:status",
        "dash:state",
        "dash:call_result",
        "dash:query_result",
        "dash:accounts_changed",
    } <= emit
    assert set(SUBSCRIBES) <= subscribe and set(EMITS) <= emit
    assert {"db:connected", "vault:ready_for_data", "plugin:settings_changed"} <= subscribe
    assert all(t.startswith("dash:") for t in set(SUBSCRIBES) | set(EMITS))


def test_the_connector_only_uses_declared_topics_at_runtime():
    """Every ``dash:*`` string literal in the code is in the manifest's lists."""
    used = set()
    for path in (REPO_ROOT / "app").rglob("*.py"):
        used |= set(re.findall(r'"(dash:[a-z_]+)"', path.read_text(encoding="utf-8")))
    assert used <= set(SUBSCRIBES) | set(EMITS), used - set(SUBSCRIBES) - set(EMITS)


def test_settings(entrypoint):
    fields = {_get(f, "key"): f for f in _get(entrypoint.manifest, "settings_schema")}
    assert _get(fields["max_connections"], "default") == "20"
    assert _get(fields["linger_seconds"], "default") == "60"
    assert _get(fields["interval_seconds"], "default") == "60"


async def test_setup_wires_the_routes_and_the_bus(entrypoint, db):
    ctx = SetupCtx(entrypoint.manifest)
    entrypoint.setup(ctx)
    router, public = ctx.routers[0]
    assert public is False, "every account route needs a signed-in user"
    paths = {(route.path, tuple(sorted(route.methods))) for route in router.routes}
    assert ("/accounts", ("GET",)) in paths and ("/accounts/test", ("POST",)) in paths
    assert ("/accounts/{account_id}", ("PUT",)) in paths and ("/accounts/{account_id}", ("DELETE",)) in paths
    assert {("/accounts/me", (m,)) for m in ("GET", "PUT", "DELETE")} <= paths
    assert {"db:connected", "vault:ready_for_data", "plugin:settings_changed"} <= set(ctx.handlers)
    assert "connector_vikunja:start" in [name for name, _ in ctx.tasks]
    # run the start task: hello goes out, settings are applied
    start = next(coro for name, coro in ctx.tasks if name == "connector_vikunja:start")
    await start
    await entrypoint._service.connector._ready
    await entrypoint._service.connector.stop()
    assert ("dash:hello", hello_payload(), False) in ctx.events
    for _name, coro in ctx.tasks:
        coro.close()


async def test_setup_applies_the_settings(entrypoint, db):
    ctx = SetupCtx(entrypoint.manifest)
    entrypoint.setup(ctx)
    await next(coro for name, coro in ctx.tasks if name == "connector_vikunja:start")
    await entrypoint._service.connector._ready
    tuning = entrypoint._service.connector.tuning
    assert (tuning.max_connections, tuning.linger, tuning.interval) == (7, 90.0, 45.0)
    await entrypoint.teardown(ctx)
    assert ("dash:bye", {"connector": "vikunja"}, False) in ctx.events
    for _name, coro in ctx.tasks:
        coro.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({}, (20, 60.0, 60.0)),
        ({"max_connections": "abc", "linger_seconds": "", "interval_seconds": "x"}, (20, 60.0, 60.0)),
        ({"max_connections": "0", "linger_seconds": "1", "interval_seconds": "1"}, (1, 5.0, 15.0)),
        ({"max_connections": "999", "linger_seconds": "99999", "interval_seconds": "99999"}, (200, 3600.0, 3600.0)),
    ],
)
def test_settings_are_clamped(raw, expected):
    from app.logic.service import tuning_from_settings

    tuning = tuning_from_settings(raw)
    assert (tuning.max_connections, tuning.linger, tuning.interval) == expected


async def test_health_is_cheap_and_standby_is_healthy(entrypoint, db):
    assert (await entrypoint.health(None)).status == "unknown"
    ctx = SetupCtx(entrypoint.manifest)
    entrypoint.setup(ctx)
    service = entrypoint._service
    assert (await entrypoint.health(None)).details["reason"] == "table_not_initialized"
    service.db_ready = True
    service.connector.start()
    await service.connector._ready
    health = await entrypoint.health(None)
    assert health.status == "ok" and health.details["polling"] == 0, "no demand, no polling: healthy"
    queries = []
    from sqlalchemy import event

    event.listen(db.engine, "before_cursor_execute", lambda *a: queries.append(a))
    for _ in range(3):
        await entrypoint.health(None)
    assert queries == [], "health() runs no query"
    db.is_connected = False
    assert (await entrypoint.health(None)).details["reason"] == "db_unavailable"
    await service.connector.stop()
    for _name, coro in ctx.tasks:
        coro.close()


async def test_health_degrades_on_a_rejected_token(entrypoint, db, vk):
    from tests.support.stack import make_stack

    ctx = SetupCtx(entrypoint.manifest)
    entrypoint.setup(ctx)
    for _name, coro in ctx.tasks:
        coro.close()
    stack = await make_stack()
    entrypoint._service = stack.service
    await stack.add_account("main", vk.url, "wrong-token-dummy")
    await stack.host.query("main", "todo", {"entity_id": "todo.project_1"})
    health = await entrypoint.health(None)
    assert health.status == "degraded" and health.details["reason"] == "account_token_rejected"
    await stack.stop()


def test_hello_is_stable_and_declares_shared_accounts_only():
    hello = hello_payload()
    assert hello == hello_payload(), "a different hello without a bye would lock the name"
    assert hello["account_schema"]["personal"] is False and hello["account_schema"]["test"] is True
    assert hello["connector"] == "vikunja" and hello["i18n_namespace"] == "connector_vikunja"
    assert hello["capabilities"] == ["state", "todo"] and hello["domains"] == ["todo"] and hello["actions"] == {}
    json.dumps(hello)


def test_locales_have_the_same_keys_and_cover_every_label_key():
    def flat(tree, prefix=""):
        for key, value in tree.items():
            if isinstance(value, dict):
                yield from flat(value, f"{prefix}{key}.")
            else:
                yield f"{prefix}{key}"

    en = json.loads((REPO_ROOT / "locales" / "connector_vikunja.en.json").read_text(encoding="utf-8"))
    de = json.loads((REPO_ROOT / "locales" / "connector_vikunja.de.json").read_text(encoding="utf-8"))
    assert set(flat(en)) == set(flat(de))
    schema_keys = {
        f[k] for f in hello_payload()["account_schema"]["fields"] for k in ("label_key", "help_key") if k in f
    }
    assert schema_keys <= set(flat(en))
    # the English literals in the schema are the English locale
    for field in hello_payload()["account_schema"]["fields"]:
        node = en["fields"][field["key"]]
        assert (field["label"], field["help"]) == (node["label"], node["help"])


def test_requirements_are_plain_specifiers():
    for line in (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            assert re.fullmatch(
                r"[A-Za-z0-9_.-]+(\[[a-z,]+\])?([<>=!~]=?[0-9][0-9A-Za-z.*]*)(,[<>=!~]=?[0-9][0-9A-Za-z.*]*)*", line
            ), line
            assert " @ " not in line and "://" not in line and not line.startswith("-")


@pytest.mark.skipif(not HAVE_CORE, reason="needs a core on the path (PYTHONPATH=<core>/app)")
def test_manifest_validates_against_the_real_core(entrypoint):
    assert entrypoint.manifest.kind == "connector"
    assert entrypoint.manifest.dependencies[0].id == "lyndrix.plugin.extended_dashboards"
