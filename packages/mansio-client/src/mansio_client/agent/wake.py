"""Runtime-neutral idle-wake capability declarations.

The wake *effect* is the same across runtimes: a directed message starts a
turn in an idle session within a declared bound.  The *mechanism* differs and
must be evidence-backed.  A runtime is ``verified`` only after a real idle
wake passed conformance; ``experimental`` means a path exists but is not yet
proven; ``unsupported`` means no native path is known and the limitation must
be visible rather than emulated silently.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from . import tag
from .tier import Tier, TierDirective

WakeStatus = Literal["verified", "experimental", "unsupported"]
WakePath = Literal["native_turn", "hook_rearm", "daemon", "scheduled", "tmux", "next_turn_only"]
WAKE_PRIORITY: tuple[WakePath, ...] = (
    "native_turn",
    "hook_rearm",
    "daemon",
    "scheduled",
    "tmux",
    "next_turn_only",
)
WAKE_EXIT_CODE = 2


@dataclass(frozen=True)
class WakeCapability:
    """One runtime's declared idle-wake status and evidence."""

    runtime: str
    status: WakeStatus
    mechanism: str
    evidence: str
    evidence_date: str

    def summary(self) -> str:
        """Return a one-line status suitable for ``doctor`` output."""
        return f"{self.status}: {self.mechanism} (evidence: {self.evidence}, {self.evidence_date})"


CAPABILITIES: dict[str, WakeCapability] = {
    "claude-code": WakeCapability(
        runtime="claude-code",
        status="verified",
        mechanism="managed Stop hook with asyncRewake running `mansio-agent watch`",
        evidence="manual idle wake observed on tester1/tester2",
        evidence_date="2026-12-05",
    ),
    "codex": WakeCapability(
        runtime="codex",
        status="verified",
        mechanism=(
            "async `Stop` hook -> `mansio-agent codex-stop-hook` -> "
            "`codex queue --thread <session_id> --message <fixed prompt>`; "
            "the handler field is `async`, and exit 2 alone does not start a turn"
        ),
        evidence=(
            "T67 live TUI conformance on codex-cli 0.162.1: one Stop hook "
            "consumed a message and one codex queue turn started; no wake "
            "loop after 15 s; clean shutdown; implicit MCP session read of a "
            "directed DM"
        ),
        evidence_date="2026-12-05",
    ),
    "opencode": WakeCapability(
        runtime="opencode",
        status="verified",
        mechanism=(
            "managed plugin on `session.idle` -> `mansio-agent watch` -> "
            "`client.session.prompt` in the same session"
        ),
        evidence=(
            "T75 live conformance on opencode 1.19.0 (2026-12-06): an idle "
            "headless `opencode serve` session consumed a peer message through "
            "`mansio-agent watch` and produced a new model turn containing that "
            "message; TUI and long-idle re-arm remain unverified"
        ),
        evidence_date="2026-12-06",
    ),
    "agy": WakeCapability(
        runtime="agy",
        status="verified",
        mechanism=(
            "managed `Stop` hook -> `mansio-agent agy-stop-hook` -> "
            '`mansio-agent watch` -> `{"decision":"continue","reason":...}`'
        ),
        evidence=(
            "T75 live conformance on agy 1.5.25 (2026-12-06): project and user "
            "`Stop` hooks consumed a peer message and produced a second model "
            "turn in the same conversation; the handler guards on "
            "`executionNum == 0`. This is turn-boundary wake, not true idle wake"
        ),
        evidence_date="2026-12-06",
    ),
    "pi": WakeCapability(
        runtime="pi",
        status="verified",
        mechanism=(
            "extension bridge on a Unix socket -> `pi.sendMessage(..., triggerTurn:true)`; "
            "`pi --mode rpc` fallback for a given session id"
        ),
        evidence=(
            "live probe on pi 1.2.0 (2026-12-07, `wake-probe-pi`, token echo): the "
            "shipped extension bridge woke an idle session; the RPC fallback was not "
            "exercised in that probe"
        ),
        evidence_date="2026-12-07",
    ),
    "generic": WakeCapability(
        runtime="generic",
        status="experimental",
        mechanism="`mansio-agent watch` plus a PTY/tmux supervisor; no host injection",
        evidence="design/COORDINATOR_WAKEUP.md; no conformance run",
        evidence_date="2026-12-05",
    ),
}


def capability(runtime: str) -> WakeCapability | None:
    """Return the declared capability for *runtime*, if any."""
    return CAPABILITIES.get(runtime)


class WakeHost(Protocol):
    """The two host-specific pieces: resolve a session and inject a turn."""

    name: str

    def resolve_session(self, *, explicit: str | None, stdin: Any | None) -> str | None: ...

    def inject(
        self,
        messages: list[tuple[str, Any]],
        session_id: str | None,
        *,
        stream: Any,
        tier: Tier | None = None,
    ) -> int: ...


class _StopHookWakeHost:
    """Shared implementation for hosts that wake through a command exit code."""

    name = ""

    def resolve_session(self, *, explicit: str | None, stdin: Any | None) -> str | None:
        from .watch import resolve_watch_session

        return resolve_watch_session(self.name or None, explicit=explicit, stdin=stdin)

    def inject(
        self,
        messages: list[tuple[str, Any]],
        session_id: str | None,
        *,
        stream: Any,
        tier: Tier | None = None,
    ) -> int:
        from .watch import format_wakeup

        print(format_wakeup(messages, session_id, tier=tier), file=stream)
        return WAKE_EXIT_CODE


class ClaudeCodeWakeHost(_StopHookWakeHost):
    """Claude Code: ``Stop`` + ``asyncRewake``; exit code 2 starts the turn."""

    name = "claude"


class CodexWakeHost(_StopHookWakeHost):
    """Codex: emit the payload and exit 2; an async ``Stop`` wrapper queues it.

    Codex has a per-turn ``Stop`` hook, but its handler field is ``async``
    (not ``asyncRewake``), and exit code 2 alone does not start a turn.  The
    wrapper must run ``codex queue --thread <session_id>`` to inject the
    turn.  Live conformance passed on codex-cli 0.162.1 (T67, 2026-12-05).
    """

    name = "codex"


class PlainWakeHost(_StopHookWakeHost):
    """Generic wrapper target: emit the payload and let the wrapper inject it."""

    name = "plain"


def host_for(poll_format: str) -> WakeHost:
    """Return the host adapter for *poll_format*.

    The adapter owns only session resolution and turn injection.  Polling,
    cursor handling, locking, sanitization, and payload rendering stay in the
    shared watcher core.
    """
    if poll_format == "claude":
        return ClaudeCodeWakeHost()
    if poll_format == "codex":
        return CodexWakeHost()
    return PlainWakeHost()


# ── manifest-driven routing and receipts ─────────────────────────────────

ReceiptState = Literal["pending", "enqueued", "processed", "failed"]
PROCESSED_SOURCES = frozenset({"turn/completed", "echo", "explicit echo"})


@dataclass
class Receipt:
    """Delivery state for one message id.

    An enqueue ACK only means the wake was queued.  ``processed`` requires an
    explicit ``turn/completed`` event or an explicit echo; a failed delivery
    stays pending and is never retried by this module.
    """

    message_id: str
    state: ReceiptState = "pending"
    error: str | None = None
    processed_by: str | None = None

    @property
    def is_pending(self) -> bool:
        """Whether the message still needs handling."""
        return self.state != "processed"

    @property
    def is_processed(self) -> bool:
        """Whether a turn completion or explicit echo was observed."""
        return self.state == "processed"

    def enqueue(self) -> None:
        """Record an enqueue ACK; this does not acknowledge processing."""
        if not self.is_pending:
            return
        self.state = "enqueued"
        self.error = None

    def fail(self, error: str) -> None:
        """Record a failed attempt while keeping the message pending."""
        if not self.is_pending:
            return
        self.state = "failed"
        self.error = error

    def processed(self, source: str) -> None:
        """Mark the message processed, only for a real completion signal.

        Args:
            source: ``turn/completed`` or an explicit echo.

        Raises:
            ValueError: If *source* is not a completion signal.
        """
        if source not in PROCESSED_SOURCES:
            raise ValueError(f"not a processed ACK source: {source!r}")
        self.state = "processed"
        self.processed_by = source
        self.error = None


@dataclass
class ReceiptLedger:
    """In-memory receipt state keyed by message id."""

    _receipts: dict[str, Receipt] = field(default_factory=dict)

    def receipt(self, message_id: str) -> Receipt:
        """Return the receipt for *message_id*, creating a pending one."""
        return self._receipts.setdefault(message_id, Receipt(message_id))

    def enqueue(self, message_id: str) -> Receipt:
        """Record that a wake was successfully enqueued."""
        receipt = self.receipt(message_id)
        receipt.enqueue()
        return receipt

    def fail(self, message_id: str, error: str) -> Receipt:
        """Record a failed delivery; the message remains pending."""
        receipt = self.receipt(message_id)
        receipt.fail(error)
        return receipt

    def processed(self, message_id: str, source: str) -> Receipt:
        """Record a processed ACK from a completion event or explicit echo."""
        receipt = self.receipt(message_id)
        receipt.processed(source)
        return receipt

    def pending(self) -> list[Receipt]:
        """Return unprocessed receipts, including enqueued and failed ones."""
        return [receipt for receipt in self._receipts.values() if receipt.is_pending]

    def is_processed(self, message_id: str) -> bool:
        """Whether *message_id* has a processed ACK."""
        receipt = self._receipts.get(message_id)
        return receipt is not None and receipt.is_processed


def manifest_for(runtime: str) -> Any | None:
    """Look up a runtime manifest in config without requiring Agent A's API.

    The manifest may be exposed by a getter or a mapping.  ``None`` means
    the runtime has no manifest, in which case routers use explicit inputs.
    """
    from . import config

    for name in ("manifest_for", "runtime_manifest", "get_manifest"):
        getter = getattr(config, name, None)
        if callable(getter):
            try:
                found = getter(runtime)
            except (KeyError, LookupError, ValueError, TypeError):
                continue
            if found is not None:
                return found
    for name in ("MANIFESTS", "RUNTIME_MANIFESTS", "MANIFESTS_BY_RUNTIME", "RUNTIME_MANIFEST"):
        table = getattr(config, name, None)
        if isinstance(table, dict) and runtime in table:
            return table[runtime]
    return None


def manifest_wake(manifest: Any | None) -> str | None:
    """Return the declared wake path of *manifest*, if any."""
    if manifest is None:
        return None
    value = manifest.get("wake") if isinstance(manifest, dict) else getattr(manifest, "wake", None)
    if not isinstance(value, str) or not value:
        return None
    return "scheduled" if value == "poll" else value


def manifest_tiers(manifest: Any | None) -> frozenset[Tier]:
    """Return the native tiers declared by *manifest*."""
    if manifest is None:
        return frozenset()
    value = (
        manifest.get("tier_support")
        if isinstance(manifest, dict)
        else getattr(manifest, "tier_support", None)
    )
    if value is None or isinstance(value, (str, bytes)):
        return frozenset()
    tiers: set[Tier] = set()
    for item in value:
        try:
            tiers.add(Tier.from_value(item))
        except ValueError:
            continue
    return frozenset(tiers)


def resolve_tier(
    requested: Tier | str,
    manifest: Any | None = None,
    *,
    trigger_turn: bool | None = None,
) -> TierDirective:
    """Resolve a tier against a manifest, degrading when unsupported."""
    if manifest is None:
        return TierDirective.of(requested, trigger_turn=trigger_turn)
    return TierDirective.of(
        requested, tier_support=manifest_tiers(manifest), trigger_turn=trigger_turn
    )


@dataclass(frozen=True)
class WakeRoute:
    """The chosen wake path and why it won."""

    path: WakePath
    declared: str | None
    reason: str


def route(
    manifest: Any | None = None,
    *,
    available: Iterable[str] | None = None,
    handlers: dict[str, Callable[[], Any]] | None = None,
) -> WakeRoute:
    """Pick a wake path in manifest-first, priority-fallback order.

    The declared path wins when it is available.  Otherwise the priority is
    ``native_turn`` → ``hook_rearm`` → ``daemon`` → ``scheduled``/poll →
    ``tmux`` → ``next_turn_only``.  No handler is invoked here.

    Args:
        manifest: Runtime manifest exposing ``wake`` and ``tier_support``.
        available: Paths the caller can actually use.  Defaults to handler
            keys, or just the declared path when no handlers are given.
        handlers: Optional path-to-callable map; used to infer availability.

    Returns:
        The selected route.  ``next_turn_only`` is the last safe fallback.
    """
    declared = manifest_wake(manifest)
    if available is not None:
        usable = {str(value) for value in available}
    elif handlers is not None:
        usable = {str(value) for value in handlers}
    elif declared is not None:
        usable = {declared}
    else:
        usable = set()
    usable.discard("poll")
    if "poll" in (handlers or {}):
        usable.add("scheduled")

    candidates: list[WakePath] = []
    if declared in WAKE_PRIORITY and declared in usable:
        candidates.append(declared)
    candidates.extend(path for path in WAKE_PRIORITY if path not in candidates)
    for path in candidates:
        if path in usable:
            reason = "declared" if path == declared else "fallback"
            return WakeRoute(path=path, declared=declared, reason=reason)
    return WakeRoute(path="next_turn_only", declared=declared, reason="no available wake path")


def dispatch(
    manifest: Any | None,
    *,
    message_id: str,
    handlers: dict[str, Callable[[], Any]],
    ledger: ReceiptLedger | None = None,
    available: Iterable[str] | None = None,
) -> tuple[WakeRoute, Receipt]:
    """Attempt one wake without retrying failed side effects.

    A successful *enqueue* is recorded only after its handler returns.  The
    receipt stays pending until someone records ``turn/completed`` or an
    explicit echo through :meth:`ReceiptLedger.processed`.

    Args:
        manifest: Runtime manifest used for path selection.
        message_id: Id used as the receipt's dedupe key.
        handlers: Path-to-callable map.  A handler may return a
            :class:`Receipt`; any other return value counts as an enqueue ACK.
        ledger: Receipt store.  A new one is used when omitted.
        available: Optional explicit path availability.

    Returns:
        The chosen route and its receipt.
    """
    receipts = ledger if ledger is not None else ReceiptLedger()
    decision = route(manifest, available=available, handlers=handlers)
    handler = handlers.get(decision.path)
    if handler is None:
        return decision, receipts.receipt(message_id)
    try:
        result = handler()
    except Exception as exc:  # one attempt only; no side-effect replay
        return decision, receipts.fail(message_id, f"{type(exc).__name__}: {exc}")
    if isinstance(result, Receipt):
        if result.message_id != message_id:
            result.message_id = message_id
        receipts._receipts[message_id] = result
        return decision, result
    return decision, receipts.enqueue(message_id)


def deliver_tagged(
    messages: list[tuple[str, Any]],
    *,
    tier: Tier | str,
    session_id: str | None,
    deliver: Callable[[str], Any],
    ledger: ReceiptLedger | None = None,
    seen: set[str] | None = None,
) -> ReceiptLedger:
    """Deliver tagged text once per message id and record each result.

    The caller owns any mark-read call: this function only renders text and
    reports receipts.  An id enters the dedupe set only after *deliver*
    succeeds, so a failed delivery stays pending and is not silently dropped.
    There is no retry loop; the caller decides whether to try again.

    Args:
        messages: ``(channel, message)`` pairs in delivery order.
        tier: Tier that sets the tag and injection size.
        session_id: Session written into each tag.
        deliver: Callable that accepts one rendered text payload.
        ledger: Receipt store; a new one is used when omitted.
        seen: Optional id dedupe set shared across calls.

    Returns:
        The ledger with one receipt per attempted message id.
    """
    receipts = ledger if ledger is not None else ReceiptLedger()
    known = set() if seen is None else seen
    for channel, message in messages:
        message_id = str(getattr(message, "id", ""))
        if message_id and message_id in known:
            continue
        text = tag.format_tagged_wakeup([(channel, message)], tier, session_id)
        try:
            deliver(text)
        except Exception as exc:
            receipts.fail(message_id, f"{type(exc).__name__}: {exc}")
            continue
        if message_id:
            known.add(message_id)
        receipts.enqueue(message_id)
    return receipts
