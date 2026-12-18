"""SubscriptionStore conformance: Memory and SQLite behave the same."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from mansio.backend_ports import SubscriptionStore
from mansio.backends import MemoryBackend
from mansio.backends.maildir import MaildirBackend
from mansio.backends.sqlite import SQLiteBackend, _has_table
from mansio.bus import Bus
from mansio_core.types import ChannelMeta, Subscription

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"


@pytest.fixture(params=("memory", "sqlite"))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[SubscriptionStore]:
    backend: MemoryBackend | SQLiteBackend
    if request.param == "memory":
        backend = MemoryBackend()
    else:
        backend = SQLiteBackend(str(tmp_path / "subscriptions.db"))
    try:
        yield backend
    finally:
        backend.close()


class TestSubscriptionStoreConformance:
    def test_memory_and_sqlite_advertise_the_capability(self, store: SubscriptionStore) -> None:
        assert isinstance(store, SubscriptionStore)

    def test_create_is_idempotent_for_the_same_identity(self, store: SubscriptionStore) -> None:
        first = store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        again = store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        assert first.id == again.id

    def test_filter_order_is_canonical(self, store: SubscriptionStore) -> None:
        first = store.create_or_get_subscription(
            "alice", "s1", "general", "pull", {"beta": 2, "alpha": 1}
        )
        again = store.create_or_get_subscription(
            "alice", "s1", "general", "pull", {"alpha": 1, "beta": 2}
        )
        assert first.id == again.id
        assert first.filter == {"alpha": 1, "beta": 2}

    def test_source_rows_are_owned_and_isolated(self, store: SubscriptionStore) -> None:
        sub = store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        assert store.get_subscription(sub.id, "alice") == sub
        assert store.get_subscription(sub.id, "bob") is None
        assert store.advance_subscription(sub.id, "bob", A1) is None
        assert store.delete_subscription(sub.id, "bob") is False

    def test_advance_only_moves_forward(self, store: SubscriptionStore) -> None:
        sub = store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        advanced = store.advance_subscription(sub.id, "alice", A3)
        assert advanced is not None
        assert advanced.cursor == A3
        assert advanced.updated_at

        backward = store.advance_subscription(sub.id, "alice", A1)
        assert backward is not None
        assert backward.cursor == A3

        forward = store.advance_subscription(sub.id, "alice", A2)
        assert forward is not None
        assert forward.cursor == A3

    def test_list_filters_by_session_and_none_lists_all(self, store: SubscriptionStore) -> None:
        store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        store.create_or_get_subscription("alice", "s2", "dev", "stream", None)
        store.create_or_get_subscription("alice", "", "ops", "pull", None)
        store.create_or_get_subscription("bob", "s1", "general", "pull", None)

        assert {sub.stream for sub in store.list_subscriptions("alice")} == {
            "general",
            "dev",
            "ops",
        }
        assert [sub.stream for sub in store.list_subscriptions("alice", "s1")] == ["general"]
        assert [sub.stream for sub in store.list_subscriptions("alice", "")] == ["ops"]

    def test_sessions_are_nonempty_and_sorted(self, store: SubscriptionStore) -> None:
        store.create_or_get_subscription("alice", "s2", "general", "pull", None)
        store.create_or_get_subscription("alice", "s1", "dev", "pull", None)
        store.create_or_get_subscription("alice", "", "ops", "pull", None)
        assert store.subscription_sessions("alice") == ["s1", "s2"]

    def test_counts_group_by_stream_across_owners(self, store: SubscriptionStore) -> None:
        assert store.subscription_counts_by_stream() == {}
        store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        store.create_or_get_subscription("alice", "s1", "general", "pull", {"kind": "task"})
        store.create_or_get_subscription("alice", "s2", "general", "stream", None)
        store.create_or_get_subscription("bob", "", "general", "pull", None)
        store.create_or_get_subscription("bob", "s1", "dev", "pull", None)
        assert store.subscription_counts_by_stream() == {"general": 4, "dev": 1}

        store.delete_subscriptions("alice", "s1")
        assert store.subscription_counts_by_stream() == {"general": 2, "dev": 1}

        dev = store.create_or_get_subscription("bob", "s1", "dev", "pull", None)
        assert store.delete_subscription(dev.id, "bob") is True
        assert store.subscription_counts_by_stream() == {"general": 2}

    def test_delete_targets_one_row_set(self, store: SubscriptionStore) -> None:
        store.create_or_get_subscription("alice", "s1", "general", "pull", None)
        store.create_or_get_subscription("alice", "s1", "dev", "pull", None)
        store.create_or_get_subscription("alice", "s2", "general", "pull", None)
        store.create_or_get_subscription("bob", "s1", "general", "pull", None)

        assert store.delete_subscriptions("alice", "s1") == 2
        assert store.list_subscriptions("alice", "s1") == []
        assert len(store.list_subscriptions("alice", "s2")) == 1
        assert len(store.list_subscriptions("bob")) == 1

        assert store.delete_subscriptions("alice") == 1
        assert store.list_subscriptions("alice") == []
        assert store.delete_subscriptions("alice") == 0

    def test_unknown_mode_is_rejected(self, store: SubscriptionStore) -> None:
        with pytest.raises(ValueError):
            store.create_or_get_subscription("alice", "s1", "general", "bogus", None)

    def test_returned_filter_is_a_mapping(self, store: SubscriptionStore) -> None:
        sub = store.create_or_get_subscription(
            "alice", "s1", "general", "pull", {"msg_type": "chat"}
        )
        assert isinstance(sub, Subscription)
        assert sub.filter == {"msg_type": "chat"}


def test_maildir_does_not_advertise_subscription_store(tmp_path: Path) -> None:
    backend = MaildirBackend(str(tmp_path / "maildir"))
    try:
        assert not isinstance(backend, SubscriptionStore)
    finally:
        backend.close()


def test_bus_counts_fallback_subscriptions_without_subscription_store(tmp_path: Path) -> None:
    backend = MaildirBackend(str(tmp_path / "maildir"))
    bus = Bus(backend=backend)
    try:
        bus.create_or_get_subscription("alice", "s1", "general", "pull", None)
        assert bus.persisted_subscription_counts() == {"general": 1}
    finally:
        bus.close()


def test_sqlite_v5_to_v6_migration(tmp_path: Path) -> None:
    path = tmp_path / "v5.db"
    backend = SQLiteBackend(str(path))
    for name, stream_type in (
        ("general", "log"),
        ("dm:alice:bob", "log"),
        ("notebook:alice", "record"),
        ("memory:alice", "record"),
    ):
        backend.create_channel(
            ChannelMeta(
                name=name,
                owner="alice",
                visibility="public",
                created_at="2026-01-01T00:00:00+00:00",
                type=stream_type,
            )
        )
    backend.close()

    with sqlite3.connect(path) as raw:
        raw.execute("DROP TABLE subscriptions")
        raw.execute(
            "CREATE TABLE user_cursors ("
            "user_id TEXT NOT NULL, session_id TEXT NOT NULL DEFAULT '', "
            "channel TEXT NOT NULL, cursor TEXT NOT NULL, updated_at TEXT NOT NULL, "
            "PRIMARY KEY (user_id, session_id, channel))"
        )
        raw.execute(
            "CREATE TABLE channels_v5 ("
            "name TEXT PRIMARY KEY, owner TEXT NOT NULL, "
            "visibility TEXT NOT NULL DEFAULT 'public', created_at TEXT NOT NULL)"
        )
        raw.execute(
            "INSERT INTO channels_v5 (name, owner, visibility, created_at) "
            "SELECT name, owner, visibility, created_at FROM channels"
        )
        raw.execute("DROP TABLE channels")
        raw.execute("ALTER TABLE channels_v5 RENAME TO channels")
        raw.execute("UPDATE _meta SET value = '5' WHERE key = 'schema_version'")
        raw.commit()

    reopened = SQLiteBackend(str(path))
    try:
        assert _has_table(reopened._conn, "subscriptions")
        assert not _has_table(reopened._conn, "user_cursors")
        assert reopened.get_channel("general").type == "log"
        assert reopened.get_channel("dm:alice:bob").type == "log"
        assert reopened.get_channel("notebook:alice").type == "record"
        assert reopened.get_channel("memory:alice").type == "record"
    finally:
        reopened.close()
