"""Phase 1 account_id tests: Principal, TokenStore migration and HTTP identity."""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace
from typing import cast

import pytest
from mansio.adapters import HttpAdapter
from mansio.adapters.http import _principal_from_validation
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.principal import Principal, PrincipalKind
from mansio.token_store import TokenStore

_OLD_SCHEMA = """
CREATE TABLE tokens (
    id           TEXT PRIMARY KEY,
    token_hash   TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    user_id      TEXT,
    label        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    last_used_at TEXT
);
"""


def _legacy_row(conn: sqlite3.Connection, token_id: str, user_id: str | None, token: str) -> None:
    """Insert a row the way an old binary does: no account_id column."""
    import hashlib

    conn.execute(
        "INSERT INTO tokens (id, token_hash, token_prefix, user_id, label, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            token_id,
            hashlib.sha256(token.encode()).hexdigest(),
            token[:8],
            user_id,
            "legacy",
            "2024-01-01",
        ),
    )
    conn.commit()


class TestPrincipalAccount:
    def test_user_defaults_account_to_user_id(self) -> None:
        principal = Principal.user("agent-alice")
        assert principal.user_id == "agent-alice"
        assert principal.account_id == "agent-alice"
        assert Principal(kind=PrincipalKind.USER, user_id="agent-alice").account_id == "agent-alice"

    def test_user_keeps_explicit_account(self) -> None:
        principal = Principal.user("agent-alice", "account-a")
        assert principal.account_id == "account-a"
        assert principal != Principal.user("agent-alice", "account-b")
        assert len({principal, Principal.user("agent-alice", "account-a")}) == 1

    def test_invalid_account_id_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="invalid account id"):
            Principal.user("agent-alice", "Bad ID")

    @pytest.mark.parametrize(
        "factory", [Principal.supertoken, Principal.admin, Principal.service, Principal.no_auth]
    )
    def test_privileged_kinds_carry_no_account(self, factory) -> None:
        principal = factory()
        assert principal.account_id is None
        with pytest.raises(ValueError, match="carries no account_id"):
            Principal(kind=principal.kind, user_id=None, account_id="account-a")

    def test_privileged_kind_rejects_account_with_user(self) -> None:
        with pytest.raises(ValueError, match="carries no user_id"):
            Principal(kind=PrincipalKind.ADMIN, user_id="agent-alice", account_id="account-a")


class TestTokenAccount:
    def test_fresh_database_declares_column(self, tmp_path) -> None:
        from mansio.token_store import _CREATE_TABLE

        assert "account_id   TEXT" in _CREATE_TABLE
        store = TokenStore(str(tmp_path / "fresh.db"))
        columns = {row[1] for row in store._conn().execute("PRAGMA table_info(tokens)")}
        assert "account_id" in columns

    def test_create_and_validate_carry_account(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        entry = store.create_token("agent-alice", account_id="account-a")
        assert entry["account_id"] == "account-a"
        assert store.validate(entry["token"]) == "agent-alice"
        assert store.validate_identity(entry["token"]) == ("agent-alice", "account-a")
        assert store.list_tokens()[0]["account_id"] == "account-a"

        default = store.create_token("agent-bob")
        assert default["account_id"] == "agent-bob"
        assert store.validate_identity(default["token"]) == ("agent-bob", "agent-bob")

    def test_supertoken_and_invalid_token(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        entry = store.create_token()
        assert entry["account_id"] is None
        assert store.validate_identity(entry["token"]) is None
        assert store.validate(entry["token"]) is None
        assert store.validate_identity("mst-invalid") is False

    @pytest.mark.parametrize("account_id", ["", "   ", "Bad ID"])
    def test_invalid_account_id_rejected(self, tmp_path, account_id) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        with pytest.raises(ValueError, match="account_id|account id"):
            store.create_token("agent-alice", account_id=account_id)

    def test_supertoken_ignores_explicit_account(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        entry = store.create_token(None, "super", account_id="account-a")
        assert entry["account_id"] is None

    def test_supertoken_ignores_invalid_explicit_account(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        entry = store.create_token(None, "super", account_id="Bad ID")
        assert entry["account_id"] is None
        assert store.validate_identity(entry["token"]) is None


class TestAccountMigration:
    def test_backfill_is_idempotent_and_repeatable(self, tmp_path) -> None:
        path = tmp_path / "old.db"
        conn = sqlite3.connect(path)
        conn.executescript(_OLD_SCHEMA)
        _legacy_row(conn, "old-1", "agent-alice", "mst-alice" + "0" * 42)
        _legacy_row(conn, "old-2", None, "mst-super" + "0" * 42)
        conn.close()

        store = TokenStore(str(path))
        columns = {row[1] for row in store._conn().execute("PRAGMA table_info(tokens)")}
        assert "account_id" in columns
        rows = [
            tuple(row) for row in store._conn().execute("SELECT user_id, account_id FROM tokens")
        ]
        assert sorted(rows, key=str) == [("agent-alice", "agent-alice"), (None, None)]

        assert store.backfill_account_ids() == 0
        assert TokenStore(str(path)).backfill_account_ids() == 0

        # An old writer that stayed alive past the startup backfill inserts
        # a row without the new column; the second backfill closes the race.
        old_writer = sqlite3.connect(path)
        _legacy_row(old_writer, "old-3", "agent-bob", "mst-bob" + "0" * 43)
        old_writer.close()
        assert store.validate_identity("mst-bob" + "0" * 43) == ("agent-bob", "agent-bob")
        assert store.backfill_account_ids() == 1
        assert store.backfill_account_ids() == 0
        assert (
            store._conn().execute("SELECT account_id FROM tokens WHERE id = 'old-3'").fetchone()[0]
            == "agent-bob"
        )

        # The old reader's explicit column list still works on the migrated DB.
        old_reader = sqlite3.connect(path)
        assert len(old_reader.execute("SELECT id, token_hash, user_id FROM tokens").fetchall()) == 3
        old_reader.close()


class TestHttpAccountIdentity:
    def test_mapping_accepts_identity_tuple(self) -> None:
        principal = _principal_from_validation(("agent-alice", "account-a"))
        assert principal.kind is PrincipalKind.USER
        assert principal.user_id == "agent-alice"
        assert principal.account_id == "account-a"
        assert _principal_from_validation(None).account_id is None

    def test_middleware_builds_principal_with_account(self, tmp_path) -> None:
        store = TokenStore(str(tmp_path / "tokens.db"))
        token = store.create_token("agent-alice", account_id="account-a")["token"]
        bus = Bus(backend=MemoryBackend())
        adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=store)
        adapter.attach(bus)
        try:
            middleware = adapter._app._before_request_handlers[0]
            request = SimpleNamespace(
                method="GET",
                path="/v1/channels",
                headers={"authorization": f"Bearer {token}"},
                state=SimpleNamespace(session_id=None),
            )
            assert asyncio.run(middleware(request)) is None
            assert request.state.principal.user_id == "agent-alice"
            assert request.state.principal.account_id == "account-a"
        finally:
            bus.close()


class TestOldBinaryCompatibility:
    @staticmethod
    def _old_store_class():
        import importlib.util
        from pathlib import Path

        fixture = Path(__file__).parent / "fixtures" / "token_store_pre_account.py"
        spec = importlib.util.spec_from_file_location("token_store_pre_account", fixture)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.TokenStore

    def test_old_binary_reads_and_writes_migrated_database(self, tmp_path) -> None:
        old_store = self._old_store_class()(str(tmp_path / "shared.db"))
        old_token = old_store.create_token("agent-alice", "old")["token"]

        store = TokenStore(str(tmp_path / "shared.db"))
        assert store.backfill_account_ids() == 0
        assert store.validate_identity(old_token) == ("agent-alice", "agent-alice")

        # The old reader still works on rows written by the new one.
        new_entry = store.create_token("agent-bob", account_id="account-b")
        assert old_store.validate(new_entry["token"]) == "agent-bob"
        assert all("account_id" not in row for row in old_store.list_tokens())

        # An old writer that survived the startup backfill inserts a NULL
        # account_id row; every current reader resolves it to the user id.
        post_backfill = old_store.create_token("agent-carol", "old-after-backfill")
        token_id = post_backfill["id"]
        raw = (
            store._conn()
            .execute("SELECT account_id FROM tokens WHERE id = ?", (token_id,))
            .fetchone()
        )
        assert raw[0] is None
        assert store.validate_identity(post_backfill["token"]) == ("agent-carol", "agent-carol")

        rotated = store.rotate_token(token_id)
        assert rotated is not None
        entries = (
            store.list_tokens(),
            store.list_user_tokens("agent-carol"),
            [rotated],
        )
        for group in entries:
            entry = next(entry for entry in group if entry["id"] == token_id)
            assert entry["account_id"] == "agent-carol"

        assert old_store.validate(rotated["token"]) == "agent-carol"
        assert store.backfill_account_ids() == 1
        assert store.backfill_account_ids() == 0


class TestConcurrentColumnMigration:
    def test_duplicate_column_race_is_treated_as_migrated(self) -> None:
        class RacingConnection:
            def __init__(self) -> None:
                self.alter_attempts = 0

            def execute(self, sql: str, *_args: object):
                if "PRAGMA table_info" in sql:
                    cols = [(0, "account_id")] if self.alter_attempts else []
                    return SimpleNamespace(fetchall=lambda: cols)
                if "ALTER TABLE" in sql:
                    self.alter_attempts += 1
                    raise sqlite3.OperationalError("duplicate column name: account_id")
                raise AssertionError(sql)

            def commit(self) -> None:
                return None

        conn = RacingConnection()
        TokenStore._ensure_account_id_column(cast(sqlite3.Connection, conn))
        assert conn.alter_attempts == 1

    def test_other_alter_errors_propagate(self) -> None:
        class BrokenConnection:
            def execute(self, sql: str, *_args: object):
                if "PRAGMA table_info" in sql:
                    return SimpleNamespace(fetchall=lambda: [])
                raise sqlite3.OperationalError("database is locked")

        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            TokenStore._ensure_account_id_column(cast(sqlite3.Connection, BrokenConnection()))
