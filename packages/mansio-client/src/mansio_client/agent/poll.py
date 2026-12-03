"""The ``mansio-agent poll`` hook command."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from mansio_client.client import MansioClient
from mansio_client.delivery import AgentDelivery
from mansio_client.env import env_or, resolve_session_id, validate_session_id

from . import runtimes


def parse_channels(value: str | None) -> list[str] | None:
    """Parse ``--channels`` or ``MANSIO_CHANNELS`` into a list."""
    raw = value if value is not None else env_or("MANSIO_CHANNELS")
    if raw is None:
        return None
    channels = [part.strip() for part in raw.split(",") if part.strip()]
    return channels or None


def read_hook_session_id(stream: Any | None = None) -> str | None:
    """Return ``session_id`` from the SessionStart payload on stdin.

    Claude Code and Codex write one JSON object to the hook's stdin.  A
    terminal is never read, so a manual ``mansio-agent poll`` does not wait
    for input; an empty, non-JSON, or session-less payload returns ``None``
    and lets the caller fall back to the environment.
    """
    source = sys.stdin if stream is None else stream
    try:
        if source.isatty():
            return None
    except (AttributeError, OSError, ValueError):
        return None
    try:
        raw = source.read()
    except (OSError, ValueError):
        return None
    if not raw or not raw.strip():
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        return None
    return session_id


def resolve_poll_session(runtime: str | None, stream: Any | None = None) -> str | None:
    """Resolve the session for one poll.

    ``MANSIO_SESSION_ID`` wins when set, then the hook payload's
    ``session_id``, then the runtime's environment variable.  An invalid
    hook value raises instead of silently falling back, matching the
    fail-loud rule for ``MANSIO_SESSION_ID``.
    """
    if os.environ.get("MANSIO_SESSION_ID"):
        return resolve_session_id(runtime)
    hook_session = read_hook_session_id(stream)
    if hook_session is not None:
        return validate_session_id(hook_session)
    return resolve_session_id(runtime)


def collect(client: Any, channels: list[str] | None) -> tuple[list[str], list[tuple[str, Any]]]:
    """Poll *channels*, or all non-system channels when *channels* is None."""
    delivery = AgentDelivery(client)
    if channels is None:
        channels = [
            channel
            for channel in delivery.channels()
            if isinstance(channel, str) and not channel.startswith("_system:")
        ]

    found: list[tuple[str, Any]] = []
    for channel in channels:
        try:
            messages = delivery.pull(channel)
        except Exception as exc:
            print(f"mansio-agent poll: skipping {channel}: {exc}", file=sys.stderr)
            continue
        found.extend((channel, message) for message in messages)
    return channels, found


def format_context(
    channels: list[str],
    messages: list[tuple[str, Any]],
    session_id: str | None = None,
) -> str:
    """Render the hook context text.

    A resolved runtime session is printed as its own line so the agent
    runtime knows which session id to pass back on later tool calls.
    """
    if not channels:
        text = "[mansio] No channels found."
    elif not messages:
        text = "[mansio] No new messages."
    else:
        lines = ["[mansio] Unread messages:", ""]
        for channel, message in messages:
            lines.append(f"--- #{channel} ---")
            lines.append(f"{message.sender}: {message.payload}")
        text = "\n".join(lines)
    if session_id is not None:
        text = f"{text}\n[mansio] session: {session_id}"
    return text


def render(poll_format: str, context: str) -> str:
    """Render *context* in the runtime's hook output shape."""
    if poll_format in ("claude", "codex"):
        return json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": context,
                }
            }
        )
    return context


def run(
    *,
    poll_format: str,
    channels: list[str] | None,
    token: str | None,
    cwd: Path | None = None,
    stdin: Any | None = None,
) -> int:
    """Run one poll. Returns a process exit code.

    When *stdin* (default ``sys.stdin``) is not a terminal, the SessionStart
    hook payload is read from it for the runtime session id.
    """
    url, user_id = runtimes.resolve_connection(poll_format, cwd=cwd)
    token = runtimes.resolve_token(poll_format, cwd=cwd, token=token)
    if not url or not user_id:
        print(
            "mansio-agent poll: MANSIO_URL and MANSIO_USER_ID are required "
            "(environment or installed config)",
            file=sys.stderr,
        )
        return 1
    try:
        runtime = poll_format if poll_format in ("claude", "codex") else None
        session_id = resolve_poll_session(runtime, stdin)
        with MansioClient(url, user_id, token=token, session_id=session_id) as client:
            resolved, messages = collect(client, channels)
    except Exception as exc:
        print(f"mansio-agent poll: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(render(poll_format, format_context(resolved, messages, session_id)))
    return 0
