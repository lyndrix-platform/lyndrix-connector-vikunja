"""Loading the host's conformance suite from a checkout of Extended Dashboards.

The suite lives in the host repository (``app/testing/``). That repository has
its own package called ``app`` — the same name this plugin uses — so the host
checkout is loaded under another name (``edash_host_app``); its relative
imports keep working.

Point ``EDASH_HOST_PATH`` at a checkout of the host plugin. Without it the
tests that need the suite are skipped with a message that says so.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

ENV = "EDASH_HOST_PATH"
_ALIAS = "edash_host_app"


def host_path() -> Path | None:
    value = os.environ.get(ENV)
    if not value:
        return None
    path = Path(value)
    return path if (path / "app" / "testing" / "connector_conformance.py").is_file() else None


def skip_reason() -> str:
    if not os.environ.get(ENV):
        return f"{ENV} is not set: point it at a checkout of lyndrix-plugin-extended-dashboards (conformance suite)"
    return f"{ENV}={os.environ[ENV]} has no app/testing/connector_conformance.py"


def load() -> tuple[ModuleType, ModuleType, ModuleType]:
    """(conformance, bus, protocol) modules of the host checkout."""
    root = host_path()
    assert root is not None, skip_reason()
    if _ALIAS not in sys.modules:
        package_dir = root / "app"
        spec = importlib.util.spec_from_file_location(
            _ALIAS, package_dir / "__init__.py", submodule_search_locations=[str(package_dir)]
        )
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[_ALIAS] = module
        sys.dont_write_bytecode = True  # never write .pyc files into the host checkout
        spec.loader.exec_module(module)
    return (
        importlib.import_module(f"{_ALIAS}.testing.connector_conformance"),
        importlib.import_module(f"{_ALIAS}.testing.bus"),
        importlib.import_module(f"{_ALIAS}.logic.connectors.protocol"),
    )
