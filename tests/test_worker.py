"""Deterministic crash/replay/fencing tests for the v1 agent worker."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from pathlib import Path

import pytest

from mansio_v1.agentabi_adapter import AgentAbiAdapterError, AgentAbiSessionAdapter
from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Mailbox, NotFound, StaleFence
from mansio_v1.runtime import (
    DEFAULT_LEASE_MS,
    LEASE_SAFETY_MARGIN_MS,
    ArtifactPayload,
    BreakerState,
    RuntimeCapabilities,
    SafePoint,
    TurnResult,
    WakeBudget,
)
from mansio_v1.worker import (
    RUNTIME_DB_SCHEMA_VERSION,
    AgentWorker,
    RuntimeSchemaMismatch,
    RuntimeSchemaVersionError,
    WorkerError,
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
    def __init__(
        self,
        handler=None,
        *,
        caps=None,
        point=SafePoint.IDLE,
        name="fake",
        invoke_timeout_ms=None,
    ):
        self._name = name
        self._handler = handler
        self._caps = caps or _caps()
        self._point = point
        self.invoke_timeout_ms = invoke_timeout_ms
        self.calls = []

    @property
    def name(self) -> str:
        return self._name

    def capabilities(self):
        return self._caps

    def safe_point(self):
        return self._point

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


def _make(tmp_path: Path, clock: Clock, *, lease_ms: int = 100, max_hop: int = 4):
    db = tmp_path / "mansio.db"
    cas = LocalCas(tmp_path / "cas", db_path=db)
    box = Mailbox(db, clock=clock, max_attempts=3)
    return db, cas, box


def _envelope_body(text: str, **kwargs) -> str:
    return Envelope(text=text, **kwargs).to_body()


def test_end_to_end_two_agents_artifact_handoff(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)

    def alice_handler(request, safe_point):
        assert safe_point is SafePoint.IDLE
        if request.artifact_content is not None:
            assert request.sender == "bob"
            assert request.artifact_content == b'{"pass":true}'
            return TurnResult(text="DONE", reply_to="user")
        assert request.text == "compute"
        return TurnResult(
            text="42",
            artifact=ArtifactPayload(b'{"answer":42}', "application/json"),
            reply_to="bob",
        )

    def bob_handler(request, safe_point):
        assert request.text == "42"
        assert request.sender == "alice"
        assert request.artifact is not None
        assert request.artifact_content == b'{"answer":42}'
        return TurnResult(
            text="PASS",
            artifact=ArtifactPayload(b'{"pass":true}', "application/json"),
            reply_to="alice",
        )

    alice_adapter = FakeAdapter(alice_handler, name="alice-runtime")
    bob_adapter = FakeAdapter(bob_handler, name="bob-runtime")
    with (
        AgentWorker("alice", box, alice_adapter, db_path=db, cas=cas, clock=clock) as alice,
        AgentWorker("bob", box, bob_adapter, db_path=db, cas=cas, clock=clock) as bob,
    ):
        box.enqueue(
            "alice",
            _envelope_body("compute"),
            sender="user",
            message_id="task-1",
        )
        first = alice.poll_once()
        assert first.status == "acked" and first.reply_to == "bob"
        assert len(alice_adapter.calls) == 1

        bob_msg_id = first.reply_message_id
        bob_row = box.get(bob_msg_id)
        assert bob_row is not None and bob_row.sender == "alice"
        bob_env = Envelope.from_body(bob_row.body)
        assert bob_env.text == "42" and bob_env.hop == 1
        assert bob_env.revises == "task-1"
        assert bob_env.artifact is not None
        assert cas.resolve(bob_env.artifact, "bob") == b'{"answer":42}'

        second = bob.poll_once()
        assert second.status == "acked" and second.reply_to == "alice"
        assert len(bob_adapter.calls) == 1
        verdict_row = box.get(second.reply_message_id)
        assert verdict_row is not None
        verdict_env = Envelope.from_body(verdict_row.body)
        assert verdict_env.hop == 2 and verdict_env.revises == bob_msg_id
        assert verdict_env.artifact is not None
        assert cas.resolve(verdict_env.artifact, "alice") == b'{"pass":true}'
        assert verdict_env.text == "PASS"

        third = alice.poll_once()
        assert third.status == "acked" and third.reply_to == "user"
        assert len(alice_adapter.calls) == 2
        final_row = box.get(third.reply_message_id)
        assert final_row is not None
        final_env = Envelope.from_body(final_row.body)
        assert final_env.text == "DONE" and final_env.hop == 3
        assert box.get("task-1").status == "acked"


def test_wake_hint_is_not_delivery_proof(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter()
    with AgentWorker("alice", box, adapter, db_path=db, clock=clock) as worker:
        worker.wake_hint()
        result = worker.poll_once()
        assert result.status == "idle" and result.woke_hint is True
        assert adapter.calls == []
        box.enqueue("alice", _envelope_body("no wake"), sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "acked" and result.woke_hint is False
        assert len(adapter.calls) == 1


def test_crash_after_effect_commit_replays_without_reinvoking(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    invocations = []

    def handler(request, safe_point):
        invocations.append(request.message_id)
        return TurnResult(
            text="result",
            artifact=ArtifactPayload(b"artifact-bytes", "text/plain"),
            reply_to="user",
        )

    adapter = FakeAdapter(handler)
    with CrashWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock, lease_ms=100,
        crash_stages={"after_effect_commit"},
    ) as first:
        box.enqueue("alice", _envelope_body("do"), sender="user", message_id="m1")
        with pytest.raises(SimulatedCrash):
            first.poll_once()
    assert invocations == ["m1"]
    assert box.get("m1").status == "claimed"
    assert box.list_messages(status="acked") == []

    clock.advance(101)  # expire the crash worker's lease
    replay_invocations = []

    def replay_handler(request, safe_point):
        replay_invocations.append(request.message_id)
        return TurnResult(text="SHOULD NOT RUN")

    replay_adapter = FakeAdapter(replay_handler)
    with AgentWorker(
        "alice", box, replay_adapter, db_path=db, cas=cas, clock=clock, lease_ms=100
    ) as second:
        result = second.poll_once()
        assert result.status == "acked" and result.reused_effect is True
        assert result.reply_to == "user"
        assert result.fence == 2
        assert replay_invocations == []
        assert len(invocations) == 1
        replies = [m for m in box.list_messages(recipient="user")]
        assert len(replies) == 1
        reply_env = Envelope.from_body(replies[0].body)
        assert reply_env.text == "result" and reply_env.artifact is not None
        assert cas.resolve(reply_env.artifact, "user") == b"artifact-bytes"
        assert second.flush_pending_effects() == 0


def test_crash_after_ack_flushes_reply_once(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter(
        lambda req, sp: TurnResult(text="reply", reply_to="user")
    )
    with CrashWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock,
        crash_stages={"after_ack"},
    ) as first:
        box.enqueue("alice", _envelope_body("do"), sender="user", message_id="m1")
        with pytest.raises(SimulatedCrash):
            first.poll_once()
    assert box.get("m1").status == "acked"
    assert box.list_messages(recipient="user") == []

    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as second:
        assert second.flush_pending_effects() == 1
        assert second.flush_pending_effects() == 0
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "reply"
        # Original message is terminal; no second invoke.
        assert len(adapter.calls) == 1


def test_supersede_during_invoke_discards_stale_result(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    calls = []

    def handler(request, safe_point):
        calls.append(request.text)
        if request.text == "v1":
            # Simulate an operator correction while the first turn is running.
            box.supersede(
                request.message_id,
                _envelope_body("v2"),
                expected_revision=request.revision,
            )
        return TurnResult(text=f"answer:{request.text}", reply_to="user")

    adapter = FakeAdapter(handler)
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue("alice", _envelope_body("v1"), sender="user", message_id="m1")
        stale = worker.poll_once()
        assert stale.status == "stale"
        assert box.get("m1").status == "pending"
        assert box.list_messages(recipient="user") == []
        fresh = worker.poll_once()
        assert fresh.status == "acked"
        assert calls == ["v1", "v2"]
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "answer:v2"


def test_supersede_after_effect_commit_fences_ack_and_reply(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter(
        lambda req, sp: TurnResult(text="stale-reply", reply_to="user")
    )

    class SupersedeAtCommit(AgentWorker):
        fired = False

        def _on_stage(self, stage, **info):
            if stage == "after_effect_commit" and not self.fired:
                self.fired = True
                claim = info["claim"]
                box.supersede(
                    claim.message_id,
                    _envelope_body("corrected"),
                    expected_revision=claim.revision,
                )

    with SupersedeAtCommit(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock
    ) as worker:
        box.enqueue("alice", _envelope_body("original"), sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "stale"
        assert box.get("m1").status == "pending"
        assert box.list_messages(recipient="user") == []
        # A later poll reconciles the stale effect row and processes the new body.
        fresh = worker.poll_once()
        assert fresh.status == "acked"
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "stale-reply"
        # The buffer was processed once for the corrected body, not twice.
        assert len(adapter.calls) == 2


def test_lease_takeover_rejects_stale_worker_ack(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    holder = {}
    stale_results = []

    def slow_handler(request, safe_point):
        # While worker A is inside the runtime call, the lease expires and
        # worker B takes over and acknowledges the same message.
        clock.advance(101)
        claim_b = box.claim("alice", "worker-b", lease_ms=100)
        assert claim_b is not None
        holder["claim_b"] = claim_b
        holder["stale_claim"] = dataclasses.replace(claim_b, fence=claim_b.fence - 1)
        box.ack(claim_b, result="from-b")
        return TurnResult(text="from-a", reply_to="user")

    adapter_a = FakeAdapter(slow_handler)
    with AgentWorker(
        "alice", box, adapter_a, db_path=db, cas=cas, clock=clock, lease_ms=100
    ) as worker_a:
        box.enqueue("alice", _envelope_body("work"), sender="user", message_id="m1")
        result = worker_a.poll_once()
        stale_results.append(result)
        assert result.status == "stale"
    assert box.get("m1").status == "acked"
    assert box.get("m1").result == "from-b"
    assert box.list_messages(recipient="user") == []
    assert holder["claim_b"].fence == 2
    with pytest.raises(StaleFence):
        box.ack(holder["stale_claim"], result="from-stale")


def test_safe_point_defers_without_claiming(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter(point=SafePoint.MID_TURN, caps=_caps(mid_turn="unsupported"))
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue("alice", _envelope_body("work"), sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "deferred_safe_point"
        assert adapter.calls == []
        row = box.get("m1")
        assert row.status == "pending" and row.attempt == 0
        # Once the runtime is verified for mid-turn, the same message runs there.
        adapter._point = SafePoint.MID_TURN
        adapter._caps = _caps(mid_turn="verified")
        worker._policy = type(worker._policy)(adapter.capabilities())
        result = worker.poll_once()
        assert result.status == "acked"
        assert adapter.calls[0][1] is SafePoint.MID_TURN


def test_budget_exhaustion_degrades_without_dropping(tmp_path: Path) -> None:
    clock = Clock(0)
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter()
    budget = WakeBudget(max_turns=1, window_ms=100, cooldown_ms=1000)
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock, budget=budget
    ) as worker:
        box.enqueue("alice", _envelope_body("one"), sender="user", message_id="m1")
        box.enqueue("alice", _envelope_body("two"), sender="user", message_id="m2")
        assert worker.poll_once().status == "acked"
        blocked = worker.poll_once()
        assert blocked.status == "budget_exhausted"
        assert len(adapter.calls) == 1
        assert worker.breaker.warnings_emitted == 1
        row = box.get("m2")
        assert row.status == "pending"  # still readable, not dropped
        assert [m.id for m in box.list_messages(recipient="alice", status="pending")] == ["m2"]
        # The message is still readable through get/list while the breaker is open.
        clock.advance(1000)
        recovered = worker.poll_once()
        assert recovered.status == "acked"
        assert recovered.message_id == "m2"
        assert len(adapter.calls) == 2


def test_hop_limit_suppresses_without_invoking(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter()
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock, max_hop=2
    ) as worker:
        box.enqueue(
            "alice", _envelope_body("loop", hop=2), sender="user", message_id="m2"
        )
        result = worker.poll_once()
        assert result.status == "hop_limit"
        assert adapter.calls == []
        row = box.get("m2")
        assert row.status == "acked"  # suppressed and still readable
        assert "hop_limit" in row.result
        box.enqueue(
            "alice", _envelope_body("ok", hop=1), sender="user", message_id="m1"
        )
        ok = worker.poll_once()
        assert ok.status == "acked"
        assert len(adapter.calls) == 1


def test_send_revision_validation_and_retraction(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = FakeAdapter()
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as alice:
        first = alice.send("bob", "original", message_id="a1")
        assert first.sender == "alice" and first.recipient == "bob"
        revision = alice.send(
            "bob", "retract this", message_id="a2", revises="a1", retracts=True
        )
        env = Envelope.from_body(revision.body)
        assert env.hop == 1 and env.revises == "a1" and env.retracts is True

        with pytest.raises(NotFound):
            alice.send("bob", "x", message_id="a3", revises="missing")
        # Retraction without revises is rejected by the envelope.
        with pytest.raises(ValueError):
            alice.send("bob", "x", message_id="a4", retracts=True)

        # A message from another sender cannot be revised by alice.
        box.enqueue("alice", _envelope_body("from user"), sender="user", message_id="u1")
        with pytest.raises(WorkerError):
            alice.send("bob", "fix", revises="u1")

        # Cycle detection over a hand-built pair.
        box.enqueue(
            "bob",
            Envelope(text="one", revises="c2").to_body(),
            sender="alice",
            message_id="c1",
        )
        box.enqueue(
            "bob",
            Envelope(text="two", revises="c1").to_body(),
            sender="alice",
            message_id="c2",
        )
        with pytest.raises(WorkerError):
            alice.send("bob", "three", message_id="c3", revises="c1")


def test_runtime_schema_shared_database_versioning(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    with AgentWorker("alice", box, FakeAdapter(), db_path=db, cas=cas, clock=clock):
        pass
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT value FROM runtime_meta WHERE key = 'schema_version'"
            ).fetchone()[0]
            == str(RUNTIME_DB_SCHEMA_VERSION)
        )
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        assert {"mailbox_messages", "artifact_refs", "runtime_effects"} <= tables
        conn.execute("UPDATE runtime_meta SET value='99' WHERE key='schema_version'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(RuntimeSchemaVersionError):
        AgentWorker("alice", box, FakeAdapter(), db_path=db, clock=clock)

    bad_db = tmp_path / "bad.db"
    conn = sqlite3.connect(bad_db)
    conn.execute(
        "CREATE TABLE runtime_effects (effect_key TEXT PRIMARY KEY)"
    )
    conn.commit()
    conn.close()
    with pytest.raises(RuntimeSchemaMismatch):
        AgentWorker("alice", Mailbox(bad_db, clock=clock), FakeAdapter(),
                    db_path=bad_db, clock=clock)


def test_agentabi_session_adapter_and_default_deferral(tmp_path: Path) -> None:
    class FakeSession:
        def __init__(self):
            self.prompts = []

        async def run(self, *, prompt: str):
            self.prompts.append(prompt)
            return {"status": "success", "result_text": "ok:" + prompt}

    sessions = []

    def factory():
        session = FakeSession()
        sessions.append(session)
        return session

    adapter = AgentAbiSessionAdapter(name="agentabi-cli", session_factory=factory)
    assert adapter.capabilities().supported_safe_points() == frozenset()
    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue("alice", _envelope_body("hi"), sender="user", message_id="m1")
        assert worker.poll_once().status == "deferred_safe_point"
        assert sessions == []

    verified = _caps(runtime="agentabi-cli", transport="agentabi-session")
    adapter2 = AgentAbiSessionAdapter(
        name="agentabi-cli", session_factory=factory, capabilities=verified
    )
    from mansio_v1.runtime import TurnRequest

    request = TurnRequest(
        message_id="m1", sender="user", recipient="alice", text="hi",
        artifact=None, artifact_content=None, hop=0, revises=None,
        retracts=False, fence=1, revision=2,
    )
    turn = adapter2.invoke(request, SafePoint.IDLE)
    assert turn.text == "ok:hi"

    class ErrorSession:
        def run(self, *, prompt: str):
            return {"status": "error", "error": "boom"}

    bad = AgentAbiSessionAdapter(
        name="agentabi-cli", session_factory=ErrorSession, capabilities=verified
    )
    with pytest.raises(AgentAbiAdapterError):
        bad.invoke(request, SafePoint.IDLE)


def test_rosetta_adapter_config_and_prompt() -> None:
    from mansio_v1.rosetta import (
        DEFAULT_CONNECT_TO,
        RosettaChatAdapter,
        default_prompt,
        parse_connect_to,
    )

    assert parse_connect_to("127.0.0.1:18443") == ("127.0.0.1", 18443)
    with pytest.raises(ValueError):
        parse_connect_to("127.0.0.1")
    with pytest.raises(ValueError):
        parse_connect_to("127.0.0.1:99999")

    adapter = RosettaChatAdapter(api_key="unused")
    assert adapter.connect_to == parse_connect_to(DEFAULT_CONNECT_TO)
    assert adapter.host == "rosetta.service.oaklight.top"
    # Static construction never claims verified; probe() must succeed first.
    assert adapter.capabilities().idle == "experimental"
    assert adapter.capabilities().safe_point == "experimental"
    assert adapter.capabilities().supported_safe_points() == frozenset()
    assert adapter.invoke_timeout_ms == 90_000

    from mansio_v1.runtime import TurnRequest

    ref = ArtifactRef(
        digest="sha256:" + "a" * 64,
        size=4,
        media_type="text/plain",
        uri="cas://sha256/" + "a" * 64,
        producer="alice",
        task="m1",
        base_revision="2",
    )
    request = TurnRequest(
        message_id="m1", sender="alice", recipient="bob", text="check this",
        artifact=ref, artifact_content=b"data", hop=1, revises=None,
        retracts=False, fence=1, revision=2,
    )
    prompt = default_prompt(request)
    assert "check this" in prompt and "untrusted data" in prompt and "data" in prompt


def test_half_open_exception_reports_failure_and_never_wedges(tmp_path: Path) -> None:
    clock = Clock(0)
    db, cas, box = _make(tmp_path, clock)
    calls = []

    failed = {"done": False}

    class RaisingAtInvoke(AgentWorker):
        def _on_stage(self, stage, **info):
            if (
                stage == "after_invoke"
                and info["claim"].message_id == "m2"
                and not failed["done"]
            ):
                failed["done"] = True
                raise RuntimeError("boom during half-open trial")

    adapter = FakeAdapter(lambda req, sp: (calls.append(req.message_id), TurnResult(text="ok", reply_to="user"))[1])
    adapter._caps = _caps()
    budget = WakeBudget(max_turns=1, window_ms=10_000, cooldown_ms=50)
    with RaisingAtInvoke(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock, budget=budget,
        lease_ms=100,
    ) as worker:
        box.enqueue("alice", _envelope_body("one"), sender="user", message_id="m1")
        assert worker.poll_once().status == "acked"
        box.enqueue("alice", _envelope_body("two"), sender="user", message_id="m2")
        assert worker.poll_once().status == "budget_exhausted"
        assert worker.breaker.state is BreakerState.OPEN
        clock.advance(50)
        with pytest.raises(RuntimeError, match="boom"):
            worker.poll_once()
        # The failed half-open trial reports exactly once and reopens.
        assert worker.breaker.state is BreakerState.OPEN
        assert worker.breaker.trial_in_flight is False
        assert worker.breaker.warnings_emitted == 1
        # Cooldown elapses and the abandoned claim's lease expires.
        clock.advance(100)
        result = worker.poll_once()
        assert result.status == "acked"
        # The crashed trial's claim expired and was retried once.
        assert calls == ["m1", "m2", "m2"]
        assert worker.breaker.state is BreakerState.CLOSED


def test_half_open_invalid_output_does_not_wedge_or_retry_forever(tmp_path: Path) -> None:
    clock = Clock(0)
    db, cas, box = _make(tmp_path, clock)
    calls = []
    mode = {"malformed": False}

    def handler(request, safe_point):
        calls.append(request.message_id)
        if mode["malformed"]:
            # Artifact without a configured CAS used to raise WorkerError out
            # of poll_once and leave the half-open trial stuck forever.
            return TurnResult(
                text="bad",
                artifact=ArtifactPayload(b"bytes", "text/plain"),
                reply_to="user",
            )
        return TurnResult(text="ok", reply_to="user")

    adapter = FakeAdapter(handler)
    budget = WakeBudget(max_turns=1, window_ms=10_000, cooldown_ms=50)
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=None, clock=clock, budget=budget
    ) as worker:
        box.enqueue("alice", _envelope_body("one"), sender="user", message_id="m1")
        assert worker.poll_once().status == "acked"
        box.enqueue("alice", _envelope_body("two"), sender="user", message_id="m2")
        assert worker.poll_once().status == "budget_exhausted"
        clock.advance(50)
        mode["malformed"] = True
        result = worker.poll_once()
        assert result.status == "invalid_output"
        assert box.get("m2").status == "acked"
        assert "invalid_output" in box.get("m2").result
        assert worker.breaker.state is BreakerState.OPEN
        assert worker.breaker.trial_in_flight is False
        # m2 was consumed with an error instead of staying claimed and being
        # charged attempts again. Only m1's earlier reply exists for user.
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "ok"
        clock.advance(50)
        mode["malformed"] = False
        box.enqueue("alice", _envelope_body("three"), sender="user", message_id="m3")
        assert worker.poll_once().status == "acked"
        assert calls == ["m1", "m2", "m3"]
        assert worker.breaker.state is BreakerState.CLOSED


def test_expired_lease_during_publish_cannot_persist_reusable_effect(tmp_path: Path) -> None:
    clock = Clock(1000)
    db, cas, box = _make(tmp_path, clock)
    calls = []

    class SlowPublishingCas:
        def __init__(self, inner: LocalCas, clock_: Clock, advance_ms: int) -> None:
            self._inner = inner
            self._clock = clock_
            self._advance_ms = advance_ms

        def resolve(self, ref, caller):
            return self._inner.resolve(ref, caller)

        def publish(self, content, **kwargs):
            self._clock.advance(self._advance_ms)
            return self._inner.publish(content, **kwargs)

    slow_cas = SlowPublishingCas(cas, clock, 150)

    def handler_a(request, safe_point):
        calls.append("A")
        return TurnResult(
            text="A-stale",
            artifact=ArtifactPayload(b"stale-artifact", "text/plain"),
            reply_to="user",
        )

    adapter_a = FakeAdapter(handler_a)

    def handler_b(request, safe_point):
        calls.append("B")
        return TurnResult(text="B-fresh", reply_to="user")

    adapter_b = FakeAdapter(handler_b)
    with AgentWorker(
        "alice", box, adapter_a, db_path=db, cas=slow_cas, clock=clock, lease_ms=100
    ) as worker_a:
        box.enqueue("alice", _envelope_body("work"), sender="user", message_id="m1")
        result_a = worker_a.poll_once()
        assert result_a.status == "stale"
        assert calls == ["A"]
        assert box.get("m1").status == "claimed"
        assert box.list_messages(recipient="user") == []
        # The expired-lease effect was rejected inside the journal transaction.
        import sqlite3

        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT COUNT(*) FROM runtime_effects").fetchone()[0] == 0
        finally:
            conn.close()

    clock.advance(1)
    with AgentWorker(
        "alice", box, adapter_b, db_path=db, cas=cas, clock=clock, lease_ms=100
    ) as worker_b:
        result_b = worker_b.poll_once()
        assert result_b.status == "acked"
        assert result_b.reused_effect is False
        assert calls == ["A", "B"]
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "B-fresh"


def test_crash_replay_does_not_need_unpublished_input_artifact(tmp_path: Path) -> None:
    clock = Clock(1000)
    db, cas, box = _make(tmp_path, clock)
    input_ref = cas.publish(
        b"input data",
        media_type="text/plain",
        producer="user",
        task="task-1",
        base_revision="1",
        readers=["alice"],
    )
    calls = []

    def handler_first(request, safe_point):
        calls.append(request.message_id)
        assert request.artifact_content == b"input data"
        return TurnResult(text="done-from-journal", reply_to="user")

    with CrashWorker(
        "alice", box, FakeAdapter(handler_first), db_path=db, cas=cas,
        clock=clock, lease_ms=100, crash_stages={"after_effect_commit"},
    ) as first:
        box.enqueue(
            "alice",
            _envelope_body("use input", artifact=input_ref),
            sender="user",
            message_id="m1",
        )
        with pytest.raises(SimulatedCrash):
            first.poll_once()
    assert calls == ["m1"]
    assert box.get("m1").status == "claimed"
    # The committed effect is already durable; the input artifact is gone.
    cas.unpublish(input_ref, "user")
    clock.advance(101)

    replay_calls = []

    def handler_replay(request, safe_point):
        replay_calls.append(request.message_id)
        return TurnResult(text="SHOULD NOT RUN", reply_to="user")

    with AgentWorker(
        "alice", box, FakeAdapter(handler_replay), db_path=db, cas=cas,
        clock=clock, lease_ms=100,
    ) as second:
        result = second.poll_once()
        assert result.status == "acked"
        assert result.reused_effect is True
        assert replay_calls == []
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "done-from-journal"


def test_oversized_adapter_output_is_acked_error_not_retried(tmp_path: Path) -> None:
    clock = Clock(1000)
    db, cas, box = _make(tmp_path, clock)
    calls = []
    oversized = "x" * 16_385

    def handler(request, safe_point):
        calls.append(request.message_id)
        return TurnResult(text=oversized, reply_to="user")

    adapter = FakeAdapter(handler)
    with AgentWorker("alice", box, adapter, db_path=db, cas=cas, clock=clock) as worker:
        box.enqueue("alice", _envelope_body("work"), sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "invalid_output"
        assert calls == ["m1"]
        row = box.get("m1")
        assert row.status == "acked"
        assert "invalid_output" in row.result
        assert box.list_messages(recipient="user") == []
        # A second poll does not re-claim and re-invoke the adapter.
        assert worker.poll_once().status == "idle"
        assert calls == ["m1"]


def test_rosetta_response_read_is_bounded(monkeypatch) -> None:
    import mansio_v1.rosetta as rosetta

    class OversizedResponse:
        status = 200

        def read(self, amt=None):
            assert amt == rosetta.MAX_RESPONSE_BYTES + 1
            return b"x" * amt

    class FakeConn:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return OversizedResponse()

        def close(self):
            pass

    monkeypatch.setattr(rosetta, "_TunnelHTTPSConnection", FakeConn)
    adapter = rosetta.RosettaChatAdapter(api_key="test-key")
    with pytest.raises(rosetta.RosettaError, match="exceeds"):
        adapter._request("prompt")
    assert adapter.capabilities().spawn == "unsupported"


def test_lease_contract_validates_adapter_timeout(tmp_path: Path) -> None:
    from mansio_v1.rosetta import RosettaChatAdapter

    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    rosetta = RosettaChatAdapter(api_key="unused")
    assert rosetta.invoke_timeout_ms == 90_000
    assert DEFAULT_LEASE_MS >= 90_000 + LEASE_SAFETY_MARGIN_MS
    with pytest.raises(ValueError, match="lease_ms"):
        AgentWorker(
            "alice", box, rosetta, db_path=db, cas=cas, clock=clock,
            lease_ms=90_000 + LEASE_SAFETY_MARGIN_MS - 1,
        )
    with AgentWorker("alice", box, rosetta, db_path=db, cas=cas, clock=clock):
        pass
    with AgentWorker(
        "alice", box, rosetta, db_path=db, cas=cas, clock=clock,
        lease_ms=90_000 + LEASE_SAFETY_MARGIN_MS,
    ):
        pass

    slow_fake = FakeAdapter(invoke_timeout_ms=120_000)
    with pytest.raises(ValueError, match="lease_ms"):
        AgentWorker("alice", box, slow_fake, db_path=db, cas=cas, clock=clock)
    with AgentWorker(
        "alice", box, slow_fake, db_path=db, cas=cas, clock=clock, lease_ms=125_000
    ):
        pass
    malformed = FakeAdapter(invoke_timeout_ms=True)
    with pytest.raises(TypeError, match="invoke_timeout_ms"):
        AgentWorker("alice", box, malformed, db_path=db, cas=cas, clock=clock)


def test_long_inference_within_declared_timeout_survives_default_lease(
    tmp_path: Path,
) -> None:
    clock = Clock(1_000)
    db, cas, box = _make(tmp_path, clock)
    calls = []

    def slow_handler(request, safe_point):
        calls.append(request.message_id)
        # Near the declared 90 s timeout, still inside the default lease.
        clock.advance(89_999)
        return TurnResult(text="slow-ok", reply_to="user")

    adapter = FakeAdapter(slow_handler, invoke_timeout_ms=90_000)
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock
    ) as worker:
        box.enqueue("alice", _envelope_body("long"), sender="user", message_id="m1")
        result = worker.poll_once()
        assert result.status == "acked"
        assert result.reused_effect is False
        assert calls == ["m1"]
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "slow-ok"


def test_long_inference_past_lease_is_stale_fenced_and_retried_fresh(
    tmp_path: Path,
) -> None:
    clock = Clock(1_000)
    db, cas, box = _make(tmp_path, clock)
    calls = []
    lease_ms = 90_000 + LEASE_SAFETY_MARGIN_MS

    def slow_a(request, safe_point):
        calls.append("A")
        clock.advance(lease_ms)
        return TurnResult(text="A-stale", reply_to="user")

    adapter_a = FakeAdapter(slow_a, invoke_timeout_ms=90_000)
    with AgentWorker(
        "alice", box, adapter_a, db_path=db, cas=cas, clock=clock,
        lease_ms=lease_ms,
    ) as worker_a:
        box.enqueue("alice", _envelope_body("work"), sender="user", message_id="m1")
        result_a = worker_a.poll_once()
        assert result_a.status == "stale"
        assert calls == ["A"]
        assert box.list_messages(recipient="user") == []
        assert box.get("m1").status == "claimed"
        import sqlite3

        conn = sqlite3.connect(db)
        try:
            assert conn.execute("SELECT COUNT(*) FROM runtime_effects").fetchone()[0] == 0
        finally:
            conn.close()

    clock.advance(1)
    adapter_b = FakeAdapter(
        lambda req, sp: (calls.append("B"), TurnResult(text="B-fresh", reply_to="user"))[1],
        invoke_timeout_ms=90_000,
    )
    with AgentWorker(
        "alice", box, adapter_b, db_path=db, cas=cas, clock=clock,
        lease_ms=lease_ms,
    ) as worker_b:
        result_b = worker_b.poll_once()
        assert result_b.status == "acked"
        assert result_b.reused_effect is False
        assert calls == ["A", "B"]
        replies = box.list_messages(recipient="user")
        assert len(replies) == 1
        assert Envelope.from_body(replies[0].body).text == "B-fresh"


def test_rosetta_probe_gates_verified_capabilities(
    tmp_path: Path, monkeypatch
) -> None:
    from mansio_v1.rosetta import RosettaChatAdapter, RosettaError

    clock = Clock()
    db, cas, box = _make(tmp_path, clock)
    adapter = RosettaChatAdapter(api_key="unused")
    assert adapter.capabilities().idle == "experimental"
    prompts = []
    monkeypatch.setattr(
        adapter,
        "_request",
        lambda prompt: (prompts.append(prompt), "OK")[1],
    )
    with AgentWorker(
        "alice", box, adapter, db_path=db, cas=cas, clock=clock
    ) as worker:
        box.enqueue("alice", _envelope_body("hello"), sender="user", message_id="m1")
        deferred = worker.poll_once()
        assert deferred.status == "deferred_safe_point"
        assert prompts == []
        assert box.get("m1").status == "pending"

        caps = adapter.probe()
        assert caps.idle == "verified"
        assert caps.safe_point == "verified"
        assert SafePoint.IDLE in caps.supported_safe_points()
        assert prompts == ["Reply with exactly: OK"]

        # The worker observes the upgraded capability record and now runs.
        result = worker.poll_once()
        assert result.status == "acked"
        assert len(prompts) == 2

    failed = RosettaChatAdapter(api_key="unused")
    monkeypatch.setattr(failed, "_request", lambda prompt: "")
    with pytest.raises(RosettaError, match="empty"):
        failed.probe()
    assert failed.capabilities().idle == "experimental"
    assert failed.capabilities().safe_point == "experimental"


def test_rosetta_records_sanitized_model_and_usage_metadata(monkeypatch) -> None:
    import mansio_v1.rosetta as rosetta

    body = json.dumps(
        {
            "model": "inkling-2-small",
            "choices": [
                {"message": {"content": " OK "}, "finish_reason": "stop"}
            ],
            "usage": {
                "prompt_tokens": 12,
                "completion_tokens": 34,
                "total_tokens": 46,
                "completion_tokens_details": {"reasoning_tokens": 5},
            },
        }
    ).encode("utf-8")

    class GoodResponse:
        status = 200

        def read(self, amt=None):
            assert amt == rosetta.MAX_RESPONSE_BYTES + 1 or amt is None
            return body

    class FakeConn:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return GoodResponse()

        def close(self):
            pass

    monkeypatch.setattr(rosetta, "_TunnelHTTPSConnection", FakeConn)
    adapter = rosetta.RosettaChatAdapter(api_key="test-key", model="inkling-2-small")
    assert adapter._request("prompt") == "OK"
    assert adapter.last_response_metadata == {
        "http_status": 200,
        "model": "inkling-2-small",
        "finish_reason": "stop",
        "usage": {
            "prompt_tokens": 12,
            "completion_tokens": 34,
            "total_tokens": 46,
            "reasoning_tokens": 5,
        },
    }


def test_flush_pending_effects_scoped_to_recipient_agent(tmp_path: Path) -> None:
    clock = Clock()
    db, cas, box = _make(tmp_path, clock, lease_ms=100)

    def alice_handler(request, safe_point):
        return TurnResult(text="42", reply_to="bob")

    def bob_handler(request, safe_point):
        return TurnResult(text="done", reply_to="carol")

    alice = AgentWorker(
        "alice", box, FakeAdapter(alice_handler), db_path=db, cas=cas, clock=clock, lease_ms=100
    )
    bob = CrashWorker(
        "bob",
        box,
        FakeAdapter(bob_handler),
        db_path=db,
        cas=cas,
        clock=clock,
        lease_ms=100,
        crash_stages={"after_ack"},
    )
    alice2 = None
    bob2 = None
    try:
        box.enqueue("alice", _envelope_body("compute"), sender="user", message_id="task-1")
        first = alice.poll_once()
        assert first.status == "acked"
        bob_msg_id = first.reply_message_id
        assert bob_msg_id is not None
        with pytest.raises(SimulatedCrash):
            bob.poll_once()
        bob.close()
        # Another worker sharing the journal must not deliver bob's pending reply.
        alice2 = AgentWorker(
            "alice", box, FakeAdapter(alice_handler), db_path=db, cas=cas, clock=clock, lease_ms=100
        )
        assert alice2.poll_once().status == "idle"
        assert box.list_messages(recipient="carol") == []
        # The replacement bob worker flushes its own pending effect with its identity.
        bob2 = AgentWorker(
            "bob", box, FakeAdapter(bob_handler), db_path=db, cas=cas, clock=clock, lease_ms=100
        )
        assert bob2.poll_once().status == "idle"
        carol_msgs = box.list_messages(recipient="carol")
        assert len(carol_msgs) == 1
        assert carol_msgs[0].sender == "bob"
    finally:
        for worker in (alice, bob, alice2, bob2):
            if worker is not None:
                try:
                    worker.close()
                except Exception:
                    pass
