"""A fake Vikunja on ``127.0.0.1`` (random port): just enough HTTP/1.1 for the connector's reads.

Routes (all ``GET``; every other method is answered with 405 and recorded):

* ``/api/v1/projects`` — list, ``page`` / ``per_page``;
* ``/api/v1/projects/<id>`` — the project object with its ``views``;
* ``/api/v1/projects/<id>/tasks`` — tasks, ``filter=done = false``, ``page`` / ``per_page``;
* ``/api/v1/projects/<id>/views/<view>/tasks`` — a kanban view answers with buckets (``per_page`` applies per
  bucket), any other view with a flat task list.

Like the real server it caps ``per_page`` at 50. It records everything it received (``requests``: method, path,
query, ``Authorization`` seen or not) and can misbehave on purpose (``redirect_to``, ``html``, ``status``,
``delay``, ``huge``, ``raw_body``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

ZERO_DATE = "0001-01-01T00:00:00Z"


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    authorization: str | None
    at: float = 0.0


@dataclass
class Bucket:
    id: int
    title: str
    task_ids: list[int] = field(default_factory=list)


class FakeVikunja:
    def __init__(self, tokens: set[str] | None = None) -> None:
        self.tokens = set(tokens or {"test-token-dummy"})
        self.projects: dict[int, dict[str, Any]] = {}
        self.tasks: dict[int, dict[int, dict[str, Any]]] = {}  # project → task id → task
        self.views: dict[tuple[int, int], dict[str, Any]] = {}  # (project, view) → {title, kind, buckets}
        self.requests: list[Request] = []
        # Misbehaviour
        self.redirect_to: str | None = None
        self.html = False
        self.status: int | None = None
        self.delay = 0.0
        self.huge = 0
        self.raw_body: bytes | None = None
        self.raw_wire: bytes | None = None  # sent verbatim instead of an HTTP answer, then the socket closes
        self.gate: asyncio.Event | None = None  # while set and closed, every read waits here
        self.broken: set[int] = set()  # projects whose every read answers 500 (the rest of the server works)
        self.inflight = 0
        self.max_inflight = 0
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    # ── Data ─────────────────────────────────────────────────────────────────

    def add_project(self, project: int, title: str) -> None:
        self.projects[project] = {"id": project, "title": title, "views": []}
        self.tasks.setdefault(project, {})

    def remove_project(self, project: int) -> None:
        self.projects.pop(project, None)
        self.tasks.pop(project, None)

    def add_task(self, project: int, task_id: int, title: str, **fields: Any) -> dict[str, Any]:
        task = {
            "id": task_id,
            "title": title,
            "done": False,
            "due_date": ZERO_DATE,
            "priority": 0,
            "description": "dummy description that must never be passed on",
            "project_id": project,
            **fields,
        }
        self.tasks.setdefault(project, {})[task_id] = task
        return task

    def add_view(
        self, project: int, view: int, title: str, kind: str = "kanban", buckets: list[tuple[int, str, list[int]]] = ()
    ) -> None:
        self.projects[project]["views"].append({"id": view, "title": title, "view_kind": kind})
        self.views[(project, view)] = {"kind": kind, "buckets": [Bucket(i, t, list(ids)) for i, t, ids in buckets]}

    def set_done(self, project: int, task_id: int, done: bool = True) -> None:
        self.tasks[project][task_id]["done"] = done

    def count(self, method: str | None = None, path: str | None = None) -> int:
        return sum(
            1 for r in self.requests if (method is None or r.method == method) and (path is None or r.path == path)
        )

    @property
    def methods(self) -> set[str]:
        return {r.method for r in self.requests}

    # ── Server ───────────────────────────────────────────────────────────────

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), 1)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, _version = lines[0].split(" ", 2)
            headers = {
                k.strip().lower(): v.strip() for k, v in (line.split(":", 1) for line in lines[1:] if ":" in line)
            }
            length = int(headers.get("content-length", "0"))
            if length:
                await reader.readexactly(length)
            parts = urlsplit(target)
            query = {k: v[0] for k, v in parse_qs(parts.query, keep_blank_values=True).items()}
            self.requests.append(Request(method, parts.path, query, headers.get("authorization"), time.monotonic()))
            self.inflight += 1
            self.max_inflight = max(self.max_inflight, self.inflight)
            try:
                if self.gate is not None:
                    await self.gate.wait()
                if self.delay:
                    await asyncio.sleep(self.delay)
            finally:
                self.inflight -= 1
            if self.raw_wire is not None:
                writer.write(self.raw_wire)
                await writer.drain()
                return
            status, content_type, body, extra = self._route(method, parts.path, query, headers.get("authorization"))
            writer.write(
                (
                    f"HTTP/1.1 {status} X\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\n"
                    + "".join(f"{k}: {v}\r\n" for k, v in extra.items())
                    + "Connection: close\r\n\r\n"
                ).encode("latin-1")
                + body
            )
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError):
            pass
        finally:
            writer.close()

    def _json(self, status: int, value: Any) -> tuple[int, str, bytes, dict[str, str]]:
        return status, "application/json", json.dumps(value).encode(), {}

    def _route(
        self, method: str, path: str, query: dict[str, str], authorization: str | None
    ) -> tuple[int, str, bytes, dict[str, str]]:
        if self.redirect_to:
            return 302, "text/plain", b"", {"Location": self.redirect_to + path}
        if self.html:
            return 200, "text/html", b"<html><body>not Vikunja</body></html>", {}
        if self.raw_body is not None:
            return 200, "application/json", self.raw_body, {}
        if self.huge:
            return 200, "application/json", b"[" + b'"x",' * (self.huge // 4) + b'"x"]', {}
        if method != "GET":
            return self._json(405, {"message": "method not allowed"})
        if self.status is not None:
            return self._json(self.status, {"message": "forced"})
        if authorization is None or authorization.removeprefix("Bearer ") not in self.tokens:
            return self._json(401, {"code": 11, "message": "missing, malformed, expired or otherwise invalid token"})
        segments = [s for s in path.split("/") if s]
        if segments[:3] != ["api", "v1", "projects"]:
            return self._json(404, {"message": "not found"})
        rest = segments[3:]
        page, per_page = self._paging(query)
        if not rest:
            projects = list(self.projects.values())
            return self._json(200, projects[(page - 1) * per_page : page * per_page])
        project = int(rest[0]) if rest[0].isdigit() else -1
        if project in self.broken:
            return self._json(500, {"message": "broken project"})
        if project not in self.projects:
            return self._json(404, {"code": 3001, "message": "project does not exist"})
        if len(rest) == 1:
            return self._json(200, self.projects[project])
        if rest[1:] == ["tasks"]:
            tasks = list(self.tasks[project].values())
            if query.get("filter") == "done = false":
                tasks = [t for t in tasks if not t["done"]]
            return self._json(200, tasks[(page - 1) * per_page : page * per_page])
        if len(rest) == 4 and rest[1] == "views" and rest[3] == "tasks" and rest[2].isdigit():
            view = self.views.get((project, int(rest[2])))
            if view is None:
                return self._json(404, {"code": 11001, "message": "view does not exist"})
            if view["kind"] != "kanban":
                tasks = list(self.tasks[project].values())
                return self._json(200, tasks[(page - 1) * per_page : page * per_page])
            buckets = [
                {
                    "id": b.id,
                    "title": b.title,
                    "count": len(b.task_ids),
                    "tasks": [
                        self.tasks[project][t]
                        for t in b.task_ids[(page - 1) * per_page : page * per_page]
                        if t in self.tasks[project]
                    ],
                }
                for b in view["buckets"]
            ]
            return self._json(200, buckets)
        return self._json(404, {"message": "not found"})

    @staticmethod
    def _paging(query: dict[str, str]) -> tuple[int, int]:
        page = int(query.get("page", "1") or 1)
        per_page = int(query.get("per_page", "50") or 50)
        return max(page, 1), min(max(per_page, 1), 50)
