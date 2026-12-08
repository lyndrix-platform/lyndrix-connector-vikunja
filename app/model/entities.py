"""Entity ids of this connector and what they point at.

``todo.project_<id>`` is the open tasks of one project, ``todo.project_<id>_view_<view>`` one kanban view
of it. Both ids are numbers only, and the connector never builds a request path from the id string: it parses
it once into an ``EntityRef`` of integers and everything downstream (``vikunja_client`` path builders) takes
integers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DOMAIN = "todo"
_ID_RE = re.compile(r"^todo\.project_([0-9]{1,9})(?:_view_([0-9]{1,9}))?$")


@dataclass(frozen=True)
class EntityRef:
    project: int
    view: int | None = None

    @property
    def entity_id(self) -> str:
        base = f"{DOMAIN}.project_{self.project}"
        return base if self.view is None else f"{base}_view_{self.view}"


def parse_entity_id(value: object) -> EntityRef | None:
    """The reference an entity id stands for, or ``None``.

    Strict: the id must match the pattern *and* be canonical (ids from 1, no leading zeros), so that two
    different strings never name the same project."""
    if not isinstance(value, str):
        return None
    match = _ID_RE.fullmatch(value)
    if match is None:
        return None
    project = int(match.group(1))
    view = None if match.group(2) is None else int(match.group(2))
    if project < 1 or (view is not None and view < 1):
        return None
    ref = EntityRef(project, view)
    return ref if ref.entity_id == value else None
