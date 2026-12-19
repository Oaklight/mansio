"""Deterministic tests for envelope, capabilities, safe points, budget."""

from __future__ import annotations

import pytest

from mansio_v1.agentabi_adapter import capabilities_from_agentabi
from mansio_v1.envelope import MAX_HOP, Envelope, EnvelopeError
from mansio_v1.runtime import (
    BreakerState,
    CircuitBreaker,
    RuntimeCapabilities,
    SafePoint,
    SafePointPolicy,
    WakeBudget,
)


class Clock:
    def __init__(self, now_ms: int = 1_000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


def _artifact_ref():
    from mansio_v1.artifacts import publish_reference

    return publish_reference(
        b"payload",
        media_type="application/json",
        uri="cas://sha256/example",
        producer="alice",
        task="task-1",
        base_revision="2",
    )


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


def test_envelope_roundtrip_and_validation() -> None:
    ref = _artifact_ref()
    env = Envelope(text="hello", artifact=ref, hop=2, revises="m1")
    parsed = Envelope.from_body(env.to_body())
    assert parsed == env
    assert parsed.next_hop() == 3

    assert Envelope(text="x", revises="m1", retracts=True, hop=0).retracts is True

    with pytest.raises(EnvelopeError):
        Envelope(text="x", retracts=True)
    with pytest.raises(EnvelopeError):
        Envelope(text="", revises="m1", retracts=True)
    with pytest.raises(EnvelopeError):
        Envelope(text="x", hop=-1)
    with pytest.raises(EnvelopeError):
        Envelope(text="x", hop=MAX_HOP)
    with pytest.raises(EnvelopeError):
        Envelope(text="x", hop=True)  # type: ignore[arg-type]
    with pytest.raises(EnvelopeError):
        Envelope(text="x", revises="")
    with pytest.raises(EnvelopeError):
        Envelope(text="x", schema_version=2)
    with pytest.raises(EnvelopeError):
        Envelope.from_body("not json")
    with pytest.raises(EnvelopeError):
        Envelope.from_dict(
            {
                "schema_version": 1,
                "text": "x",
                "artifact": None,
                "hop": 0,
                "revises": None,
                "retracts": False,
                "extra": 1,
            }
        )
    with pytest.raises(EnvelopeError):
        Envelope.from_dict({"schema_version": 1, "text": "x"})


def test_agentabi_capability_conversion_and_verified_policy() -> None:
    record = {
        "runtime": "codex",
        "transport": "peer-app-server",
        "idle": "verified",
        "safe_point": "verified",
        "queue_next_turn": "unsupported",
        "cancel": "verified",
        "resume": "verified",
        "spawn": "verified",
        "events": "verified",
        "hooks": "theoretical",
    }
    caps = capabilities_from_agentabi(record)
    assert caps.runtime == "codex"
    assert caps.supported_safe_points() == frozenset(
        {SafePoint.IDLE, SafePoint.TURN_BOUNDARY}
    )
    with pytest.raises(ValueError):
        capabilities_from_agentabi({"runtime": "codex"})
    with pytest.raises(ValueError):
        capabilities_from_agentabi({**record, "idle": "probably"})
    with pytest.raises(ValueError):
        _caps(idle="maybe")

    steer = capabilities_from_agentabi({**record, "steer": "verified"})
    assert steer.supports(SafePoint.MID_TURN)

    for status in ("experimental", "theoretical", "unsupported"):
        cap = _caps(idle=status, safe_point=status, mid_turn=status)
        assert cap.supported_safe_points() == frozenset()
        policy = SafePointPolicy(cap)
        assert policy.resolve(SafePoint.IDLE) is None
        assert policy.resolve(SafePoint.TURN_BOUNDARY) is None
        assert policy.resolve(SafePoint.MID_TURN) is None

    # Never deliver into a running turn unless the mid-turn primitive is verified.
    running = _caps(idle="unsupported", safe_point="verified")
    policy = SafePointPolicy(running)
    assert policy.resolve(SafePoint.MID_TURN) is None
    assert policy.resolve(SafePoint.IDLE) is SafePoint.TURN_BOUNDARY
    verified_running = _caps(mid_turn="verified")
    assert SafePointPolicy(verified_running).resolve(SafePoint.MID_TURN) is SafePoint.MID_TURN


def test_circuit_breaker_budget_half_open_and_window_edge() -> None:
    clock = Clock(0)
    breaker = CircuitBreaker(
        budget=WakeBudget(max_turns=2, window_ms=100, cooldown_ms=50),
        clock=clock,
    )
    assert breaker.acquire() is True  # t=0
    clock.advance(10)
    assert breaker.acquire() is True  # t=10
    clock.advance(10)
    assert breaker.acquire() is False  # t=20 -> opens
    assert (breaker.state, breaker.warnings_emitted) == (BreakerState.OPEN, 1)
    assert breaker.acquire() is False  # still open, no extra warning
    assert breaker.warnings_emitted == 1
    clock.advance(49)  # t=69, cooldown ends at 70
    assert breaker.acquire() is False
    clock.advance(1)  # t=70
    assert breaker.acquire() is True  # one half-open trial
    assert breaker.state is BreakerState.HALF_OPEN
    assert breaker.acquire() is False
    breaker.report(False)
    assert breaker.state is BreakerState.OPEN
    assert breaker.opened_at_ms == 70
    clock.advance(50)
    assert breaker.acquire() is True
    breaker.report(True)
    assert breaker.state is BreakerState.CLOSED
    # Fresh window after close.
    assert breaker.acquire() is True

    # Window edge: starts at 0 are pruned at t=window, not at t=window-1.
    edge_clock = Clock(0)
    edge = CircuitBreaker(
        budget=WakeBudget(max_turns=1, window_ms=100, cooldown_ms=0),
        clock=edge_clock,
    )
    assert edge.acquire() is True
    edge_clock.advance(99)
    assert edge.acquire() is False  # opens at 99
    edge_clock.advance(1)  # t=100, cooldown 0 -> half-open trial
    assert edge.acquire() is True
    edge.report(True)
    assert edge.state is BreakerState.CLOSED
    edge_clock.advance(0)
    assert edge.acquire() is True
