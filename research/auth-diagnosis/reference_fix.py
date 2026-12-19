"""Reference auth lookup/update helpers for the v1 diagnosis regression tests.

These helpers are NOT production code and are not wired into v0 or v1
runtime. They pin the proposed fix behaviour so tests can verify semantics
and scaling against the diagnosed v0 path:

1. Lookup by the existing UNIQUE ``tokens.token_hash`` index instead of
   scanning every token row with a constant-time compare per row.
2. ``has_tokens`` uses ``EXISTS`` (stop at first row) instead of ``COUNT(*)``.
3. ``last_used_at`` writes are throttled per token id instead of committing
   on every validated request.
"""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Literal

TOKEN_PREFIX = "mst-"
LEGACY_TOKEN_PREFIX = "pzt-"
DEFAULT_LAST_USED_INTERVAL_S = 60.0

# Documented subset of the v0 tokens/accounts schema, used by self-contained
# tests when no v0 checkout is present.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS tokens (
    id           TEXT PRIMARY KEY,
    token_hash   TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    user_id      TEXT,
    account_id   TEXT,
    label        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    last_used_at TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'disabled')),
    state_reason TEXT NOT NULL DEFAULT '',
    state_changed_at TEXT,
    state_changed_by TEXT,
    max_tokens INTEGER,
    max_owned_channels INTEGER,
    max_publish_per_minute INTEGER,
    username TEXT,
    password_hash TEXT,
    role TEXT CHECK (role IN ('root', 'admin')),
    agent_id TEXT,
    last_login_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT
);
"""

LOOKUP_BY_HASH_SQL = (
    "SELECT t.id, t.token_hash, t.user_id, "
    "COALESCE(t.account_id, t.user_id) AS account_id, "
    "COALESCE(a.state, 'active') AS state "
    "FROM tokens t LEFT JOIN accounts a "
    "ON a.account_id = COALESCE(t.account_id, t.user_id) "
    "WHERE t.token_hash = ? LIMIT 1"
)
FULL_SCAN_SQL = (
    "SELECT t.id, t.token_hash, t.user_id, "
    "COALESCE(t.account_id, t.user_id) AS account_id, "
    "COALESCE(a.state, 'active') AS state "
    "FROM tokens t LEFT JOIN accounts a "
    "ON a.account_id = COALESCE(t.account_id, t.user_id)"
)
HAS_TOKENS_EXISTS_SQL = "SELECT EXISTS(SELECT 1 FROM tokens)"
HAS_TOKENS_COUNT_SQL = "SELECT COUNT(*) FROM tokens"
UPDATE_LAST_USED_SQL = "UPDATE tokens SET last_used_at = ? WHERE id = ?"


@dataclass(frozen=True, slots=True)
class Validation:
    kind: Literal["user", "supertoken", "invalid", "disabled"]
    token_id: str | None = None
    user_id: str | None = None
    account_id: str | None = None
    token_hash: str | None = None


def _hash_token(token_str: str) -> str:
    import hashlib

    return hashlib.sha256(token_str.encode()).hexdigest()


def lookup_token(conn: sqlite3.Connection, token_str: str) -> Validation:
    """Validate *token_str* with an indexed hash lookup and no DB write."""
    if not token_str or not (
        token_str.startswith(TOKEN_PREFIX) or token_str.startswith(LEGACY_TOKEN_PREFIX)
    ):
        return Validation("invalid")
    provided_hash = _hash_token(token_str)
    row = conn.execute(LOOKUP_BY_HASH_SQL, (provided_hash,)).fetchone()
    if row is None:
        return Validation("invalid")
    stored_hash = row[1]
    if stored_hash is None or not secrets.compare_digest(provided_hash, stored_hash):
        return Validation("invalid")
    token_id, _, user_id, account_id, state = row
    if user_id is not None and state == "disabled":
        return Validation(
            "disabled",
            token_id=token_id,
            user_id=user_id,
            account_id=account_id,
            token_hash=stored_hash,
        )
    if user_id is None:
        return Validation("supertoken", token_id=token_id, token_hash=stored_hash)
    return Validation(
        "user",
        token_id=token_id,
        user_id=user_id,
        account_id=account_id,
        token_hash=stored_hash,
    )


def has_tokens(conn: sqlite3.Connection) -> bool:
    row = conn.execute(HAS_TOKENS_EXISTS_SQL).fetchone()
    return bool(row[0])


def write_last_used(conn: sqlite3.Connection, token_id: str, now_iso: str) -> None:
    try:
        conn.execute(UPDATE_LAST_USED_SQL, (now_iso, token_id))
        conn.commit()
    except sqlite3.Error:
        pass


class LastUsedThrottle:
    """Allow at most one ``last_used_at`` write per token per interval.

    Thread-safe. The map is bounded; when full, the oldest entry is evicted
    so a stale write is allowed on the next call for that token.
    """

    def __init__(
        self,
        interval_s: float = DEFAULT_LAST_USED_INTERVAL_S,
        max_entries: int = 10_000,
        clock=time.monotonic,
    ) -> None:
        if interval_s <= 0:
            raise ValueError("interval_s must be positive")
        if max_entries < 1:
            raise ValueError("max_entries must be positive")
        self._interval_s = interval_s
        self._max_entries = max_entries
        self._clock = clock
        self._written: dict[str, float] = {}
        self._lock = threading.Lock()

    def should_write(self, token_id: str) -> bool:
        now = self._clock()
        with self._lock:
            previous = self._written.get(token_id)
            if previous is not None and now - previous < self._interval_s:
                return False
            if previous is None and len(self._written) >= self._max_entries:
                oldest = min(self._written, key=self._written.__getitem__)
                del self._written[oldest]
            self._written[token_id] = now
            return True

    def forget(self, token_id: str) -> None:
        with self._lock:
            self._written.pop(token_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._written)
