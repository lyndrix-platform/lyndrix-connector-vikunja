"""Vikunja transport: read-only REST over plain HTTP(S), standard library only.

One helper, ``_get``, sends every request this connector ever makes, and it can only send ``GET``: there is no
method parameter, and the opener refuses to send anything else. It never follows a redirect (a redirect would
carry the token to another host), ignores the environment's proxy settings, and reads at most
``MAX_HTTP_BODY_BYTES``. Every request path is assembled from integers by the ``*_path`` functions below — a
raw string from a caller never becomes part of a path.

Errors are *coarse* on purpose (``VikunjaError.code``): what Vikunja said in a body never travels further than
the class of the failure, because status texts end up in front of users otherwise.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ..model import limits

USER_AGENT = "lyndrix-connector-vikunja"
API = "/api/v1"


class VikunjaError(Exception):
    """Base of everything a Vikunja exchange can raise. ``code`` is coarse and safe to show."""

    code = "error"


class AuthRejected(VikunjaError):
    code = "auth_failed"


class NotVikunja(VikunjaError):
    code = "not_vikunja"


class Unreachable(VikunjaError):
    code = "unreachable"


class RateLimited(Unreachable):
    code = "rate_limited"


class NotFound(VikunjaError):
    code = "not_found"


# ── Paths: integers in, a safe path out ──────────────────────────────────────


def _int(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= limits.MAX_ID:
        raise ValueError("a Vikunja id is an integer from 1 to 999999999")
    return value


def projects_path() -> str:
    return f"{API}/projects"


def project_path(project: int) -> str:
    return f"{API}/projects/{_int(project)}"


def project_tasks_path(project: int) -> str:
    return f"{API}/projects/{_int(project)}/tasks"


def view_tasks_path(project: int, view: int) -> str:
    return f"{API}/projects/{_int(project)}/views/{_int(view)}/tasks"


def page_query(page: int, per_page: int, *, open_only: bool = False) -> dict[str, str]:
    query = {"page": str(_page(page)), "per_page": str(_page(per_page))}
    if open_only:
        query["filter"] = "done = false"
    return query


def _page(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= 1000:
        raise ValueError("a page number or size is an integer from 1 to 1000")
    return value


# ── The one place that sends ─────────────────────────────────────────────────


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would send the Authorization header to wherever it points. Never follow one."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class _GetOnly(urllib.request.BaseHandler):
    """Belt and braces: whatever builds a request, only GET passes."""

    handler_order = 1  # before the protocol handlers

    def _check(self, request: urllib.request.Request) -> urllib.request.Request:
        if request.get_method() != "GET" or request.data is not None:
            raise ValueError("this connector only reads")
        return request

    http_request = https_request = _check


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    too_large: bool = False


def _get(url: str, token: str, verify_tls: bool, timeout: float, max_bytes: int) -> Reply:
    context = ssl.create_default_context()
    if not verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    opener = urllib.request.build_opener(
        _NoRedirect, _GetOnly, urllib.request.HTTPSHandler(context=context), urllib.request.ProxyHandler({})
    )
    request = urllib.request.Request(  # noqa: S310 - the scheme is validated when the account is saved
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": USER_AGENT},
        method="GET",
    )
    # Total on purpose: whatever a remote end does on the wire ends in one of the coarse classes, never in an
    # exception of http.client, ssl, socket or the codecs.
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read(max_bytes + 1)
            return Reply(response.status, body[:max_bytes], too_large=len(body) > max_bytes)
    except urllib.error.HTTPError as exc:
        return Reply(exc.code, b"")
    except http.client.HTTPException:
        # BadStatusLine, RemoteDisconnected, IncompleteRead, LineTooLong ...: something answered, not as HTTP.
        raise NotVikunja("the answer is not HTTP") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, http.client.HTTPException):
            raise NotVikunja("the answer is not HTTP") from None
        raise Unreachable("Vikunja is not reachable") from None
    except (TimeoutError, OSError):  # includes ssl.SSLError and connection resets
        raise Unreachable("Vikunja is not reachable") from None
    except (ValueError, UnicodeError):  # a malformed status line or header the parser cannot read
        raise NotVikunja("the answer is not HTTP") from None


@dataclass(frozen=True)
class Client:
    """The address and credentials of one account, for one burst of reads."""

    base_url: str
    token: str
    verify_tls: bool = True
    timeout: float = limits.HTTP_TIMEOUT_SECONDS
    max_bytes: int = limits.MAX_HTTP_BODY_BYTES

    async def get_json(self, path: str, query: dict[str, str] | None = None) -> Any:
        """GET ``base_url + path`` in a worker thread and parse the JSON. Raises a ``VikunjaError``."""
        url = self.base_url + path + (f"?{urlencode(query)}" if query else "")
        reply = await asyncio.to_thread(_get, url, self.token, self.verify_tls, self.timeout, self.max_bytes)
        return _json(reply)


def _json(reply: Reply) -> Any:
    status = reply.status
    if status in (401, 403):
        raise AuthRejected("the token was rejected")
    if status == 404:
        raise NotFound("no such resource")
    if status == 429:
        raise RateLimited("Vikunja asks to slow down")
    if status >= 500:
        raise Unreachable("Vikunja has a problem")
    if status != 200:  # 3xx included: a redirect is never followed
        raise NotVikunja("unexpected answer")
    if reply.too_large:
        raise NotVikunja("the answer is too large")
    try:
        return json.loads(reply.body)
    except (ValueError, UnicodeDecodeError):
        raise NotVikunja("the answer is not JSON") from None


async def probe(base_url: str, token: str, *, verify_tls: bool = True, timeout: float = 5.0) -> str | None:
    """One authenticated read. ``None`` = fine, else ``auth_failed``, ``unreachable`` or ``not_vikunja``."""
    client = Client(base_url, token, verify_tls, timeout=timeout)
    try:
        answer = await asyncio.wait_for(client.get_json(projects_path(), page_query(1, 1)), timeout * 2)
    except AuthRejected:
        return "auth_failed"
    except NotVikunja:
        return "not_vikunja"
    except (Unreachable, TimeoutError):
        return "unreachable"
    except NotFound:
        return "not_vikunja"
    except Exception:  # whatever a foreign answer does to the reader: it is not Vikunja
        return "not_vikunja"
    return None if isinstance(answer, list) else "not_vikunja"
