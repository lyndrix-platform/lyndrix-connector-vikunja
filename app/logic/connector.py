"""The bus side: the ``dash:*`` contract of Extended Dashboards, spoken for Vikunja.

Reads like a real connector does:

* ``hello`` on start and on every ``dash:discover`` (always the same content: a different ``hello`` without
  a ``bye`` in between would lock the name), then ``accounts``; ``bye`` on stop.
* One ``Link`` per account (``link.py``) polls Vikunja while entities are wanted. A ``dash:want`` with
  entities and a ``dash:query`` are demand; the link polls, lingers and backs off by its own rules.
* ``dash:state`` batches go out at most every ``batch_interval`` seconds, one message per account, only for
  wanted entities, and never for an account whose want is empty.
* The connector reads only: it declares no action, and every ``dash:call`` is refused (after the account is
  known, before anything is requested).

Accounts live in the shared database; a change is announced on the local bus (``dash:accounts``) and to the
other instances (``dash:accounts_changed`` with ``cluster=True``), which re-read.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from core.api import get_logger

from ..model import limits
from ..model.entities import parse_entity_id
from ..version import VERSION
from . import queries
from .accounts import AccountService
from .link import Link, Tuning
from .repository import AccountRecord

log = get_logger("Plugin:ConnectorVikunja")

# Topics (the connector's side of the contract).
DISCOVER = "dash:discover"
WANT = "dash:want"
CALL = "dash:call"
QUERY = "dash:query"
HELLO = "dash:hello"
ACCOUNTS = "dash:accounts"
BYE = "dash:bye"
STATUS = "dash:status"
STATE = "dash:state"
CALL_RESULT = "dash:call_result"
QUERY_RESULT = "dash:query_result"
ACCOUNTS_CHANGED = "dash:accounts_changed"

SUBSCRIBES = (DISCOVER, WANT, CALL, QUERY, ACCOUNTS_CHANGED)
EMITS = (HELLO, ACCOUNTS, BYE, STATUS, STATE, CALL_RESULT, QUERY_RESULT, ACCOUNTS_CHANGED)

CAPABILITIES = ["state", "todo"]
DOMAINS = ["todo"]
I18N_NAMESPACE = "connector_vikunja"

ACCOUNT_SCHEMA: dict[str, Any] = {
    "fields": [
        {
            "key": "url",
            "label": "Vikunja address",
            "label_key": "fields.url.label",
            "type": "url",
            "required": True,
            "help": "Base address, e.g. https://vikunja.example",
            "help_key": "fields.url.help",
        },
        {
            "key": "token",
            "label": "API token",
            "label_key": "fields.token.label",
            "type": "secret",
            "required": True,
            "help": (
                "Created in the settings of a dedicated Vikunja user, read-only. Stored in Vault, never shown again."
            ),
            "help_key": "fields.token.help",
        },
        {
            "key": "verify_tls",
            "label": "Verify the TLS certificate",
            "label_key": "fields.verify_tls.label",
            "type": "bool",
            "required": False,
            "help": "Turn off only for a self-signed certificate on a trusted network.",
            "help_key": "fields.verify_tls.help",
        },
    ],
    # The personal-account model is not released yet: shared accounts only.
    "personal": False,
    "test": True,
}


def hello_payload() -> dict[str, Any]:
    return {
        "connector": limits.CONNECTOR_NAME,
        "name": "Vikunja",
        "version": VERSION,
        "i18n_namespace": I18N_NAMESPACE,
        "domains": list(DOMAINS),
        "capabilities": list(CAPABILITIES),
        "actions": {},
        "account_schema": ACCOUNT_SCHEMA,
    }


class VikunjaConnector:
    def __init__(self, ctx: Any, accounts: AccountService, tuning: Tuning | None = None) -> None:
        self._ctx = ctx
        self._accounts = accounts
        self.tuning = tuning or Tuning()
        self._records: dict[str, AccountRecord] = {}
        self._links: dict[str, Link] = {}
        self._subscribed = False
        self._running = False
        self._ready: asyncio.Task[None] | None = None
        self._reload_lock = asyncio.Lock()
        # Batching of dash:state
        self._pending: dict[str, dict[str, dict[str, Any] | None]] = {}
        self._pending_full: set[str] = set()
        self._flush_handle: asyncio.TimerHandle | None = None
        accounts.on_change(self._on_local_change)

    # ── Lifecycle ────────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        if not self._subscribed:
            for topic, handler in (
                (DISCOVER, self._on_discover),
                (WANT, self._on_want),
                (CALL, self._on_call),
                (QUERY, self._on_query),
                (ACCOUNTS_CHANGED, self._on_accounts_changed),
            ):
                self._ctx.subscribe(topic)(handler)
            self._subscribed = True
        self._running = True
        self._ctx.emit(HELLO, hello_payload())
        self._ready = asyncio.get_running_loop().create_task(self._announce(), name="vikunja_connector:announce")

    async def stop(self) -> None:
        """Say goodbye, stop every poll."""
        self._running = False
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        self._ctx.emit(BYE, {"connector": limits.CONNECTOR_NAME})
        ready, self._ready = self._ready, None
        if ready is not None and not ready.done():
            ready.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ready
        links, self._links = list(self._links.values()), {}
        for link in links:
            await link.close()
        self._pending.clear()
        self._pending_full.clear()

    async def _announce(self) -> None:
        """The accounts after the hello. They come from the database; while it is not there, the list is empty
        (a valid list: no account to use) and is sent again as soon as it can be read."""
        await self.reload(announce=True, first=True)

    async def _on_discover(self, _payload: Any = None) -> None:
        if not self._running:
            return
        ready = self._ready
        if ready is not None and not ready.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.shield(ready)
        self._ctx.emit(HELLO, hello_payload())
        self._emit_accounts()

    # ── Accounts ─────────────────────────────────────────────────────────────

    async def reload(self, *, announce: bool = True, first: bool = False) -> None:
        """Read the accounts from the shared database and bring the links in line. A failed read keeps the
        known list (a hiccup must not drop every account), except at start, where the list is empty."""
        async with self._reload_lock:
            try:
                records = await self._accounts.records()
            except Exception as exc:
                if first:
                    # Expected on the very first start: the table is created on db:connected, which may
                    # come a moment later. The empty list goes out now, the real one after ``init_db``.
                    log.info(f"accounts not readable yet ({type(exc).__name__}) - announcing none for now")
                    self._emit_accounts()
                else:
                    log.warning(f"reading the accounts failed ({type(exc).__name__})")
                return
            fresh = {record.id: record for record in records}
            for gone in [a for a in self._links if a not in fresh]:
                link = self._links.pop(gone)
                self._drop_pending(gone)
                await link.close()
            for account_id, record in fresh.items():
                previous = self._records.get(account_id)
                link = self._links.get(account_id)
                if link is not None:
                    changed = link.record.cred_rev != record.cred_rev
                    link.record = record
                    if changed:
                        await link.reset()  # reports phase idle: a rejected token is forgotten
                elif previous is not None and previous.cred_rev != record.cred_rev:
                    self.status(account_id, "idle")
            self._records = fresh
            if announce:
                self._emit_accounts()

    def _emit_accounts(self) -> None:
        accounts = [
            {
                "id": record.id,
                "label": record.label,
                "scope": "shared",
                "groups": list(record.groups),
                "default": record.default,
            }
            for record in sorted(self._records.values(), key=lambda r: r.id)
        ]
        self._ctx.emit(ACCOUNTS, {"connector": limits.CONNECTOR_NAME, "accounts": accounts})

    async def _on_local_change(self, _ids: set[str]) -> None:
        """An admin changed an account here: re-read, announce, tell the other instances."""
        if self._running:
            await self.reload(announce=True)
        self._ctx.emit(ACCOUNTS_CHANGED, {"connector": limits.CONNECTOR_NAME}, cluster=True)

    async def _on_accounts_changed(self, payload: Any) -> None:
        # Without _origin it is our own announcement - already applied.
        if not self._running or not isinstance(payload, dict) or not payload.get("_origin"):
            return
        if payload.get("connector") != limits.CONNECTOR_NAME:
            return
        await self.reload(announce=True)

    # ── Links ────────────────────────────────────────────────────────────────

    def _link(self, account_id: Any) -> Link | None:
        if not isinstance(account_id, str):
            return None
        record = self._records.get(account_id)
        if record is None:
            return None
        link = self._links.get(account_id)
        if link is None:
            link = self._links[account_id] = Link(self, record)
        return link

    # LinkHost ---------------------------------------------------------------

    def status(self, account: str, phase: str, error: str | None = None) -> None:
        payload: dict[str, Any] = {"connector": limits.CONNECTOR_NAME, "account": account, "phase": phase}
        if error:
            payload["error"] = error[: limits.MAX_ERROR_TEXT]
        self._ctx.emit(STATUS, payload)

    def connection_count(self, exclude: str) -> int:
        return sum(1 for link in self._links.values() if link.account != exclude and link.holds_connection)

    async def token(self, account: str) -> str | None:
        return await self._accounts.token(account)

    # ── Want ─────────────────────────────────────────────────────────────────

    async def _on_want(self, payload: Any) -> None:
        if not self._running or not isinstance(payload, dict) or payload.get("connector") != limits.CONNECTOR_NAME:
            return
        entities = payload.get("entities")
        link = self._link(payload.get("account"))
        if link is None or not isinstance(entities, list):
            return
        if len(entities) > limits.MAX_ENTITIES_PER_ACCOUNT:
            return
        # Only this connector's own entities are polled, and only up to a bound: more would be one request each
        # per interval against Vikunja.
        ours = sorted({e for e in entities if parse_entity_id(e) is not None})
        link.set_wanted(frozenset(ours[: limits.MAX_POLLED_ENTITIES]))

    # ── State batches ────────────────────────────────────────────────────────

    def queue_state(self, account: str, changes: dict[str, dict[str, Any] | None], *, full: bool) -> None:
        if not self._running:
            return
        if full:
            self._pending[account] = {}
            self._pending_full.add(account)
        pending = self._pending.setdefault(account, {})
        pending.update(changes)
        if self._flush_handle is None:
            self._flush_handle = asyncio.get_running_loop().call_later(self.tuning.batch_interval, self.flush)

    def _drop_pending(self, account: str) -> None:
        self._pending.pop(account, None)
        self._pending_full.discard(account)

    def flush(self) -> None:
        """Send what is pending, one ``dash:state`` per account. Only wanted entities, only for accounts whose
        want is not empty."""
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None
        pending, self._pending = self._pending, {}
        full, self._pending_full = self._pending_full, set()
        for account, changes in sorted(pending.items()):
            link = self._links.get(account)
            if link is None or not link.wanted:
                continue
            changes = {e: s for e, s in changes.items() if e in link.wanted}
            if changes or account in full:
                self._ctx.emit(
                    STATE,
                    {
                        "connector": limits.CONNECTOR_NAME,
                        "account": account,
                        "full": account in full,
                        "changes": changes,
                    },
                )

    # ── Requests ─────────────────────────────────────────────────────────────

    def _reply(self, topic: str, request_id: str, result: Any = None, error: tuple[str, str] | None = None) -> None:
        if error is None:
            self._ctx.emit(topic, {"request_id": request_id, "ok": True, "result": result})
        else:
            code, message = error
            self._ctx.emit(
                topic,
                {
                    "request_id": request_id,
                    "ok": False,
                    "error": {"code": code, "message": message[: limits.MAX_ERROR_TEXT]},
                },
            )

    def _request_id(self, payload: Any) -> str | None:
        if not self._running or not isinstance(payload, dict) or payload.get("connector") != limits.CONNECTOR_NAME:
            return None
        request_id = payload.get("request_id")
        return request_id if isinstance(request_id, str) and 0 < len(request_id) <= 64 else None

    async def _on_call(self, payload: Any) -> None:
        """There is no action to run: an unknown account is named, everything else is refused. Nothing is
        requested from Vikunja and nothing connects."""
        request_id = self._request_id(payload)
        if request_id is None:
            return
        if self._link(payload.get("account")) is None:
            return self._reply(CALL_RESULT, request_id, error=("unknown_account", "no such account"))
        self._reply(CALL_RESULT, request_id, error=("action_not_declared", "this connector declares no actions"))

    async def _on_query(self, payload: Any) -> None:
        request_id = self._request_id(payload)
        if request_id is None:
            return
        try:
            await self._query(request_id, payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a request must always be answered
            log.error(f"a query failed unexpectedly ({type(exc).__name__})", exc_info=True)
            self._reply(QUERY_RESULT, request_id, error=("internal_error", "the query failed"))

    async def _query(self, request_id: str, payload: dict[str, Any]) -> None:
        link = self._link(payload.get("account"))
        if link is None:
            return self._reply(QUERY_RESULT, request_id, error=("unknown_account", "no such account"))
        try:
            query = queries.parse_query(payload.get("kind"), payload.get("params"))
            result = await queries.run_query(link, query)
        except queries.QueryError as exc:
            return self._reply(QUERY_RESULT, request_id, error=(exc.code, exc.message))
        self._reply(QUERY_RESULT, request_id, queries.fit(query.kind, result))

    # ── Health ───────────────────────────────────────────────────────────────

    def health_details(self) -> dict[str, Any]:
        """Cheap, no I/O: what this instance holds right now."""
        phases = [link.phase for link in self._links.values()]
        return {
            "accounts": len(self._records),
            "polling": sum(1 for link in self._links.values() if link.polling),
            "auth_failed": phases.count("auth_failed"),
        }
