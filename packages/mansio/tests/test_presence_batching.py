"""SQLite presence batching: coalescing, read-your-write, durability, failure retry."""

from __future__ import annotations

import sqlite3
import time

import pytest
from mansio.backends import SQLiteBackend
from mansio.backends.sqlite import (
    DEFAULT_PRESENCE_FLUSH_INTERVAL,
    PRESENCE_FLUSH_ENV,
    _presence_interval,
)

LONG = 3600.0  # never flushes on its own during a test


@pytest.fixture()
def db(tmp_path):
    return str(tmp_path / "presence.db")


@pytest.fixture()
def backend(db):
    backend = SQLiteBackend(db, presence_flush_interval=LONG)
    yield backend
    backend.close()


def _rows(path: str) -> list[tuple]:
    with sqlite3.connect(path) as conn:
        return conn.execute(
            "SELECT user_id, session_id, last_seen, metadata FROM user_presence "
            "ORDER BY user_id, session_id"
        ).fetchall()


class TestInterval:
    def test_default_and_env_and_argument(self, monkeypatch):
        monkeypatch.delenv(PRESENCE_FLUSH_ENV, raising=False)
        assert _presence_interval(None) == DEFAULT_PRESENCE_FLUSH_INTERVAL == 1.0
        monkeypatch.setenv(PRESENCE_FLUSH_ENV, "0.25")
        assert _presence_interval(None) == 0.25
        assert _presence_interval(5.0) == 5.0  # the argument wins
        monkeypatch.setenv(PRESENCE_FLUSH_ENV, "not-a-number")
        assert _presence_interval(None) == 1.0
        assert _presence_interval(-3.0) == 0.0


class TestCoalescing:
    def test_many_heartbeats_for_one_identity_are_one_row_and_one_commit(self, backend, db):
        for i in range(100):
            backend.heartbeat("alice", {"n": i})
        assert backend.presence_flush_count == 0
        assert _rows(db) == []  # still pending
        users = backend.users()
        assert [(u.user_id, u.metadata) for u in users] == [("alice", {"n": 99})]
        assert backend.presence_flush_count == 1
        assert len(_rows(db)) == 1

    def test_a_large_fleet_is_one_transaction(self, backend, db):
        for user in range(500):
            for session in ("", "s1", "s2"):
                backend.heartbeat(f"agent-{user:04d}", {"u": user}, session_id=session)
        assert backend.presence_flush_count == 0
        assert len(backend.users()) == 1500
        assert backend.presence_flush_count == 1  # one commit for 1500 identities
        assert len(_rows(db)) == 1500

    def test_each_flush_is_one_commit_not_one_per_heartbeat(self, backend):
        for round_ in range(3):
            for user in range(50):
                backend.heartbeat(f"agent-{user:03d}", {"round": round_})
            backend.users()
        assert backend.presence_flush_count == 3

    def test_sessions_are_separate_rows(self, backend):
        backend.heartbeat("alice", {"pid": 1}, session_id="s1")
        backend.heartbeat("alice", {"pid": 2}, session_id="s2")
        backend.heartbeat("alice", {"pid": 3}, session_id="s1")  # replaces s1 only
        by_session = {u.session_id: u.metadata for u in backend.users()}
        assert by_session == {"s1": {"pid": 3}, "s2": {"pid": 2}}


class TestReadYourWrite:
    def test_users_and_user_status_see_a_pending_heartbeat(self, backend):
        backend.heartbeat("alice", {"role": "w"})
        status = backend.user_status("alice")
        assert status is not None and status.metadata == {"role": "w"}
        backend.heartbeat("bob", None)
        assert {u.user_id for u in backend.users()} == {"alice", "bob"}

    def test_user_status_with_session_scope_flushes_too(self, backend):
        backend.heartbeat("alice", {"pid": 7}, session_id="s1")
        status = backend.user_status("alice", session_id="s1")
        assert status is not None and status.metadata == {"pid": 7}

    def test_last_seen_is_the_heartbeat_time_not_the_flush_time(self, backend):
        backend.heartbeat("alice", None)
        time.sleep(0.05)
        flushed_at = time.time()
        status = backend.user_status("alice")
        assert status is not None
        from datetime import datetime

        seen = datetime.fromisoformat(status.last_seen).timestamp()
        assert flushed_at - seen >= 0.04

    def test_delete_presence_removes_pending_rows_too(self, backend, db):
        backend.heartbeat("alice", {"a": 1})
        backend.heartbeat("bob", {"b": 1})
        assert backend.delete_presence("alice") == 1
        assert [u.user_id for u in backend.users()] == ["bob"]
        assert [r[0] for r in _rows(db)] == ["bob"]

    def test_status_offline_after_the_timeout_is_unchanged(self, backend):
        backend.heartbeat("alice", None)
        assert backend.user_status("alice", timeout_seconds=120).status == "online"
        time.sleep(1.1)
        assert backend.user_status("alice", timeout_seconds=1).status == "offline"


class TestMetadataSemantics:
    def test_auto_fields_round_trip(self, backend):
        meta = {
            "display_name": "Alice",
            "runtime": "claude",
            "cwd": "/work",
            "pid": 4242,
            "host": "box",
            "tmux": {"pane": "%3", "socket": "default"},
        }
        backend.heartbeat("alice", meta, session_id="s1")
        assert backend.user_status("alice", session_id="s1").metadata == meta

    def test_none_clears_and_empty_dict_round_trips(self, backend):
        backend.heartbeat("alice", {"a": 1})
        backend.heartbeat("alice", None)
        assert backend.user_status("alice").metadata is None
        backend.heartbeat("alice", {})
        assert backend.user_status("alice").metadata == {}

    def test_the_latest_pending_value_wins_over_a_stored_one(self, backend):
        backend.heartbeat("alice", {"v": 1})
        backend.users()
        backend.heartbeat("alice", {"v": 2})
        backend.heartbeat("alice", None)
        assert backend.user_status("alice").metadata is None


class TestDurability:
    def test_close_flushes_and_reopening_sees_the_rows(self, db):
        backend = SQLiteBackend(db, presence_flush_interval=LONG)
        backend.heartbeat("alice", {"k": 1})
        backend.heartbeat("bob", None, session_id="s1")
        assert _rows(db) == []
        backend.close()
        assert [(r[0], r[1]) for r in _rows(db)] == [("alice", ""), ("bob", "s1")]
        reopened = SQLiteBackend(db, presence_flush_interval=LONG)
        try:
            assert {u.user_id for u in reopened.users()} == {"alice", "bob"}
        finally:
            reopened.close()

    def test_the_timer_flushes_without_any_read(self, db):
        backend = SQLiteBackend(db, presence_flush_interval=0.05)
        try:
            backend.heartbeat("alice", {"k": 1})
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not _rows(db):
                time.sleep(0.02)
            assert [r[0] for r in _rows(db)] == ["alice"]  # visible to another connection
            assert backend.presence_flush_count == 1
        finally:
            backend.close()

    def test_a_burst_inside_one_interval_is_one_timer_flush(self, db):
        backend = SQLiteBackend(db, presence_flush_interval=0.2)
        try:
            for i in range(200):
                backend.heartbeat(f"agent-{i % 20:02d}", {"i": i})
            time.sleep(0.6)
            assert backend.presence_flush_count == 1
            assert len(_rows(db)) == 20
        finally:
            backend.close()

    def test_zero_interval_writes_every_heartbeat(self, db):
        backend = SQLiteBackend(db, presence_flush_interval=0)
        try:
            backend.heartbeat("alice", {"k": 1})
            assert [r[0] for r in _rows(db)] == ["alice"]
            backend.heartbeat("alice", {"k": 2})
            assert backend.presence_flush_count == 2
        finally:
            backend.close()


class TestFlushFailure:
    def test_failed_flush_keeps_the_rows_and_the_next_one_retries(self, backend, db):
        backend.heartbeat("alice", {"k": 1})
        with sqlite3.connect(db) as conn:
            conn.execute("ALTER TABLE user_presence RENAME TO user_presence_gone")
        with pytest.raises(sqlite3.Error):
            backend.users()
        with pytest.raises(sqlite3.Error):
            backend.users()  # still pending, still failing, nothing lost
        with sqlite3.connect(db) as conn:
            conn.execute("ALTER TABLE user_presence_gone RENAME TO user_presence")
        users = backend.users()
        assert [(u.user_id, u.metadata) for u in users] == [("alice", {"k": 1})]
        assert backend.presence_flush_count == 1

    def test_close_survives_a_failing_flush(self, db):
        backend = SQLiteBackend(db, presence_flush_interval=LONG)
        backend.heartbeat("alice", {"k": 1})
        with sqlite3.connect(db) as conn:
            conn.execute("ALTER TABLE user_presence RENAME TO user_presence_gone")
        backend.close()  # logs, never raises


class TestTouch:
    """Activity refreshes ``last_seen`` and keeps the announced metadata."""

    def test_touch_keeps_stored_metadata(self, backend):
        backend.heartbeat("alice", {"runtime": "claude", "pid": 7}, session_id="s1")
        backend.users()  # stored
        backend.touch_presence("alice", session_id="s1")
        status = backend.user_status("alice", session_id="s1")
        assert status is not None and status.metadata == {"runtime": "claude", "pid": 7}

    def test_touch_keeps_a_pending_heartbeats_metadata(self, backend):
        backend.heartbeat("alice", {"k": 1})
        backend.touch_presence("alice")
        backend.touch_presence("alice")
        assert backend.user_status("alice").metadata == {"k": 1}

    def test_a_heartbeat_after_a_touch_replaces_the_metadata(self, backend):
        backend.heartbeat("alice", {"k": 1})
        backend.touch_presence("alice")
        backend.heartbeat("alice", {"k": 2})
        backend.touch_presence("alice")
        assert backend.user_status("alice").metadata == {"k": 2}

    def test_touch_creates_a_row_without_metadata(self, backend):
        backend.touch_presence("newcomer", session_id="s9")
        status = backend.user_status("newcomer", session_id="s9")
        assert status is not None and status.metadata is None and status.status == "online"

    def test_touch_refreshes_last_seen(self, backend):
        backend.heartbeat("alice", {"k": 1})
        first = backend.user_status("alice").last_seen
        time.sleep(0.01)
        backend.touch_presence("alice")
        assert backend.user_status("alice").last_seen > first

    def test_touch_does_not_resurrect_cleared_metadata_or_clear_empty(self, backend):
        backend.heartbeat("alice", {})
        backend.touch_presence("alice")
        assert backend.user_status("alice").metadata == {}
        backend.heartbeat("alice", None)
        backend.touch_presence("alice")
        assert backend.user_status("alice").metadata is None

    def test_touch_is_one_batched_write(self, backend):
        for i in range(300):
            backend.touch_presence(f"agent-{i % 30:02d}", session_id="s")
        backend.users()
        assert backend.presence_flush_count == 1

    def test_memory_backend_touch_keeps_metadata(self):
        from mansio.backends import MemoryBackend

        memory = MemoryBackend()
        memory.heartbeat("alice", {"k": 1})
        memory.touch_presence("alice")
        assert memory.user_status("alice").metadata == {"k": 1}
        memory.touch_presence("bob")
        assert memory.user_status("bob").metadata is None
