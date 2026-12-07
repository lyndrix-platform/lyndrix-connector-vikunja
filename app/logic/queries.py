"""The ``dash:query`` kinds this connector answers: ``todo`` and ``states``.

Both are fixed reads of Vikunja with parameters checked here (``parse_query``, before the account is used).
The entity id is parsed once into integers (``model.entities``); nothing from a request becomes part of a
request path as text.

* ``todo`` ``{entity_id}`` → a list of items ``{summary, uid, status, due?, priority?, bucket?}``, the same
  shape the Home Assistant connector returns for a todo entity, so one card works with both. Only open tasks
  exist here (``status`` is always ``needs_action``), at most ``MAX_TODO_ITEMS``, in Vikunja's order — for a
  view in board order, each item with its bucket's title.
* ``states`` ``{entity_ids}`` → ``{states: {entity_id: {s}}}`` for the ids that are Vikunja entities and
  exist; every other id is left out (the host reads that as "unknown"). No attributes, no ``lc``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from ..model import limits
from ..model.entities import DOMAIN, EntityRef, parse_entity_id
from ..model.tasks import state_string, todo_items
from . import vikunja_client as api
from .fetch import NO_TITLE, fetch_snapshot
from .link import Link, NotConnected
from .vikunja_client import NotFound


class QueryError(Exception):
    """A query is refused or failed. ``code`` matches ``^[a-z0-9_]{1,40}$``, ``message`` is short and safe."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedQuery:
    kind: str
    ref: EntityRef | None = None
    entity_ids: tuple[str, ...] = ()
    refs: tuple[EntityRef | None, ...] = ()


KINDS = frozenset({"todo", "states"})


def _exactly(params: dict[str, Any], keys: set[str]) -> None:
    if set(params) != keys:
        raise QueryError("bad_parameter", f"this query takes exactly: {', '.join(sorted(keys))}")


def parse_query(kind: Any, params: Any) -> ParsedQuery:
    """The connector's own check of a query (the host checked first). Raises ``QueryError``."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise QueryError("bad_query", "unknown query kind")
    if not isinstance(params, dict):
        raise QueryError("bad_parameter", "params must be an object")
    if kind == "states":
        _exactly(params, {"entity_ids"})
        ids = params["entity_ids"]
        if not isinstance(ids, list) or not 0 < len(ids) <= limits.MAX_STATES_PER_QUERY:
            raise QueryError("bad_parameter", f"states takes 1-{limits.MAX_STATES_PER_QUERY} entity ids")
        if not all(limits.valid_entity_id(item) for item in ids):
            raise QueryError("bad_entity", "entity id is malformed")
        if len(set(ids)) != len(ids):
            raise QueryError("bad_parameter", "states takes every entity id once")
        return ParsedQuery(kind, entity_ids=tuple(ids), refs=tuple(parse_entity_id(item) for item in ids))
    _exactly(params, {"entity_id"})
    entity_id = params["entity_id"]
    if not limits.valid_entity_id(entity_id) or not entity_id.startswith(f"{DOMAIN}."):
        raise QueryError("bad_entity", "this query needs a todo entity")
    ref = parse_entity_id(entity_id)
    if ref is None:
        raise QueryError("bad_entity", "not an entity of this connector")
    return ParsedQuery(kind, ref=ref)


async def run_query(link: Link, query: ParsedQuery) -> Any:
    """Answer one parsed query on the account's link. Raises ``QueryError``."""
    try:
        if query.kind == "todo":
            assert query.ref is not None
            return await _todo(link, query.ref)
        return await _states(link, query)
    except NotConnected:
        raise QueryError("not_connected", "the account could not be connected") from None
    except TimeoutError:
        raise QueryError("timeout", "Vikunja did not answer in time") from None
    except NotFound:
        raise QueryError("not_found", "no such list") from None


async def _todo(link: Link, ref: EntityRef) -> list[dict[str, Any]]:
    async def read(client: api.Client) -> list[dict[str, Any]]:
        # The display name is not part of the result: no extra read for it.
        return todo_items(await fetch_snapshot(client, ref, title=NO_TITLE))

    return await link.use(read)


async def _states(link: Link, query: ParsedQuery) -> dict[str, Any]:
    """``{states: {entity_id: {s}}}``. Ids that are no entity of this connector, and projects that do not
    exist, are left out. One failing read fails the query."""
    targets = [(entity_id, ref) for entity_id, ref in zip(query.entity_ids, query.refs, strict=True) if ref]

    async def read(client: api.Client) -> dict[str, dict[str, str]]:
        async def one(entity_id: str, ref: EntityRef) -> tuple[str, dict[str, str] | None]:
            try:
                snapshot = await fetch_snapshot(client, ref, title=NO_TITLE)
            except NotFound:
                return entity_id, None
            return entity_id, {"s": state_string(len(snapshot.tasks))}

        found = await asyncio.gather(*(one(entity_id, ref) for entity_id, ref in targets))
        return {entity_id: entry for entity_id, entry in found if entry is not None}

    return {"states": await link.use(read)}


# ── Reply size ───────────────────────────────────────────────────────────────


def fit(kind: str, result: Any) -> Any:
    """Make a result fit the host's budget for its kind by dropping the tail of the longest list —
    never by cutting a value in half."""
    budget = limits.MAX_STATES_RESULT_CHARS if kind == "states" else limits.MAX_RESULT_CHARS
    while _size(result) > budget or _nodes(result) > limits.MAX_RESULT_NODES:
        if isinstance(result, list):
            if not result:
                break
            del result[_keep(len(result), result, budget) :]
        elif isinstance(result, dict):
            longest = max((v for v in result.values() if isinstance(v, list)), key=len, default=None)
            if not longest:
                break
            del longest[_keep(len(longest), result, budget) :]
        else:
            break
    return result


def _keep(length: int, result: Any, budget: int) -> int:
    """How many rows of the longest list stay: in proportion to how far over budget the whole result is (with a
    margin), at least one row fewer than before."""
    over = max(_size(result) / budget, _nodes(result) / limits.MAX_RESULT_NODES, 1.0)
    return min(length - 1, int(length / over * 0.95))


def _size(value: Any) -> int:
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False))


def _nodes(value: Any) -> int:
    if isinstance(value, dict):
        return 1 + sum(_nodes(v) for v in value.values())
    if isinstance(value, list):
        return 1 + sum(_nodes(v) for v in value)
    return 1
