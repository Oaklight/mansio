"""Cross-backend conformance for the optional CursorStore capability.

MemoryBackend and SQLiteBackend must expose identical cursor semantics:
rows are keyed by ``(user_id, session_id, channel)``, writes merge per
channel without rolling back, deletes target one exact row set, and the
user-level empty session is distinct from every named session. Maildir
does not implement the capability. SQLite's v4 -> v5 migration creates
the cursor table only, so a second run changes nothing.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from mansio.backend_ports import CursorStore
from mansio.backends import MemoryBackend
from mansio.backends.maildir import MaildirBackend
from mansio.backends.sqlite import (
    SCHEMA_VERSION,
    SQLiteBackend,
    _get_schema_version,
    _has_table,
    _migrate_v4_to_v5,
)
from mansio_core.types import Message

A1 = "01a2-0001"
A2 = "01a2-0002"
A3 = "01a2-0003"


@pytest.fixture(autouse=True)
def _clear_mansio_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep ambient Mansio settings out of these backend tests."""
    for name in tuple(os.environ):
        if name.startswith("MANSIO_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture(params=("memory", "sqlite"))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[CursorStore]:
    """Yield each backend that advertises CursorStore."""
    backend: MemoryBackend | SQLiteBackend
    if request.param == "memory":
        backend = MemoryBackend()
    else:
        backend = SQLiteBackend(str(tmp_path / "cursor-conformance.db"))
    try:
        yield backend
    finally:
        backend.close()


class TestCursorStoreConformance:
    def test_memory_and_sqlite_advertise_the_capability(self, store: CursorStore) -> None:
        assert isinstance(store, CursorStore)

    def test_rows_are_isolated_by_user_session_and_channel(self, store: CursorStore) -> None:
        store.put_cursors("alice", "s1", {"general": A1, "dev": A2})
        store.put_cursors("alice", "s2", {"general": A3})
        store.put_cursors("bob", "s1", {"general": A2})

        assert store.get_cursors("alice", "s1") == {"general": A1, "dev": A2}
        assert store.get_cursors("alice", "s2") == {"general": A3}
        assert store.get_cursors("bob", "s1") == {"general": A2}

        # Updating one channel must leave its sibling in the same row alone.
        store.put_cursors("alice", "s1", {"general": A3})
        assert store.get_cursors("alice", "s1") == {"general": A3, "dev": A2}

    def test_max_merge_never_rolls_back(self, store: CursorStore) -> None:
        store.put_cursors("alice", "s1", {"general": A2, "dev": A1})

        merged = store.put_cursors("alice", "s1", {"general": A1, "dev": A3, "ops": A1})
        assert merged == {"general": A2, "dev": A3, "ops": A1}
        assert store.get_cursors("alice", "s1") == merged

        assert store.put_cursors("alice", "s1", {"general": A1}) == {
            "general": A2,
            "dev": A3,
            "ops": A1,
        }
        assert store.get_cursors("alice", "s1") == {
            "general": A2,
            "dev": A3,
            "ops": A1,
        }

    def test_delete_removes_exactly_the_requested_row_set(self, store: CursorStore) -> None:
        store.put_cursors("alice", "s1", {"general": A1})
        store.put_cursors("alice", "s2", {"general": A2})
        store.put_cursors("bob", "s1", {"general": A3})

        assert store.delete_cursors("alice", "s1") == 1
        assert store.get_cursors("alice", "s1") == {}
        assert store.get_cursors("alice", "s2") == {"general": A2}
        assert store.get_cursors("bob", "s1") == {"general": A3}
        assert store.delete_cursors("alice", "s1") == 0

    def test_empty_session_is_independent_of_named_sessions(self, store: CursorStore) -> None:
        store.put_cursors("alice", "", {"general": A1})
        store.put_cursors("alice", "s1", {"general": A2})

        assert store.get_cursors("alice") == {"general": A1}
        assert store.get_cursors("alice", "") == {"general": A1}
        assert store.get_cursors("alice", "s1") == {"general": A2}

        assert store.delete_cursors("alice", "s1") == 1
        assert store.get_cursors("alice", "") == {"general": A1}
        store.put_cursors("alice", "s1", {"general": A2})

        assert store.delete_cursors("alice", "") == 1
        assert store.get_cursors("alice", "s1") == {"general": A2}


def test_maildir_does_not_advertise_cursor_store(tmp_path: Path) -> None:
    backend = MaildirBackend(str(tmp_path / "maildir"))
    try:
        assert not isinstance(backend, CursorStore)
    finally:
        backend.close()


class TestSQLiteV4ToV5Migration:
    def test_migration_is_create_only_and_idempotent(self, tmp_path: Path) -> None:
        path = tmp_path / "v4.db"
        backend = SQLiteBackend(str(path))
        backend.store(
            Message(
                id=A1,
                channel="general",
                sender="alice",
                msg_type="chat",
                payload="hello",
                timestamp="2026-01-01T00:00:00+00:00",
            )
        )
        backend.heartbeat("alice", {"display_name": "Alice"}, session_id="s1")
        backend.close()

        # Downgrade the file to a v4 shape: no cursor table, version 4.
        with sqlite3.connect(path) as raw:
            raw.execute("DROP TABLE user_cursors")
            raw.execute("UPDATE _meta SET value = '4' WHERE key = 'schema_version'")
            raw.commit()

        migrated = SQLiteBackend(str(path))
        try:
            assert _get_schema_version(migrated._conn) == SCHEMA_VERSION
            assert _has_table(migrated._conn, "user_cursors")
            assert migrated._conn.execute("SELECT count(*) FROM user_cursors").fetchone()[0] == 0

            # Seed a cursor row, then rerun the migration and verify that
            # both the table definition and the row are untouched.
            migrated.put_cursors("alice", "s1", {"general": A2})
            table_sql = migrated._conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'user_cursors'"
            ).fetchone()[0]
            before = migrated._conn.execute(
                "SELECT user_id, session_id, channel, cursor FROM user_cursors"
            ).fetchall()

            _migrate_v4_to_v5(migrated._conn)

            after_table_sql = migrated._conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'user_cursors'"
            ).fetchone()[0]
            after = migrated._conn.execute(
                "SELECT user_id, session_id, channel, cursor FROM user_cursors"
            ).fetchall()

            assert after_table_sql == table_sql
            assert after == before
            assert _get_schema_version(migrated._conn) == SCHEMA_VERSION
            assert [message.payload for message in migrated.query("general")] == ["hello"]
            presence = migrated.user_status("alice", session_id="s1")
            assert presence is not None
            assert presence.metadata == {"display_name": "Alice"}
        finally:
            migrated.close()
