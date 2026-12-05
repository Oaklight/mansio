"""Frozen pre-account_id TokenStore used for rollback compatibility tests.

The SQL and control flow here are copied from ``mansio/token_store.py`` at
commit ``a1a2e43`` (the state before account_id Phase 1). Do not modernize
this module: an old binary must still read and write a database migrated by
the current TokenStore.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

_TOKEN_PREFIX = "mst-"
_LEGACY_TOKEN_PREFIX = "pzt-"
_DISPLAY_PREFIX_LEN = 8

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS tokens (
    id           TEXT PRIMARY KEY,
    token_hash   TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    user_id      TEXT,
    label        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    last_used_at TEXT
);
"""


def _now_iso() -> str:
    """Return current UTC time as ISO 8601 string."""
    return datetime.now(timezone.utc).isoformat()


def _hash_token(token: str) -> str:
    """SHA-256 hash of a token string."""
    return hashlib.sha256(token.encode()).hexdigest()


def _generate_token() -> str:
    """Generate a new token with ``mst-`` prefix."""
    return f"{_TOKEN_PREFIX}{secrets.token_hex(24)}"


class TokenStore:
    """The old token store: no account_id column in any statement."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._local = threading.local()
        conn = self._conn()
        conn.executescript(_CREATE_TABLE)

    def _conn(self) -> sqlite3.Connection:
        """Return a thread-local SQLite connection."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_path, timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def list_tokens(self) -> list[dict[str, Any]]:
        """List all tokens with metadata (no secret values)."""
        rows = (
            self._conn()
            .execute(
                "SELECT id, token_prefix, user_id, label, created_at, last_used_at "
                "FROM tokens ORDER BY created_at DESC"
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def list_user_tokens(self, user_id: str) -> list[dict[str, Any]]:
        """List tokens belonging to a specific user."""
        rows = (
            self._conn()
            .execute(
                "SELECT id, token_prefix, user_id, label, created_at, last_used_at "
                "FROM tokens WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def create_token(self, user_id: str | None = None, label: str = "") -> dict[str, Any]:
        """Create a new agent token using the pre-account_id INSERT."""
        if isinstance(user_id, str) and not user_id.strip():
            raise ValueError("user_id must be a non-empty string or None")
        token = _generate_token()
        token_hash = _hash_token(token)
        token_prefix = token[:_DISPLAY_PREFIX_LEN]
        token_id = uuid.uuid4().hex[:8]
        now = _now_iso()

        conn = self._conn()
        conn.execute(
            "INSERT INTO tokens (id, token_hash, token_prefix, user_id, label, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (token_id, token_hash, token_prefix, user_id, label, now),
        )
        conn.commit()

        return {
            "id": token_id,
            "token": token,
            "token_prefix": token_prefix,
            "user_id": user_id,
            "label": label,
            "created_at": now,
            "last_used_at": None,
        }

    def rotate_token(self, token_id: str) -> dict[str, Any] | None:
        """Rotate a token using the pre-account_id SELECT."""
        new_token = _generate_token()
        new_hash = _hash_token(new_token)
        new_prefix = new_token[:_DISPLAY_PREFIX_LEN]

        conn = self._conn()
        cursor = conn.execute(
            "UPDATE tokens SET token_hash = ?, token_prefix = ? WHERE id = ?",
            (new_hash, new_prefix, token_id),
        )
        if cursor.rowcount == 0:
            return None

        row = conn.execute(
            "SELECT id, token_prefix, user_id, label, created_at, last_used_at "
            "FROM tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        conn.commit()

        result = dict(row)
        result["token"] = new_token
        return result

    def validate(self, token_str: str) -> str | None | bool:
        """Validate a token using the pre-account_id SELECT."""
        if not token_str or not (
            token_str.startswith(_TOKEN_PREFIX) or token_str.startswith(_LEGACY_TOKEN_PREFIX)
        ):
            return False

        provided_hash = _hash_token(token_str)
        conn = self._conn()
        rows = conn.execute("SELECT id, token_hash, user_id FROM tokens").fetchall()

        matched_id: str | None = None
        matched_user: str | None = None
        for row in rows:
            if secrets.compare_digest(provided_hash, row["token_hash"]):
                matched_id = row["id"]
                matched_user = row["user_id"]
                break

        if matched_id is None:
            return False

        try:
            conn.execute(
                "UPDATE tokens SET last_used_at = ? WHERE id = ?",
                (_now_iso(), matched_id),
            )
            conn.commit()
        except sqlite3.Error:
            pass

        return matched_user
