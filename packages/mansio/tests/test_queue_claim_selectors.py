"""Queue claim selectors (``message_id``, ``assignee``) and ``acked_at``.

The default claim stays oldest-first; the selectors only narrow which message
is eligible, and the unclaimed-or-lease-expired rule still applies.
"""

from __future__ import annotations

import pytest
from mansio.backends import MaildirBackend, MemoryBackend, SQLiteBackend
from mansio.bus import Bus


def _task(assignee: str, **extra) -> dict:
    return {
        "kind": "task",
        "project": "mansio",
        "task": f"t-{assignee}",
        "assignee": assignee,
        "schema_version": 1,
        **extra,
    }


@pytest.fixture(params=["memory", "sqlite", "maildir"])
def bus(request, tmp_path):
    if request.param == "memory":
        b = Bus(backend=MemoryBackend())
    elif request.param == "sqlite":
        b = Bus(backend=SQLiteBackend(tmp_path / "test.db"))
    else:
        b = Bus(backend=MaildirBackend(tmp_path / "maildir"))
    yield b
    b.close()


class TestClaimByMessageId:
    def test_claims_only_the_named_message(self, bus):
        bus.publish("jobs", "admin", "task", "first", queue=True)
        second = bus.publish("jobs", "admin", "task", "second", queue=True)

        result = bus.queue_claim("jobs", "worker", message_id=second)

        assert result is not None
        assert result.message.id == second
        assert result.message.payload == "second"

    def test_skipped_older_message_stays_claimable(self, bus):
        first = bus.publish("jobs", "admin", "task", "first", queue=True)
        second = bus.publish("jobs", "admin", "task", "second", queue=True)
        bus.queue_claim("jobs", "worker", message_id=second)

        default = bus.queue_claim("jobs", "other")

        assert default is not None
        assert default.message.id == first

    def test_default_claim_is_unchanged_without_selectors(self, bus):
        first = bus.publish("jobs", "admin", "task", "first", queue=True)
        bus.publish("jobs", "admin", "task", "second", queue=True)

        result = bus.queue_claim("jobs", "worker")

        assert result is not None
        assert result.message.id == first

    def test_message_in_another_channel_is_not_claimed(self, bus):
        other = bus.publish("other-lane", "admin", "task", "elsewhere", queue=True)
        bus.publish("jobs", "admin", "task", "here", queue=True)

        assert bus.queue_claim("jobs", "worker", message_id=other) is None
        # The message in the other channel is untouched.
        assert bus.queue_status(other)["status"] == "unclaimed"

    def test_unknown_message_id_returns_none(self, bus):
        bus.publish("jobs", "admin", "task", "here", queue=True)
        assert bus.queue_claim("jobs", "worker", message_id="no-such-id") is None

    def test_already_claimed_message_is_not_claimed_again(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        assert bus.queue_claim("jobs", "worker-1", message_id=msg_id) is not None

        assert bus.queue_claim("jobs", "worker-2", message_id=msg_id) is None
        assert bus.queue_status(msg_id)["claimed_by"] == "worker-1"

    def test_completed_message_is_not_claimed_again(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        bus.queue_claim("jobs", "worker-1", message_id=msg_id)
        bus.queue_ack(msg_id, "worker-1")

        assert bus.queue_claim("jobs", "worker-2", message_id=msg_id) is None

    def test_expired_lease_can_be_reclaimed_by_id(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        bus.queue_claim("jobs", "worker-1", lease_seconds=0, message_id=msg_id)

        again = bus.queue_claim("jobs", "worker-2", message_id=msg_id)

        assert again is not None
        assert again.claimed_by == "worker-2"
        assert bus.queue_ack(msg_id, "worker-1") is None

    def test_regular_message_is_not_claimable_by_id(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "not a queue row")
        assert bus.queue_claim("jobs", "worker", message_id=msg_id) is None


class TestClaimByAssignee:
    def _publish_pair(self, bus):
        a = bus.publish("tasks", "admin", "task", "for-a", metadata=_task("a"), queue=True)
        b = bus.publish("tasks", "admin", "task", "for-b", metadata=_task("b"), queue=True)
        return a, b

    def test_claiming_as_b_never_returns_as_row(self, bus):
        a, b = self._publish_pair(bus)

        result = bus.queue_claim("tasks", "b", assignee="b")

        assert result is not None
        assert result.message.id == b
        # B asking again finds nothing; A's row is still unclaimed.
        assert bus.queue_claim("tasks", "b", assignee="b") is None
        assert bus.queue_status(a)["status"] == "unclaimed"

    def test_oldest_first_within_the_assignee_filter(self, bus):
        bus.publish("tasks", "admin", "task", "a-1", metadata=_task("a"), queue=True)
        b_first = bus.publish("tasks", "admin", "task", "b-1", metadata=_task("b"), queue=True)
        b_second = bus.publish("tasks", "admin", "task", "b-2", metadata=_task("b"), queue=True)

        first = bus.queue_claim("tasks", "b", assignee="b")
        second = bus.queue_claim("tasks", "b", assignee="b")

        assert first is not None
        assert second is not None
        assert [first.message.id, second.message.id] == [b_first, b_second]

    def test_only_kind_task_rows_match(self, bus):
        bus.publish(
            "tasks",
            "admin",
            "task",
            "status row",
            metadata=_task("b", kind="status"),
            queue=True,
        )
        assert bus.queue_claim("tasks", "b", assignee="b") is None

    def test_rows_without_metadata_never_match(self, bus):
        bus.publish("tasks", "admin", "task", "bare", queue=True)
        assert bus.queue_claim("tasks", "b", assignee="b") is None

    def test_no_match_returns_none_instead_of_falling_back(self, bus):
        self._publish_pair(bus)
        assert bus.queue_claim("tasks", "c", assignee="c") is None

    def test_default_claim_still_takes_the_oldest_row(self, bus):
        a, _ = self._publish_pair(bus)
        result = bus.queue_claim("tasks", "anyone")
        assert result is not None
        assert result.message.id == a

    def test_message_id_and_assignee_must_both_match(self, bus):
        a, b = self._publish_pair(bus)

        assert bus.queue_claim("tasks", "b", message_id=a, assignee="b") is None
        result = bus.queue_claim("tasks", "b", message_id=b, assignee="b")
        assert result is not None
        assert result.message.id == b


class TestBlankSelectorMatchesNothing:
    def test_blank_selectors_never_fall_back_to_the_default_claim(self, bus):
        bus.publish("tasks", "admin", "task", "for-a", metadata=_task("a"), queue=True)

        assert bus.queue_claim("tasks", "b", assignee="") is None
        assert bus.queue_claim("tasks", "b", message_id="") is None


class TestAckedAt:
    def test_ack_records_acked_at(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        bus.queue_claim("jobs", "worker")

        acked = bus.queue_ack(msg_id, "worker")

        assert acked is not None
        assert acked.acked_at is not None
        assert acked.acked_at >= acked.claimed_at

    def test_status_exposes_acked_at(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        assert bus.queue_status(msg_id)["acked_at"] is None

        claim = bus.queue_claim("jobs", "worker")
        assert claim is not None
        assert claim.acked_at is None
        assert bus.queue_status(msg_id)["acked_at"] is None

        acked = bus.queue_ack(msg_id, "worker")
        assert bus.queue_status(msg_id)["acked_at"] == acked.acked_at

    def test_failed_ack_does_not_set_acked_at(self, bus):
        msg_id = bus.publish("jobs", "admin", "task", "work", queue=True)
        bus.queue_claim("jobs", "worker")

        assert bus.queue_ack(msg_id, "intruder") is None
        assert bus.queue_status(msg_id)["acked_at"] is None


def test_sqlite_migration_leaves_an_old_completed_row_null(tmp_path):
    import sqlite3

    db = tmp_path / "old-completed.db"
    old = Bus(backend=SQLiteBackend(db))
    msg_id = old.publish("jobs", "admin", "task", "done long ago", queue=True)
    old.queue_claim("jobs", "worker")
    assert old.queue_ack(msg_id, "worker") is not None
    old.close()
    # Rewind to the pre-acked_at schema: a completed row with no ack time.
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE messages DROP COLUMN acked_at")
    conn.commit()
    conn.close()

    migrated = Bus(backend=SQLiteBackend(db))
    try:
        status = migrated.queue_status(msg_id)
        assert status is not None
        assert status["status"] == "completed"
        assert status["acked_at"] is None
        # The row stays completed and unclaimable; migration did not invent a time.
        assert migrated.queue_claim("jobs", "other", message_id=msg_id) is None
        after = migrated.queue_status(msg_id)
        assert after is not None
        assert after["acked_at"] is None
    finally:
        migrated.close()
    raw = sqlite3.connect(db)
    try:
        assert raw.execute("SELECT acked_at FROM messages WHERE id = ?", (msg_id,)).fetchone() == (
            None,
        )
    finally:
        raw.close()


def test_sqlite_migrates_a_database_without_acked_at(tmp_path):
    import sqlite3

    db = tmp_path / "old.db"
    backend = SQLiteBackend(db)
    backend.close()
    conn = sqlite3.connect(db)
    conn.execute("ALTER TABLE messages DROP COLUMN acked_at")
    conn.commit()
    conn.close()

    reopened = Bus(backend=SQLiteBackend(db))
    try:
        msg_id = reopened.publish("jobs", "admin", "task", "work", queue=True)
        reopened.queue_claim("jobs", "worker")
        assert reopened.queue_ack(msg_id, "worker").acked_at is not None
    finally:
        reopened.close()
