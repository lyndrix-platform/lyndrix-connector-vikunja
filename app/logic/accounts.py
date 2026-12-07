"""Shared accounts: validation, storage, the secret store.

Metadata lives in the connector's table (``repository``); the API
token lives in the core's secret store under ``vikunja_account_token.<id>``. The token
passes through this module on its way in (``put``) and out to the connection
code (``token``) and nowhere else: not into a response, not into a log line,
not onto the bus.

Only shared accounts exist. The personal-account model of the platform is not
released yet, so there is none of it here.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from core.api import get_logger

from ..model import limits
from ..model.urls import UrlError, normalize_base_url
from . import repository, vikunja_client
from .repository import AccountRecord

log = get_logger("Plugin:ConnectorVikunja:Accounts")

SECRET_PREFIX = "vikunja_account_token."  # noqa: S105 - a secret-store key prefix, not a password
MAX_ACCOUNTS = 500
KEEP = object()  # a field left out of a PUT: the stored value stays

# Fields a PUT or a test may carry, besides the account id (which is in the path).
_FIELDS = frozenset({"label", "url", "token", "verify_tls", "groups", "default"})
_TEST_FIELDS = frozenset({"id", "url", "token", "verify_tls"})


class AccountError(Exception):
    """An account operation failed. ``code``/``message``/``field`` are the contract's error body."""

    def __init__(self, code: str, message: str, status: int = 422, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.field = field

    def body(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.field:
            error["field"] = self.field
        return {"error": error}


ChangeListener = Callable[[set[str]], Awaitable[None]]


def secret_key(account_id: str) -> str:
    return f"{SECRET_PREFIX}{account_id}"


def check_account_id(value: Any) -> str:
    if not isinstance(value, str) or not limits.ACCOUNT_ID_RE.fullmatch(value) or value in limits.RESERVED_ACCOUNT_IDS:
        raise AccountError(
            "invalid_id", "the account id is 1-40 characters of a-z, 0-9, _ or -, and not 'me' or 'default'", field="id"
        )
    return value


def _plain_text(value: Any, field: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise AccountError("invalid_field", f"{field} must be text", field=field)
    text = value.strip()
    if not text:
        raise AccountError("invalid_field", f"{field} must not be empty", field=field)
    if len(text) > max_length:
        raise AccountError("invalid_field", f"{field} is longer than {max_length} characters", field=field)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise AccountError("invalid_field", f"{field} must not contain control characters", field=field)
    return text


def check_token(value: Any) -> str:
    """The token's shape only; the value is never echoed in an error."""
    if not isinstance(value, str) or not value:
        raise AccountError("invalid_field", "the token must be a non-empty text or null", field="token")
    if len(value) > limits.MAX_TOKEN:
        raise AccountError("invalid_field", "the token is too long", field="token")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise AccountError("invalid_field", "the token must not contain whitespace", field="token")
    return value


def check_url(value: Any) -> str:
    try:
        return normalize_base_url(value)
    except UrlError as exc:
        raise AccountError("invalid_url", str(exc), field="url") from None


def check_groups(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or len(value) > limits.MAX_GROUPS:
        raise AccountError(
            "invalid_field", f"groups must be a list of at most {limits.MAX_GROUPS} names", field="groups"
        )
    groups = [_plain_text(item, "groups", limits.MAX_GROUP_NAME) for item in value]
    if len(set(groups)) != len(groups):
        raise AccountError("invalid_field", "groups must not repeat a name", field="groups")
    return tuple(groups)


def _boolean(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise AccountError("invalid_field", f"{field} must be true or false", field=field)
    return value


def _only(body: Any, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise AccountError("invalid_body", "the request body must be a JSON object")
    for key in body:
        if key not in allowed:
            raise AccountError("unknown_field", "this field is not part of the account", field=str(key)[:40])
    return body


def view(record: AccountRecord, *, manage: bool) -> dict[str, Any]:
    """An account as the API shows it. Without ``accounts.manage`` only what a dashboard user needs to
    recognise it: no groups, no address. The token is never part of it, only ``has.token``."""
    out: dict[str, Any] = {"id": record.id, "label": record.label, "scope": "shared", "default": record.default}
    if manage:
        out.update(
            groups=list(record.groups),
            url=record.base_url,
            verify_tls=record.verify_tls,
            has={"token": record.has_token},
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
    return out


class AccountService:
    """Accounts for one core instance. ``ctx`` offers ``aget_secret`` / ``aset_secret`` (the core's secret store)."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._listeners: list[ChangeListener] = []

    def on_change(self, listener: ChangeListener) -> None:
        self._listeners.append(listener)

    async def _changed(self, ids: set[str]) -> None:
        for listener in self._listeners:
            await listener(ids)

    # ── Secret store ─────────────────────────────────────────────────────────

    async def token(self, account_id: str) -> str | None:
        """The stored token, or ``None``. For the connection code only."""
        value = await self._ctx.aget_secret(secret_key(account_id))
        return value if isinstance(value, str) and value else None

    async def _store_token(self, account_id: str, value: str) -> None:
        """``""`` deletes."""
        if not await self._ctx.aset_secret(secret_key(account_id), value):
            raise AccountError(
                "secret_store_failed", "the token could not be stored (is Vault available?)", status=503, field="token"
            )

    # ── Reads ────────────────────────────────────────────────────────────────

    async def records(self) -> list[AccountRecord]:
        return await asyncio.to_thread(repository.list_accounts)

    async def list_views(self, *, manage: bool) -> list[dict[str, Any]]:
        return [view(record, manage=manage) for record in await self.records()]

    # ── Writes ───────────────────────────────────────────────────────────────

    async def put(self, account_id: str, body: Any) -> tuple[bool, dict[str, Any]]:
        """Create or update a shared account. Returns (created, view). Fields left out keep their value;
        ``token: null`` deletes the stored token."""
        account_id = check_account_id(account_id)
        data = _only(body, _FIELDS)
        existing = await asyncio.to_thread(repository.get_account, account_id)
        if existing is None:
            for required in ("label", "url", "token"):
                if data.get(required) is None:
                    raise AccountError("required", f"{required} is required for a new account", field=required)
            if await asyncio.to_thread(repository.count_accounts) >= MAX_ACCOUNTS:
                raise AccountError("too_many_accounts", f"at most {MAX_ACCOUNTS} accounts", status=409)

        fields: dict[str, Any] = {}
        if "label" in data:
            fields["label"] = _plain_text(data["label"], "label", limits.MAX_LABEL)
        credentials_changed = False
        if "url" in data:
            fields["base_url"] = check_url(data["url"])
            credentials_changed |= existing is None or fields["base_url"] != existing.base_url
        if "verify_tls" in data:
            fields["verify_tls"] = _boolean(data["verify_tls"], "verify_tls")
            credentials_changed |= existing is None or fields["verify_tls"] != existing.verify_tls
        elif existing is None:
            fields["verify_tls"] = True
        if "groups" in data:
            fields["groups"] = check_groups(data["groups"])
        elif existing is None:
            fields["groups"] = ()
        if "default" in data:
            fields["default"] = _boolean(data["default"], "default")

        token: Any = KEEP
        if "token" in data:
            token = None if data["token"] is None else check_token(data["token"])
            if token is None and existing is not None and not existing.has_token:
                token = KEEP  # nothing to delete
        if token is not KEEP:
            # The secret goes first: when the store is down nothing else changes.
            await self._store_token(account_id, "" if token is None else token)
            fields["has_token"] = token is not None
            credentials_changed = True
        elif existing is None:
            fields["has_token"] = False

        created, record = await asyncio.to_thread(
            repository.save_account, account_id, fields, credentials_changed=credentials_changed
        )
        await self._changed({account_id})
        return created, view(record, manage=True)

    async def delete(self, account_id: str) -> None:
        account_id = check_account_id(account_id)
        existing = await asyncio.to_thread(repository.get_account, account_id)
        if existing is None:
            raise AccountError("unknown_account", "no such account", status=404)
        if existing.has_token:
            await self._store_token(account_id, "")
        await asyncio.to_thread(repository.delete_account, account_id)
        await self._changed({account_id})

    # ── Probe ────────────────────────────────────────────────────────────────

    async def probe(self, body: Any) -> dict[str, Any]:
        """One authenticated read, with the entered values (missing ones from the stored account ``id``).
        The answer is ``{ok: true}`` or ``{ok: false, error}`` with a coarse code (``auth_failed``,
        ``unreachable``, ``not_vikunja``); what Vikunja said never comes back."""
        data = _only(body, _TEST_FIELDS)
        stored: AccountRecord | None = None
        if data.get("id") is not None:
            stored = await asyncio.to_thread(repository.get_account, check_account_id(data["id"]))
            if stored is None:
                raise AccountError("unknown_account", "no such account", status=404, field="id")
        url = check_url(data["url"]) if data.get("url") is not None else (stored.base_url if stored else None)
        if url is None:
            raise AccountError("required", "url is required", field="url")
        verify_tls = (
            _boolean(data["verify_tls"], "verify_tls")
            if "verify_tls" in data
            else (stored.verify_tls if stored else True)
        )
        token = check_token(data["token"]) if data.get("token") is not None else None
        if token is None and stored is not None:
            token = await self.token(stored.id)
        if token is None:
            raise AccountError("required", "token is required", field="token")
        error = await vikunja_client.probe(url, token, verify_tls=verify_tls)
        return {"ok": True} if error is None else {"ok": False, "error": error}
