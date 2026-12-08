"""Reading one entity from Vikunja: the open tasks of a project or of a kanban view.

* project: ``GET /api/v1/projects/{id}/tasks?filter=done = false`` page by page;
* view: ``GET /api/v1/projects/{id}/views/{view}/tasks`` — for a kanban view Vikunja answers with the buckets
  and their tasks (the read the host's old "pipeline" card did); the page applies per bucket;
* title: ``GET /api/v1/projects/{id}`` (it also lists the project's views), read once and reused for a while.

Pagination is bounded: ``limits.PER_PAGE`` tasks per request, ``limits.MAX_PAGES`` requests. When the last page
is still full the result carries ``truncated`` — the numbers are a lower bound then.
"""

from __future__ import annotations

from collections.abc import Mapping

from ..model import limits
from ..model.entities import EntityRef
from ..model.tasks import Snapshot, Task, clip, read_task
from . import vikunja_client as api
from .vikunja_client import Client, NotVikunja


async def fetch_title(client: Client, ref: EntityRef) -> str:
    """The display name: the project's title, for a view followed by the view's title."""
    raw = await client.get_json(api.project_path(ref.project))
    if not isinstance(raw, Mapping):
        raise NotVikunja("a project is an object")
    title = clip(raw.get("title"), limits.MAX_NAME) or f"Project {ref.project}"
    if ref.view is None:
        return title
    for view in raw.get("views") or ():
        if isinstance(view, Mapping) and view.get("id") == ref.view and view.get("title"):
            return clip(f"{title} / {view['title']}", limits.MAX_NAME)
    return title


async def _project_tasks(client: Client, project: int) -> tuple[list[Task], bool]:
    tasks: list[Task] = []
    for page in range(1, limits.MAX_PAGES + 1):
        raw = await client.get_json(
            api.project_tasks_path(project), api.page_query(page, limits.PER_PAGE, open_only=True)
        )
        if not isinstance(raw, list):
            raise NotVikunja("a task list is an array")
        tasks.extend(task for task in (read_task(item) for item in raw) if task is not None)
        if len(raw) < limits.PER_PAGE:
            return tasks, False
    return tasks, True


async def _view_tasks(client: Client, project: int, view: int) -> tuple[list[Task], tuple[tuple[str, int], ...], bool]:
    """Buckets in board order with their open tasks. A view that is not a board answers with a flat task list:
    then there are no buckets, and the tasks come as they are."""
    order: list[str] = []  # bucket keys in board order
    titles: dict[str, str] = {}
    by_bucket: dict[str, list[Task]] = {}
    flat: list[Task] = []
    is_board = False
    for page in range(1, limits.MAX_PAGES + 1):
        raw = await client.get_json(api.view_tasks_path(project, view), api.page_query(page, limits.PER_PAGE))
        if not isinstance(raw, list):
            raise NotVikunja("a view answer is an array")
        saturated = False  # some bucket (or the flat list) filled its page: there may be more
        for index, item in enumerate(raw):
            if not isinstance(item, Mapping):
                continue
            if "tasks" not in item:  # a plain task: the view has no buckets
                task = read_task(item)
                saturated = len(raw) >= limits.PER_PAGE
                if task is not None:
                    flat.append(task)
                continue
            is_board = True
            raw_tasks = item["tasks"] if isinstance(item["tasks"], list) else []
            key = str(item.get("id", index))
            if key not in titles:
                if len(order) >= limits.MAX_BUCKETS:
                    continue
                order.append(key)
                titles[key] = clip(item.get("title"), limits.MAX_BUCKET_TITLE)
                by_bucket[key] = []
            by_bucket[key].extend(
                task for task in (read_task(t, bucket=titles[key]) for t in raw_tasks) if task is not None
            )
            saturated |= len(raw_tasks) >= limits.PER_PAGE
        if not saturated:
            return (*_board(is_board, order, titles, by_bucket, flat), False)
    return (*_board(is_board, order, titles, by_bucket, flat), True)


def _board(
    is_board: bool, order: list[str], titles: dict[str, str], by_bucket: dict[str, list[Task]], flat: list[Task]
) -> tuple[list[Task], tuple[tuple[str, int], ...]]:
    if not is_board:
        return flat, ()
    tasks = [task for key in order for task in by_bucket[key]]
    return tasks, tuple((titles[key], len(by_bucket[key])) for key in order)


NO_TITLE = ""  # pass as ``title`` when the display name is not needed: saves the read of the project


async def fetch_snapshot(client: Client, ref: EntityRef, *, title: str | None = None) -> Snapshot:
    """The open tasks of ``ref``. Without a ``title`` the project is read first (that also shows whether it
    exists and gives the view's title). Raises ``NotFound`` for a project or view that does not exist."""
    name = title if title is not None else await fetch_title(client, ref)
    if ref.view is None:
        tasks, truncated = await _project_tasks(client, ref.project)
        return Snapshot(title=name, tasks=tuple(tasks), truncated=truncated)
    tasks, buckets, truncated = await _view_tasks(client, ref.project, ref.view)
    return Snapshot(title=name, tasks=tuple(tasks), buckets=buckets, truncated=truncated)


__all__ = ["NO_TITLE", "fetch_snapshot", "fetch_title"]
