"""The ``mansio-agent watch`` command for host wake-ups.

Claude Code can run a ``Stop`` hook with ``asyncRewake``: the command runs in
the background after a turn, and exit code 2 wakes an idle session with the
command's stderr as context.  This module turns one unfiltered pull loop into
that contract while keeping the persisted cursor semantics of
:class:`mansio_client.delivery.AgentDelivery`.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from mansio_client.client import MansioClient
from mansio_client.delivery import AgentDelivery
from mansio_client.env import validate_session_id

from . import poll, runtimes, tag, wake
from .tier import Tier

WAKE_EXIT_CODE = wake.WAKE_EXIT_CODE
WATCHER_BUSY_EXIT_CODE = 3
DEFAULT_TIMEOUT_SECONDS = 600.0
DEFAULT_INTERVAL_SECONDS = 1.0
CHANNEL_REFRESH_SECONDS = 30.0
MAX_MESSAGE_CHARS = 8000

Sleep = Callable[[float], None]
Monotonic = Callable[[], float]


def take_claude_intent(
    *,
    session_id: str | None,
    workspace: Path,
    env: Mapping[str, str] | None = None,
    state_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Consume one Claude wake intent written by ``mansio-agent wake``.

    The Stop watcher reads the same private file the Claude driver writes, so
    an external wake request can re-enter an idle Claude Code session through
    the installed ``asyncRewake`` hook.  The file is removed even when its
    JSON is invalid, so a corrupt intent cannot block later wake requests.

    Args:
        session_id: Runtime session that owns the intent.
        workspace: Workspace that owns the session.
        env: Environment mapping, injected for tests.
        state_dir: Intent directory, injected for tests.

    Returns:
        The parsed intent payload, or ``None`` when nothing was armed.
    """
    from .wake_drivers.claude import ClaudeDriver

    driver = ClaudeDriver(state_dir=state_dir, env=env)
    path = driver.intent_path(session_id=session_id, workspace=workspace)
    if path is None or not path.is_file():
        return None
    payload: Any = None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        payload = None
    finally:
        with suppress(OSError):
            path.unlink()
    if not isinstance(payload, dict) or payload.get("intent") != "wake":
        return None
    return payload


class WakeIntentArmed(Exception):
    """An external Claude wake intent was armed while the watcher waited.

    The intent is consumed once; the watcher stops polling and exits with
    ``WAKE_EXIT_CODE`` so the host re-enters the conversation with the
    intent text.  This is how ``mansio-agent wake --runtime claude`` reaches
    an idle session whose Stop watcher is already running.
    """

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__("wake intent armed")
        self.payload = payload


def resolve_watch_session(
    runtime: str | None,
    *,
    explicit: str | None = None,
    stdin: Any | None = None,
) -> str | None:
    """Resolve the session used by a watcher.

    An explicit ``--session-id`` wins.  Otherwise the precedence matches
    :func:`mansio_agent.poll.resolve_poll_session`: ``MANSIO_SESSION_ID``,
    the hook JSON on stdin, then the runtime environment.

    Args:
        runtime: Runtime name used for environment fallback.
        explicit: Value of the ``--session-id`` flag, if any.
        stdin: Hook stdin stream.  A terminal is not read.

    Returns:
        A validated session id, or ``None`` for user-level cursors.

    Raises:
        ValueError: If the selected value is not a valid session id.
    """
    if explicit is not None:
        return validate_session_id(explicit)
    return poll.resolve_poll_session(runtime, stdin)


def _lock_dir() -> Path:
    """Return the private directory that holds watcher lock files."""
    configured = os.environ.get("MANSIO_WATCH_LOCK_DIR")
    if configured:
        return Path(configured)
    runtime_dir = os.environ.get("XDG_RUNTIME_DIR")
    if runtime_dir:
        return Path(runtime_dir) / "mansio"
    state_dir = os.environ.get("XDG_STATE_HOME")
    base = Path(state_dir) if state_dir else Path.home() / ".local" / "state"
    return base / "mansio" / "watch"


def _lock_path(user_id: str, session_id: str | None) -> Path:
    identity = f"{user_id}\0{session_id or ''}".encode()
    digest = hashlib.sha256(identity).hexdigest()[:32]
    return _lock_dir() / f"{digest}.lock"


def _arm_marker_path(user_id: str, session_id: str | None) -> Path:
    """Return the marker that records the one-shot backlog arm for a session."""
    identity = f"{user_id}\0{session_id or ''}".encode()
    digest = hashlib.sha256(identity).hexdigest()[:32]
    return _lock_dir() / f"{digest}.armed"


def _arm_marker_exists(user_id: str, session_id: str | None) -> bool:
    return _arm_marker_path(user_id, session_id).exists()


def _write_arm_marker(user_id: str, session_id: str | None) -> None:
    """Record that this session already armed at head."""
    path = _arm_marker_path(user_id, session_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path.parent, 0o700)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)


def _try_lock(fd: int) -> bool:
    """Try to take a non-blocking exclusive lock on *fd*."""
    if os.name == "posix":
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    if os.name == "nt":
        import msvcrt

        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    raise OSError(f"watcher locking is not supported on {os.name!r}")


def _unlock(fd: int) -> None:
    """Release a lock acquired by :func:`_try_lock`."""
    if os.name == "posix":
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)
    elif os.name == "nt":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def watcher_lock(user_id: str, session_id: str | None) -> Iterator[bool]:
    """Hold the one-watcher-per-session lock for the duration of the block.

    Concurrent watchers on one ``(user_id, session_id)`` would share the
    same persisted cursor but keep stale in-memory snapshots, so they can
    re-deliver messages to each other.  The lock is local to the host and
    is released automatically when the process exits.

    Args:
        user_id: Mansio identity.
        session_id: Runtime session, or ``None`` for the user-level cursor.

    Yields:
        ``True`` when the lock was acquired, ``False`` when another watcher
        already owns it.

    Raises:
        OSError: If the lock directory or file cannot be created.
    """
    directory = _lock_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(directory, 0o700)
    fd = os.open(_lock_path(user_id, session_id), os.O_CREAT | os.O_RDWR, 0o600)
    if os.name == "posix":
        os.fchmod(fd, 0o600)
    acquired = False
    try:
        acquired = _try_lock(fd)
        yield acquired
    finally:
        try:
            if acquired:
                _unlock(fd)
        finally:
            os.close(fd)


def _user_channels(delivery: AgentDelivery) -> list[str]:
    """Return the non-system channels a watcher should poll."""
    return [
        channel
        for channel in delivery.channels()
        if isinstance(channel, str) and not channel.startswith("_system:")
    ]


def _poll_once(
    delivery: AgentDelivery,
    channels: list[str],
    warned: set[str],
    stderr: Any,
) -> list[tuple[str, Any]]:
    """Pull every channel once and return the messages found."""
    found: list[tuple[str, Any]] = []
    for channel in channels:
        try:
            messages = delivery.pull(channel)
        except Exception as exc:
            if channel not in warned:
                print(f"mansio-agent watch: skipping {channel}: {exc}", file=stderr)
                warned.add(channel)
            continue
        warned.discard(channel)
        found.extend((channel, message) for message in messages)
    return found


def skip_backlog(
    delivery: AgentDelivery,
    channels: list[str],
    *,
    stderr: Any | None = None,
) -> bool:
    """Advance each channel cursor to its newest message without emitting.

    This is a deliberate at-most-once skip: the messages are consumed and
    remain readable through a cursor-free read such as ``mansio_read``.
    It drains the same default pull subscription that the watcher polls
    (the scan high-water mark advances past the user's own rows without
    returning them), so the first poll after arming sees only new messages.
    Returns ``True`` only when every channel was drained, so a transient
    error leaves the first-arm marker unset and the next watcher retries.
    """
    stream = sys.stderr if stderr is None else stderr
    ok = True
    warned: set[str] = set()
    for channel in channels:
        try:
            while delivery.pull(channel):
                pass
        except Exception as exc:
            ok = False
            if channel not in warned:
                print(f"mansio-agent watch: cannot arm {channel}: {exc}", file=stream)
                warned.add(channel)
        else:
            warned.discard(channel)
    return ok


def wait_for_messages(
    delivery: AgentDelivery,
    channels: list[str] | None,
    *,
    timeout: float,
    interval: float = DEFAULT_INTERVAL_SECONDS,
    stderr: Any = sys.stderr,
    sleep: Sleep = time.sleep,
    monotonic: Monotonic = time.monotonic,
    intent_check: Callable[[], dict[str, Any] | None] | None = None,
) -> list[tuple[str, Any]]:
    """Wait until one unfiltered pull returns messages or *timeout* expires.

    When *channels* is ``None``, the watcher discovers every non-system
    channel and refreshes that list periodically so a channel created
    during an idle period is still observed.

    Args:
        delivery: Agent delivery façade over one client.
        channels: Explicit channel list, or ``None`` to discover.
        timeout: Seconds to wait; ``0`` waits until the host cancels.
        interval: Seconds between pull cycles.
        stderr: Stream for one-time per-channel errors.
        sleep: Sleep implementation, injected by tests.
        monotonic: Clock implementation, injected by tests.
        intent_check: Optional callback polled before and after each poll
            cycle for an armed Claude wake intent.  A non-``None`` result
            stops the wait and raises :class:`WakeIntentArmed` with that
            payload.

    Returns:
        A list of ``(channel, message)`` pairs.  Empty means timed out.

    Raises:
        WakeIntentArmed: When *intent_check* returns an intent payload.
    """
    deadline = None if timeout == 0 else monotonic() + timeout
    active = list(channels) if channels is not None else None
    next_refresh = 0.0
    warned: set[str] = set()

    while True:
        if intent_check is not None:
            intent = intent_check()
            if intent is not None:
                raise WakeIntentArmed(intent)
        now = monotonic()
        if active is None and now >= next_refresh:
            active = _user_channels(delivery)
            next_refresh = now + CHANNEL_REFRESH_SECONDS

        found = _poll_once(delivery, active or [], warned, stderr)
        if found:
            return found

        if intent_check is not None:
            intent = intent_check()
            if intent is not None:
                raise WakeIntentArmed(intent)

        if deadline is None:
            remaining = interval
        else:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return []
        sleep(min(interval, remaining))


def _safe_text(value: object, *, limit: int = MAX_MESSAGE_CHARS) -> str:
    """Escape terminal control characters, forged tags, and cap a field."""
    return tag._safe_text(value, limit=limit)


def format_wakeup(
    messages: list[tuple[str, Any]],
    session_id: str | None = None,
    *,
    tier: Tier | str | None = None,
) -> str:
    """Render the text that an ``asyncRewake`` hook shows to the agent.

    Without *tier* the legacy wake text is unchanged.  With it, the shared
    tag renderer applies the tier's injection size and dedupes by id.
    """
    if tier is not None:
        return tag.format_tagged_wakeup(messages, tier, session_id)
    lines = [
        f"[mansio] Wakeup: {len(messages)} new message(s) were consumed.",
        "Handle them before stopping. Use mansio_read for older history.",
        "",
    ]
    for channel, message in messages:
        message_id = getattr(message, "id", "")
        intent = getattr(message, "intent", None)
        suffix = f" intent={_safe_text(intent)}" if intent else ""
        lines.append(f"--- #{_safe_text(channel)} id={_safe_text(message_id)}{suffix} ---")
        lines.append(
            f"{_safe_text(getattr(message, 'sender', 'unknown'))}: "
            f"{_safe_text(getattr(message, 'payload', ''))}"
        )
    if session_id is not None:
        lines.append(f"[mansio] session: {_safe_text(session_id)}")
    return "\n".join(lines)


def _watch_session(
    *,
    url: str,
    user_id: str,
    token: str | None,
    session_id: str | None,
    channels: list[str] | None,
    timeout: float,
    interval: float,
    arm_at_head: bool,
    stream: Any,
    sleep: Sleep,
    monotonic: Monotonic,
    intent_check: Callable[[], dict[str, Any] | None] | None = None,
) -> list[tuple[str, Any]] | None:
    """Run one locked watcher session; ``None`` means another owner holds it."""
    started = monotonic()
    with watcher_lock(user_id, session_id) as acquired:
        if not acquired:
            return None
        with MansioClient(
            url,
            user_id,
            token=token,
            session_id=session_id,
        ) as client:
            delivery = AgentDelivery(client)
            if arm_at_head and not _arm_marker_exists(user_id, session_id):
                arm_channels = channels
                if arm_channels is None:
                    arm_channels = _user_channels(delivery)
                if skip_backlog(delivery, arm_channels, stderr=stream):
                    _write_arm_marker(user_id, session_id)
            remaining = timeout
            if timeout != 0:
                remaining = timeout - (monotonic() - started)
                if remaining <= 0:
                    return []
            return wait_for_messages(
                delivery,
                channels,
                timeout=remaining,
                interval=interval,
                stderr=stream,
                sleep=sleep,
                monotonic=monotonic,
                intent_check=intent_check,
            )


def run(
    *,
    poll_format: str,
    channels: list[str] | None,
    token: str | None,
    runtime: str | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    interval: float = DEFAULT_INTERVAL_SECONDS,
    session_id: str | None = None,
    arm_at_head: bool = False,
    cwd: Path | None = None,
    stdin: Any | None = None,
    stderr: Any | None = None,
    sleep: Sleep = time.sleep,
    monotonic: Monotonic = time.monotonic,
    tier: Tier | str | None = None,
) -> int:
    """Run one watcher and return an ``asyncRewake``-compatible exit code.

    Exit code ``2`` means messages were emitted to stderr and the host
    should wake the agent.  Exit code ``0`` means no messages arrived before
    the timeout or the host canceled the process.  Exit code ``3`` means
    another watcher already owns the session cursor; the conflict is visible
    instead of silent.  Exit code ``1`` is a configuration or connection
    error.

    Args:
        poll_format: ``claude``, ``codex``, or ``plain`` for env resolution.
        channels: Explicit channels, or ``None`` to discover non-system ones.
        token: Optional token override; environment resolution is preferred.
        timeout: Seconds to watch, including the first-arm backlog drain;
            ``0`` waits until the host cancels.
        interval: Seconds between pull cycles.
        session_id: Optional explicit runtime session.
        arm_at_head: On the first watcher for this session, advance every
            channel cursor to its newest message without emitting.  This is
            a deliberate at-most-once backlog skip; history stays readable
            through ``mansio_read``.
        cwd: Directory used for installed-config lookup.
        stdin: Hook stdin stream for the runtime session id.
        stderr: Stream for wake context and errors.
        tier: Optional tier; when set, the wake text uses local tags and the
            tier's injection size instead of the legacy body rendering.
        sleep: Sleep implementation, injected by tests.
        monotonic: Clock implementation, injected by tests.
    """
    stream = sys.stderr if stderr is None else stderr
    if timeout < 0:
        print("mansio-agent watch: timeout must be non-negative", file=stream)
        return 1
    if interval <= 0:
        print("mansio-agent watch: interval must be positive", file=stream)
        return 1

    url, user_id = runtimes.resolve_connection(poll_format, cwd=cwd, runtime=runtime)
    token = runtimes.resolve_token(poll_format, cwd=cwd, token=token, runtime=runtime)
    if not url or not user_id:
        print(
            "mansio-agent watch: MANSIO_URL and MANSIO_USER_ID are required "
            "(environment or installed config)",
            file=stream,
        )
        return 1

    host = wake.host_for(poll_format)
    try:
        resolved_session = host.resolve_session(explicit=session_id, stdin=stdin)
    except ValueError as exc:
        print(f"mansio-agent watch: {exc}", file=stream)
        return 1

    workspace = cwd or Path.cwd()
    intent: dict[str, Any] | None = None
    if poll_format == "claude":
        intent = take_claude_intent(
            session_id=resolved_session,
            workspace=workspace,
        )
    if intent is not None:
        text = _safe_text(str(intent.get("text", "")))
        tier = _safe_text(str(intent.get("tier", "")))
        print(f"[mansio] Wake intent tier={tier}: {text}", file=stream)
        return WAKE_EXIT_CODE

    intent_check: Callable[[], dict[str, Any] | None] | None = None
    if poll_format == "claude":

        def intent_check() -> dict[str, Any] | None:
            return take_claude_intent(session_id=resolved_session, workspace=workspace)

    try:
        messages = _watch_session(
            url=url,
            user_id=user_id,
            token=token,
            session_id=resolved_session,
            channels=channels,
            timeout=timeout,
            interval=interval,
            arm_at_head=arm_at_head,
            stream=stream,
            sleep=sleep,
            monotonic=monotonic,
            intent_check=intent_check,
        )
    except WakeIntentArmed as armed:
        text = _safe_text(str(armed.payload.get("text", "")))
        tier = _safe_text(str(armed.payload.get("tier", "")))
        print(f"[mansio] Wake intent tier={tier}: {text}", file=stream)
        return WAKE_EXIT_CODE
    except Exception as exc:
        print(f"mansio-agent watch: {type(exc).__name__}: {exc}", file=stream)
        return 1

    if messages is None:
        print(
            "mansio-agent watch: another watcher already owns this session cursor; not starting",
            file=stream,
        )
        return WATCHER_BUSY_EXIT_CODE
    if not messages:
        return 0
    return host.inject(messages, resolved_session, stream=stream, tier=tier)
