"""Deterministic tests for the Mansio v1 SQLite WAL mailbox core.

Every test uses an injected integer-millisecond clock. Race tests use one
SQLite connection per thread and a ``threading.Barrier`` so interleavings are
decided by SQLite's ``BEGIN IMMEDIATE`` serialization, not by sleeps.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest

from mansio_v1.mailbox import (
    MAILBOX_SCHEMA_VERSION,
    Claim,
    IdConflict,
    InvalidTransition,
    Mailbox,
    NotFound,
    RevisionConflict,
    SchemaMismatch,
    SchemaVersionError,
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
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "mailbox.db"


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def box(db_path: Path, clock: Clock):
    mailbox = Mailbox(db_path, clock=clock)
    yield mailbox
    mailbox.close()


def test_wal_mode_and_namespaced_schema_version(db_path: Path) -> None:
    with Mailbox(db_path, clock=Clock()):
        pass
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        # The mailbox version lives in its own table; PRAGMA user_version is
        # database-global and must not be claimed by this component.
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT value FROM mailbox_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            == "1"
        )
    finally:
        conn.close()


def test_enqueue_is_atomic_and_idempotent(box: Mailbox, clock: Clock) -> None:
    msg = box.enqueue("alice", "hello", sender="bob", message_id="m1")
    assert (msg.id, msg.recipient, msg.sender, msg.body) == ("m1", "alice", "bob", "hello")
    assert (msg.status, msg.revision, msg.attempt, msg.fence) == ("pending", 1, 0, 0)
    assert (msg.created_at_ms, msg.updated_at_ms) == (clock.now_ms, clock.now_ms)

    clock.advance(50)
    replay = box.enqueue("alice", "hello", sender="bob", message_id="m1")
    assert replay == msg
    assert len(box.list_messages()) == 1

    with pytest.raises(IdConflict):
        box.enqueue("alice", "different", sender="bob", message_id="m1")

    other = box.enqueue("alice", "second")
    assert other.id != "m1"
    assert len(box.list_messages()) == 2


def test_claim_is_fifo_per_recipient_and_isolated(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "one", message_id="m1")
    clock.advance(1)
    box.enqueue("alice", "two", message_id="m2")
    box.enqueue("bob", "other", message_id="m3")

    first = box.claim("alice", "worker-a", lease_ms=100)
    assert isinstance(first, Claim)
    assert (first.message_id, first.body, first.owner) == ("m1", "one", "worker-a")
    assert (first.fence, first.attempt, first.revision) == (1, 1, 2)
    assert (first.claimed_at_ms, first.lease_until_ms) == (clock.now_ms, clock.now_ms + 100)

    second = box.claim("alice", "worker-a", lease_ms=100)
    assert second is not None and second.message_id == "m2"
    assert box.claim("alice", "worker-a", lease_ms=100) is None

    bob_msg = box.claim("bob", "worker-b", lease_ms=100)
    assert bob_msg is not None and bob_msg.message_id == "m3"


def test_ack_lifecycle_is_terminal_and_idempotent(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "hello", message_id="m1")
    claim = box.claim("alice", "worker-a", lease_ms=100)
    assert claim is not None
    clock.advance(10)

    acked = box.ack(claim, result="ok")
    assert acked.status == "acked"
    assert acked.revision == claim.revision + 1
    assert acked.acked_at_ms == clock.now_ms
    assert acked.result == "ok"
    assert acked.claim_owner == "worker-a"

    clock.advance(500)  # long past the original lease: retry is still idempotent
    assert box.ack(claim, result="ignored") == acked
    assert box.get("m1") == acked
    assert [m.id for m in box.list_messages(status="acked")] == ["m1"]

    with pytest.raises(NotFound):
        box.ack(Claim("missing", "alice", "", "", "w", 1, 1, 1, 0, 1))


def test_renew_bumps_revision_and_fences_old_receipt(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "hello", message_id="m1")
    first = box.claim("alice", "worker-a", lease_ms=100)
    assert first is not None
    clock.advance(40)
    renewed = box.renew(first, lease_ms=500)
    assert renewed.revision == first.revision + 1
    assert renewed.lease_until_ms == clock.now_ms + 500
    assert renewed.fence == first.fence

    with pytest.raises(RevisionConflict):
        box.ack(first)
    with pytest.raises(RevisionConflict):
        box.renew(first, lease_ms=100)

    acked = box.ack(renewed)
    assert acked.status == "acked"
    assert acked.revision == renewed.revision + 1


def test_lease_expiry_redelivery_and_stale_fence(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "hello", message_id="m1")
    stale = box.claim("alice", "worker-a", lease_ms=100)
    assert stale is not None

    clock.advance(100)  # expiry boundary: lease_until_ms <= now expires
    current = box.claim("alice", "worker-b", lease_ms=100)
    assert current is not None
    assert current.message_id == "m1"
    assert current.attempt == 2
    assert current.fence == stale.fence + 1
    assert current.revision == stale.revision + 2  # recovery + new claim

    with pytest.raises(StaleFence) as excinfo:
        box.ack(stale)
    assert excinfo.value.reason == "fenced"

    acked = box.ack(current)
    assert acked.status == "acked"
    assert acked.fence == current.fence


def test_ack_after_expiry_without_reclaim_is_fenced(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "hello", message_id="m1")
    claim = box.claim("alice", "worker-a", lease_ms=100)
    assert claim is not None
    before = box.get("m1")
    clock.advance(100)

    with pytest.raises(StaleFence) as excinfo:
        box.ack(claim)
    assert excinfo.value.reason == "lease_expired"
    assert box.get("m1") == before  # failed ack did not mutate state

    report = box.recover_expired()
    assert (report.requeued, report.dead) == (1, 0)
    recovered = box.get("m1")
    assert recovered is not None
    assert recovered.status == "pending"
    assert recovered.claim_owner is None
    assert recovered.revision == before.revision + 1
    assert box.recover_expired().requeued == 0


def test_max_attempts_moves_expired_claim_to_dead(db_path: Path, clock: Clock) -> None:
    with Mailbox(db_path, clock=clock, max_attempts=2) as box:
        box.enqueue("alice", "hello", message_id="m1")
        first = box.claim("alice", "w1", lease_ms=100)
        assert first is not None
        clock.advance(100)
        second = box.claim("alice", "w2", lease_ms=100)
        assert second is not None
        assert (second.attempt, second.fence) == (2, 2)

        clock.advance(100)
        report = box.recover_expired()
        assert (report.requeued, report.dead) == (0, 1)
        msg = box.get("m1")
        assert msg is not None and msg.status == "dead"
        assert box.claim("alice", "w3", lease_ms=100) is None
        assert box.recover_expired() == type(report)(0, 0)
        with pytest.raises(StaleFence):
            box.ack(second)


def test_recover_expired_scopes_by_recipient(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "a", message_id="ma")
    box.enqueue("bob", "b", message_id="mb")
    ca = box.claim("alice", "wa", lease_ms=50)
    cb = box.claim("bob", "wb", lease_ms=500)
    assert ca is not None and cb is not None
    clock.advance(50)

    report = box.recover_expired(recipient="alice")
    assert (report.requeued, report.dead) == (1, 0)
    assert box.get("ma").status == "pending"
    assert box.get("mb").status == "claimed"
    assert box.recover_expired().requeued == 0  # bob's lease is still live


def test_crash_recovery_across_connections(db_path: Path, clock: Clock) -> None:
    crashed = Mailbox(db_path, clock=clock)
    crashed.enqueue("alice", "hello", message_id="m1")
    stale = crashed.claim("alice", "dead-worker", lease_ms=100)
    assert stale is not None
    crashed.close()  # simulated crash: no ack, no cleanup

    clock.advance(101)
    with Mailbox(db_path, clock=clock) as restarted:
        assert restarted.get("m1").status == "claimed"  # durable pre-crash state
        current = restarted.claim("alice", "new-worker", lease_ms=100)
        assert current is not None
        assert (current.message_id, current.attempt, current.fence) == ("m1", 2, 2)
        with pytest.raises(StaleFence):
            restarted.ack(stale)
        acked = restarted.ack(current, result="done")
        assert acked.status == "acked"
        assert acked.result == "done"

    with Mailbox(db_path, clock=clock) as reopened:
        final = reopened.get("m1")
        assert final is not None and final.status == "acked"
        assert reopened.claim("alice", "late", lease_ms=100) is None


def test_supersede_advances_revision_and_fences_worker(box: Mailbox, clock: Clock) -> None:
    box.enqueue("alice", "old", message_id="m1")
    claim = box.claim("alice", "worker-a", lease_ms=100)
    assert claim is not None
    assert claim.revision == 2

    with pytest.raises(RevisionConflict):
        box.supersede("m1", "new", expected_revision=1)

    updated = box.supersede("m1", "new", expected_revision=claim.revision)
    assert (updated.body, updated.status) == ("new", "pending")
    assert updated.revision == claim.revision + 1
    assert updated.fence == claim.fence + 1
    assert updated.attempt == 0
    assert updated.claim_owner is None

    with pytest.raises(StaleFence):
        box.ack(claim)

    fresh = box.claim("alice", "worker-b", lease_ms=100)
    assert fresh is not None
    assert (fresh.body, fresh.attempt, fresh.fence) == ("new", 1, 3)
    acked = box.ack(fresh)
    assert acked.status == "acked"
    with pytest.raises(InvalidTransition):
        box.supersede("m1", "again", expected_revision=acked.revision)


def test_not_found_and_input_validation(db_path: Path, clock: Clock) -> None:
    with Mailbox(db_path, clock=clock) as box:
        assert box.get("nope") is None
        assert box.list_messages() == []
        ghost = Claim("nope", "a", "", "", "w", 1, 1, 1, 0, 1)
        with pytest.raises(NotFound):
            box.ack(ghost)
        with pytest.raises(NotFound):
            box.renew(ghost, lease_ms=10)
        with pytest.raises(NotFound):
            box.supersede("nope", "x", expected_revision=1)
        with pytest.raises(ValueError):
            box.enqueue("", "body")
        with pytest.raises(ValueError):
            box.enqueue("alice", "body", message_id="")
        with pytest.raises(ValueError):
            box.claim("alice", "w", lease_ms=0)
        with pytest.raises(ValueError):
            box.claim("", "w", lease_ms=10)
        with pytest.raises(ValueError):
            box.claim("alice", "", lease_ms=10)
    with pytest.raises(ValueError):
        Mailbox(db_path, clock=clock, max_attempts=0)



# -- schema coordination and file permissions -----------------------------


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_shared_database_keeps_foreign_tables_and_global_user_version(
    db_path: Path, clock: Clock
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA user_version = 7")
        conn.execute(
            "CREATE TABLE artifact_refs ("
            "digest TEXT PRIMARY KEY, schema_version INTEGER NOT NULL)"
        )
        conn.execute("INSERT INTO artifact_refs VALUES ('sha256:aa', 1)")
        conn.commit()
    finally:
        conn.close()

    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "hello", message_id="m1")
        claim = box.claim("alice", "worker", lease_ms=100)
        assert claim is not None
        assert box.ack(claim).status == "acked"
        with Mailbox(db_path, clock=clock) as second:
            assert second.get("m1").status == "acked"

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 7
        assert conn.execute(
            "SELECT digest, schema_version FROM artifact_refs"
        ).fetchall() == [("sha256:aa", 1)]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {"artifact_refs", "mailbox_meta", "mailbox_messages"} <= tables
    finally:
        conn.close()


def test_unsupported_mailbox_schema_version_is_rejected_not_clobbered(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "keep", message_id="m1")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA user_version = 9")
        conn.execute("UPDATE mailbox_meta SET value = '2' WHERE key = 'schema_version'")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(SchemaVersionError) as excinfo:
        Mailbox(db_path, clock=clock)
    assert (excinfo.value.expected, excinfo.value.actual) == (
        MAILBOX_SCHEMA_VERSION,
        2,
    )

    conn = sqlite3.connect(db_path)
    try:
        assert (
            conn.execute(
                "SELECT value FROM mailbox_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            == "2"
        )
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 9
        assert conn.execute("SELECT COUNT(*) FROM mailbox_messages").fetchone()[0] == 1
    finally:
        conn.close()


def test_unversioned_mailbox_table_is_rejected_not_adopted(
    db_path: Path, clock: Clock
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE mailbox_messages (id TEXT PRIMARY KEY, legacy TEXT)")
        conn.execute("INSERT INTO mailbox_messages VALUES ('legacy', 'keep')")
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(SchemaMismatch):
        Mailbox(db_path, clock=clock)

    conn = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "mailbox_meta" not in tables
        assert conn.execute("SELECT * FROM mailbox_messages").fetchall() == [
            ("legacy", "keep")
        ]
    finally:
        conn.close()


def test_mailbox_meta_missing_version_row_is_rejected(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock):
        pass
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM mailbox_meta")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(SchemaMismatch):
        Mailbox(db_path, clock=clock)


def test_mailbox_meta_wrong_structure_is_rejected(
    db_path: Path, clock: Clock
) -> None:
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("CREATE TABLE mailbox_meta (unexpected TEXT)")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(SchemaMismatch):
        Mailbox(db_path, clock=clock)


def test_mailbox_messages_missing_column_is_rejected(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock):
        pass
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("ALTER TABLE mailbox_messages DROP COLUMN result")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(SchemaMismatch):
        Mailbox(db_path, clock=clock)


def test_new_database_and_wal_sidecars_are_owner_only(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "secret", message_id="m1")
        claim = box.claim("alice", "worker", lease_ms=1_000)
        assert claim is not None
        sidecars = [
            db_path,
            Path(f"{db_path}-wal"),
            Path(f"{db_path}-shm"),
        ]
        for path in sidecars:
            assert path.exists(), path
            assert _mode(path) == 0o600, (str(path), oct(_mode(path)))
    assert _mode(db_path) == 0o600


def test_existing_loose_database_and_live_sidecars_are_tightened(
    db_path: Path, clock: Clock
) -> None:
    first = Mailbox(db_path, clock=clock)
    second = Mailbox(db_path, clock=clock)
    try:
        first.enqueue("alice", "secret", message_id="m1")
        paths = [db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm")]
        for path in paths:
            os.chmod(path, 0o644)
            assert _mode(path) == 0o644

        third = Mailbox(db_path, clock=clock)
        third.close()
        for path in paths:
            assert _mode(path) == 0o600, (str(path), oct(_mode(path)))
        assert second.get("m1").status == "pending"
    finally:
        second.close()
        first.close()


def test_precreated_loose_database_file_is_tightened(
    db_path: Path, clock: Clock
) -> None:
    db_path.touch()
    os.chmod(db_path, 0o644)
    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "body")
        assert _mode(db_path) == 0o600


def test_in_memory_database_needs_no_file_permissions() -> None:
    with Mailbox(":memory:", clock=Clock()) as box:
        box.enqueue("alice", "hello", message_id="m1")
        claim = box.claim("alice", "worker", lease_ms=100)
        assert claim is not None and claim.message_id == "m1"


def test_race_concurrent_initialization_on_fresh_database(
    db_path: Path, clock: Clock
) -> None:
    workers = 6
    barrier = threading.Barrier(workers)
    errors: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            with Mailbox(db_path, clock=clock) as box:
                barrier.wait(timeout=10)
                box.enqueue("alice", f"body-{index}", message_id=f"m-{index}")
        except Exception as exc:  # pragma: no cover - failure diagnostic
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert errors == []
    with Mailbox(db_path, clock=clock) as check:
        assert len(check.list_messages()) == workers
    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM mailbox_meta").fetchone()[0] == 1
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        conn.close()


# -- deterministic race tests --------------------------------------------


def test_race_concurrent_claims_are_single_flight(db_path: Path, clock: Clock) -> None:
    with Mailbox(db_path, clock=clock) as setup:
        for index in range(5):
            setup.enqueue("alice", f"body-{index}", message_id=f"m{index}")

    workers = 8
    barrier = threading.Barrier(workers)
    claims: list[Claim] = []
    none_results = 0
    lock = threading.Lock()

    def worker(index: int) -> None:
        nonlocal none_results
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            claim = box.claim("alice", f"worker-{index}", lease_ms=1_000)
        with lock:
            if claim is None:
                none_results += 1
            else:
                claims.append(claim)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(claims) == 5
    assert none_results == 3
    assert {claim.message_id for claim in claims} == {f"m{i}" for i in range(5)}
    assert all(claim.attempt == 1 and claim.fence == 1 for claim in claims)

    with Mailbox(db_path, clock=clock) as check:
        statuses = [m.status for m in check.list_messages()]
        assert statuses == ["claimed"] * 5


def test_race_stale_worker_cannot_ack_after_takeover(db_path: Path, clock: Clock) -> None:
    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "hello", message_id="m1")
        stale = box.claim("alice", "worker-a", lease_ms=100)
        assert stale is not None
        clock.advance(100)
        current = box.claim("alice", "worker-b", lease_ms=100)
        assert current is not None

    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}
    lock = threading.Lock()

    def stale_ack() -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            try:
                box.ack(stale)
                result = "acked"
            except StaleFence:
                result = "stale"
        with lock:
            outcomes["stale"] = result

    def current_ack() -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            try:
                box.ack(current)
                result = "acked"
            except Exception as exc:  # pragma: no cover - failure diagnostic
                result = type(exc).__name__
        with lock:
            outcomes["current"] = result

    threads = [threading.Thread(target=stale_ack), threading.Thread(target=current_ack)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert outcomes == {"stale": "stale", "current": "acked"}
    with Mailbox(db_path, clock=clock) as check:
        msg = check.get("m1")
        assert msg is not None and msg.status == "acked"
        assert msg.fence == current.fence


def test_race_concurrent_duplicate_enqueue_is_idempotent(db_path: Path, clock: Clock) -> None:
    barrier = threading.Barrier(2)
    results: list[object] = []
    lock = threading.Lock()

    def worker() -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            msg = box.enqueue("alice", "same", sender="bob", message_id="m1")
        with lock:
            results.append(msg)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(results) == 2 and results[0] == results[1]
    assert results[0].revision == 1
    with Mailbox(db_path, clock=clock) as check:
        assert len(check.list_messages()) == 1


def test_race_conflicting_same_id_enqueues_have_one_winner(db_path: Path, clock: Clock) -> None:
    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker(body: str) -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            try:
                box.enqueue("alice", body, message_id="m1")
                outcome = "ok"
            except IdConflict:
                outcome = "conflict"
        with lock:
            outcomes.append(outcome)

    threads = [
        threading.Thread(target=worker, args=("first",)),
        threading.Thread(target=worker, args=("second",)),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert sorted(outcomes) == ["conflict", "ok"]
    with Mailbox(db_path, clock=clock) as check:
        items = check.list_messages()
        assert len(items) == 1 and items[0].body in {"first", "second"}


def test_race_enqueue_and_claim_preserve_each_message_once(
    db_path: Path, clock: Clock
) -> None:
    total = 20
    producers = 4
    claimers = 4
    barrier = threading.Barrier(producers + claimers)
    stop = threading.Event()
    claimed: list[str] = []
    lock = threading.Lock()

    with Mailbox(db_path, clock=clock) as setup:
        assert setup.list_messages() == []

    def producer(index: int) -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            for offset in range(total // producers):
                box.enqueue(
                    "alice",
                    f"body-{index}-{offset}",
                    message_id=f"m-{index}-{offset}",
                )

    def claimer(index: int) -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            while not stop.is_set():
                claim = box.claim("alice", f"worker-{index}", lease_ms=60_000)
                if claim is not None:
                    with lock:
                        claimed.append(claim.message_id)
            while True:
                claim = box.claim("alice", f"worker-{index}", lease_ms=60_000)
                if claim is None:
                    break
                with lock:
                    claimed.append(claim.message_id)

    producer_threads = [threading.Thread(target=producer, args=(i,)) for i in range(producers)]
    claimer_threads = [threading.Thread(target=claimer, args=(i,)) for i in range(claimers)]
    for thread in producer_threads + claimer_threads:
        thread.start()
    for thread in producer_threads:
        thread.join(timeout=20)
    stop.set()
    for thread in claimer_threads:
        thread.join(timeout=20)

    expected = {f"m-{i}-{j}" for i in range(producers) for j in range(total // producers)}
    assert len(claimed) == len(expected)
    assert set(claimed) == expected
    with Mailbox(db_path, clock=clock) as check:
        items = check.list_messages()
        assert len(items) == len(expected)
        assert all(item.status == "claimed" and item.attempt == 1 for item in items)


def test_race_ack_versus_supersede_has_one_winner(db_path: Path, clock: Clock) -> None:
    with Mailbox(db_path, clock=clock) as box:
        box.enqueue("alice", "old", message_id="m1")
        claim = box.claim("alice", "worker-a", lease_ms=1_000)
        assert claim is not None

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def ack_worker() -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            try:
                box.ack(claim)
                outcome = "ack:ok"
            except (StaleFence, RevisionConflict, InvalidTransition) as exc:
                outcome = f"ack:{type(exc).__name__}"
        with lock:
            outcomes.append(outcome)

    def supersede_worker() -> None:
        with Mailbox(db_path, clock=clock) as box:
            barrier.wait(timeout=10)
            try:
                box.supersede("m1", "new", expected_revision=claim.revision)
                outcome = "supersede:ok"
            except (StaleFence, RevisionConflict, InvalidTransition) as exc:
                outcome = f"supersede:{type(exc).__name__}"
        with lock:
            outcomes.append(outcome)

    threads = [
        threading.Thread(target=ack_worker),
        threading.Thread(target=supersede_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    winners = [outcome for outcome in outcomes if outcome.endswith(":ok")]
    assert len(winners) == 1, outcomes
    with Mailbox(db_path, clock=clock) as check:
        msg = check.get("m1")
        assert msg is not None
        if winners[0] == "ack:ok":
            assert msg.status == "acked" and msg.body == "old"
        else:
            assert msg.status == "pending" and msg.body == "new"
            assert msg.revision == claim.revision + 1
            assert msg.fence == claim.fence + 1


# -- deterministic fairness, scheduling, and write-retry regression tests --


class AtomicClock:
    """Thread-safe monotonically increasing millisecond clock for claim order."""

    def __init__(self, start_ms: int = 1_000, step_ms: int = 10) -> None:
        self._now_ms = start_ms
        self._step_ms = step_ms
        self._lock = threading.Lock()

    def __call__(self) -> int:
        with self._lock:
            self._now_ms += self._step_ms
            return self._now_ms


def test_race_inflight_work_allows_parallel_claims_in_fifo_order(
    db_path: Path,
) -> None:
    clock = AtomicClock()
    with Mailbox(db_path, clock=clock) as setup:
        for index in range(3):
            setup.enqueue("alice", f"body-{index}", message_id=f"m{index}")

    workers = 3
    barrier = threading.Barrier(workers)
    all_claimed = threading.Event()
    release_work = threading.Event()
    claims: list[Claim] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            with Mailbox(db_path, clock=clock) as box:
                barrier.wait(timeout=10)
                claim = box.claim("alice", f"worker-{index}", lease_ms=60_000)
                assert claim is not None
                with lock:
                    claims.append(claim)
                    if len(claims) == workers:
                        all_claimed.set()
                # Nontrivial per-task work happens while the claim is held.
                assert release_work.wait(timeout=10)
                box.ack(claim, result=f"done-{index}")
        except Exception as exc:  # pragma: no cover - failure diagnostic
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    assert all_claimed.wait(timeout=15), (
        "workers did not hold distinct claims concurrently"
    )

    # Every message is in flight at once under a distinct owner, before any
    # ack: one busy worker does not serialize the other workers' claims.
    with Mailbox(db_path, clock=clock) as check:
        in_flight = check.list_messages()
        assert len(in_flight) == workers
        assert all(
            msg.status == "claimed" and msg.attempt == 1 and msg.fence == 1
            for msg in in_flight
        )
        assert len({msg.claim_owner for msg in in_flight}) == workers

    release_work.set()
    for thread in threads:
        thread.join(timeout=20)
    assert errors == []

    assert len(claims) == workers
    assert {claim.message_id for claim in claims} == {"m0", "m1", "m2"}
    assert len({claim.claimed_at_ms for claim in claims}) == workers
    # Concurrent claims serialize through BEGIN IMMEDIATE; FIFO requires the
    # oldest pending row to be claimed first.
    assert [
        claim.message_id for claim in sorted(claims, key=lambda c: c.claimed_at_ms)
    ] == ["m0", "m1", "m2"]
    with Mailbox(db_path, clock=clock) as check:
        assert all(msg.status == "acked" for msg in check.list_messages())


def test_race_synchronized_eager_workers_claim_each_message_once(
    db_path: Path, clock: Clock
) -> None:
    total = 20
    workers = 4
    with Mailbox(db_path, clock=clock) as setup:
        for index in range(total):
            setup.enqueue("alice", f"body-{index}", message_id=f"m{index}")

    barrier = threading.Barrier(workers)
    claimed: list[str] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            with Mailbox(db_path, clock=clock) as box:
                barrier.wait(timeout=10)
                while True:
                    claim = box.claim("alice", f"worker-{index}", lease_ms=60_000)
                    if claim is None:
                        break
                    box.ack(claim)
                    with lock:
                        claimed.append(claim.message_id)
        except Exception as exc:  # pragma: no cover - failure diagnostic
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert errors == []
    # Distribution across workers is deliberately not asserted: with instant
    # ack loops one worker may drain a small preloaded batch. Single-flight and
    # exactly-once delivery are the invariants.
    assert len(claimed) == total
    assert set(claimed) == {f"m{index}" for index in range(total)}
    with Mailbox(db_path, clock=clock) as check:
        messages = check.list_messages()
        assert len(messages) == total
        assert all(
            msg.status == "acked" and msg.attempt == 1 and msg.fence == 1
            for msg in messages
        )


def test_renew_keeps_claim_live_while_another_worker_claims_next(
    box: Mailbox, clock: Clock
) -> None:
    box.enqueue("alice", "first", message_id="m1")
    box.enqueue("alice", "second", message_id="m2")
    first = box.claim("alice", "worker-a", lease_ms=100)
    assert first is not None
    clock.advance(60)
    renewed = box.renew(first, lease_ms=100)
    clock.advance(60)  # past the original lease, inside the renewed lease

    second = box.claim("alice", "worker-b", lease_ms=100)
    assert second is not None
    assert (second.message_id, second.attempt, second.fence) == ("m2", 1, 1)
    still_claimed = box.get("m1")
    assert still_claimed is not None
    assert still_claimed.status == "claimed"
    assert still_claimed.claim_owner == "worker-a"

    clock.advance(40)  # renewed lease expires exactly now
    third = box.claim("alice", "worker-c", lease_ms=100)
    assert third is not None
    assert (third.message_id, third.attempt, third.fence) == ("m1", 2, 2)
    with pytest.raises(StaleFence):
        box.ack(renewed)
    assert box.ack(third).status == "acked"
    assert box.ack(second).status == "acked"


def test_expired_claim_stays_at_fifo_head_and_dead_letters_bounded(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock, max_attempts=3) as box:
        box.enqueue("alice", "poison", message_id="m0")
        box.enqueue("alice", "next", message_id="m1")
        first = box.claim("alice", "w1", lease_ms=100)
        assert first is not None and first.message_id == "m0"

        clock.advance(100)
        # A requeued expired claim keeps its FIFO head position ahead of m1.
        second = box.claim("alice", "w2", lease_ms=100)
        assert second is not None
        assert (second.message_id, second.attempt, second.fence) == ("m0", 2, 2)

        clock.advance(100)
        third = box.claim("alice", "w3", lease_ms=100)
        assert third is not None
        assert (third.message_id, third.attempt, third.fence) == ("m0", 3, 3)

        clock.advance(100)
        # A poison message is dead-lettered at max_attempts and the next
        # pending message is claimed instead of starving behind it.
        fourth = box.claim("alice", "w4", lease_ms=100)
        assert fourth is not None
        assert (fourth.message_id, fourth.attempt, fourth.fence) == ("m1", 1, 1)
        dead = box.get("m0")
        assert dead is not None and dead.status == "dead"
        with pytest.raises(StaleFence):
            box.ack(third)
        assert box.ack(fourth).status == "acked"


class _FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


class _LockedThenOkConnection:
    def __init__(self, locked_attempts: int) -> None:
        self.locked_attempts = locked_attempts
        self.executed: list[str] = []

    def execute(self, sql: str) -> None:
        self.executed.append(sql)
        if sql == "BEGIN IMMEDIATE" and len(self.executed) <= self.locked_attempts:
            raise sqlite3.OperationalError("database is locked")


def test_begin_immediate_retries_locked_with_short_bounded_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mansio_v1.mailbox as mailbox_mod

    fake_time = _FakeTime()
    monkeypatch.setattr(mailbox_mod, "time", fake_time)
    with Mailbox(":memory:", busy_timeout_ms=1_000) as box:
        conn = _LockedThenOkConnection(locked_attempts=4)
        box._begin_immediate(conn)  # type: ignore[arg-type]

    assert conn.executed == ["BEGIN IMMEDIATE"] * 5
    assert len(fake_time.sleeps) == 4
    assert all(0.0005 <= delay <= 0.002 for delay in fake_time.sleeps)


def test_begin_immediate_honors_busy_timeout_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mansio_v1.mailbox as mailbox_mod

    fake_time = _FakeTime()
    monkeypatch.setattr(mailbox_mod, "time", fake_time)
    with Mailbox(":memory:", busy_timeout_ms=20) as box:
        conn = _LockedThenOkConnection(locked_attempts=10_000)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            box._begin_immediate(conn)  # type: ignore[arg-type]

    assert conn.executed.count("BEGIN IMMEDIATE") > 1
    assert fake_time.now >= 0.020


class _ErrorConnection:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.executed: list[str] = []

    def execute(self, sql: str) -> None:
        self.executed.append(sql)
        raise self.error


def test_begin_immediate_propagates_non_lock_errors_without_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mansio_v1.mailbox as mailbox_mod

    fake_time = _FakeTime()
    monkeypatch.setattr(mailbox_mod, "time", fake_time)
    with Mailbox(":memory:", busy_timeout_ms=1_000) as box:
        conn = _ErrorConnection(sqlite3.OperationalError("disk I/O error"))
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            box._begin_immediate(conn)  # type: ignore[arg-type]

    assert conn.executed == ["BEGIN IMMEDIATE"]
    assert fake_time.sleeps == []


def test_begin_immediate_zero_budget_fails_without_sleeping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import mansio_v1.mailbox as mailbox_mod

    fake_time = _FakeTime()
    monkeypatch.setattr(mailbox_mod, "time", fake_time)
    with Mailbox(":memory:", busy_timeout_ms=0) as box:
        conn = _LockedThenOkConnection(locked_attempts=10_000)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            box._begin_immediate(conn)  # type: ignore[arg-type]

    assert conn.executed == ["BEGIN IMMEDIATE"]
    assert fake_time.sleeps == []


def test_locked_write_with_zero_budget_fails_immediately(
    db_path: Path, clock: Clock
) -> None:
    with Mailbox(db_path, clock=clock, busy_timeout_ms=0) as box:
        holder = sqlite3.connect(db_path, isolation_level=None)
        try:
            holder.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                box.enqueue("alice", "body", message_id="m1")
        finally:
            if holder.in_transaction:
                holder.execute("ROLLBACK")
            holder.close()
        assert box.get("m1") is None
