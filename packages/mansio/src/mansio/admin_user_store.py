"""AdminUser storage: scrypt passwords, root bootstrap, login verification.

Part of :class:`mansio.token_store.TokenStore` (same database file). An
AdminUser is a human who logs into the admin panel; it is not a messaging
identity. Passwords are stored as ``scrypt$N$r$p$salt$hash`` (hex) with
``hashlib.scrypt`` and compared in constant time; no third-party dependency.
Only hashes are stored, and no method returns one.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import sqlite3
import uuid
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
ROOT_USERNAME = "root"
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,64}\Z")
ROLES = ("root", "admin")
STATES = ("active", "disabled")

ADMIN_USERS_DDL = """
CREATE TABLE IF NOT EXISTS admin_users (
    id            TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('root','admin')),
    account_id    TEXT,
    agent_id      TEXT,
    state         TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','disabled')),
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    last_login_at TEXT
);
"""

_PUBLIC_COLUMNS = (
    "id, username, role, account_id, agent_id, state, created_at, updated_at, last_login_at"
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
# user costs one scrypt like a wrong password does.
_DUMMY_HASH = hash_password("dummy-password-for-timing", salt=b"\x00" * SALT_BYTES)


def check_password_policy(password: str) -> None:
    """Raise ``ValueError`` unless *password* is acceptable for a new password."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")


class AdminUserMixin:
    """AdminUser methods of :class:`TokenStore` (needs ``_conn``)."""

    _conn: Callable[[], sqlite3.Connection]

    def _admin_row(self, where: str, value: str) -> dict[str, Any] | None:
        row = (
            self._conn()
            .execute(f"SELECT {_PUBLIC_COLUMNS} FROM admin_users WHERE {where} = ?", (value,))
            .fetchone()
        )
        return dict(row) if row is not None else None

    def get_admin_user(self, admin_user_id: str) -> dict[str, Any] | None:
        """Return one admin user by id (no password hash), or ``None``."""
        return self._admin_row("id", admin_user_id)

    def get_admin_user_by_username(self, username: str) -> dict[str, Any] | None:
        """Return one admin user by login name, or ``None``."""
        return self._admin_row("username", username)

    def list_admin_users(self) -> list[dict[str, Any]]:
        """List every admin user ordered by username (no password hashes)."""
        rows = (
            self._conn()
            .execute(f"SELECT {_PUBLIC_COLUMNS} FROM admin_users ORDER BY username")
            .fetchall()
        )
        return [dict(row) for row in rows]

    def has_admin_users(self) -> bool:
        """Whether the ``admin_users`` table has any row."""
        return self._conn().execute("SELECT 1 FROM admin_users LIMIT 1").fetchone() is not None

    def has_root_admin(self) -> bool:
        """Whether a root admin user exists."""
        row = (
            self._conn().execute("SELECT 1 FROM admin_users WHERE role = 'root' LIMIT 1").fetchone()
        )
        return row is not None

    def bootstrap_root(self, password: str) -> bool:
        """Create the ``root`` admin user if the table is empty.

        The configured password is used as given (no policy check: it is the
        operator's existing admin password). Idempotent: with any row present
        nothing changes, so the database stays authoritative afterwards.

        Returns:
            True if a root user was created by this call.
        """
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "INSERT INTO admin_users (id, username, password_hash, role, account_id, state, "
            "created_at, updated_at) "
            "SELECT ?, ?, ?, 'root', NULL, 'active', ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM admin_users)",
            (uuid.uuid4().hex[:12], ROOT_USERNAME, hash_password(password), now, now),
        )
        conn.commit()
        return cursor.rowcount > 0

    def create_admin_user(
        self,
        username: str,
        password: str,
        *,
        role: str = "admin",
        account_id: str | None = None,
    ) -> dict[str, Any]:
        """Create an admin user and return it (no password hash).

        Raises:
            ValueError: Invalid username, password, role or account binding, or
                the username is taken. A root user has no account; an
                ``admin`` user needs one.
        """
        if role not in ROLES:
            raise ValueError(f"role must be one of {', '.join(ROLES)}")
        if not isinstance(username, str) or not USERNAME_RE.match(username):
            raise ValueError("username must be 3-64 chars of a-z, 0-9, '.', '_' or '-'")
        check_password_policy(password)
        if role == "root":
            if account_id is not None:
                raise ValueError("a root admin user has no account")
        elif account_id is None or not is_valid_user_id(account_id):
            raise ValueError("an admin user needs a valid account_id")
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        user_id = uuid.uuid4().hex[:12]
        try:
            conn.execute(
                "INSERT INTO admin_users (id, username, password_hash, role, account_id, state, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, 'active', ?, ?)",
                (user_id, username, hash_password(password), role, account_id, now, now),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise ValueError(f"username '{username}' is taken") from exc
        created = self.get_admin_user(user_id)
        assert created is not None
        return created

    def verify_admin_login(self, username: str, password: str) -> dict[str, Any] | None:
        """Return the active admin user for valid credentials, else ``None``.

        An unknown, disabled or wrong-password login costs one scrypt each, so
        timing does not reveal which usernames exist. A successful login
        records ``last_login_at``.
        """
        conn = self._conn()
        row = conn.execute(
            "SELECT id, password_hash, state FROM admin_users WHERE username = ?", (username,)
        ).fetchone()
        stored = row["password_hash"] if row is not None else _DUMMY_HASH
        matches = verify_password(password, stored)
        if row is None or not matches or row["state"] != "active":
            return None
        now = datetime.now(timezone.utc).isoformat()
        conn.execute("UPDATE admin_users SET last_login_at = ? WHERE id = ?", (now, row["id"]))
        conn.commit()
        return self.get_admin_user(row["id"])

    def check_admin_password(self, admin_user_id: str, password: str) -> bool:
        """Check *password* for one admin user without touching ``last_login_at``."""
        row = (
            self._conn()
            .execute("SELECT password_hash FROM admin_users WHERE id = ?", (admin_user_id,))
            .fetchone()
        )
        stored = row["password_hash"] if row is not None else _DUMMY_HASH
        return verify_password(password, stored) and row is not None

    def set_admin_agent(self, admin_user_id: str, agent_id: str | None) -> dict[str, Any] | None:
        """Set or clear the agent an admin user is linked to; ``None`` if the user is unknown.

        The link is a plain reference: the caller decides whether *agent_id* may be
        linked (the store does not look at tokens or accounts).
        """
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "UPDATE admin_users SET agent_id = ?, updated_at = ? WHERE id = ?",
            (agent_id, now, admin_user_id),
        )
        conn.commit()
        return self.get_admin_user(admin_user_id) if cursor.rowcount > 0 else None

    def set_admin_password(self, admin_user_id: str, new_password: str) -> bool:
        """Set a new password (policy-checked); return False if the user is unknown."""
        check_password_policy(new_password)
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "UPDATE admin_users SET password_hash = ?, updated_at = ? WHERE id = ?",
            (hash_password(new_password), now, admin_user_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def set_admin_state(self, admin_user_id: str, state: str) -> tuple[dict[str, Any], bool] | None:
        """Set a user's state; return ``(user, changed)`` or ``None`` if unknown.

        Raises:
            ValueError: Invalid state, or an attempt to disable a root user.
        """
        if state not in STATES:
            raise ValueError(f"state must be one of {', '.join(STATES)}")
        current = self.get_admin_user(admin_user_id)
        if current is None:
            return None
        if state == "disabled" and current["role"] == "root":
            raise ValueError("a root admin user cannot be disabled")
        if current["state"] == state:
            return current, False
        conn = self._conn()
        now = datetime.now(timezone.utc).isoformat()
        cursor = conn.execute(
            "UPDATE admin_users SET state = ?, updated_at = ? WHERE id = ? AND state != ?",
            (state, now, admin_user_id, state),
        )
        conn.commit()
        updated = self.get_admin_user(admin_user_id)
        assert updated is not None
        return updated, cursor.rowcount > 0
