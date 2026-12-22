"""Contract tests for documented L1/L2/L3 invariants not covered elsewhere.

These tests close concrete gaps found while auditing the merged #603-#607
layer slices.  They use injected clocks and temporary SQLite files only: no
network, model, or wall-clock sleeps decide outcomes.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from mansio_v1.artifacts import LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import (
    InvalidTransition,
    Mailbox,
    MailboxError,
    OutgoingMessage,
)
from mansio_v1.runtime import (
    ArtifactPayload,
    RuntimeCapabilities,
    SafePoint,
    TurnResult,
)
from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, MailboxQueue, Task
from mansio_v1.worker import (
    AgentWorker,
    RuntimeSchemaMismatch,
)


class Clock:
    def __init__(self, now_ms: int = 1_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


def _caps(**overrides):
    base = dict(
        runtime="fake",
        transport="in-process",
        idle="verified",
        safe_point="verified",
        queue_next_turn="unsupported",
        cancel="unsupported",
        resume="unsupported",
        spawn="verified",
        events="unsupported",
        hooks="unsupported",
    )
    base.update(overrides)
    return RuntimeCapabilities(**base)


class FakeAdapter:
    def __init__(self, handler=None, *, caps=None) -> None:
        self._handler = handler
        self._caps = caps or _caps()
        self.calls = []

    @property
    def name(self) -> str:
        return "fake"

    def capabilities(self):
        return self._caps

    @property
    def invoke_timeout_ms(self):
        return None

    def safe_point(self):
        return SafePoint.IDLE

    def invoke(self, request, safe_point):
        self.calls.append((request, safe_point))
        if self._handler is not None:
            return self._handler(request, safe_point)
        return TurnResult(text=f"echo:{request.text}", reply_to=request.sender or None)


class CrashWorker(AgentWorker):
    def __init__(self, *args, crash_stages=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.crash_stages = set(crash_stages)

    def _on_stage(self, stage, **info):
        if stage in self.crash_stages:
            raise SimulatedCrash(stage)


class SimulatedCrash(BaseException):
    pass


def _make(tmp_path: Path, clock: Clock):
    db = tmp_path / "mansio.db"
    cas = LocalCas(tmp_path / "cas", db_path=db)
    box = Mailbox(db, clock=clock)
    return db, cas, box


# -- L1 mailbox -----------------------------------------------------------


def test_l1_supersede_rejects_dead_terminal_message(tmp_path: Path) -> None:
    clock = Clock()
    db = tmp_path / "mailbox.db"
    with Mailbox(db, clock=clock, max_attempts=1) as box:
        box.enqueue("work", "payload", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        clock.advance(100)
        report = box.recover_expired()
        assert (report.requeued, report.dead) == (0, 1)
        row = box.get("m1")
        assert row is not None and row.status == "dead"
        with pytest.raises(InvalidTransition):
            box.supersede("m1", "revived", expected_revision=row.revision)


def test_l1_ack_with_messages_existing_identical_successor_is_noop(
    tmp_path: Path,
) -> None:
    clock = Clock()
    with Mailbox(tmp_path / "mailbox.db", clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        box.enqueue(
            "work", "existing successor", sender="dispatcher", message_id="m2"
        )
        before = box.get("m2")
        assert before is not None and before.status == "pending"
        claim = box.claim_specific("m1", "work", "w1", lease_ms=100)
        assert claim is not None
        draft = OutgoingMessage(
            recipient="work",
            body="existing successor",
            sender="dispatcher",
            message_id="m2",
        )
        acked = box.ack_with_messages(claim, next_messages=[draft])
        assert acked.status == "acked"
        assert box.get("m2") == before


def test_l1_ack_with_messages_rejects_empty_successor_id(tmp_path: Path) -> None:
    clock = Clock()
    with Mailbox(tmp_path / "mailbox.db", clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        bad = OutgoingMessage(recipient="work", body="next", message_id="")
        with pytest.raises(ValueError):
            box.ack_with_messages(claim, next_messages=[bad])
        row = box.get("m1")
        assert row is not None and row.status == "claimed"


def test_l1_fenced_transaction_rejects_callback_commit_or_rollback(
    tmp_path: Path,
) -> None:
    clock = Clock()
    db = tmp_path / "mailbox.db"
    raw = sqlite3.connect(db)
    try:
        raw.execute("CREATE TABLE caller_journal (value TEXT NOT NULL)")
        raw.commit()
    finally:
        raw.close()
    with Mailbox(db, clock=clock) as box:
        box.enqueue("work", "trigger", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None

        # A callback that rolls back is detected and leaves no caller write.
        with pytest.raises(MailboxError), box.fenced_transaction(claim) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('rolled-back')")
            conn.execute("ROLLBACK")
        with sqlite3.connect(db) as check:
            assert check.execute("SELECT value FROM caller_journal").fetchall() == []
        row = box.get("m1")
        assert row is not None and row.status == "claimed"

        # A callback that commits is also detected; the live claim remains usable.
        with pytest.raises(MailboxError), box.fenced_transaction(claim) as conn:
            conn.execute("COMMIT")
        row = box.get("m1")
        assert row is not None and row.status == "claimed"
        with box.fenced_transaction(claim) as conn:
            conn.execute("INSERT INTO caller_journal VALUES ('live')")
        assert box.ack(claim).status == "acked"


def test_l1_ack_and_renew_reject_non_claim_receipts(tmp_path: Path) -> None:
    clock = Clock()
    with Mailbox(tmp_path / "mailbox.db", clock=clock) as box:
        box.enqueue("work", "payload", message_id="m1")
        claim = box.claim("work", "w1", lease_ms=100)
        assert claim is not None
        forged = SimpleNamespace(
            message_id="m1",
            recipient="work",
            sender="",
            body="payload",
            owner="w1",
            fence=claim.fence,
            revision=claim.revision,
            attempt=claim.attempt,
            claimed_at_ms=claim.claimed_at_ms,
            lease_until_ms=claim.lease_until_ms,
        )
        with pytest.raises(TypeError):
            box.renew(forged, lease_ms=100)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            box.ack(forged)  # type: ignore[arg-type]
        row = box.get("m1")
        assert row is not None and row.status == "claimed"
        assert box.ack(claim).status == "acked"


# -- L2 scheduler ---------------------------------------------------------


def test_l2_mailbox_queue_isolates_projects(tmp_path: Path) -> None:
    q = MailboxQueue(tmp_path / "mbox.db", lease_ms=1_000)
    q.add(Task(id="P1-t1", project_id="P1", title="p1 task"))
    assert q.claim("A", "P2") is None
    row = q._mbox().get("P1-t1")
    assert row is not None
    assert (row.recipient, row.status, row.attempt, row.fence) == (
        "P1",
        "pending",
        0,
        0,
    )
    claimed = q.claim("A", "P1")
    assert claimed is not None and claimed.id == "P1-t1"


def test_l2_mailbox_queue_rejects_wrong_receipt_and_acked_release(
    tmp_path: Path,
) -> None:
    q = MailboxQueue(tmp_path / "mbox.db", lease_ms=1_000)
    q.add(Task(id="T1", project_id="P1", title="t1"))
    claimed = q.claim("A", "P1")
    assert claimed is not None and claimed.claim is not None
    receipt = claimed.claim

    with pytest.raises(PermissionError):
        q.done("B", "T1", "outcome", claim=receipt)
    with pytest.raises(PermissionError):
        q.done("A", "OTHER", "outcome", claim=receipt)
    with pytest.raises(PermissionError):
        q.done("A", "T1", "outcome", fence=receipt.fence + 1, claim=receipt)
    with pytest.raises(TypeError):
        q.release("A", "T1", claim=object())
    row = q._mbox().get("T1")
    assert row is not None and row.status == "claimed"

    q.done("A", "T1", "outcome", claim=receipt)
    with pytest.raises(PermissionError):
        q.release("A", "T1", claim=receipt)


def test_l2_mailbox_queue_requires_explicit_project_id(tmp_path: Path) -> None:
    q = MailboxQueue(tmp_path / "mbox.db", lease_ms=1_000)
    q.add(Task(id="P1-t1", project_id="P1", title="p1 task"))
    with pytest.raises(ValueError, match="project_id is required"):
        q.claim("A")
    with pytest.raises(ValueError, match="project_id is required"):
        q.claim("A", "")
    claimed = q.claim("A", "P1")
    assert claimed is not None and claimed.id == "P1-t1"


def test_l2_scheduler_requires_workers_at_least_projects() -> None:
    too_few = [AgentSpec("A", ["P1", "P2"], lambda task: "ok")]
    with pytest.raises(ValueError, match="workers >= projects"):
        BipartiteScheduler(object(), too_few)
    enough = [
        AgentSpec("A", ["P1"], lambda task: "ok"),
        AgentSpec("B", ["P2"], lambda task: "ok"),
    ]
    scheduler = BipartiteScheduler(object(), enough)
    assert [spec.id for spec in scheduler.agents] == ["A", "B"]


# -- L3 worker ------------------------------------------------------------


def _runtime_schema_db(tmp_path: Path, case: str) -> Path:
    db = tmp_path / f"{case}.db"
    Mailbox(db, clock=Clock()).close()
    conn = sqlite3.connect(db)
    try:
        if case == "meta_without_effects":
            conn.execute(
                "CREATE TABLE runtime_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO runtime_meta (key, value) VALUES ('schema_version', '1')"
            )
        elif case == "bad_meta_columns":
            conn.execute("CREATE TABLE runtime_meta (bad TEXT PRIMARY KEY)")
        elif case == "missing_version_row":
            conn.execute(
                "CREATE TABLE runtime_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE runtime_effects (effect_key TEXT PRIMARY KEY)"
            )
        elif case == "invalid_version":
            conn.execute(
                "CREATE TABLE runtime_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE runtime_effects (effect_key TEXT PRIMARY KEY)"
            )
            conn.execute(
                "INSERT INTO runtime_meta (key, value) VALUES ('schema_version', 'bad')"
            )
        elif case == "missing_columns":
            conn.execute(
                "CREATE TABLE runtime_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE runtime_effects (effect_key TEXT PRIMARY KEY)"
            )
            conn.execute(
                "INSERT INTO runtime_meta (key, value) VALUES ('schema_version', '1')"
            )
        else:
            raise AssertionError(case)
        conn.commit()
    finally:
        conn.close()
    return db


@pytest.mark.parametrize(
    "case",
    [
        "meta_without_effects",
        "bad_meta_columns",
        "missing_version_row",
        "invalid_version",
        "missing_columns",
    ],
)
def test_l3_runtime_schema_mismatch_is_rejected(tmp_path: Path, case: str) -> None:
    clock = Clock()
    db = _runtime_schema_db(tmp_path, case)
    with Mailbox(db, clock=clock) as box:
        with pytest.raises(RuntimeSchemaMismatch):
            AgentWorker("alice", box, FakeAdapter(), db_path=db, clock=clock)


def test_l3_invalid_envelope_is_acked_error_without_invoke(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter()
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue("alice", "not an envelope", sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "invalid_envelope"
        assert adapter.calls == []
        row = box.get("m1")
        assert row is not None and row.status == "acked"
        assert row.result is not None and "invalid_envelope" in row.result
        assert worker.poll_once().status == "idle"


def test_l3_unauthorized_artifact_is_acked_error_without_invoke(
    tmp_path: Path,
) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    ref = cas.publish(
        b"secret",
        media_type="text/plain",
        producer="user",
        task="task-1",
        base_revision="1",
        readers=["bob"],
    )
    adapter = FakeAdapter()
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue(
            "alice",
            Envelope(text="read", artifact=ref).to_body(),
            sender="user",
            message_id="m1",
        )
        result = worker.poll_once()
        assert result.status == "artifact_error"
        assert adapter.calls == []
        row = box.get("m1")
        assert row is not None and row.status == "acked"
        assert row.result is not None and "artifact_error" in row.result


def test_l3_invalid_artifact_payload_media_type_is_acked_error_without_retry(
    tmp_path: Path,
) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter(
        lambda request, safe_point: TurnResult(
            text="ok",
            artifact=ArtifactPayload(b"data", "not a media type"),
            reply_to="user",
        )
    )
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock
    ) as worker:
        box.enqueue(
            "alice",
            Envelope(text="hi").to_body(),
            sender="user",
            message_id="m1",
        )
        result = worker.poll_once()
        assert result.status == "invalid_output"
        assert adapter.calls and adapter.calls[0][0].text == "hi"
        row = box.get("m1")
        assert row is not None and row.status == "acked"
        assert row.result is not None and "invalid_output" in row.result
        assert len(box.list_messages(recipient="user")) == 0
        assert worker.poll_once().status == "idle"


def test_l3_crash_after_reply_before_done_replays_idempotently(
    tmp_path: Path,
) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter(
        lambda request, point: TurnResult(text="reply", reply_to="user")
    )
    with CrashWorker(
        "alice",
        box,
        adapter,
        db_path=db,
        cas=cas,
        clock=clock,
        crash_stages={"after_reply"},
    ) as first:
        box.enqueue(
            "alice", Envelope(text="work").to_body(), sender="user", message_id="m1"
        )
        with pytest.raises(SimulatedCrash):
            first.poll_once()
    assert len(box.list_messages(recipient="user")) == 1

    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as second:
        second.flush_pending_effects()
        assert second.flush_pending_effects() == 0
    replies = box.list_messages(recipient="user")
    assert len(replies) == 1
    assert Envelope.from_body(replies[0].body).text == "reply"
    assert len(adapter.calls) == 1
