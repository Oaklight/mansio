"""Handle one Codex ``Stop`` hook.

Codex runs a Stop command asynchronously after a turn.  Exit code 2 alone does
not start a turn, so this handler waits with the shared watcher and, only after
the watcher consumes a message, calls ``codex queue`` with a fixed prompt.  The
token stays in the inherited environment or installed config; message content
stays out of argv.
"""

from __future__ import annotations

import io
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from mansio_client.env import env_or

from . import config, poll, watch

WAKE_PROMPT = (
    "[mansio] Wakeup: the Stop watcher consumed new message(s) and advanced "
    "the cursor. Use mansio_read on your subscribed channels before stopping."
)
QUEUE_COMMAND = "codex"
Watcher = Callable[..., int]
Queue = Callable[[str], int]


def _timeout(stream: Any) -> float | None:
    """Read the watcher timeout, defaulting below Codex's 600 s host limit."""
    raw = env_or("MANSIO_WAKE_TIMEOUT")
    if raw is None or not raw.strip():
        return config.CODEX_STOP_WAKE_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        print(
            "mansio-agent codex-stop-hook: MANSIO_WAKE_TIMEOUT must be a number",
            file=stream,
        )
        return None
    if value <= 0:
        print(
            "mansio-agent codex-stop-hook: MANSIO_WAKE_TIMEOUT must be positive",
            file=stream,
        )
        return None
    return value


def _queue_wake(session_id: str) -> int:
    """Ask Codex to start a new turn in *session_id* with the fixed prompt."""
    argv = [
        QUEUE_COMMAND,
        "queue",
        "--thread",
        session_id,
        "--message",
        WAKE_PROMPT,
    ]
    try:
        completed = subprocess.run(
            argv,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        print(
            f"mansio-agent codex-stop-hook: cannot run codex queue: {exc}",
            file=sys.stderr,
        )
        return 1
    if completed.returncode != 0:
        print(
            f"mansio-agent codex-stop-hook: codex queue failed for thread {session_id}",
            file=sys.stderr,
        )
        return 1
    return 0


def run(
    *,
    stdin: Any | None = None,
    stderr: Any | None = None,
    timeout: float | None = None,
    arm_at_head: bool = False,
    channels: list[str] | None = None,
    watcher: Watcher | None = None,
    queue: Queue | None = None,
) -> int:
    """Handle a Stop payload from stdin and return a process exit code.

    Args:
        stdin: Hook JSON stream; defaults to ``sys.stdin``.
        stderr: Diagnostic stream; defaults to ``sys.stderr``.
        timeout: Watcher lifetime; defaults to ``MANSIO_WAKE_TIMEOUT`` or 590 s.
        arm_at_head: Skip the first-arm backlog when true.
        watcher: Watcher implementation, injected by tests.
        queue: ``codex queue`` implementation, injected by tests.

    Returns:
        ``0`` for no message, a queued wake, a missing/malformed session id,
        or a watcher blocked by another scope's lock; non-zero when the
        watcher or ``codex queue`` fails.
    """
    stream = sys.stderr if stderr is None else stderr
    payload = poll.read_hook_payload(stdin)
    session_id = poll.payload_session_id(payload)
    if session_id is None:
        return 0
    poll.remember_codex_session("codex", payload, session_id)

    resolved_timeout = _timeout(stream) if timeout is None else timeout
    if resolved_timeout is None:
        return 1

    watch_runner = watch.run if watcher is None else watcher
    queue_runner = _queue_wake if queue is None else queue
    code = watch_runner(
        poll_format="codex",
        channels=channels if channels is not None else poll.parse_channels(None),
        token=None,
        timeout=resolved_timeout,
        interval=watch.DEFAULT_INTERVAL_SECONDS,
        session_id=session_id,
        arm_at_head=arm_at_head,
        stdin=io.StringIO(""),
        stderr=io.StringIO(),
    )
    if code == 0:
        return 0
    if code == watch.WATCHER_BUSY_EXIT_CODE:
        # Another scope's watcher owns the wake for this session.
        return 0
    if code != watch.WAKE_EXIT_CODE:
        print(
            f"mansio-agent codex-stop-hook: watcher exited {code}",
            file=stream,
        )
        return code
    return 0 if queue_runner(session_id) == 0 else 1
