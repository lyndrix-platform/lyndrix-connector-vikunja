"""The address of a Vikunja instance, as an admin enters it.

The server fetches this URL (REST reads) with the account's token, so it
is validated hard: ``http``/``https`` only, a host, no credentials, query or
fragment in it. The URL is *not* restricted to public addresses: Vikunja
often lives in the internal network, so an admin with ``accounts.manage``
can make the server connect to any address he names (see ``docs/``). A
trailing ``/api/v1`` is cut off: the connector adds it itself.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from . import limits


class UrlError(ValueError):
    """The URL is not acceptable. The message is safe to show."""


def normalize_base_url(value: object) -> str:
    """Validate and normalise (no trailing slash). Raises ``UrlError``."""
    if not isinstance(value, str) or not value.strip():
        raise UrlError("the address is required")
    url = value.strip()
    if len(url) > limits.MAX_URL:
        raise UrlError(f"the address is longer than {limits.MAX_URL} characters")
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in url):
        raise UrlError("the address must not contain spaces or control characters")
    try:
        parts = urlsplit(url)
        port = parts.port  # raises ValueError for a malformed port
    except ValueError:
        raise UrlError("the address is malformed") from None
    if parts.scheme not in ("http", "https"):
        raise UrlError("the address must start with http:// or https://")
    if not parts.hostname:
        raise UrlError("the address has no host")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UrlError("the address must not contain credentials")
    if parts.fragment or "#" in url:
        raise UrlError("the address must not contain a fragment")
    if parts.query or "?" in url:
        raise UrlError("the address must not contain a query")
    if port == 0:
        raise UrlError("the port is invalid")
    base = url.rstrip("/")
    if base.endswith("/api/v1"):
        base = base[: -len("/api/v1")].rstrip("/")
    return base
