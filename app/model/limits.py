"""Every bound the connector enforces, in one place.

The numbers mirror the host's connector contract (``docs/connector-contract.md``
of the Extended Dashboards plugin): what exceeds a limit there is dropped, so
this connector never sends it in the first place. The rest are this connector's
own bounds towards Vikunja (page sizes, page caps, response size).
"""

from __future__ import annotations

import re

CONNECTOR_NAME = "vikunja"
PLUGIN_ID = "lyndrix.connector.vikunja"
HOST_PLUGIN_ID = "lyndrix.plugin.extended_dashboards"

# ── Identifiers ──────────────────────────────────────────────────────────────

ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
MAX_ENTITY_ID = 255
ACCOUNT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
RESERVED_ACCOUNT_IDS = frozenset({"me", "default"})
MAX_LABEL = 80
MAX_GROUPS = 64
MAX_GROUP_NAME = 128

# ── Account fields ───────────────────────────────────────────────────────────

MAX_URL = 2048
MAX_TOKEN = 4096

# ── State ────────────────────────────────────────────────────────────────────

MAX_STATE_STRING = 255
MAX_ENTITIES_PER_ACCOUNT = 2000
BATCH_INTERVAL_SECONDS = 0.1

# ── Calls and queries ────────────────────────────────────────────────────────

CONNECT_BUDGET_SECONDS = 15.0
QUERY_TIMEOUT_SECONDS = 9.0  # the host waits 10 s for a connected account
CONNECTION_LINGER_SECONDS = 60.0
MAX_CONNECTIONS = 20
AUTH_RETRY_HOLD_SECONDS = 60.0  # after a rejected token: no new attempt before this passed

MAX_ERROR_TEXT = 200
MAX_RESULT_CHARS = 512 * 1024
MAX_RESULT_NODES = 20_000
MAX_STATES_PER_QUERY = 50
MAX_STATES_RESULT_CHARS = 64 * 1024

# ── Polling ──────────────────────────────────────────────────────────────────

DEFAULT_INTERVAL_SECONDS = 60.0
MIN_INTERVAL_SECONDS = 15
MAX_INTERVAL_SECONDS = 3600
INTERVAL_JITTER = 0.1  # +-10 % on every entity's next poll
PARALLEL_REQUESTS = 4  # per account
MAX_POLLED_ENTITIES = 100  # per account; more wanted ones are not polled
TITLE_TTL_SECONDS = 600.0  # how long a project title is reused before it is read again

# ── Vikunja ──────────────────────────────────────────────────────────────────

PER_PAGE = 50  # Vikunja's default maximum page size
MAX_PAGES = 10  # pages per entity and poll: at most PER_PAGE * MAX_PAGES tasks (per bucket for a view)
MAX_HTTP_BODY_BYTES = 2 * 1024 * 1024
HTTP_TIMEOUT_SECONDS = 10.0
MAX_ID = 999_999_999  # nine digits, like the entity ids

# ── What leaves the connector ────────────────────────────────────────────────

MAX_TITLE = 200  # task title
MAX_NAME = 120  # friendly_name
MAX_BUCKET_TITLE = 80
MAX_BUCKETS = 50
MAX_TODO_ITEMS = 200
MAX_DUE = 40


def valid_entity_id(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_ENTITY_ID and ENTITY_RE.fullmatch(value) is not None
