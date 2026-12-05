"""SQLite-backed token store for agent API authentication.

Manages agent tokens (create, validate, rotate, delete) with:
- SHA-256 hashing — plaintext never stored, shown once at creation
- Constant-time comparison — prevents timing attacks
- Supertoken support — user_id=NULL grants wildcard access
- last_used_at tracking — updated on every validated request
- Thread-local connection pool — one SQLite connection per thread,
  reused across calls to avoid per-request connection overhead

Token format: ``mst-{48 hex chars}`` (mansio token).
Tokens with the legacy ``pzt-`` prefix are still accepted for validation.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from mansio_core.types import is_valid_user_id

_TOKEN_PREFIX = "mst-"
_LEGACY_TOKEN_PREFIX = "pzt-"
_TOKEN_HEX_LEN = 48  # 24 bytes = 48 hex chars
_DISPLAY_PREFIX_LEN = 8  # chars of token shown in listings

_CREATE_TABLE = """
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
CREATE TABLE IF NOT EXISTS channel_prefixes (
    prefix      TEXT PRIMARY KEY,
    label       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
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
    return f"{_TOKEN_PREFIX}{secrets.token_hex(_TOKEN_HEX_LEN // 2)}"


class TokenStore:
    """SQLite-backed agent token store.

    Uses the same database file as the message bus. Creates a
    ``tokens`` table if it does not exist. Connections are cached
    per-thread via ``threading.local()`` to avoid opening a new
    SQLite connection on every request.

    Args:
        db_path: Path to the SQLite database file.

    Example:
        >>> store = TokenStore("/data/mansio.db")
        >>> entry = store.create_token("agent-alice", "Alice's bot")
        >>> print(entry["token"])  # shown once
        >>> result = store.validate(entry["token"])
        >>> assert result == "agent-alice"
    """

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._local = threading.local()
        self._ensure_table()

    def _conn(self) -> sqlite3.Connection:
        """Return a thread-local SQLite connection, creating one if needed."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._db_path, timeout=10)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def _ensure_table(self) -> None:
        """Create or migrate the tokens table and backfill account ids."""
        conn = self._conn()
        conn.executescript(_CREATE_TABLE)
        self._ensure_user_id_column(conn)
        self._ensure_account_id_column(conn)
        self.backfill_account_ids()

    @staticmethod
    def _ensure_user_id_column(conn: sqlite3.Connection) -> None:
        """Migrate legacy agent_id column to user_id (idempotent)."""
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tokens)").fetchall()}
        if "agent_id" in cols and "user_id" not in cols:
            conn.execute("ALTER TABLE tokens RENAME COLUMN agent_id TO user_id")
            conn.commit()

    @staticmethod
    def _ensure_account_id_column(conn: sqlite3.Connection) -> None:
        """Add the nullable account_id column to an existing table (idempotent)."""
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tokens)").fetchall()}
        if "account_id" in cols:
            return
        try:
            conn.execute("ALTER TABLE tokens ADD COLUMN account_id TEXT")
            conn.commit()
        except sqlite3.OperationalError as exc:
            # Two starters can pass the PRAGMA check before either ALTER
            # commits; treat a duplicate column as the migration already done.
            if "duplicate column name" not in str(exc).lower():
                raise
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tokens)").fetchall()}
            if "account_id" not in cols:
                raise

    def backfill_account_ids(self) -> int:
        """Fill NULL account ids from user ids; safe to re-run.

        Readers already fall back to ``user_id``, so re-running this after
        old writers are gone closes the race where such a writer inserted a
        row after the startup backfill. Supertoken rows stay NULL.

        Returns:
            Number of rows updated by this call.
        """
        cursor = self._conn().execute(
            "UPDATE tokens SET account_id = user_id "
            "WHERE account_id IS NULL AND user_id IS NOT NULL"
        )
        self._conn().commit()
        return cursor.rowcount

    def list_tokens(self, account_id: str | None = None) -> list[dict[str, Any]]:
        """List all tokens with metadata (no secret values).

        Args:
            account_id: When set, only tokens of this account (including
                old rows whose account falls back to ``user_id``).

        Returns:
            List of token entries with id, token_prefix, user_id,
            account_id (falling back to user_id for old rows), label,
            created_at, and last_used_at.
        """
        sql = (
            "SELECT id, token_prefix, user_id, "
            "COALESCE(account_id, user_id) AS account_id, "
            "label, created_at, last_used_at FROM tokens"
        )
        params: tuple[str, ...] = ()
        if account_id is not None:
            sql += " WHERE COALESCE(account_id, user_id) = ?"
            params = (account_id,)
        rows = self._conn().execute(sql + " ORDER BY created_at DESC", params).fetchall()
        return [dict(row) for row in rows]

    def list_users(self, *, account_key: bool = False) -> list[dict[str, Any]]:
        """List distinct users with token counts.

        Args:
            account_key: Include each user's account id for account-grouped
                rosters. The default keeps the existing response shape.

        Returns:
            List of dicts with user_id, token_count, last_active and, when
            requested, account_id.
        """
        rows = (
            self._conn()
            .execute(
                "SELECT user_id, COALESCE(account_id, user_id) AS account_id, "
                "COUNT(*) as token_count, "
                "MAX(COALESCE(last_used_at, created_at)) as last_active "
                "FROM tokens WHERE user_id IS NOT NULL "
                "GROUP BY user_id ORDER BY user_id"
            )
            .fetchall()
        )
        result = [
            {
                "user_id": row["user_id"],
                "token_count": row["token_count"],
                "last_active": row["last_active"],
            }
            for row in rows
        ]
        if account_key:
            for entry, row in zip(result, rows, strict=True):
                entry["account_id"] = row["account_id"]
        return result

    def list_user_tokens(self, user_id: str) -> list[dict[str, Any]]:
        """List tokens belonging to a specific user.

        Args:
            user_id: The user identifier.

        Returns:
            Token entries for this user.
        """
        rows = (
            self._conn()
            .execute(
                "SELECT id, token_prefix, user_id, "
                "COALESCE(account_id, user_id) AS account_id, "
                "label, created_at, last_used_at "
                "FROM tokens WHERE user_id = ? ORDER BY created_at DESC",
                (user_id,),
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def user_exists(self, user_id: str) -> bool:
        """Check if a user has any tokens."""
        row = (
            self._conn()
            .execute(
                "SELECT 1 FROM tokens WHERE user_id = ? LIMIT 1",
                (user_id,),
            )
            .fetchone()
        )
        return row is not None

    def delete_user(self, user_id: str) -> int:
        """Delete all tokens for a user.

        Args:
            user_id: The user identifier.

        Returns:
            Number of tokens deleted.
        """
        conn = self._conn()
        cursor = conn.execute("DELETE FROM tokens WHERE user_id = ?", (user_id,))
        conn.commit()
        return cursor.rowcount

    def create_token(
        self,
        user_id: str | None = None,
        label: str = "",
        *,
        account_id: str | None = None,
    ) -> dict[str, Any]:
        """Create a new agent token.

        Args:
            user_id: User ID this token authenticates as.
                None creates a supertoken (wildcard).
            label: Human-readable description.
            account_id: Owning account id. Omitted means ``user_id``;
                supertokens always have no account.

        Returns:
            Dict with all fields including the plaintext ``token``
            (shown this once only).

        Raises:
            ValueError: If *user_id* is empty or invalid (use ``None``
                explicitly for supertokens), or if a provided *account_id*
                is invalid for a user token. Supertokens discard
                *account_id*, so an ignored value is not validated.
        """
        if isinstance(user_id, str) and not user_id.strip():
            raise ValueError("user_id must be a non-empty string or None")
        if user_id is None:
            # Supertokens carry no account; an ignored value is not an error.
            account_id = None
        else:
            if account_id is None:
                account_id = user_id
            elif isinstance(account_id, str) and not account_id.strip():
                raise ValueError("account_id must be a non-empty string or None")
            if not is_valid_user_id(account_id):
                raise ValueError(f"invalid account id {account_id!r}")
        token = _generate_token()
        token_hash = _hash_token(token)
        token_prefix = token[:_DISPLAY_PREFIX_LEN]
        token_id = uuid.uuid4().hex[:8]
        now = _now_iso()

        conn = self._conn()
        conn.execute(
            "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (token_id, token_hash, token_prefix, user_id, account_id, label, now),
        )
        conn.commit()

        return {
            "id": token_id,
            "token": token,
            "token_prefix": token_prefix,
            "user_id": user_id,
            "account_id": account_id,
            "label": label,
            "created_at": now,
            "last_used_at": None,
        }

    def delete_token(self, token_id: str) -> bool:
        """Delete a token by ID.

        Args:
            token_id: The token's unique identifier.

        Returns:
            True if deleted, False if not found.
        """
        conn = self._conn()
        cursor = conn.execute("DELETE FROM tokens WHERE id = ?", (token_id,))
        conn.commit()
        return cursor.rowcount > 0

    def rotate_token(self, token_id: str) -> dict[str, Any] | None:
        """Rotate a token: generate new value, keep same ID and metadata.

        Args:
            token_id: The token's unique identifier.

        Returns:
            Dict with updated fields including new plaintext ``token``,
            or None if token_id not found.
        """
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
            "SELECT id, token_prefix, user_id, "
            "COALESCE(account_id, user_id) AS account_id, "
            "label, created_at, last_used_at "
            "FROM tokens WHERE id = ?",
            (token_id,),
        ).fetchone()
        conn.commit()

        result = dict(row)
        result["token"] = new_token
        return result

    def validate(self, token_str: str) -> str | None | bool:
        """Validate a token and return the associated user_id.

        This keeps the original wire contract: callers that only need the
        user id do not have to change. New callers should use
        :meth:`validate_identity` to receive the account as well.

        Args:
            token_str: The plaintext token from the request.

        Returns:
            - ``str``: the user_id bound to this token
            - ``None``: valid supertoken (wildcard, any agent)
            - ``False``: invalid token
        """
        result = self.validate_identity(token_str)
        if isinstance(result, tuple):
            return result[0]
        return result

    def validate_identity(self, token_str: str) -> tuple[str, str] | None | bool:
        """Validate a token and return both its user and owning account.

        Uses constant-time comparison to prevent timing attacks. Rows with
        a NULL ``account_id`` (written by an old binary) resolve to their
        ``user_id``, so readers stay compatible during migration.
        Supertokens carry neither id and return ``None`` when valid.

        Args:
            token_str: The plaintext token from the request.

        Returns:
            - ``(user_id, account_id)``: a scoped user token
            - ``None``: valid supertoken
            - ``False``: invalid token
        """
        if not token_str or not (
            token_str.startswith(_TOKEN_PREFIX) or token_str.startswith(_LEGACY_TOKEN_PREFIX)
        ):
            return False

        if token_str.startswith(_LEGACY_TOKEN_PREFIX):
            import warnings

            warnings.warn(
                "Token prefix 'pzt-' is deprecated, rotate to a new 'mst-' token. "
                "Support for 'pzt-' tokens will be removed in mansio 1.0.",
                DeprecationWarning,
                stacklevel=2,
            )

        provided_hash = _hash_token(token_str)
        conn = self._conn()

        # Explicit column lists keep readers compatible with databases
        # written before account_id existed.
        rows = conn.execute("SELECT id, token_hash, user_id, account_id FROM tokens").fetchall()

        matched_id: str | None = None
        matched_user: str | None = None
        matched_account: str | None = None

        for row in rows:
            if secrets.compare_digest(provided_hash, row["token_hash"]):
                matched_id = row["id"]
                matched_user = row["user_id"]
                matched_account = row["account_id"]
                break

        if matched_id is None:
            return False

        # Update last_used_at in the same connection (best-effort)
        try:
            conn.execute(
                "UPDATE tokens SET last_used_at = ? WHERE id = ?",
                (_now_iso(), matched_id),
            )
            conn.commit()
        except sqlite3.Error:
            pass

        if matched_user is None:
            return None
        return (matched_user, matched_account or matched_user)

    # ── Channel Prefix Management ─────────────────────────────────

    _BUILTIN_PREFIXES = frozenset({"_system", "dm", "notebook", "memory", "broadcast"})

    def list_prefixes(self) -> list[dict[str, Any]]:
        """List all registered custom channel prefixes."""
        rows = (
            self._conn()
            .execute("SELECT prefix, label, created_at FROM channel_prefixes ORDER BY prefix")
            .fetchall()
        )
        return [dict(row) for row in rows]

    def register_prefix(self, prefix: str, label: str = "") -> dict[str, Any] | None:
        """Register a custom channel prefix (admin-only).

        Returns entry dict, or None if it's a built-in prefix.
        """
        if prefix in self._BUILTIN_PREFIXES:
            return None
        now = _now_iso()
        conn = self._conn()
        # Don't overwrite created_at if prefix already exists
        conn.execute(
            "INSERT INTO channel_prefixes (prefix, label, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(prefix) DO UPDATE SET label = excluded.label",
            (prefix, label, now),
        )
        conn.commit()
        row = conn.execute(
            "SELECT prefix, label, created_at FROM channel_prefixes WHERE prefix = ?",
            (prefix,),
        ).fetchone()
        return dict(row) if row else {"prefix": prefix, "label": label, "created_at": now}

    def delete_prefix(self, prefix: str) -> bool:
        """Remove a registered custom prefix."""
        if prefix in self._BUILTIN_PREFIXES:
            return False
        conn = self._conn()
        cursor = conn.execute("DELETE FROM channel_prefixes WHERE prefix = ?", (prefix,))
        conn.commit()
        return cursor.rowcount > 0

    def is_registered_prefix(self, prefix: str) -> bool:
        """Check if a prefix is registered (custom or built-in)."""
        if prefix in self._BUILTIN_PREFIXES:
            return True
        row = (
            self._conn()
            .execute("SELECT 1 FROM channel_prefixes WHERE prefix = ?", (prefix,))
            .fetchone()
        )
        return row is not None

    def has_tokens(self) -> bool:
        """Check if any tokens exist in the store.

        Returns:
            True if at least one token is configured.
        """
        row = self._conn().execute("SELECT COUNT(*) FROM tokens").fetchone()
        return row[0] > 0
