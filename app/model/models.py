"""The connector's one table: account metadata.

The access token is **not** here. It lives in the core's secret store under a
key per account (``logic/accounts.py``); this table only remembers *that* one
is stored (``has_token``). Timestamps are naive UTC; the API speaks epoch
seconds.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

TABLE_ACCOUNTS = "vikunja_connector_accounts"


class _Base(DeclarativeBase):
    """Own metadata: ``create_all`` touches only this plugin's table."""


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def epoch(value: datetime | None) -> int | None:
    return None if value is None else int(value.replace(tzinfo=UTC).timestamp())


class AccountRow(_Base):
    __tablename__ = TABLE_ACCOUNTS

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    verify_tls: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # JSON list of group names.
    groups: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_token: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Bumped whenever the URL, the TLS setting or the token changes: a peer instance that
    # re-reads the table sees by this number that the connection must be rebuilt.
    cred_rev: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utcnow)

    def group_list(self) -> list[str]:
        try:
            value = json.loads(self.groups or "[]")
        except ValueError:
            return []
        return [g for g in value if isinstance(g, str)] if isinstance(value, list) else []
