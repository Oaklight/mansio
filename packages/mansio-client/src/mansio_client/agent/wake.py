"""Runtime-neutral idle-wake capability declarations.

The wake *effect* is the same across runtimes: a directed message starts a
turn in an idle session within a declared bound.  The *mechanism* differs and
must be evidence-backed.  A runtime is ``verified`` only after a real idle
wake passed conformance; ``experimental`` means a path exists but is not yet
proven; ``unsupported`` means no native path is known and the limitation must
be visible rather than emulated silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Protocol

WakeStatus = Literal["verified", "experimental", "unsupported"]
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
    ) -> int:
        from .watch import format_wakeup

        print(format_wakeup(messages, session_id), file=stream)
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
