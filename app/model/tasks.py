"""Vikunja task objects → what this connector passes on.

Only a few fields survive: the title, the done flag, the due date, the priority and the bucket title. Task
descriptions, labels, assignees, comments and attachments are never read into the result. Text is passed as
plain text and clipped (never cut into the middle of a state, never stripped: the UI escapes).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import limits


@dataclass(frozen=True)
class Task:
    id: int
    title: str
    due: str | None = None
    priority: int = 0
    bucket: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """The open tasks of one entity at one moment."""

    title: str
    tasks: tuple[Task, ...]
    # (title, open tasks) in board order; ``None`` for a project (no board).
    buckets: tuple[tuple[str, int], ...] | None = None
    truncated: bool = False


def clip(value: Any, length: int) -> str:
    return "" if value is None else str(value)[:length]


def _integer(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def due_text(value: Any) -> str | None:
    """Vikunja's ``due_date`` as an ISO 8601 text, or ``None``. Its zero value (year 1) means "no due date"."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.year < 1900:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")[: limits.MAX_DUE]


def read_task(raw: Any, bucket: str | None = None) -> Task | None:
    """An *open* task from a Vikunja task object; ``None`` for a done task or something that is no task."""
    if not isinstance(raw, Mapping) or raw.get("done") is True:
        return None
    task_id = _integer(raw.get("id"))
    title = raw.get("title")
    if task_id is None or task_id < 1 or not isinstance(title, str) or not title:
        return None
    priority = _integer(raw.get("priority"))
    return Task(
        id=task_id,
        title=title[: limits.MAX_TITLE],
        due=due_text(raw.get("due_date")),
        priority=priority if priority is not None and 0 < priority <= 5 else 0,
        bucket=None if bucket is None else bucket[: limits.MAX_BUCKET_TITLE],
    )


def state_string(count: int) -> str:
    return str(count)[: limits.MAX_STATE_STRING]


def attributes(snapshot: Snapshot, name: str, *, board: bool) -> dict[str, Any]:
    attrs: dict[str, Any] = {"friendly_name": name[: limits.MAX_NAME]}
    if board:
        attrs["buckets"] = [
            {"title": title[: limits.MAX_BUCKET_TITLE], "count": count}
            for title, count in (snapshot.buckets or ())[: limits.MAX_BUCKETS]
        ]
    if snapshot.truncated:
        attrs["truncated"] = True
    return attrs


def todo_items(snapshot: Snapshot) -> list[dict[str, Any]]:
    """The ``todo`` query result: the same item shape the Home Assistant connector returns
    (``summary``, ``uid``, ``status``, ``due``), plus ``priority`` when set and ``bucket`` for a board."""
    items: list[dict[str, Any]] = []
    for task in snapshot.tasks[: limits.MAX_TODO_ITEMS]:
        item: dict[str, Any] = {"summary": task.title, "uid": str(task.id), "status": "needs_action"}
        if task.due:
            item["due"] = task.due
        if task.priority:
            item["priority"] = task.priority
        if task.bucket is not None:
            item["bucket"] = task.bucket
        items.append(item)
    return items
