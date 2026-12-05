"""CursorStore capability: Memory and SQLite behave the same.

Cursors are ``channel -> message id`` maps keyed by ``(user_id, session_id)``,
merged per channel with the larger id winning (message ids are time-ordered).
Backends without a cursor table (Maildir, NATS) must not advertise the
capability, so callers keep the message-based path.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from mansio.backend_ports import CursorStore
from mansio.backends import MemoryBackend
from mansio.backends.sqlite import (
    SCHEMA_VERSION,
    SQLiteBackend,
    _get_schema_version,
    _has_table,
    _migrate_v4_to_v5,
    check_schema,
)

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        backend = MemoryBackend()
    else:
        backend = SQLiteBackend(str(tmp_path / "cursors.db"))
    yield backend
    backend.close()


class TestCapability:
    def test_memory_and_sqlite_are_cursor_stores(self, tmp_path) -> None:
        sqlite_backend = SQLiteBackend(str(tmp_path / "cap.db"))
        try:
            assert isinstance(MemoryBackend(), CursorStore)
            assert isinstance(sqlite_backend, CursorStore)
        finally:
            sqlite_backend.close()

    def test_maildir_does_not_advertise_the_capability(self, tmp_path) -> None:
        from mansio.backends.maildir import MaildirBackend

        backend = MaildirBackend(str(tmp_path / "maildir"))
        try:
            assert not isinstance(backend, CursorStore)
        finally:
            backend.close()

    def test_nats_does_not_advertise_the_capability(self) -> None:
        # Read the source instead of importing it: the NATS module needs the
        # optional nats-py package, which is not installed everywhere.
        import ast

        import mansio.backends

        source = (Path(mansio.backends.__file__).parent / "nats.py").read_text()
        (cls,) = [
            node
            for node in ast.parse(source).body
            if isinstance(node, ast.ClassDef) and node.name == "NATSBackend"
        ]
        methods = {
            n.name for n in cls.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
        }
        bases = {b.id for b in cls.bases if isinstance(b, ast.Name)}
        assert not methods & {"get_cursors", "put_cursors", "cursor_sessions", "delete_cursors"}
        assert "CursorStore" not in bases


class TestSessionEnumeration:
    def test_cursor_sessions_lists_only_nonempty_rows(self, store) -> None:
        assert store.cursor_sessions("alice") == []

        store.put_cursors("alice", "", {"general": A1})
        store.put_cursors("alice", "s2", {"general": A2})
        store.put_cursors("alice", "s1", {"dev": A1})
        store.put_cursors("bob", "s3", {"general": A1})

        assert store.cursor_sessions("alice") == ["s1", "s2"]
        assert store.cursor_sessions("ghost") == []

        store.delete_cursors("alice", "s1")
        assert store.cursor_sessions("alice") == ["s2"]


class TestMerge:
    def test_empty_store_reads_empty(self, store) -> None:
        assert store.get_cursors("alice", "s1") == {}

    def test_put_returns_the_merged_map_and_get_matches(self, store) -> None:
        merged = store.put_cursors("alice", "s1", {"general": A1, "dev": A2})
        assert merged == {"general": A1, "dev": A2}
        assert store.get_cursors("alice", "s1") == merged

    def test_larger_id_wins_per_channel(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A2, "dev": A1})
        merged = store.put_cursors("alice", "s1", {"general": A1, "dev": A3, "ops": A1})
        # general keeps the larger stored id, dev advances, ops is new.
        assert merged == {"general": A2, "dev": A3, "ops": A1}

    def test_smaller_id_never_lowers_a_cursor(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A3})
        assert store.put_cursors("alice", "s1", {"general": A1}) == {"general": A3}
        assert store.get_cursors("alice", "s1") == {"general": A3}

    def test_put_keeps_channels_it_does_not_mention(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A1, "dev": A2})
        assert store.put_cursors("alice", "s1", {"general": A3}) == {"general": A3, "dev": A2}

    def test_put_is_idempotent(self, store) -> None:
        first = store.put_cursors("alice", "s1", {"general": A2})
        second = store.put_cursors("alice", "s1", {"general": A2})
        assert first == second == {"general": A2}

    def test_empty_put_writes_nothing_and_returns_the_stored_map(self, store) -> None:
        assert store.put_cursors("alice", "s1", {}) == {}
        store.put_cursors("alice", "s1", {"general": A1})
        assert store.put_cursors("alice", "s1", {}) == {"general": A1}
        assert store.get_cursors("bob", "s1") == {}


class TestIsolation:
    def test_sessions_are_independent_rows(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A1})
        store.put_cursors("alice", "s2", {"general": A3})
        assert store.get_cursors("alice", "s1") == {"general": A1}
        assert store.get_cursors("alice", "s2") == {"general": A3}

    def test_empty_session_is_the_user_level_row(self, store) -> None:
        store.put_cursors("alice", "", {"general": A2})
        store.put_cursors("alice", "s1", {"dev": A1})
        assert store.get_cursors("alice") == {"general": A2}
        assert store.get_cursors("alice", "") == {"general": A2}
        # A session read never falls back to the user-level row.
        assert store.get_cursors("alice", "s1") == {"dev": A1}
        assert store.get_cursors("alice", "s9") == {}

    def test_users_are_independent(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A3})
        assert store.get_cursors("bob", "s1") == {}
        store.put_cursors("bob", "s1", {"general": A1})
        assert store.get_cursors("alice", "s1") == {"general": A3}
        assert store.get_cursors("bob", "s1") == {"general": A1}


class TestDelete:
    def test_delete_one_session(self, store) -> None:
        store.put_cursors("alice", "s1", {"general": A1, "dev": A2})
        store.put_cursors("alice", "s2", {"general": A1})
        assert store.delete_cursors("alice", "s1") == 2
        assert store.get_cursors("alice", "s1") == {}
        assert store.get_cursors("alice", "s2") == {"general": A1}

    def test_delete_user_level_row_only(self, store) -> None:
        store.put_cursors("alice", "", {"general": A1})
        store.put_cursors("alice", "s1", {"general": A1})
        assert store.delete_cursors("alice", "") == 1
        assert store.get_cursors("alice", "s1") == {"general": A1}

    def test_delete_every_session_of_one_user(self, store) -> None:
        store.put_cursors("alice", "", {"general": A1})
        store.put_cursors("alice", "s1", {"general": A1, "dev": A2})
        store.put_cursors("bob", "s1", {"general": A1})
        assert store.delete_cursors("alice") == 3
        assert store.get_cursors("alice", "s1") == {}
        assert store.get_cursors("bob", "s1") == {"general": A1}

    def test_delete_nothing_returns_zero(self, store) -> None:
        assert store.delete_cursors("ghost") == 0
        assert store.delete_cursors("ghost", "s1") == 0


class TestConcurrency:
    def test_concurrent_writers_never_lose_an_advance(self, store) -> None:
        ids = [f"01a2-{n:04d}" for n in range(1, 41)]
        errors: list[BaseException] = []

        def writer(offset: int) -> None:
            try:
                for n in range(offset, len(ids), 4):
                    store.put_cursors("alice", "s1", {"general": ids[n], f"c{offset}": ids[n]})
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert not errors
        merged = store.get_cursors("alice", "s1")
        assert merged["general"] == ids[-1]
        for offset in range(4):
            assert merged[f"c{offset}"] == max(ids[offset::4])

    def test_two_sqlite_connections_on_one_file_never_lose_an_advance(self, tmp_path: Path) -> None:
        path = str(tmp_path / "shared.db")
        first, second = SQLiteBackend(path), SQLiteBackend(path)
        ids = [f"01a2-{n:04d}" for n in range(1, 41)]
        errors: list[BaseException] = []

        def writer(backend: SQLiteBackend, chunk: list[str]) -> None:
            try:
                for cursor in chunk:
                    backend.put_cursors("alice", "s1", {"general": cursor})
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        # Interleave so each connection writes both older and newer ids.
        threads = [
            threading.Thread(target=writer, args=(first, ids[0::2])),
            threading.Thread(target=writer, args=(second, ids[1::2][::-1])),
        ]
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            assert not errors
            assert first.get_cursors("alice", "s1") == {"general": ids[-1]}
            assert second.get_cursors("alice", "s1") == {"general": ids[-1]}
        finally:
            first.close()
            second.close()


class TestSQLitePersistenceAndMigration:
    def test_cursors_survive_reopen(self, tmp_path: Path) -> None:
        path = str(tmp_path / "persist.db")
        backend = SQLiteBackend(path)
        backend.put_cursors("alice", "s1", {"general": A2})
        backend.close()
        reopened = SQLiteBackend(path)
        try:
            assert reopened.get_cursors("alice", "s1") == {"general": A2}
        finally:
            reopened.close()

    def test_fresh_database_is_current_and_has_the_table(self, tmp_path: Path) -> None:
        backend = SQLiteBackend(str(tmp_path / "fresh.db"))
        try:
            assert SCHEMA_VERSION == 5
            assert _has_table(backend._conn, "user_cursors")
            assert _get_schema_version(backend._conn) == 5
        finally:
            backend.close()

    def test_v4_file_migrates_create_only_and_keeps_data(self, tmp_path: Path) -> None:
        from mansio_core.types import Message

        path = str(tmp_path / "v4.db")
        backend = SQLiteBackend(path)
        backend.store(
            Message(
                id="01a2-0001",
                channel="general",
                sender="alice",
                msg_type="chat",
                payload="hello",
                timestamp="2026-01-01T00:00:00+00:00",
            )
        )
        backend.heartbeat("alice", {"display_name": "Alice"}, session_id="s1")
        backend.close()

        # Turn the file into a v4 database: no cursor table, version 4.
        raw = sqlite3.connect(path)
        raw.execute("DROP TABLE user_cursors")
        raw.execute("UPDATE _meta SET value = '4' WHERE key = 'schema_version'")
        raw.commit()
        raw.close()

        migrated = SQLiteBackend(path)
        try:
            assert _get_schema_version(migrated._conn) == 5
            assert _has_table(migrated._conn, "user_cursors")
            assert migrated._conn.execute("SELECT count(*) FROM user_cursors").fetchone()[0] == 0
            assert [m.payload for m in migrated.query("general")] == ["hello"]
            status = migrated.user_status("alice", session_id="s1")
            assert status is not None
            assert status.metadata == {"display_name": "Alice"}
            assert migrated.put_cursors("alice", "s1", {"general": A1}) == {"general": A1}
        finally:
            migrated.close()

    def test_check_schema_migrates_a_bare_v4_connection(self) -> None:
        conn = sqlite3.connect(":memory:")
        conn.executescript(
            "CREATE TABLE messages (id TEXT PRIMARY KEY);"
            "CREATE TABLE _meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
            "INSERT INTO _meta VALUES ('schema_version', '4');"
        )
        assert check_schema(conn, ":memory:") == "migrated"
        assert _has_table(conn, "user_cursors")
        assert _get_schema_version(conn) == SCHEMA_VERSION

    def test_migration_is_idempotent_and_never_touches_rows(self) -> None:
        conn = sqlite3.connect(":memory:")
        _migrate_v4_to_v5(conn)
        conn.execute("INSERT INTO user_cursors VALUES ('alice', 's1', 'general', ?, 't')", (A1,))
        _migrate_v4_to_v5(conn)
        rows = conn.execute("SELECT user_id, cursor FROM user_cursors").fetchall()
        assert rows == [("alice", A1)]
