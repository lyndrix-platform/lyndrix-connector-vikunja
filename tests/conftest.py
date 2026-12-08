"""Test bootstrap and shared fixtures.

The suite runs in two places:

* inside a core checkout (``PYTHONPATH=<core>/app``) against the real
  ``core.api`` — ``core.services`` must be imported first there (circular
  import in lyndrix-core);
* on a bare checkout with only ``requirements-dev.txt`` installed. Then a
  minimal stand-in for ``core.api`` is installed (``tests/core_stub.py``).

Nothing here touches the network beyond ``127.0.0.1``: Vikunja is
``tests/support/fake_vikunja.py``.
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:  # pragma: no cover - only with a core on the path
    import core.services  # noqa: F401

    HAVE_CORE = True
except Exception:
    HAVE_CORE = False

from tests.core_stub import FakeDb, install_core_stub  # noqa: E402

if not HAVE_CORE:
    install_core_stub()

from sqlalchemy import create_engine, event  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from tests.support.fake_vikunja import FakeVikunja  # noqa: E402

TOKEN = "test-token-dummy-0001"


@pytest.fixture()
def db(monkeypatch):
    """In-memory SQLite with foreign keys enforced, like MariaDB does. One engine shared by everything in a test
    (so two simulated instances see the same database)."""
    from app.model import database

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    event.listen(engine, "connect", lambda conn, _rec: conn.execute("PRAGMA foreign_keys=ON"))
    fake = FakeDb(engine=engine, SessionLocal=sessionmaker(bind=engine), is_connected=True)
    monkeypatch.setattr(database, "db_instance", fake)
    database.ensure_tables()
    return fake


@pytest.fixture()
async def vk():
    server = FakeVikunja(tokens={TOKEN})
    await server.start()
    yield server
    await server.stop()


@pytest.fixture()
def token():
    return TOKEN


def identity(*permissions, username="tester"):
    from tests.core_stub import FakeIdentity

    return FakeIdentity(username=username, permissions=permissions)


@pytest.fixture()
def manage_identity():
    from app.api.router import PERM_MANAGE

    return identity(PERM_MANAGE, username="admin")


__all__ = ["REPO_ROOT", "TOKEN", "SimpleNamespace", "identity"]
