"""Wiring of one connector instance: accounts, bus side, settings, database readiness.

Not a module-level singleton: ``entrypoint.py`` creates one per plugin load, and
the tests create two to simulate two core instances.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

from core.api import get_logger

from ..model import database, limits
from .accounts import AccountService
from .connector import VikunjaConnector
from .link import Tuning

log = get_logger("Plugin:ConnectorVikunja:Service")


def _int_setting(raw: Any, default: int, low: int, high: int) -> int:
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return min(max(value, low), high)


def tuning_from_settings(settings: dict[str, Any], base: Tuning | None = None) -> Tuning:
    """The settings clamped to their range; a missing or unreadable one keeps the value of ``base``."""
    base = base or Tuning()
    return replace(
        base,
        interval=float(
            _int_setting(
                settings.get("interval_seconds"),
                int(base.interval),
                limits.MIN_INTERVAL_SECONDS,
                limits.MAX_INTERVAL_SECONDS,
            )
        ),
        max_connections=_int_setting(settings.get("max_connections"), base.max_connections, 1, 200),
        linger=float(_int_setting(settings.get("linger_seconds"), int(base.linger), 5, 3600)),
    )


class ConnectorService:
    def __init__(self, ctx: Any, tuning: Tuning | None = None) -> None:
        self.ctx = ctx
        self.accounts = AccountService(ctx)
        self.connector = VikunjaConnector(ctx, self.accounts, tuning)
        self.db_ready = False

    async def init_db(self, reason: str) -> None:
        """Create the table once the database is there (also on every reconnect), then read the accounts."""
        try:
            await asyncio.to_thread(database.ensure_tables)
        except Exception as exc:
            log.error(f"creating the table failed ({type(exc).__name__}): {exc}")
            return
        self.db_ready = True
        log.info(f"table ready ({reason})")
        if self.connector.running:
            await self.connector.reload(announce=True)

    async def apply_settings(self) -> None:
        try:
            settings = await self.ctx.aget_all_settings()
        except Exception as exc:
            log.warning(f"reading the settings failed ({type(exc).__name__})")
            return
        self.connector.tuning = tuning_from_settings(
            settings if isinstance(settings, dict) else {}, self.connector.tuning
        )
