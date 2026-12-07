"""A minimal stand-in for ``core.api``.

Used on a bare checkout. It covers exactly the names this plugin imports from
the core, so a new import from the core fails here loudly instead of being
papered over.
"""

import logging
import sys
import types
from contextlib import contextmanager
from types import SimpleNamespace


class FakeIdentity:
    """Stand-in for ``core.api.ApiIdentity``."""

    def __init__(self, username="tester", permissions=(), method="session"):
        self.username = username
        self.method = method
        self._permissions = frozenset(permissions)

    def allows(self, permission: str) -> bool:
        return permission in self._permissions


class FakeDb(SimpleNamespace):
    """``db_instance`` with a bootstrap lock that records its use."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.locks = []

    @contextmanager
    def advisory_lock(self, name, timeout=60, *, warn=True):
        self.locks.append(name)
        yield True


def install_core_stub() -> None:
    from fastapi import APIRouter, HTTPException, Request
    from pydantic import BaseModel, ConfigDict

    def require_api_auth(request: Request):
        identity = getattr(request.app.state, "identity", None)
        if identity is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return identity

    class _Loose(BaseModel):
        model_config = ConfigDict(extra="allow")

    class ModuleManifest(_Loose):
        id: str
        name: str
        version: str

    class PluginHealthStatus(_Loose):
        status: str = "unknown"

    api = types.ModuleType("core.api")
    api.APIRouter = APIRouter
    api.ApiIdentity = FakeIdentity
    api.require_api_auth = require_api_auth
    api.ModuleManifest = ModuleManifest
    api.PluginHealthStatus = PluginHealthStatus
    api.get_logger = logging.getLogger
    api.db_instance = FakeDb(engine=None, SessionLocal=None, is_connected=False)
    core = types.ModuleType("core")
    core.__path__ = []  # type: ignore[attr-defined]
    core.api = api  # type: ignore[attr-defined]
    sys.modules["core"] = core
    sys.modules["core.api"] = api
