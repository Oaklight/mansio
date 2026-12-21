"""Narrow runtime adapter contract, safe points, and wake budgets for v1.

The worker owns durable coordination (SQLite mailbox + effect journal).  The
runtime adapter owns exactly one thing: running one agent turn at a safe point
and returning text or an artifact payload.  Adapters do not touch the mailbox,
leases, fences, or the effect journal.

Safe points follow the RFC vocabulary:

* ``IDLE`` (S0): between turns;
* ``TURN_BOUNDARY`` (S1): a turn-complete hook or boundary;
* ``MID_TURN`` (S2): a host primitive that admits input into a running turn.

There is no deliverable point during generation or a tool call (S3).  A
capability status must be ``verified`` before the worker uses that point;
``experimental``, ``theoretical``, and ``unsupported`` do not enable delivery.

Budgets are deterministic and clock-injected.  Exhaustion opens a circuit
breaker and does not drop a message: the worker skips the claim and leaves
the row readable in the mailbox.  The breaker is closed, open, or half-open
(one trial after cooldown).  These numbers are configurable defaults, not a
claim about any particular deployment.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable

from mansio_v1.artifacts import ArtifactRef

CAPABILITY_STATUSES = frozenset({"verified", "experimental", "theoretical", "unsupported"})
_AGENTABI_DIMENSIONS = (
    "runtime",
    "transport",
    "idle",
    "safe_point",
    "queue_next_turn",
    "cancel",
    "resume",
    "spawn",
    "events",
    "hooks",
)
_VERIFIED_ONLY = "verified"


class SafePoint(str, Enum):
    """A moment at which a runtime accepts new input without corrupting state."""

    IDLE = "idle"
    TURN_BOUNDARY = "turn_boundary"
    MID_TURN = "mid_turn"


DEFAULT_LEASE_MS = 120_000
"""Default mailbox lease; covers the default Rosetta 90 s call timeout."""

LEASE_SAFETY_MARGIN_MS = 5_000
"""Extra margin required above an adapter's declared invoke timeout."""


def adapter_invoke_timeout_ms(adapter: object) -> int | None:
    """Return an adapter's declared maximum invoke duration, if any."""
    value = getattr(adapter, "invoke_timeout_ms", None)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise TypeError(
            "adapter invoke_timeout_ms must be a positive integer or None"
        )
    return value


def validate_lease_for_adapter(lease_ms: int, adapter: object) -> None:
    """Reject a lease shorter than the adapter's declared call timeout.

    The adapter contract is optional: an adapter that knows its per-call
    timeout exposes ``invoke_timeout_ms``.  The worker's blocking ``invoke``
    has no heartbeat, so the lease must outlive the call plus a safety margin;
    otherwise a slow turn could lose its lease and be retried concurrently.
    """
    timeout_ms = adapter_invoke_timeout_ms(adapter)
    if timeout_ms is None:
        return
    minimum = timeout_ms + LEASE_SAFETY_MARGIN_MS
    if lease_ms < minimum:
        raise ValueError(
            f"lease_ms={lease_ms} is too short for adapter "
            f"invoke_timeout_ms={timeout_ms}; require at least {minimum} ms "
            f"(timeout + {LEASE_SAFETY_MARGIN_MS} ms margin)"
        )


@dataclass(frozen=True, slots=True)
class RuntimeCapabilities:
    """Capability record in the same shape as agentabi's typed contract.

    Unknown capability values are rejected so a typo cannot silently enable a
    safe point.  ``mid_turn`` is an optional extension: agentabi 0.5.0's audit
    table records ``safe_point`` and ``queue_next_turn`` but not a steer flag.
    """

    runtime: str
    transport: str
    idle: str
    safe_point: str
    queue_next_turn: str
    cancel: str
    resume: str
    spawn: str
    events: str
    hooks: str
    mid_turn: str = "unsupported"

    def __post_init__(self) -> None:
        for name in (
            "runtime",
            "transport",
            "idle",
            "safe_point",
            "queue_next_turn",
            "cancel",
            "resume",
            "spawn",
            "events",
            "hooks",
            "mid_turn",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"capability {name!r} must be a non-empty string")
        for name in (
            "idle",
            "safe_point",
            "queue_next_turn",
            "cancel",
            "resume",
            "spawn",
            "events",
            "hooks",
            "mid_turn",
        ):
            status = getattr(self, name)
            if status not in CAPABILITY_STATUSES:
                raise ValueError(
                    f"unknown capability status {status!r} for {name!r}"
                )

    @classmethod
    def from_agentabi_record(cls, record: Mapping[str, object]) -> RuntimeCapabilities:
        """Build from a mapping shaped like agentabi's RuntimeCapabilities."""
        missing = [name for name in _AGENTABI_DIMENSIONS if name not in record]
        if missing:
            raise ValueError(
                "agentabi capability record is missing: " + ", ".join(missing)
            )
        values: dict[str, str] = {}
        for name in _AGENTABI_DIMENSIONS:
            value = record[name]
            if not isinstance(value, str):
                raise ValueError(f"agentabi capability {name!r} must be a string")
            values[name] = value
        raw_mid = record.get("mid_turn", record.get("steer", "unsupported"))
        if not isinstance(raw_mid, str):
            raise ValueError("agentabi capability 'mid_turn' must be a string")
        return cls(**values, mid_turn=raw_mid)  # type: ignore[arg-type]

    def supports(self, point: SafePoint) -> bool:
        if point is SafePoint.IDLE:
            return self.idle == _VERIFIED_ONLY
        if point is SafePoint.TURN_BOUNDARY:
            return self.safe_point == _VERIFIED_ONLY
        if point is SafePoint.MID_TURN:
            return self.mid_turn == _VERIFIED_ONLY
        return False

    def supported_safe_points(self) -> frozenset[SafePoint]:
        return frozenset(
            point for point in SafePoint if self.supports(point)
        )


@dataclass(frozen=True, slots=True)
class SafePointPolicy:
    """Resolve where an observed runtime may be called, never at S3."""

    capabilities: RuntimeCapabilities

    def resolve(self, observed: SafePoint) -> SafePoint | None:
        """Return the safe point to use now, or None when the worker must defer.

        ``None`` means the runtime is not at a verified safe point; the worker
        must not claim or invoke.  S3 has no enum value and can never resolve.
        """
        if self.capabilities.supports(observed):
            return observed
        if observed is SafePoint.IDLE and self.capabilities.supports(
            SafePoint.TURN_BOUNDARY
        ):
            return SafePoint.TURN_BOUNDARY
        return None


@dataclass(frozen=True, slots=True)
class ArtifactPayload:
    """Artifact bytes returned by an adapter for publication."""

    content: bytes
    media_type: str

    def __post_init__(self) -> None:
        if not isinstance(self.content, (bytes, bytearray, memoryview)):
            raise TypeError("artifact content must be bytes-like")
        object.__setattr__(self, "content", bytes(self.content))
        if not isinstance(self.media_type, str) or not self.media_type:
            raise ValueError("artifact media_type must be a non-empty string")


@dataclass(frozen=True, slots=True)
class TurnRequest:
    """Validated input handed to a runtime adapter."""

    message_id: str
    sender: str
    recipient: str
    text: str
    artifact: ArtifactRef | None
    artifact_content: bytes | None
    hop: int
    revises: str | None
    retracts: bool
    fence: int
    revision: int

    @property
    def base_revision(self) -> str:
        return str(self.revision)


@dataclass(frozen=True, slots=True)
class TurnResult:
    """What an adapter returns for one turn.

    ``reply_to`` routes an optional reply message.  ``artifact`` asks the
    worker to publish bytes through ``LocalCas`` and attach the reference to
    the reply.  ``revises`` is for a retraction or correction; the worker
    defaults a reply's ``revises`` to the triggering message id.
    """

    text: str
    artifact: ArtifactPayload | None = None
    reply_to: str | None = None
    revises: str | None = None
    retracts: bool = False


TRIGGER_MESSAGE_ID = "revises"
"""Placeholder used when an adapter wants the worker to fill the trigger id."""


@runtime_checkable
class RuntimeAdapter(Protocol):
    """Minimal boundary between the durable worker and an agent runtime."""

    @property
    def name(self) -> str: ...

    def capabilities(self) -> RuntimeCapabilities: ...

    @property
    def invoke_timeout_ms(self) -> int | None:
        """Maximum expected duration of one invoke, or None when unknown."""
        ...

    def safe_point(self) -> SafePoint: ...

    def invoke(self, request: TurnRequest, safe_point: SafePoint) -> TurnResult: ...


@dataclass(frozen=True, slots=True)
class WakeBudget:
    """Per-worker wake budget (window) and breaker cooldown."""

    max_turns: int = 6
    window_ms: int = 600_000
    cooldown_ms: int = 60_000

    def __post_init__(self) -> None:
        if self.max_turns < 1:
            raise ValueError("max_turns must be at least 1")
        if self.window_ms <= 0:
            raise ValueError("window_ms must be positive")
        if self.cooldown_ms < 0:
            raise ValueError("cooldown_ms must be non-negative")


class BreakerState(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircularBreakerError(RuntimeError):
    """Internal invariant violation for the breaker state machine."""


@dataclass(slots=True)
class CircuitBreaker:
    """Deterministic wake budget and circuit breaker.

    Closed admits up to ``max_turns`` starts inside a sliding window.  The
    next attempt opens the breaker and increments ``warnings_emitted`` once.
    After ``cooldown_ms`` the breaker is half-open and admits exactly one
    trial; a success closes it, a failure reopens it for another cooldown.
    """

    budget: WakeBudget = field(default_factory=WakeBudget)
    clock: Callable[[], int] | None = None
    _starts: deque[int] = field(default_factory=deque, init=False, repr=False)
    state: BreakerState = field(default=BreakerState.CLOSED, init=False)
    opened_at_ms: int | None = field(default=None, init=False)
    trial_in_flight: bool = field(default=False, init=False)
    warnings_emitted: int = field(default=0, init=False)

    def _now(self) -> int:
        if self.clock is None:
            raise RuntimeError("CircuitBreaker needs an injected clock")
        now = self.clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("clock must return int milliseconds")
        return now

    def _prune(self, now: int) -> None:
        cutoff = now - self.budget.window_ms
        while self._starts and self._starts[0] <= cutoff:
            self._starts.popleft()

    def acquire(self) -> bool:
        """Ask to start one turn.  False means degrade without dropping work."""
        now = self._now()
        if self.state is BreakerState.OPEN:
            if self.opened_at_ms is not None and now - self.opened_at_ms >= self.budget.cooldown_ms:
                self.state = BreakerState.HALF_OPEN
                self.trial_in_flight = True
                return True
            return False
        if self.state is BreakerState.HALF_OPEN:
            return False
        self._prune(now)
        if len(self._starts) >= self.budget.max_turns:
            self.state = BreakerState.OPEN
            self.opened_at_ms = now
            self.warnings_emitted += 1
            return False
        self._starts.append(now)
        return True

    def report(self, success: bool) -> None:
        """Report the outcome of an admitted turn."""
        if self.state is BreakerState.HALF_OPEN:
            if not self.trial_in_flight:
                raise CircularBreakerError("no half-open trial is in flight")
            self.trial_in_flight = False
            if success:
                self.state = BreakerState.CLOSED
                self.opened_at_ms = None
                self._starts.clear()
            else:
                self.state = BreakerState.OPEN
                self.opened_at_ms = self._now()
            return
        if self.state is BreakerState.CLOSED:
            return
        raise CircularBreakerError("report() called while breaker is open")

    def reset(self) -> None:
        """Explicit operator reset (RFC: the breaker never self-rearms fully)."""
        self.state = BreakerState.CLOSED
        self.opened_at_ms = None
        self.trial_in_flight = False
        self._starts.clear()


__all__ = [
    "CAPABILITY_STATUSES",
    "DEFAULT_LEASE_MS",
    "LEASE_SAFETY_MARGIN_MS",
    "ArtifactPayload",
    "BreakerState",
    "CircuitBreaker",
    "CircularBreakerError",
    "RuntimeAdapter",
    "RuntimeCapabilities",
    "SafePoint",
    "SafePointPolicy",
    "TRIGGER_MESSAGE_ID",
    "TurnRequest",
    "TurnResult",
    "WakeBudget",
    "adapter_invoke_timeout_ms",
    "validate_lease_for_adapter",
]
