"""SQLite-backed token store for agent API authentication.

Manages agent tokens (create, validate, rotate, delete) with:
- SHA-256 hashing — plaintext never stored, shown once at creation
- Constant-time comparison — prevents timing attacks
- Supertoken support — user_id=NULL grants wildcard access
- last_used_at tracking — updated on every validated request
- Account state — a token of a ``disabled`` account never validates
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
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

from mansio_core.types import is_valid_user_id

from mansio.account_key_store import ACCOUNT_KEYS_DDL, MAX_ACTIVE_KEYS, AccountKeyMixin
from mansio.account_login_store import (
    AccountLoginMixin,
    ensure_login_columns,
    migrate_admin_users,
)
from mansio.quotas import QuotaExceeded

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
CREATE TABLE IF NOT EXISTS accounts (
    account_id             TEXT PRIMARY KEY,
    display_name           TEXT NOT NULL DEFAULT '',
    state                  TEXT NOT NULL DEFAULT 'active'
                           CHECK (state IN ('active', 'disabled')),
    state_reason           TEXT NOT NULL DEFAULT '',
    state_changed_at       TEXT,
    state_changed_by       TEXT,
    max_tokens             INTEGER,
    max_owned_channels     INTEGER,
    max_publish_per_minute INTEGER,
    username               TEXT,
    password_hash          TEXT,
    role                   TEXT CHECK (role IN ('root', 'admin')),
    agent_id               TEXT,
    last_login_at          TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    updated_by             TEXT
);
CREATE TABLE IF NOT EXISTS quota_windows (
    account_id TEXT NOT NULL,
    quota      TEXT NOT NULL,
    window     INTEGER NOT NULL,
    count      INTEGER NOT NULL,
    PRIMARY KEY (account_id, quota, window)
);
CREATE INDEX IF NOT EXISTS idx_quota_windows_window ON quota_windows (quota, window);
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


@dataclass(frozen=True, slots=True)
class TokenValidation:
    """Outcome of :meth:`TokenStore.validate_detailed`.

    Attributes:
        kind: ``user`` (scoped token), ``supertoken``, ``invalid`` (unknown
            or malformed token) or ``disabled`` (valid token whose account
            is disabled).
        token_id: The matched token's id, ``None`` for ``invalid``.
        user_id: The token's user, ``None`` for supertoken and ``invalid``.
        account_id: The owning account, ``None`` for supertoken and
            ``invalid``.
        token_hash: The matched row's stored hash, ``None`` for ``invalid``.
            A stream captures this at authentication so a later rotation
            (same row id, new value) is detectable.
    """

    kind: Literal["user", "supertoken", "invalid", "disabled"]
    token_id: str | None = None
    user_id: str | None = None
    account_id: str | None = None
    token_hash: str | None = None


@dataclass(frozen=True, slots=True)
class AccountDeleteOutcome:
    """Result of attempting to delete an account row and its account-owned records.

    ``deleted`` is false when agent tokens still belong to the account; those
    tokens are counted in ``tokens_affected`` and nothing is changed.
    """

    deleted: bool
    tokens_affected: int = 0
    keys_deleted: int = 0


class TokenStore(AccountLoginMixin, AccountKeyMixin):
    """SQLite-backed agent token store.

    Uses the same database file as the message bus. Creates a
    ``tokens`` table if it does not exist. Connections are cached
    per-thread via ``threading.local()`` to avoid opening a new
    SQLite connection on every request.

    Args:
        db_path: Path to the SQLite database file.
        max_account_keys: Maximum active ``act-`` keys per account
            (default 3). Revoked keys do not count.

    Example:
        >>> store = TokenStore("/data/mansio.db")
        >>> entry = store.create_token("agent-alice", "Alice's bot")
        >>> print(entry["token"])  # shown once
        >>> result = store.validate(entry["token"])
        >>> assert result == "agent-alice"
    """

    def __init__(self, db_path: str, *, max_account_keys: int = MAX_ACTIVE_KEYS) -> None:
        if (
            isinstance(max_account_keys, bool)
            or not isinstance(max_account_keys, int)
            or max_account_keys < 1
        ):
            raise ValueError("max_account_keys must be a positive integer")
        self._db_path = db_path
        self._local = threading.local()
        self.max_account_keys = max_account_keys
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
        conn.executescript(ACCOUNT_KEYS_DDL)
        self._ensure_user_id_column(conn)
        self._ensure_account_id_column(conn)
        ensure_login_columns(conn)
        migrate_admin_users(conn)
        self.backfill_account_ids()
        self.seed_accounts()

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

    def reserve_quota_window(self, account_id: str, quota: str, window: int, limit: int) -> bool:
        """Atomically take one slot of a fixed-window counter shared by processes.

        One conditional ``INSERT ... ON CONFLICT DO UPDATE ... WHERE count <
        limit`` statement, so concurrent callers (threads, or server processes
        sharing this database file) can never push the count past *limit*.

        Args:
            account_id: Account the counter belongs to.
            quota: Quota name, e.g. ``max_publish_per_minute``.
            window: Window number (the caller's minute index).
            limit: Slots per window.

        Returns:
            True when a slot was taken, False when the window is full.
        """
        if limit < 1:
            return False
        conn = self._conn()
        try:
            row = conn.execute(
                "INSERT INTO quota_windows (account_id, quota, window, count) "
                "VALUES (?, ?, ?, 1) "
                "ON CONFLICT (account_id, quota, window) DO UPDATE SET count = count + 1 "
                "WHERE count < ? RETURNING count",
                (account_id, quota, window, limit),
            ).fetchone()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return row is not None

    def release_quota_window(self, account_id: str, quota: str, window: int) -> None:
        """Give back one slot taken by :meth:`reserve_quota_window` (never below zero)."""
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE quota_windows SET count = count - 1 "
                "WHERE account_id = ? AND quota = ? AND window = ? AND count > 0",
                (account_id, quota, window),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def prune_quota_windows(self, quota: str, current_window: int) -> int:
        """Delete *quota*'s counters of windows before *current_window*.

        Keyed by quota because window numbers mean different things per quota
        (a minute index for the publish rate); another quota's counters are
        never touched. Returns the number of rows removed.
        """
        conn = self._conn()
        try:
            cursor = conn.execute(
                "DELETE FROM quota_windows WHERE quota = ? AND window < ?",
                (quota, current_window),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return cursor.rowcount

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

    def seed_accounts(self) -> int:
        """Create an ``accounts`` row for every account that has a user token.

        Create-only and safe to re-run: existing rows (and their state and
        quotas) are never touched, and supertoken rows produce no account.
        A missing row reads as an active, unlimited account, so this only
        makes accounts visible; re-running it after old writers are gone
        absorbs accounts they created.

        Returns:
            Number of rows inserted by this call.
        """
        now = _now_iso()
        conn = self._conn()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO accounts (account_id, created_at, updated_at) "
            "SELECT DISTINCT COALESCE(account_id, user_id), ?, ? "
            "FROM tokens WHERE user_id IS NOT NULL",
            (now, now),
        )
        conn.commit()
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
            QuotaExceeded: If the account's ``max_tokens`` limit is already
                reached. The count and insert share one ``BEGIN IMMEDIATE``
                transaction, so concurrent writers on one database never
                overshoot the limit.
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
        try:
            conn.execute("BEGIN IMMEDIATE")
            if account_id is not None:
                row = conn.execute(
                    "SELECT max_tokens FROM accounts WHERE account_id = ?", (account_id,)
                ).fetchone()
                limit = row["max_tokens"] if row is not None else None
                if limit is not None:
                    current = conn.execute(
                        "SELECT COUNT(*) AS n FROM tokens WHERE COALESCE(account_id, user_id) = ?",
                        (account_id,),
                    ).fetchone()["n"]
                    if current >= limit:
                        raise QuotaExceeded(account_id, "max_tokens", limit, current)
            conn.execute(
                "INSERT INTO tokens (id, token_hash, token_prefix, user_id, account_id, label, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (token_id, token_hash, token_prefix, user_id, account_id, label, now),
            )
            if account_id is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO accounts (account_id, created_at, updated_at) "
                    "VALUES (?, ?, ?)",
                    (account_id, now, now),
                )
            conn.commit()
        except BaseException:
            # The token and its account row are one unit: a failure must not
            # leave the token pending for the next commit on this connection.
            conn.rollback()
            raise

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
            # The UPDATE opened an implicit transaction. Leaving it open
            # would break the next create_token's BEGIN IMMEDIATE.
            conn.rollback()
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
        :meth:`validate_identity` or :meth:`validate_detailed`. A token of a
        disabled account is invalid here.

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

        A thin wrapper over :meth:`validate_detailed` that keeps the
        original return shape. ``disabled`` maps to ``False``, so a caller
        that only understands this contract can never treat a disabled
        account as valid.

        Args:
            token_str: The plaintext token from the request.

        Returns:
            - ``(user_id, account_id)``: a scoped user token
            - ``None``: valid supertoken
            - ``False``: invalid token or disabled account
        """
        result = self.validate_detailed(token_str)
        if result.kind == "user":
            assert result.user_id is not None and result.account_id is not None
            return (result.user_id, result.account_id)
        if result.kind == "supertoken":
            return None
        return False

    def validate_detailed(self, token_str: str) -> TokenValidation:
        """Validate a token and say why it was rejected.

        Uses constant-time comparison to prevent timing attacks; the hash
        match is the only authentication decision and the account state is
        read after it. Rows with a NULL ``account_id`` (written by an old
        binary) resolve to their ``user_id``, and an account without an
        ``accounts`` row is active. Supertokens carry no account, so they
        are never disabled.

        ``last_used_at`` is written only after the state check: an invalid
        or disabled token leaves no trace.

        Args:
            token_str: The plaintext token from the request.

        Returns:
            A :class:`TokenValidation`.
        """
        if not token_str or not (
            token_str.startswith(_TOKEN_PREFIX) or token_str.startswith(_LEGACY_TOKEN_PREFIX)
        ):
            return TokenValidation("invalid")

        if token_str.startswith(_LEGACY_TOKEN_PREFIX):
            import warnings

            warnings.warn(
                "Token prefix 'pzt-' is deprecated, rotate to a new 'mst-' token. "
                "Support for 'pzt-' tokens will be removed in mansio 1.0.",
                DeprecationWarning,
                stacklevel=3,
            )

        provided_hash = _hash_token(token_str)
        conn = self._conn()

        # Explicit column lists keep readers compatible with databases
        # written before account_id existed.
        rows = conn.execute(
            "SELECT t.id, t.token_hash, t.user_id, "
            "COALESCE(t.account_id, t.user_id) AS account_id, "
            "COALESCE(a.state, 'active') AS state "
            "FROM tokens t LEFT JOIN accounts a "
            "ON a.account_id = COALESCE(t.account_id, t.user_id)"
        ).fetchall()

        matched = None
        for row in rows:
            if secrets.compare_digest(provided_hash, row["token_hash"]):
                matched = row
                break

        if matched is None:
            return TokenValidation("invalid")

        if matched["user_id"] is not None and matched["state"] == "disabled":
            return TokenValidation(
                "disabled",
                token_id=matched["id"],
                user_id=matched["user_id"],
                account_id=matched["account_id"],
                token_hash=matched["token_hash"],
            )

        # Update last_used_at in the same connection (best-effort)
        try:
            conn.execute(
                "UPDATE tokens SET last_used_at = ? WHERE id = ?",
                (_now_iso(), matched["id"]),
            )
            conn.commit()
        except sqlite3.Error:
            pass

        if matched["user_id"] is None:
            return TokenValidation(
                "supertoken", token_id=matched["id"], token_hash=matched["token_hash"]
            )
        return TokenValidation(
            "user",
            token_id=matched["id"],
            user_id=matched["user_id"],
            account_id=matched["account_id"],
            token_hash=matched["token_hash"],
        )

    def validate_token_id(self, token_id: str, token_hash: str | None) -> TokenValidation:
        """Recheck an authenticated connection without the plaintext token.

        This is the per-event/keepalive check for an already-open stream. It
        looks the token up by primary key, so its cost does not grow with the
        number of tokens, and it does not refresh ``last_used_at`` or presence.
        A missing row means the token was revoked (including deprovision); a
        present row still applies the owning account's current state.

        ``token_hash`` is the stored hash captured when the request
        authenticated. Rotation keeps the row id and replaces the hash, so a
        mismatch means this connection's token value is no longer current and
        the row is reported as ``invalid``. The comparison uses the same
        primary-key query, not a second round trip.

        Args:
            token_id: The token id captured when the request authenticated.
            token_hash: The stored hash captured at the same time. ``None``
                is only for a connection that authenticated before this
                field existed; such a connection cannot detect rotation.

        Returns:
            The current :class:`TokenValidation` for that token.
        """
        if not token_id:
            return TokenValidation("invalid")

        row = (
            self._conn()
            .execute(
                "SELECT t.id, t.token_hash, t.user_id, "
                "COALESCE(t.account_id, t.user_id) AS account_id, "
                "COALESCE(a.state, 'active') AS state "
                "FROM tokens t LEFT JOIN accounts a "
                "ON a.account_id = COALESCE(t.account_id, t.user_id) "
                "WHERE t.id = ?",
                (token_id,),
            )
            .fetchone()
        )
        if row is None:
            return TokenValidation("invalid")
        if token_hash is not None and not secrets.compare_digest(token_hash, row["token_hash"]):
            return TokenValidation("invalid")
        if row["user_id"] is not None and row["state"] == "disabled":
            return TokenValidation(
                "disabled",
                token_id=row["id"],
                user_id=row["user_id"],
                account_id=row["account_id"],
                token_hash=row["token_hash"],
            )
        if row["user_id"] is None:
            return TokenValidation("supertoken", token_id=row["id"], token_hash=row["token_hash"])
        return TokenValidation(
            "user",
            token_id=row["id"],
            user_id=row["user_id"],
            account_id=row["account_id"],
            token_hash=row["token_hash"],
        )

    # ── Accounts ──────────────────────────────────────────────────

    _ACCOUNT_COLUMNS = (
        "account_id, display_name, state, state_reason, state_changed_at, "
        "state_changed_by, max_tokens, max_owned_channels, max_publish_per_minute, "
        "username, role, agent_id, last_login_at, created_at, updated_at, updated_by"
    )

    def _account_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return self._with_counts(dict(row))

    def _with_counts(self, entry: dict[str, Any]) -> dict[str, Any]:
        counts = (
            self._conn()
            .execute(
                "SELECT COUNT(DISTINCT user_id) AS users, COUNT(*) AS tokens FROM tokens "
                "WHERE user_id IS NOT NULL AND COALESCE(account_id, user_id) = ?",
                (entry["account_id"],),
            )
            .fetchone()
        )
        entry["user_count"] = counts["users"]
        entry["token_count"] = counts["tokens"]
        return entry

    def get_account(self, account_id: str) -> dict[str, Any] | None:
        """Return one account, or ``None`` if it has no row and no tokens.

        An account that tokens reference but that has no row yet (written
        by an old binary) is reported as the active, unlimited default.
        """
        conn = self._conn()
        row = conn.execute(
            f"SELECT {self._ACCOUNT_COLUMNS} FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if row is not None:
            return self._account_dict(row)
        first = conn.execute(
            "SELECT MIN(created_at) AS created_at FROM tokens "
            "WHERE user_id IS NOT NULL AND COALESCE(account_id, user_id) = ?",
            (account_id,),
        ).fetchone()
        if first is None or first["created_at"] is None:
            return None
        return self._implicit_account(account_id, first["created_at"])

    def _implicit_account(self, account_id: str, created_at: str) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "account_id": account_id,
            "display_name": "",
            "state": "active",
            "state_reason": "",
            "state_changed_at": None,
            "state_changed_by": None,
            "max_tokens": None,
            "max_owned_channels": None,
            "max_publish_per_minute": None,
            "username": None,
            "role": None,
            "agent_id": None,
            "last_login_at": None,
            "created_at": created_at,
            "updated_at": created_at,
            "updated_by": None,
        }
        return self._with_counts(entry)

    def delete_account(self, account_id: str) -> AccountDeleteOutcome | None:
        """Delete an account row and its keys when it has no agent tokens.

        This is the non-forced delete used by the admin UI. If any agent token
        still belongs to the account, nothing changes and the outcome reports
        that token count so the caller can disable the account instead.

        Returns:
            The outcome, or ``None`` when the account does not exist.
        """
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT 1 FROM accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            tokens = conn.execute(
                "SELECT COUNT(*) FROM tokens "
                "WHERE user_id IS NOT NULL AND COALESCE(account_id, user_id) = ?",
                (account_id,),
            ).fetchone()[0]
            if tokens:
                conn.rollback()
                return AccountDeleteOutcome(deleted=False, tokens_affected=tokens)
            if row is None:
                conn.rollback()
                return None
            keys_deleted = conn.execute(
                "DELETE FROM account_keys WHERE account_id = ?", (account_id,)
            ).rowcount
            conn.execute("DELETE FROM quota_windows WHERE account_id = ?", (account_id,))
            conn.execute("DELETE FROM accounts WHERE account_id = ?", (account_id,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return AccountDeleteOutcome(deleted=True, keys_deleted=keys_deleted)

    def create_account(
        self,
        account_id: str,
        display_name: str = "",
        *,
        actor: str | None = None,
    ) -> dict[str, Any]:
        """Create an explicit account row and return it.

        An account that already has a row or tokens is not recreated; callers
        get ``ValueError``. The table's state/ quota defaults apply: active and
        unlimited.

        Raises:
            ValueError: If *account_id* is invalid or the account exists.
        """
        if not is_valid_user_id(account_id):
            raise ValueError("account_id must be 3-64 chars, lowercase alphanumeric + hyphens")
        if self.get_account(account_id) is not None:
            raise ValueError(f"account '{account_id}' already exists")
        now = _now_iso()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT INTO accounts (account_id, display_name, created_at, updated_at, "
                "updated_by) VALUES (?, ?, ?, ?, ?)",
                (account_id, display_name, now, now, actor),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise ValueError(f"account '{account_id}' already exists") from exc
        except BaseException:
            conn.rollback()
            raise
        created = self.get_account(account_id)
        assert created is not None
        return created

    def list_accounts(self) -> list[dict[str, Any]]:
        """List every account, including ones that only tokens reference."""
        conn = self._conn()
        rows = conn.execute(
            f"SELECT {self._ACCOUNT_COLUMNS} FROM accounts ORDER BY account_id"
        ).fetchall()
        result = {row["account_id"]: self._account_dict(row) for row in rows}
        implicit = conn.execute(
            "SELECT COALESCE(account_id, user_id) AS account_id, MIN(created_at) AS created_at "
            "FROM tokens WHERE user_id IS NOT NULL GROUP BY COALESCE(account_id, user_id)"
        ).fetchall()
        for row in implicit:
            if row["account_id"] not in result:
                result[row["account_id"]] = self._implicit_account(
                    row["account_id"], row["created_at"]
                )
        return [result[key] for key in sorted(result)]

    def set_account_state(
        self,
        account_id: str,
        state: Literal["active", "disabled"],
        *,
        reason: str = "",
        actor: str | None = None,
    ) -> tuple[dict[str, Any], bool] | None:
        """Set an account's state, creating its row if it has none.

        Setting the state it already has changes nothing (the first reason
        and timestamp stay). The update is conditional in SQL
        (``WHERE state != ?``), so of several concurrent callers exactly one
        reports ``changed`` and only that one writes its reason. Disabling
        takes effect on the next validation.

        Returns:
            ``(account, changed)``, or ``None`` if the account is unknown
            (no row and no tokens). ``changed`` is true only for the call
            that actually changed the state.
        """
        if state not in ("active", "disabled"):
            raise ValueError(f"invalid account state {state!r}")
        current = self.get_account(account_id)
        if current is None:
            return None
        if state == "disabled" and current.get("role") == "root":
            raise ValueError("the root account cannot be disabled")
        if current["state"] == state:
            return current, False
        now = _now_iso()
        conn = self._conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO accounts (account_id, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (account_id, current["created_at"], now),
            )
            cursor = conn.execute(
                "UPDATE accounts SET state = ?, state_reason = ?, state_changed_at = ?, "
                "state_changed_by = ?, updated_at = ?, updated_by = ? "
                "WHERE account_id = ? AND state != ?",
                (state, reason, now, actor, now, actor, account_id, state),
            )
            changed = cursor.rowcount > 0
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        updated = self.get_account(account_id)
        assert updated is not None
        return updated, changed

    _QUOTA_COLUMNS = frozenset({"max_tokens", "max_owned_channels", "max_publish_per_minute"})

    def set_account_quotas(
        self,
        account_id: str,
        limits: dict[str, int | None],
        *,
        actor: str | None = None,
    ) -> tuple[dict[str, Any], bool] | None:
        """Set one or more account quotas, creating the row when needed.

        A ``None`` value means unlimited; a quota set below current usage
        denies later creates and never deletes existing records.  Only the
        supplied keys change.

        Returns:
            ``(account, changed)``, or ``None`` if the account is unknown.
            ``changed`` is false when every supplied value is already set.

        Raises:
            ValueError: If a key is not a quota column or a value is not a
                non-negative integer or ``None``.
        """
        unknown = set(limits) - self._QUOTA_COLUMNS
        if unknown:
            raise ValueError(f"unknown quota columns {sorted(unknown)}")
        for key, value in limits.items():
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                raise ValueError(f"{key} must be a non-negative integer or None")
        current = self.get_account(account_id)
        if current is None:
            return None
        columns = sorted(limits)
        if not columns or all(current[key] == limits[key] for key in columns):
            return current, False
        now = _now_iso()
        assignments = ", ".join(f"{key} = ?" for key in columns)
        conn = self._conn()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO accounts (account_id, created_at, updated_at) "
                "VALUES (?, ?, ?)",
                (account_id, current["created_at"], now),
            )
            conn.execute(
                f"UPDATE accounts SET {assignments}, updated_at = ?, updated_by = ? "
                "WHERE account_id = ?",
                (*(limits[key] for key in columns), now, actor, account_id),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        updated = self.get_account(account_id)
        assert updated is not None
        return updated, True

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
