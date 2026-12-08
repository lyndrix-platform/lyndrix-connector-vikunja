"""Database helpers (cluster-safe, like the host plugin's).

N core instances share one MariaDB. Bootstrap DDL runs under
``db_instance.advisory_lock("lyndrix_bootstrap")`` and treats "already exists"
as "a peer did it". MariaDB ≥ 11.6 runs ``innodb_snapshot_isolation=ON``: a
REPEATABLE READ transaction that updates a row another transaction changed
since its first read fails with error 1020 — so sessions run READ COMMITTED and
short write transactions are retried on 1020/1205/1213.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext
from typing import TypeVar

from core.api import db_instance, get_logger
from sqlalchemy.orm import Session

from .models import _Base

log = get_logger("Plugin:ConnectorVikunja:DB")

T = TypeVar("T")

RETRYABLE_CODES = frozenset({1020, 1205, 1213})  # snapshot conflict, lock wait timeout, deadlock
_EXISTS_CODES = frozenset({1050, 1060, 1061})
_EXISTS_TEXT = ("already exists", "duplicate column")


def db_error_code(exc: BaseException) -> int | None:
    orig = getattr(exc, "orig", None) or exc
    errno = getattr(orig, "errno", None)
    if isinstance(errno, int):
        return errno
    args = getattr(orig, "args", ())
    if args and isinstance(args[0], int):
        return args[0]
    match = re.match(r"\(?(\d{4})", str(orig))
    return int(match.group(1)) if match else None


def is_retryable(exc: BaseException) -> bool:
    return db_error_code(exc) in RETRYABLE_CODES


def is_already_exists(exc: BaseException) -> bool:
    if db_error_code(exc) in _EXISTS_CODES:
        return True
    message = str(getattr(exc, "orig", None) or exc).lower()
    return any(fragment in message for fragment in _EXISTS_TEXT)


def retry_write(fn: Callable[[], T], *, attempts: int = 3, pause: float = 0.05) -> T:
    """Run ``fn()`` (one complete short transaction) again on 1020/1205/1213."""
    for attempt in range(attempts):
        try:
            return fn()
        except Exception as exc:
            if attempt + 1 < attempts and is_retryable(exc):
                log.debug(f"DB: retrying write after {db_error_code(exc)} (attempt {attempt + 1})")
                time.sleep(pause * (attempt + 1))
                continue
            raise
    raise AssertionError("unreachable")  # pragma: no cover


def _bootstrap_lock():
    lock = getattr(db_instance, "advisory_lock", None)  # core API >= 1.7
    return lock("lyndrix_bootstrap") if callable(lock) else nullcontext()


def ensure_tables() -> None:
    """Create the table. Idempotent; safe when several instances boot at once."""
    if not db_instance.is_connected or not db_instance.engine:
        raise RuntimeError("Database engine not ready - call after db:connected")
    with _bootstrap_lock():
        try:
            _Base.metadata.create_all(db_instance.engine, checkfirst=True)
        except Exception as exc:
            if not is_already_exists(exc):
                raise
            log.info("DB: a peer created the connector table concurrently - re-checking")
            _Base.metadata.create_all(db_instance.engine, checkfirst=True)
    log.info("DB: Vikunja connector table ready")


@contextmanager
def get_session() -> Generator[Session, None, None]:
    """Yield a READ COMMITTED session (no-op on SQLite), rolling back on error."""
    if not db_instance.is_connected or not db_instance.SessionLocal:
        raise RuntimeError("Database not connected")
    session: Session = db_instance.SessionLocal()
    try:
        bind = session.get_bind()
        if bind is not None and getattr(bind.dialect, "name", "") in ("mysql", "mariadb"):
            session.connection(execution_options={"isolation_level": "READ COMMITTED"})
    except Exception as exc:  # isolation is an optimisation, never a reason to fail
        log.debug(f"DB: READ COMMITTED not applied: {exc}")
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
