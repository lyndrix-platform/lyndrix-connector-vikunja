"""Synchronous account storage. Callers run these in ``asyncio.to_thread``.

Only metadata: the token never passes through here (``AccountRecord.has_token``
is a flag, the value is in the secret store).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update

from ..model.database import get_session, retry_write
from ..model.models import AccountRow, epoch, utcnow


@dataclass(frozen=True)
class AccountRecord:
    id: str
    label: str
    base_url: str
    verify_tls: bool
    groups: tuple[str, ...]
    default: bool
    has_token: bool
    cred_rev: int
    created_at: int
    updated_at: int


def _record(row: AccountRow) -> AccountRecord:
    return AccountRecord(
        id=row.id,
        label=row.label,
        base_url=row.base_url,
        verify_tls=bool(row.verify_tls),
        groups=tuple(row.group_list()),
        default=bool(row.is_default),
        has_token=bool(row.has_token),
        cred_rev=int(row.cred_rev or 1),
        created_at=epoch(row.created_at) or 0,
        updated_at=epoch(row.updated_at) or 0,
    )


def list_accounts() -> list[AccountRecord]:
    with get_session() as session:
        return [_record(row) for row in session.scalars(select(AccountRow).order_by(AccountRow.id))]


def get_account(account_id: str) -> AccountRecord | None:
    with get_session() as session:
        row = session.get(AccountRow, account_id)
        return None if row is None else _record(row)


def count_accounts() -> int:
    with get_session() as session:
        return len(session.scalars(select(AccountRow.id)).all())


def save_account(account_id: str, fields: dict[str, Any], *, credentials_changed: bool) -> tuple[bool, AccountRecord]:
    """Create or update one account in one short transaction. ``fields`` may hold
    ``label``, ``base_url``, ``verify_tls``, ``groups``, ``default``, ``has_token``.
    Returns (created, record). Setting ``default`` clears it on every other account."""

    def _write() -> tuple[bool, AccountRecord]:
        with get_session() as session:
            row = session.get(AccountRow, account_id)
            created = row is None
            now = utcnow()
            if row is None:
                row = AccountRow(
                    id=account_id, label=fields["label"], base_url=fields["base_url"], created_at=now, cred_rev=1
                )
                session.add(row)
            elif credentials_changed:
                row.cred_rev = int(row.cred_rev or 1) + 1
            for key, value in fields.items():
                if key == "groups":
                    row.groups = json.dumps(list(value), ensure_ascii=False)
                elif key == "default":
                    row.is_default = bool(value)
                else:
                    setattr(row, key, value)
            row.updated_at = now
            if fields.get("default"):
                session.execute(update(AccountRow).where(AccountRow.id != account_id).values(is_default=False))
            session.commit()
            return created, _record(row)

    return retry_write(_write)


def delete_account(account_id: str) -> bool:
    def _write() -> bool:
        with get_session() as session:
            row = session.get(AccountRow, account_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    return retry_write(_write)
