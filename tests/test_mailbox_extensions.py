"""Deterministic tests for additive L1 mailbox APIs.

Covers claim_specific, release, ack_with_messages, fenced_transaction, and
OutgoingMessage. Uses an injected integer-millisecond clock; no sleeps decide
outcomes.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from mansio_v1.mailbox import (
    IdConflict,
    InvalidTransition,
    Mailbox,
    MailboxError,
    OutgoingMessage,
    RevisionConflict,
    StaleFence,
)


class Clock:
    def __init__(self, now_ms: int = 1_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


@pytest.fixture
def box_path(tmp_path: Path) -> Path:
    return tmp_path / "mailbox.db"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def box(box_path: Path, clock: Clock):
    mailbox = Mailbox(box_path, clock=clock)
    yield mailbox
    mailbox.close()


def test_claim_specific_claims_named_row_without_touching_fifo_head(
    box: Mailbox, clock: Clock
) -> None:
    box.enqueue("work", "first", message_id="m1")
    box.enqueue("work", "second", message_id="m2")
    claim = box.claim_specific("m2", "work", "w1", lease_ms=100)
    assert claim is not None
    assert (claim.message_id, claim.owner, claim.fence, claim.attempt) == (
        "m2",
        "w1",
        1,
        1,
    )
    assert (claim.revision, claim.lease_until_ms) == (2, clock.now_ms + 100)
    m1 = box.get("m1")
    assert m1 is not None
    assert (m1.status, m1.attempt, m1.fence, m1.revision) == ("pending", 0, 0, 1)
    m2 = box.get("m2")
    assert m2 is not None and m2.status == "claimed"

    # Another worker still gets the oldest pending row first.
    claim2 = box.claim("work", "w2", lease_ms=100)
    assert claim2 is not None and claim2.message_id == "m1"


def test_claim_specific_returns_none_for_wrong_recipient_or_non_pending(
    box: Mailbox,
) -> None:
    box.enqueue("work", "payload", message_id="m1")
    assert box.claim_specific("missing", "work", "w", lease_ms=100) is None
    assert box.claim_specific("m1", "other", "w", lease_ms=100) is None
    row = box.get("m1")
    assert row is not None
    assert (row.status, row.attempt, row.fence) == ("pending", 0, 0)

    claim = box.claim_specific("m1", "work", "w", lease_ms=100)
    assert claim is not None
    assert box.claim_specific("m1", "work", "w2", lease_ms=100) is None
    row = box.get("m1")
    assert row is not None
    assert (row.status, row.attempt, row.fence, row.claim_owner) == (
        "claimed",
        1,
        1,
        "w",
    )


def test_claim_specific_recovers_expired_and_respects_max_attempts(
    box_path: Path, clock: Clock
) -> None:
    with Mailbox(box_path, clock=clock, max_attempts=1) as box:
        box.enqueue("work", "payload", message_id="m1")
        first = box.claim_specific("m1", "work", "w1", lease_ms=100)
        assert first is not None
        clock.advance(100)
        # Expired at max_attempts -> recovery dead-letters, so no claim.
        assert box.claim_specific("m1", "work", "w2", lease_ms=100) is None
        row = box.get("m1")
        assert row is not None and row.status == "dead"

    clock2 = Clock(2_000)
    with Mailbox(box_path.with_name("m2.db"), clock=clock2, max_attempts=3) as box:
        box.enqueue("work", "payload", message_id="m1")
        assert box.claim_specific("m1", "work", "w1", lease_ms=100) is not None
        clock2.advance(100)
        second = box.claim_specific("m1", "work", "w2", lease_ms=100)
        assert second is not None
        assert (second.owner, second.fence, second.attempt) == ("w2", 2, 2)


def test_claim_specific_race_has_one_winner(box_path: Path) -> None:
    fixed_clock = Clock()
    with Mailbox(box_path, clock=fixed_clock) as setup:
        setup.enqueue("work", "payload", message_id="race")
    barrier = threading.Barrier(2)
    results: list[object] = []
    lock = threading.Lock()

    def worker(owner: str) -> None:
        with Mailbox(box_path, clock=fixed_clock) as mailbox:
            barrier.wait()
            claim = mailbox.claim_specific("race", "work", owner, lease_ms=1000)
            with lock:
                results.append(claim)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    with Mailbox(box_path) as check:
        row = check.get("race")
        assert row is not None
        assert (row.status, row.attempt, row.fence) == ("claimed", 1, 1)


def test_release_returns_pending_and_fences_old_receipt(
    box: Mailbox, clock: Clock
) -> None:
    box.enqueue("work", "payload", message_id="m1")
    claim = box.claim("work", "w1", lease_ms=100)
    assert claim is not None
    released = box.release(claim)
    assert (released.status, released.claim_owner, released.lease_until_ms) == (
        "pending",
        None,
        None,
    )
    assert (released.revision, released.fence, released.attempt) == (3, 2, 1)
    assert released.updated_at_ms == clock.now_ms

    with pytest.raises(StaleFence) as excinfo:
        box.ack(claim)
    assert excinfo.value.reason == "fenced"
    with pytest.raises(StaleFence):
        box.release(claim)

    second = box.claim("work", "w2", lease_ms=100)
    assert second is not None
    assert (second.owner, second.fence, second.attempt, second.revision) == (
        "w2",
        3,
        2,
        4,
    )


def test_release_rejects_expired_stale_acked_and_wrong_revision(
    box_path: Path, clock: Clock
) -> None:
    with Mailbox(box_path, clock=clock) as box:
        box.enqueue("work", "payload", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        wrong = replace(claim, revision=claim.revision + 1)
        with pytest.raises(RevisionConflict):
            box.release(wrong)

        clock.advance(100)
        with pytest.raises(StaleFence) as excinfo:
            box.release(claim)
        assert excinfo.value.reason == "lease_expired"
        row = box.get("m1")
        assert row is not None and row.status == "claimed"

        second = box.claim("work", "w2", lease_ms=100)
        assert second is not None
        with pytest.raises(StaleFence) as excinfo:
            box.release(claim)
        assert excinfo.value.reason == "fenced"
        box.ack(second)
        with pytest.raises(InvalidTransition):
            box.release(second)
        with pytest.raises(TypeError):
            box.release(object())  # type: ignore[arg-type]


def test_ack_with_messages_commits_ack_and_successors_atomically(
    box: Mailbox, clock: Clock
) -> None:
    box.enqueue("work", "trigger", message_id="m1")
    claim = box.claim("work", "w1", lease_ms=100)
    assert claim is not None
    draft = OutgoingMessage(
        recipient="work",
        body="successor",
        message_id="m2",
        sender="dispatcher",
    )
    acked = box.ack_with_messages(claim, result="done", next_messages=[draft])
    assert (acked.status, acked.result, acked.revision) == ("acked", "done", 3)
    assert acked.acked_at_ms == clock.now_ms
    successor = box.get("m2")
    assert successor is not None
    assert (
        successor.recipient,
        successor.sender,
        successor.body,
        successor.status,
        successor.revision,
        successor.attempt,
        successor.fence,
    ) == ("work", "dispatcher", "successor", "pending", 1, 0, 0)

    # Replaying the committed ACK with the same successor is idempotent.
    replay = box.ack_with_messages(claim, result="done", next_messages=[draft])
    assert replay == acked
    assert len(box.list_messages()) == 2


def test_ack_with_messages_conflict_rolls_back_ack_and_all_inserts(
    box: Mailbox,
) -> None:
    box.enqueue("work", "trigger", message_id="m1")
    box.enqueue("work", "existing", message_id="m2")
    claim = box.claim_specific("m1", "work", "w1", lease_ms=100)
    assert claim is not None
    conflicting = OutgoingMessage(
        recipient="work", body="different", message_id="m2", sender=""
    )
    with pytest.raises(IdConflict):
        box.ack_with_messages(claim, next_messages=[conflicting])
    row = box.get("m1")
    assert row is not None and row.status == "claimed"
    assert row.result is None
    existing = box.get("m2")
    assert existing is not None and existing.body == "existing"

    # First insert in the list also rolls back when a later draft conflicts.
    first = OutgoingMessage(
        recipient="work", body="ok", message_id="m3", sender=""
    )
    second_conflict = OutgoingMessage(
        recipient="work", body="bad", message_id="m2", sender=""
    )
    with pytest.raises(IdConflict):
        box.ack_with_messages(claim, next_messages=[first, second_conflict])
    assert box.get("m3") is None
    row = box.get("m1")
    assert row is not None and row.status == "claimed"


def test_ack_with_messages_rejects_stale_lease_and_invalid_drafts(
    box_path: Path, clock: Clock
) -> None:
    with Mailbox(box_path, clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        draft = OutgoingMessage(
            recipient="work", body="next", message_id="m2", sender=""
        )
        with pytest.raises(IdConflict):
            box.ack_with_messages(
                claim,
                next_messages=[
                    OutgoingMessage(
                        recipient="work", body="self", message_id="m1", sender=""
                    )
                ],
            )
        with pytest.raises(TypeError):
            box.ack_with_messages(claim, next_messages=[object()])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            box.ack_with_messages(
                claim,
                next_messages=[
                    OutgoingMessage(recipient="", body="x", message_id="m2")
                ],
            )

        clock.advance(100)
        with pytest.raises(StaleFence) as excinfo:
            box.ack_with_messages(claim, next_messages=[draft])
        assert excinfo.value.reason == "lease_expired"
        assert box.get("m2") is None
        row = box.get("m1")
        assert row is not None and row.status == "claimed"

        second = box.claim("work", "w2", lease_ms=100)
        assert second is not None
        with pytest.raises(StaleFence) as excinfo:
            box.ack_with_messages(claim, next_messages=[draft])
        assert excinfo.value.reason == "fenced"
        assert box.get("m2") is None


def test_ack_with_messages_replay_requires_committed_successors(
    box: Mailbox,
) -> None:
    box.enqueue("work", "trigger", message_id="m1")
    claim = box.claim("work", "w1", lease_ms=100)
    assert claim is not None
    draft = OutgoingMessage(
        recipient="work", body="next", message_id="m2", sender=""
    )
    box.ack_with_messages(claim, next_messages=[draft])
    different = OutgoingMessage(
        recipient="work", body="other", message_id="m2", sender=""
    )
    with pytest.raises(IdConflict):
        box.ack_with_messages(claim, next_messages=[different])
    missing = OutgoingMessage(
        recipient="work", body="next", message_id="m3", sender=""
    )
    with pytest.raises(MailboxError):
        box.ack_with_messages(claim, next_messages=[missing])
    # Existing content with exact match remains idempotent.
    assert box.ack_with_messages(claim, next_messages=[draft]).status == "acked"


def test_fenced_transaction_commits_rolls_back_and_rechecks(
    box_path: Path, clock: Clock
) -> None:
    with sqlite3.connect(box_path) as conn:
        conn.execute("CREATE TABLE caller_journal (value TEXT NOT NULL)")
    with Mailbox(box_path, clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        with box.fenced_transaction(claim) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('committed')")
        with sqlite3.connect(box_path) as check:
            assert check.execute(
                "SELECT value FROM caller_journal"
            ).fetchall() == [("committed",)]
        row = box.get("m1")
        assert row is not None and row.status == "claimed"

        with pytest.raises(RuntimeError), box.fenced_transaction(claim) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('rolled-back')")
            raise RuntimeError("boom")
        with sqlite3.connect(box_path) as check:
            assert check.execute(
                "SELECT value FROM caller_journal"
            ).fetchall() == [("committed",)]
        row = box.get("m1")
        assert row is not None and row.status == "claimed"

        # Lease expiry while inside the callback fences and rolls back.
        with (
            pytest.raises(StaleFence) as excinfo,
            box.fenced_transaction(claim) as conn,
        ):
            conn.execute("INSERT INTO caller_journal VALUES ('late')")
            clock.advance(100)
        assert excinfo.value.reason == "lease_expired"
        with sqlite3.connect(box_path) as check:
            assert check.execute(
                "SELECT value FROM caller_journal"
            ).fetchall() == [("committed",)]

        second = box.claim("work", "w2", lease_ms=100)
        assert second is not None
        with pytest.raises(StaleFence), box.fenced_transaction(claim):
            pass
        with (
            pytest.raises(RevisionConflict),
            box.fenced_transaction(replace(second, revision=second.revision + 1)),
        ):
            pass
        # The live receipt still works after validation failures.
        with box.fenced_transaction(second) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('live')")
        assert box.ack(second).status == "acked"


def test_fenced_transaction_denies_callback_commit_rollback_and_savepoint(
    box_path: Path, clock: Clock
) -> None:
    raw = sqlite3.connect(box_path)
    try:
        raw.execute("CREATE TABLE caller_journal (value TEXT NOT NULL)")
        raw.commit()
    finally:
        raw.close()
    with Mailbox(box_path, clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        for value, command in (
            ("commit-attempt", "COMMIT"),
            ("rollback-attempt", "ROLLBACK"),
            ("savepoint-attempt", "SAVEPOINT callback_sp"),
        ):
            with pytest.raises(MailboxError), box.fenced_transaction(claim) as conn:
                conn.execute("INSERT INTO caller_journal VALUES (?)", (value,))
                conn.execute(command)
            with sqlite3.connect(box_path) as check:
                assert check.execute("SELECT value FROM caller_journal").fetchall() == []
            row = box.get("m1")
            assert row is not None and row.status == "claimed"
        with box.fenced_transaction(claim) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('live')")
        assert box.ack(claim).status == "acked"
    with sqlite3.connect(box_path) as check:
        assert check.execute("SELECT value FROM caller_journal").fetchall() == [("live",)]


def test_outgoing_message_is_frozen_and_requires_fields() -> None:
    draft = OutgoingMessage(recipient="work", body="x", message_id="m2")
    assert draft.sender == ""
    with pytest.raises(FrozenInstanceError):
        draft.body = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        OutgoingMessage(recipient="work", body="x")  # type: ignore[call-arg]
