"""Account login storage: panel credentials on the ``accounts`` row.

An account is the panel identity: the ``accounts`` row is the tenant boundary
(state, quotas, ACL groups, audit) *and* optionally one panel login (username,
password hash, role). ``admin_users`` was merged into ``accounts``; a database
that still has the old table is migrated by :func:`migrate_admin_users`, which
copies each login onto its account and drops the table.

Passwords are stored as ``scrypt$N$r$p$salt$hash`` (hex) with
``hashlib.scrypt`` and compared in constant time; no third-party dependency.
Only hashes are stored, and no method returns one. Root is the account
``root`` with role ``root``; it is created from the configured admin password
when no root login exists.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from mansio_core.types import is_valid_user_id

if TYPE_CHECKING:
    from collections.abc import Callable

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
HASH_BYTES = 32
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256
ROOT_ACCOUNT_ID = "root"
ROOT_USERNAME = "root"
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,64}\Z")
ROLES = ("root", "admin")
STATES = ("active", "disabled")

# Columns added to ``accounts`` by the login merge, in migration order.
_LOGIN_COLUMNS = (
    ("username", "TEXT"),
    ("password_hash", "TEXT"),
    ("role", "TEXT"),
    ("agent_id", "TEXT"),
    ("last_login_at", "TEXT"),
)


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Return ``scrypt$N$r$p$salt$hash`` for *password*."""
    salt = salt if salt is not None else secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=HASH_BYTES
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Check *password* against a stored hash in constant time."""
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = bytes.fromhex(hash_hex)
        digest = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(digest, expected)


# A fixed hash verified against when the username is unknown, so a missing
# login costs one scrypt like a wrong password does.
_DUMMY_HASH = hash_password("dummy-password-for-timing", salt=b"\x00" * SALT_BYTES)


def check_password_policy(password: str) -> None:
    """Raise ``ValueError`` unless *password* is acceptable for a new password."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")


def ensure_login_columns(conn: sqlite3.Connection) -> None:
    """Add the login columns to an existing ``accounts`` table (idempotent)."""
    for name, ddl in _LOGIN_COLUMNS:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)").fetchall()}
        if name in columns:
            continue
        try:
            conn.execute(f"ALTER TABLE accounts ADD COLUMN {name} {ddl}")
        except sqlite3.OperationalError as exc:
            # Two starters can pass the PRAGMA check before either ALTER
            # commits; treat a duplicate column as the migration already done.
            if "duplicate column name" not in str(exc).lower():
                raise
            columns = {row[1] for row in conn.execute("PRAGMA table_info(accounts)").fetchall()}
            if name not in columns:
                raise
    # Partial unique index: a login name is unique, agent-only accounts keep NULL.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_username "
        "ON accounts (username) WHERE username IS NOT NULL"
    )
    conn.commit()


def migrate_admin_users(conn: sqlite3.Connection) -> int:
    """Merge the old ``admin_users`` table into ``accounts`` and drop it.

    Each login is copied onto its account (root becomes the account ``root``).
    When several logins shared one account, the first by creation order keeps
    the login and the rest are dropped: the merged model is one login per
    account. Idempotent — with no ``admin_users`` table nothing happens.

    Returns:
        Number of logins migrated.
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'admin_users'"
    ).fetchone()
    if exists is None:
        return 0
    # One writer merges; a second starter waits, then finds the table gone.
    conn.execute("BEGIN IMMEDIATE")
    try:
        still_there = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'admin_users'"
        ).fetchone()
        if still_there is None:
            conn.commit()
            return 0
        migrated = _merge_admin_users(conn)
        conn.execute("DROP TABLE IF EXISTS admin_users")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return migrated


def _merge_admin_users(conn: sqlite3.Connection) -> int:
    """Copy the old table's rows onto their accounts (caller holds the write lock)."""
    rows = conn.execute("SELECT * FROM admin_users ORDER BY created_at, id").fetchall()
    now = datetime.now(timezone.utc).isoformat()
    claimed: set[str] = set()
    migrated = 0
    for row in rows:
        account_id = ROOT_ACCOUNT_ID if row["role"] == "root" else row["account_id"]
        if not account_id or account_id in claimed:
            # A second login for one account cannot survive the merge.
            continue
        claimed.add(account_id)
        conn.execute(
            "INSERT OR IGNORE INTO accounts (account_id, state, created_at, updated_at) "
            "VALUES (?, 'active', ?, ?)",
            (account_id, row["created_at"] or now, now),
        )
        conn.execute(
            "UPDATE accounts SET username = ?, password_hash = ?, role = ?, agent_id = ?, "
            "last_login_at = ?, "
            "state = CASE WHEN ? = 'disabled' THEN 'disabled' ELSE state END, "
            "updated_at = ? WHERE account_id = ? AND username IS NULL",
            (
                row["username"],
                row["password_hash"],
                row["role"],
                row["agent_id"],
                row["last_login_at"],
                row["state"],
                now,
                account_id,
            ),
        )
        migrated += 1
    return migrated


class AccountLoginMixin:
    """Account login methods of :class:`TokenStore` (needs ``_conn`` and ``get_account``)."""

    _conn: Callable[[], sqlite3.Connection]
    get_account: Any

    def get_login(self, account_id: str) -> dict[str, Any] | None:
        """Return one account with a login (no password hash), or ``None``."""
        row = (
            self._conn()
            .execute(
                "SELECT 1 FROM accounts WHERE account_id = ? AND username IS NOT NULL",
                (account_id,),
            )
            .fetchone()
        )
        return self.get_account(account_id) if row is not None else None

    def get_login_by_username(self, username: str) -> dict[str, Any] | None:
        """Return the account whose login uses this name, or ``None``."""
        row = (
            self._conn()
            .execute(
                "SELECT account_id FROM accounts WHERE username = ? AND username IS NOT NULL",
                (username,),
            )
            .fetchone()
        )
        return self.get_account(row["account_id"]) if row is not None else None

    def list_logins(self) -> list[dict[str, Any]]:
        """List every account login ordered by username (no password hashes)."""
        rows = (
            self._conn()
            .execute("SELECT account_id FROM accounts WHERE username IS NOT NULL ORDER BY username")
            .fetchall()
        )
        logins = [self.get_account(row["account_id"]) for row in rows]
        return [login for login in logins if login is not None]

    def has_root_login(self) -> bool:
        """Whether the root account login exists."""
        row = (
            self._conn()
            .execute("SELECT 1 FROM accounts WHERE role = 'root' AND username IS NOT NULL")
            .fetchone()
        )
        return row is not None

    def bootstrap_root(self, password: str) -> bool:
        """Create the ``root`` login from the configured password if none exists.

        The configured password is used as given (no policy check: it is the
        operator's existing admin password). Idempotent: with a root login
        present nothing changes, so the database stays authoritative.

        Returns:
            True if a root login was created by this call.
        """
        conn = self._conn()
        if self.has_root_login():
            return False
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR IGNORE INTO accounts (account_id, state, created_at, updated_at) "
                "VALUES (?, 'active', ?, ?)",
                (ROOT_ACCOUNT_ID, now, now),
            )
            cursor = conn.execute(
                "UPDATE accounts SET username = ?, password_hash = ?, role = 'root', "
                "updated_at = ? WHERE account_id = ? AND username IS NULL",
                (ROOT_USERNAME, hash_password(password), now, ROOT_ACCOUNT_ID),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return cursor.rowcount > 0

    def create_login(self, account_id: str, username: str, password: str) -> dict[str, Any]:
        """Create the panel login of *account_id* and return it (no password hash).

        An account row without a login is created when needed, so this is also
        how a new account is born. Role is always ``admin``; root is
        bootstrapped, never created here.

        Raises:
            ValueError: Invalid account id, username or password, ``root`` as a
                username, the account already has a login, or the username is
                taken.
        """
        if not is_valid_user_id(account_id):
            raise ValueError("account_id must be 3-64 chars, lowercase alphanumeric + hyphens")
        if not isinstance(username, str) or not USERNAME_RE.match(username):
            raise ValueError("username must be 3-64 chars of a-z, 0-9, '.', '_' or '-'")
        if username == ROOT_USERNAME:
            raise ValueError("username 'root' is reserved")
        check_password_policy(password)
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT username FROM accounts WHERE account_id = ?", (account_id,)
            ).fetchone()
            if row is not None and row["username"] is not None:
                raise ValueError(f"account '{account_id}' already has a login")
            conn.execute(
                "INSERT OR IGNORE INTO accounts (account_id, state, created_at, updated_at) "
                "VALUES (?, 'active', ?, ?)",
                (account_id, now, now),
            )
            conn.execute(
                "UPDATE accounts SET username = ?, password_hash = ?, role = 'admin', "
                "updated_at = ? WHERE account_id = ?",
                (username, hash_password(password), now, account_id),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise ValueError(f"username '{username}' is taken") from exc
        except BaseException:
            conn.rollback()
            raise
        created = self.get_account(account_id)
        assert created is not None
        return created

    def verify_login(self, username: str, password: str) -> dict[str, Any] | None:
        """Return the active login for valid credentials, else ``None``.

        An unknown, disabled or wrong-password login costs one scrypt each, so
        timing does not reveal which usernames exist. A successful login
        records ``last_login_at``.
        """
        conn = self._conn()
        row = conn.execute(
            "SELECT account_id, password_hash, state FROM accounts "
            "WHERE username = ? AND username IS NOT NULL",
            (username,),
        ).fetchone()
        stored = row["password_hash"] if row is not None else _DUMMY_HASH
        matches = verify_password(password, stored or _DUMMY_HASH)
        if row is None or not matches or row["state"] != "active":
            return None
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "UPDATE accounts SET last_login_at = ? WHERE account_id = ?",
            (now, row["account_id"]),
        )
        conn.commit()
        return self.get_login(row["account_id"])

    def check_login_password(self, account_id: str, password: str) -> bool:
        """Check *password* for one account login without touching ``last_login_at``."""
        row = (
            self._conn()
            .execute(
                "SELECT password_hash FROM accounts WHERE account_id = ? AND username IS NOT NULL",
                (account_id,),
            )
            .fetchone()
        )
        stored = row["password_hash"] if row is not None else _DUMMY_HASH
        return verify_password(password, stored or _DUMMY_HASH) and row is not None

    def set_login_agent(self, account_id: str, agent_id: str | None) -> dict[str, Any] | None:
        """Set or clear the agent an account login is linked to.

        The link is a plain reference: the caller decides whether *agent_id*
        may be linked (the store does not look at tokens or accounts).
        Returns ``None`` when the account has no login.
        """
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "UPDATE accounts SET agent_id = ?, updated_at = ? "
            "WHERE account_id = ? AND username IS NOT NULL",
            (agent_id, now, account_id),
        )
        conn.commit()
        return self.get_login(account_id) if cursor.rowcount > 0 else None

    def set_login_password(self, account_id: str, new_password: str) -> bool:
        """Set a new password (policy-checked); False if the account has no login."""
        check_password_policy(new_password)
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "UPDATE accounts SET password_hash = ?, updated_at = ? "
            "WHERE account_id = ? AND username IS NOT NULL",
            (hash_password(new_password), now, account_id),
        )
        conn.commit()
        return cursor.rowcount > 0
