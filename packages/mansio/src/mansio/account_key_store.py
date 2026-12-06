"""Account key storage: ``act-`` credentials that manage one account's agent tokens.

Part of :class:`mansio.token_store.TokenStore` (same database file). An account
key is a machine credential for one account. Its only scope is
``token_manage``: it can issue, list and revoke agent tokens for that account
and nothing else. Only the SHA-256 of the key is stored; the plaintext is
returned once by :meth:`AccountKeyMixin.create_account_key`, and no other method
returns the key or its hash.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal

ACCOUNT_KEY_PREFIX = "act-"
KEY_HEX_LEN = 48
KEY_DISPLAY_PREFIX_LEN = 8
MAX_ACTIVE_KEYS = 3
SCOPE_TOKEN_MANAGE = "token_manage"
MAX_LABEL_LENGTH = 120

ACCOUNT_KEYS_DDL = """
CREATE TABLE IF NOT EXISTS account_keys (
    id           TEXT PRIMARY KEY,
    account_id   TEXT NOT NULL,
    key_hash     TEXT NOT NULL UNIQUE,
    key_prefix   TEXT NOT NULL DEFAULT '',
    label        TEXT NOT NULL DEFAULT '',
    scopes       TEXT NOT NULL DEFAULT 'token_manage',
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at   TEXT
);
"""

_PUBLIC_COLUMNS = (
    "id, account_id, key_prefix, label, scopes, created_at, created_by, last_used_at, revoked_at"
)


@dataclass(frozen=True, slots=True)
class AccountKeyValidation:
    """Outcome of :meth:`AccountKeyMixin.validate_account_key`.

    ``kind`` is ``ok``, ``invalid`` (unknown, malformed or revoked key) or
    ``disabled`` (a valid key whose account is disabled).
    """

    kind: Literal["ok", "invalid", "disabled"]
    key_id: str | None = None
    account_id: str | None = None


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


class AccountKeyMixin:
    """Account key methods of :class:`TokenStore` (needs ``_conn`` and ``get_account``)."""

    _conn: Any
    get_account: Any
    max_account_keys: int

    def create_account_key(
        self, account_id: str, label: str = "", *, created_by: str
    ) -> dict[str, Any]:
        """Create a key for an existing account and return it with its plaintext **once**.

        Raises:
            ValueError: Unknown account, an over-long label, or the account
                already has :attr:`max_account_keys` active keys.
        """
        if len(label) > MAX_LABEL_LENGTH:
            raise ValueError(f"label must be at most {MAX_LABEL_LENGTH} characters")
        if self.get_account(account_id) is None:
            raise ValueError(f"account '{account_id}' not found")
        key = f"{ACCOUNT_KEY_PREFIX}{secrets.token_hex(KEY_HEX_LEN // 2)}"
        key_id = uuid.uuid4().hex[:8]
        now = datetime.now(timezone.utc).isoformat()
        conn = self._conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute(
                "SELECT COUNT(*) FROM account_keys WHERE account_id = ? AND revoked_at IS NULL",
                (account_id,),
            ).fetchone()[0]
            if active >= self.max_account_keys:
                raise ValueError(
                    f"account '{account_id}' already has {self.max_account_keys} active keys"
                )
            conn.execute(
                "INSERT INTO account_keys (id, account_id, key_hash, key_prefix, label, scopes, "
                "created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    key_id,
                    account_id,
                    _hash_key(key),
                    key[:KEY_DISPLAY_PREFIX_LEN],
                    label,
                    SCOPE_TOKEN_MANAGE,
                    now,
                    created_by,
                ),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        created = self._account_key_row(key_id)
        assert created is not None
        return {**created, "key": key}

    def _account_key_row(self, key_id: str) -> dict[str, Any] | None:
        row = (
            self._conn()
            .execute(f"SELECT {_PUBLIC_COLUMNS} FROM account_keys WHERE id = ?", (key_id,))
            .fetchone()
        )
        return dict(row) if row is not None else None

    def list_account_keys(self, account_id: str) -> list[dict[str, Any]]:
        """List an account's keys, newest first (no key, no hash)."""
        rows = (
            self._conn()
            .execute(
                f"SELECT {_PUBLIC_COLUMNS} FROM account_keys WHERE account_id = ? "
                "ORDER BY created_at DESC",
                (account_id,),
            )
            .fetchall()
        )
        return [dict(row) for row in rows]

    def revoke_account_key(
        self, account_id: str, key_id: str
    ) -> tuple[dict[str, Any], bool] | None:
        """Revoke a key of *account_id*; return ``(key, changed)`` or ``None`` if unknown.

        A key of another account is unknown here. Revoking twice changes nothing.
        """
        current = self._account_key_row(key_id)
        if current is None or current["account_id"] != account_id:
            return None
        if current["revoked_at"] is not None:
            return current, False
        now = datetime.now(timezone.utc).isoformat()
        conn = self._conn()
        cursor = conn.execute(
            "UPDATE account_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now, key_id),
        )
        conn.commit()
        updated = self._account_key_row(key_id)
        assert updated is not None
        return updated, cursor.rowcount > 0

    def rotate_account_key(
        self, account_id: str, key_id: str
    ) -> tuple[dict[str, Any], bool] | None:
        """Replace an active key's secret and return ``(key, changed)``.

        The key keeps its id, label and creation metadata. The old hash stops
        validating immediately; the new plaintext is returned once. A key of
        another account is unknown here. A revoked key cannot be rotated and
        comes back with ``changed=False``.
        """
        current = self._account_key_row(key_id)
        if current is None or current["account_id"] != account_id:
            return None
        if current["revoked_at"] is not None:
            return current, False
        new_key = f"{ACCOUNT_KEY_PREFIX}{secrets.token_hex(KEY_HEX_LEN // 2)}"
        conn = self._conn()
        cursor = conn.execute(
            "UPDATE account_keys SET key_hash = ?, key_prefix = ?, last_used_at = NULL "
            "WHERE id = ? AND revoked_at IS NULL",
            (_hash_key(new_key), new_key[:KEY_DISPLAY_PREFIX_LEN], key_id),
        )
        conn.commit()
        updated = self._account_key_row(key_id)
        assert updated is not None
        if cursor.rowcount == 0:
            return updated, False
        return {**updated, "key": new_key}, True

    def validate_account_key(self, key: str) -> AccountKeyValidation:
        """Check a presented key in constant time; ``last_used_at`` is set only for ``ok``.

        A revoked key is ``invalid``. A key of a disabled account is
        ``disabled`` and leaves no usage trace.
        """
        if not key or not key.startswith(ACCOUNT_KEY_PREFIX):
            return AccountKeyValidation("invalid")
        provided = _hash_key(key)
        conn = self._conn()
        rows = conn.execute(
            "SELECT k.id, k.key_hash, k.account_id, COALESCE(a.state, 'active') AS state "
            "FROM account_keys k LEFT JOIN accounts a ON a.account_id = k.account_id "
            "WHERE k.revoked_at IS NULL"
        ).fetchall()
        matched = None
        for row in rows:
            if secrets.compare_digest(provided, row["key_hash"]):
                matched = row
                break
        if matched is None:
            return AccountKeyValidation("invalid")
        if matched["state"] == "disabled":
            return AccountKeyValidation(
                "disabled", key_id=matched["id"], account_id=matched["account_id"]
            )
        try:
            conn.execute(
                "UPDATE account_keys SET last_used_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), matched["id"]),
            )
            conn.commit()
        except sqlite3.Error:
            pass
        return AccountKeyValidation("ok", key_id=matched["id"], account_id=matched["account_id"])

    def account_owns_user(self, user_id: str, account_id: str) -> bool:
        """Whether *user_id* has live tokens and every one is in *account_id*.

        A user id with no tokens (never had any, or all revoked) is owned by no
        account: message-plane authorization is keyed by user id, so a token
        minted for a tokenless id would carry whatever that id was granted.
        """
        rows = self._conn().execute(
            "SELECT DISTINCT COALESCE(account_id, user_id) FROM tokens WHERE user_id = ?",
            (user_id,),
        )
        return {row[0] for row in rows.fetchall()} == {account_id}
