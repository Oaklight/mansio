"""Handle one agy ``Stop`` hook.

agy runs ``Stop`` handlers synchronously at the end of a turn.  This handler
checks the one-continuation guard, waits for one Mansio message with the shared
watcher, and emits ``{"decision": "continue", ...}`` only when a message was
consumed.  The token stays in the inherited environment or installed config;
message content stays out of argv.
"""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Callable
from typing import Any

from mansio_client.env import env_or, validate_session_id

from . import config, poll, watch

Watcher = Callable[..., int]


def _timeout(stream: Any) -> float | None:
    """Read the watcher timeout, defaulting below agy's 30 s hook limit."""
    raw = env_or("MANSIO_WAKE_TIMEOUT")
    if raw is None or not raw.strip():
        return config.AGY_STOP_WAKE_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        print("mansio-agent agy-stop-hook: MANSIO_WAKE_TIMEOUT must be a number", file=stream)
        return None
    if value <= 0:
        print("mansio-agent agy-stop-hook: MANSIO_WAKE_TIMEOUT must be positive", file=stream)
        return None
    return value


def _conversation_id(payload: dict[str, Any] | None) -> str | None:
    """Return a validated agy ``conversationId`` from a hook payload."""
    if not payload:
        return None
    value = payload.get("conversationId")
    if not isinstance(value, str) or not value:
        return None
    return validate_session_id(value)


def _should_wait(payload: dict[str, Any] | None) -> bool:
    """Whether this Stop is the first, clean end of a turn."""
    if not payload:
        return False
    event = payload.get("hookEventName")
    if event not in (None, "Stop"):
        return False
    execution_num = payload.get("executionNum", 0)
    if execution_num != 0:
        return False
    if payload.get("fullyIdle") is False:
        return False
    reason = payload.get("terminationReason")
    return reason in (None, "", "NO_TOOL_CALL")


def _empty(stream: Any) -> None:
    print("{}", file=stream)


def run(
    *,
    stdin: Any | None = None,
    stdout: Any | None = None,
    stderr: Any | None = None,
    timeout: float | None = None,
    channels: list[str] | None = None,
    arm_at_head: bool = False,
    watcher: Watcher | None = None,
) -> int:
    """Handle an agy Stop payload from stdin and return a process exit code.

    Args:
        stdin: Hook JSON stream; defaults to ``sys.stdin``.
        stdout: Hook response stream; defaults to ``sys.stdout``.
        stderr: Diagnostic stream; defaults to ``sys.stderr``.
        timeout: Watcher lifetime; defaults to ``MANSIO_WAKE_TIMEOUT`` or 20 s.
        channels: Explicit channels, or ``None`` for all non-system channels.
        arm_at_head: Skip the first-arm backlog when true.
        watcher: Watcher implementation, injected by tests.

    Returns:
        Always ``0``.  agy treats malformed or failed hooks as fail-open, so a
        failure emits ``{}`` and a diagnostic rather than breaking the turn.
    """
    out = sys.stdout if stdout is None else stdout
    err = sys.stderr if stderr is None else stderr
    payload = poll.read_hook_payload(stdin)
    if not _should_wait(payload):
        _empty(out)
        return 0

    try:
        session_id = _conversation_id(payload)
    except ValueError as exc:
        print(f"mansio-agent agy-stop-hook: invalid conversationId: {exc}", file=err)
        _empty(out)
        return 0
    if session_id is None:
        _empty(out)
        return 0

    resolved_timeout = _timeout(err) if timeout is None else timeout
    if resolved_timeout is None:
        _empty(out)
        return 0

    captured = io.StringIO()
    watch_runner = watch.run if watcher is None else watcher
    try:
        code = watch_runner(
            poll_format="plain",
            runtime="agy",
            channels=channels,
            token=None,
            timeout=resolved_timeout,
            interval=watch.DEFAULT_INTERVAL_SECONDS,
            session_id=session_id,
            arm_at_head=arm_at_head,
            stdin=io.StringIO(""),
            stderr=captured,
        )
    except Exception as exc:
        print(f"mansio-agent agy-stop-hook: watcher failed: {exc}", file=err)
        _empty(out)
        return 0

    wake_text = captured.getvalue()
    if code == watch.WAKE_EXIT_CODE and wake_text.strip():
        print(json.dumps({"decision": "continue", "reason": wake_text}), file=out)
        return 0
    if code not in (0, watch.WAKE_EXIT_CODE):
        print(f"mansio-agent agy-stop-hook: watcher exited {code}", file=err)
    _empty(out)
    return 0
