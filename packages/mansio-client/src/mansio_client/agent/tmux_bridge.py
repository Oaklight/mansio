"""Optional tmux wake bridge (``mansio-agent tmux-bridge``).

A temporary, client-side host adapter for agents that run inside a tmux pane
and have no native idle wake.  It watches Mansio channels *without consuming
them* and, when the pane is idle at an empty prompt, types one fixed line
telling the agent to call ``mansio_read``.

Design rules (see ``design/COORDINATOR_WAKEUP.md``):

* tmux is an external executable reached only through :mod:`subprocess` with
  an argument list; it is never imported, vendored, or required.
* The agent's persisted cursor is never advanced.  "Already woken" lives in a
  local state file keyed by ``(user, session)``.
* Message content is never typed into the pane.  The injected line is a fixed
  template containing only a validated channel name and message id.
* Tokens are read from the environment and never appear in a tmux command.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol

from mansio_client.client import MansioClient
from mansio_client.env import validate_session_id

from . import config, runtimes
from .watch import watcher_lock

MAP_VERSION = 1
DEFAULT_INTERVAL_SECONDS = 2.0
DEFAULT_MIN_WAKE_INTERVAL_SECONDS = 30.0
MAX_BACKOFF_SECONDS = 60.0
MAX_CONSECUTIVE_TMUX_FAILURES = 5
CAPTURE_TAIL_LINES = 5
TMUX_TIMEOUT_SECONDS = 5.0
PAGE_LIMIT = 50

WAKE_TEMPLATE = "Mansio: new message in {channel} id={message_id}. Call mansio_read and handle it."

# ASCII only: a channel or id that could carry a control sequence, a shell
# metacharacter, or a tmux key name is refused rather than escaped.
_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:/-]{1,198}[A-Za-z0-9_]\Z")
_MESSAGE_ID_RE = re.compile(r"^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_TARGET_RE = re.compile(r"^[A-Za-z0-9_%@$][A-Za-z0-9_.:%@$+-]{0,127}\Z")
_PANE_RE = re.compile(r"^%[0-9]+\Z")
_SOCKET_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}\Z")
# Full-screen TUIs draw horizontal rules above and below the input box and
# a status bar below the prompt.  Those lines carry no draft or turn state,
# so they must not stand in for the prompt when the tail is classified.
_DECORATIVE_LINE_RE = re.compile(r"^[─━═┄┅┈┉│┃╭╮╰╯├┤┬┴┼\-_.=]{4,}$")
_ENTRY_KEYS = {
    "user",
    "session",
    "target",
    "runtime",
    "prompt_pattern",
    "busy_pattern",
    "command",
    "channels",
}
_RUNTIMES = ("claude", "codex", "opencode", "agy", "pi", "gemini", "cursor", "other")

Sleep = Callable[[float], None]
Monotonic = Callable[[], float]


class BridgeError(Exception):
    """A configuration or environment problem the operator must fix."""


@dataclass(frozen=True)
class MapEntry:
    """One agent-to-pane mapping from the map file."""

    name: str
    user: str
    session: str | None
    target: str | None
    runtime: str
    prompt_pattern: re.Pattern[str]
    busy_pattern: re.Pattern[str] | None
    command: re.Pattern[str] | None
    channels: tuple[str, ...]


@dataclass
class TmuxResult:
    """Outcome of one tmux invocation."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


Runner = Callable[[list[str]], TmuxResult]


class MessageSource(Protocol):
    """Read-only view of channel messages; must not advance any cursor."""

    def head(self, channel: str) -> str | None:
        """Return the newest message id, or ``None`` for an empty channel."""

    def after(self, channel: str, message_id: str | None) -> list[Any]:
        """Return up to one page of messages after *message_id*, oldest first."""


# ── map file ────────────────────────────────────────────────────────────


def valid_channel(channel: str) -> bool:
    """Whether *channel* is safe to type into a pane."""
    return bool(_CHANNEL_RE.match(channel))


def valid_message_id(message_id: str) -> bool:
    """Whether *message_id* is a plain lowercase UUID."""
    return bool(_MESSAGE_ID_RE.match(message_id))


def valid_target(target: str) -> bool:
    """Whether *target* is a plain tmux target (``%3``, ``work:1.0``)."""
    return bool(_TARGET_RE.match(target))


def _compile(value: object, field_name: str, name: str) -> re.Pattern[str]:
    if not isinstance(value, str) or not value:
        raise BridgeError(f"{name}: {field_name} must be a non-empty regular expression")
    try:
        return re.compile(value)
    except re.error as exc:
        raise BridgeError(f"{name}: {field_name} is not a valid regular expression: {exc}") from exc


def _parse_entry(name: str, raw: object) -> MapEntry:
    if not isinstance(raw, dict):
        raise BridgeError(f"{name}: entry must be an object")
    unknown = sorted(set(raw) - _ENTRY_KEYS)
    if unknown:
        # A ``token`` key is the case that matters: secrets never live here.
        raise BridgeError(f"{name}: unknown keys {unknown}; the map file holds no secrets")

    user = raw.get("user")
    if not isinstance(user, str) or not config.is_valid_user_id(user):
        raise BridgeError(f"{name}: user must match {config.USER_ID_RE.pattern}")

    session = raw.get("session")
    if session is not None:
        try:
            session = validate_session_id(session) if isinstance(session, str) else None
        except ValueError as exc:
            raise BridgeError(f"{name}: {exc}") from exc
        if session is None:
            raise BridgeError(f"{name}: session must be a string or null")

    target = raw.get("target")
    if target is not None and (not isinstance(target, str) or not valid_target(target)):
        raise BridgeError(f"{name}: target must be a plain tmux target such as %3 or work:1.0")
    # ``null``/absent target: resolve the pane from presence metadata at start.

    runtime = raw.get("runtime")
    if runtime not in _RUNTIMES:
        raise BridgeError(f"{name}: runtime must be one of {', '.join(_RUNTIMES)}")

    channels = raw.get("channels")
    if not isinstance(channels, list) or not channels:
        raise BridgeError(f"{name}: channels must be a non-empty list")
    checked: list[str] = []
    for channel in channels:
        if not isinstance(channel, str) or not valid_channel(channel):
            raise BridgeError(f"{name}: channel {channel!r} is not safe to type into a pane")
        _check_session_scope(name, channel, session)
        checked.append(channel)

    command = raw.get("command")
    busy = raw.get("busy_pattern")
    return MapEntry(
        name=name,
        user=user,
        session=session,
        target=target,
        runtime=str(runtime),
        prompt_pattern=_compile(raw.get("prompt_pattern"), "prompt_pattern", name),
        busy_pattern=None if busy is None else _compile(busy, "busy_pattern", name),
        command=None if command is None else _compile(command, "command", name),
        channels=tuple(checked),
    )


def _check_session_scope(name: str, channel: str, session: str | None) -> None:
    """Refuse a directed DM that belongs to a different session."""
    if not channel.startswith("dm:"):
        return
    parts = channel.split(":")
    if len(parts) == 4 and parts[3] != session:
        raise BridgeError(
            f"{name}: {channel} is directed at session {parts[3]!r}, "
            f"not this entry's session {session!r}"
        )


def load_map(path: Path) -> dict[str, MapEntry]:
    """Load and validate the map file.

    Raises:
        BridgeError: If the file is unreadable or any entry is invalid.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise BridgeError(f"cannot read map file {path}: {exc.strerror or exc}") from exc
    except ValueError as exc:
        raise BridgeError(f"map file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != MAP_VERSION:
        raise BridgeError(f"map file {path} must be an object with version {MAP_VERSION}")
    entries = data.get("entries")
    if not isinstance(entries, dict) or not entries:
        raise BridgeError(f"map file {path} needs a non-empty 'entries' object")
    return {name: _parse_entry(str(name), raw) for name, raw in entries.items()}


def select_entry(entries: dict[str, MapEntry], name: str | None, user_id: str | None) -> MapEntry:
    """Pick the entry this process serves.

    One bridge process holds one token, so it serves one identity.
    """
    if name is not None:
        if name not in entries:
            raise BridgeError(f"no entry named {name!r}; have: {', '.join(sorted(entries))}")
        entry = entries[name]
    elif len(entries) == 1:
        entry = next(iter(entries.values()))
    else:
        raise BridgeError(f"--name is required; entries: {', '.join(sorted(entries))}")
    if user_id and entry.user != user_id:
        raise BridgeError(
            f"entry {entry.name!r} maps user {entry.user!r} but this process is {user_id!r}"
        )
    return entry


def resolve_auto_target(rows: Any, entry: MapEntry) -> tuple[str, str | None, str | None]:
    """Resolve a map entry's pane from presence metadata.

    Uses the ``tmux`` block (``pane`` and optional ``socket`` basename) that
    the client writes into its presence metadata.  With a session id only that
    session's row is considered.  Without one, every row for the user is
    considered; if they disagree on the pane the target is ambiguous (a user
    can run several sessions), so the entry must name a session or a target.

    Returns:
        ``(target, socket_name, cwd)``; *cwd* is the metadata working
        directory, used by the caller to corroborate the pane.

    Raises:
        BridgeError: If no row carries a usable tmux pane, or the rows are
            ambiguous.
    """
    host_name = socket.gethostname()
    candidates: list[tuple[str, tuple[str, str | None, str | None]]] = []
    for row in rows:
        if getattr(row, "user_id", None) != entry.user:
            continue
        # Only a live row: an offline row's pane id is probably stale (tmux
        # reuses pane ids after a server restart).
        if getattr(row, "status", None) != "online":
            continue
        if entry.session is not None and (getattr(row, "session_id", "") or None) != entry.session:
            continue
        metadata = getattr(row, "metadata", None) or {}
        tmux = metadata.get("tmux") if isinstance(metadata, dict) else None
        if not isinstance(tmux, dict):
            continue
        row_host = metadata.get("host")
        if isinstance(row_host, str) and row_host and row_host != host_name:
            continue
        pane = tmux.get("pane")
        if not isinstance(pane, str) or not _PANE_RE.match(pane):
            continue
        socket_name = tmux.get("socket")
        if not isinstance(socket_name, str) or not _SOCKET_RE.match(socket_name):
            socket_name = None
        cwd = metadata.get("cwd") if isinstance(metadata, dict) else None
        if not isinstance(cwd, str):
            cwd = None
        candidates.append((getattr(row, "last_seen", "") or "", (pane, socket_name, cwd)))
    if not candidates:
        raise BridgeError(
            f"{entry.name}: no presence row for user {entry.user!r}"
            + (f" session {entry.session!r}" if entry.session else "")
            + " with tmux pane metadata; start the agent inside tmux or set target explicitly"
        )
    if entry.session is None and len({c[0] for _, c in candidates}) > 1:
        raise BridgeError(
            f"{entry.name}: presence for {entry.user!r} reports several tmux panes; "
            "set session or target explicitly"
        )
    return max(candidates, key=lambda item: item[0])[1]


# ── tmux ────────────────────────────────────────────────────────────────


def tmux_available() -> str | None:
    """Return the tmux path, or ``None`` when it is not installed."""
    return shutil.which("tmux")


def make_runner(tmux_path: str, socket_name: str | None = None) -> Runner:
    """Return a runner that calls tmux with an argument list, never a shell.

    *socket_name* (the socket basename from presence metadata) is passed as
    ``-L`` so a non-default tmux server in the standard socket directory is
    reached; a socket outside that directory cannot be addressed this way.
    """
    prefix = [tmux_path, *(["-L", socket_name] if socket_name else [])]

    def run(args: list[str]) -> TmuxResult:
        try:
            proc = subprocess.run(
                [*prefix, *args],
                capture_output=True,
                text=True,
                timeout=TMUX_TIMEOUT_SECONDS,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return TmuxResult(124, "", "tmux timed out")
        except OSError as exc:
            return TmuxResult(127, "", str(exc))
        return TmuxResult(proc.returncode, proc.stdout, proc.stderr)

    return run


def wake_text(channel: str, message_id: str) -> str:
    """Render the fixed wake line.

    Raises:
        BridgeError: If either value is not safe to type.
    """
    if not valid_channel(channel):
        raise BridgeError(f"refusing to type unsafe channel {channel!r}")
    if not valid_message_id(message_id):
        raise BridgeError(f"refusing to type unsafe message id {message_id!r}")
    return WAKE_TEMPLATE.format(channel=channel, message_id=message_id)


def pane_state(run: Runner, entry: MapEntry) -> tuple[bool, str]:
    """Decide whether the pane is idle at an empty prompt.

    Returns:
        ``(idle, reason)``.  ``reason`` is a short label for logs; it never
        contains pane content.

    Raises:
        BridgeError: If tmux itself fails (target gone, server down).
    """
    if entry.command is not None:
        result = run(["display-message", "-p", "-t", entry.target, "#{pane_current_command}"])
        if result.returncode != 0:
            raise BridgeError(f"tmux display-message failed: {result.stderr.strip()}")
        if not entry.command.search(result.stdout.strip()):
            return False, "pane command does not match"
    result = run(["capture-pane", "-p", "-t", entry.target])
    if result.returncode != 0:
        raise BridgeError(f"tmux capture-pane failed: {result.stderr.strip()}")
    lines = [
        line.rstrip()
        for line in result.stdout.splitlines()
        if line.strip() and not _DECORATIVE_LINE_RE.match(line.strip())
    ]
    tail = lines[-CAPTURE_TAIL_LINES:]
    if not tail:
        return False, "pane is empty"
    if entry.busy_pattern is not None:
        # Full-screen TUIs put a status bar below the input line, so the last
        # line never matches the prompt.  A busy marker anywhere in the tail
        # wins; otherwise the live prompt must be the line directly above the
        # status bar.  Matching anywhere in the tail would accept a transcript
        # line or a dialog ("1. Yes") and overwrite a draft.  The prompt
        # pattern must match the *empty* prompt only.
        if any(entry.busy_pattern.search(line) for line in tail):
            return False, "pane reports a running turn"
        if len(tail) >= 2 and entry.prompt_pattern.search(tail[-2]):
            return True, "idle"
        return False, "prompt not found"
    if entry.prompt_pattern.search(tail[-1]):
        return True, "idle"
    return False, "busy or draft present"


def inject(run: Runner, entry: MapEntry, channel: str, message_id: str) -> None:
    """Type the fixed wake line and press Enter.

    Raises:
        BridgeError: If the text is unsafe or tmux fails.
    """
    text = wake_text(channel, message_id)
    typed = run(["send-keys", "-t", entry.target, "-l", "--", text])
    if typed.returncode != 0:
        raise BridgeError(f"tmux send-keys failed: {typed.stderr.strip()}")
    entered = run(["send-keys", "-t", entry.target, "Enter"])
    if entered.returncode != 0:
        raise BridgeError(f"tmux send-keys Enter failed: {entered.stderr.strip()}")


# ── local seen state ────────────────────────────────────────────────────


def state_dir() -> Path:
    """Return the private directory for bridge state."""
    configured = os.environ.get("MANSIO_TMUX_BRIDGE_STATE_DIR")
    if configured:
        return Path(configured)
    state_home = os.environ.get("XDG_STATE_HOME")
    base = Path(state_home) if state_home else Path.home() / ".local" / "state"
    return base / "mansio" / "tmux-bridge"


@dataclass
class SeenState:
    """Last woken message id per channel for one ``(user, session)``.

    A key that is present means the channel is armed.  Its value is the last
    id already woken for (or the head at arm time); ``None`` means armed on a
    channel that had no messages yet.
    """

    path: Path
    channels: dict[str, str | None] = field(default_factory=dict)

    @classmethod
    def load(cls, user: str, session: str | None) -> SeenState:
        digest = hashlib.sha256(f"{user}\0{session or ''}".encode()).hexdigest()[:32]
        path = state_dir() / f"{digest}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            raw = data.get("channels", {})
            channels = {
                str(k): (v if isinstance(v, str) else None)
                for k, v in raw.items()
                if isinstance(raw, dict)
            }
        except (OSError, ValueError, AttributeError):
            channels = {}
        return cls(path=path, channels=channels)

    def save(self) -> None:
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(directory, 0o700)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "channels": self.channels}, handle)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise


# ── message source ──────────────────────────────────────────────────────


class ClientSource:
    """:class:`MessageSource` over ``MansioClient.channel_read``.

    ``channel_read`` is a plain query: it never touches the persisted cursors
    that ``channel_poll`` advances, so the agent's own unread state is intact.
    """

    def __init__(self, client: MansioClient) -> None:
        self._client = client

    def head(self, channel: str) -> str | None:
        messages = self._client.channel_read(channel, limit=1, order="newest", include_own=True)
        return messages[-1].id if messages else None

    def after(self, channel: str, message_id: str | None) -> list[Any]:
        return self._client.channel_read(
            channel, limit=PAGE_LIMIT, after=message_id, order="oldest", include_own=False
        )


# ── loop ────────────────────────────────────────────────────────────────


def _arm(
    source: MessageSource,
    state: SeenState,
    channels: tuple[str, ...],
    warn: Callable[[str], None],
) -> None:
    """Record the head of each unarmed channel without waking (at-most-once)."""
    changed = False
    for channel in channels:
        if channel in state.channels:
            continue
        try:
            state.channels[channel] = source.head(channel)
        except Exception as exc:
            warn(f"cannot arm {channel}: {type(exc).__name__}: {exc}")
            continue
        changed = True
    if changed:
        state.save()


def run_loop(
    entry: MapEntry,
    source: MessageSource,
    runner: Runner,
    state: SeenState,
    *,
    interval: float = DEFAULT_INTERVAL_SECONDS,
    min_wake_interval: float = DEFAULT_MIN_WAKE_INTERVAL_SECONDS,
    timeout: float = 0.0,
    max_cycles: int | None = None,
    stderr: Any = sys.stderr,
    sleep: Sleep = time.sleep,
    monotonic: Monotonic = time.monotonic,
) -> int:
    """Watch the entry's channels and wake the pane.

    Returns:
        ``0`` on timeout, ``max_cycles``, or cancellation; ``1`` when tmux
        keeps failing, so a broken mapping is visible rather than silent.
    """
    warned: set[str] = set()

    def warn(message: str) -> None:
        if message not in warned:
            warned.add(message)
            print(f"mansio-agent tmux-bridge: {message}", file=stderr)

    deadline = None if timeout == 0 else monotonic() + timeout
    last_wake = -min_wake_interval
    backoff = interval
    tmux_failures = 0
    cycles = 0

    while True:
        _arm(source, state, entry.channels, warn)
        pending = _next_pending(entry, source, state, warn)
        delay = interval

        if pending is not None:
            channel, message_id = pending
            now = monotonic()
            if now - last_wake < min_wake_interval:
                delay = min(interval, min_wake_interval - (now - last_wake))
            else:
                try:
                    idle, _reason = pane_state(runner, entry)
                    if idle:
                        inject(runner, entry, channel, message_id)
                        state.channels[channel] = message_id
                        state.save()
                        last_wake = monotonic()
                        backoff = interval
                        tmux_failures = 0
                    else:
                        backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
                        delay = backoff
                        tmux_failures = 0
                except BridgeError as exc:
                    tmux_failures += 1
                    warn(str(exc))
                    if tmux_failures >= MAX_CONSECUTIVE_TMUX_FAILURES:
                        print(
                            f"mansio-agent tmux-bridge: giving up after {tmux_failures} "
                            "consecutive tmux failures",
                            file=stderr,
                        )
                        return 1
                    backoff = min(backoff * 2, MAX_BACKOFF_SECONDS)
                    delay = backoff

        cycles += 1
        if max_cycles is not None and cycles >= max_cycles:
            return 0
        if deadline is not None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return 0
            delay = min(delay, remaining)
        sleep(delay)


def _next_pending(
    entry: MapEntry,
    source: MessageSource,
    state: SeenState,
    warn: Callable[[str], None],
) -> tuple[str, str] | None:
    """Return the oldest not-yet-woken ``(channel, message_id)``, if any."""
    for channel in entry.channels:
        if channel not in state.channels:
            continue
        try:
            messages = source.after(channel, state.channels[channel])
        except Exception as exc:
            warn(f"skipping {channel}: {type(exc).__name__}: {exc}")
            continue
        for message in messages:
            message_id = getattr(message, "id", "")
            if valid_message_id(message_id):
                return channel, message_id
            warn(f"ignoring a message with an unsafe id in {channel}")
            # Skip over it so one bad id cannot wedge the channel.
            state.channels[channel] = message_id if isinstance(message_id, str) else None
    return None


def run(
    *,
    map_path: Path,
    name: str | None,
    token: str | None,
    interval: float = DEFAULT_INTERVAL_SECONDS,
    min_wake_interval: float = DEFAULT_MIN_WAKE_INTERVAL_SECONDS,
    timeout: float = 0.0,
    once: bool = False,
    cwd: Path | None = None,
    stderr: Any | None = None,
    runner: Runner | None = None,
    sleep: Sleep = time.sleep,
    monotonic: Monotonic = time.monotonic,
) -> int:
    """Run the bridge for one map entry (``mansio-agent tmux-bridge``)."""
    stream = sys.stderr if stderr is None else stderr
    if interval <= 0 or min_wake_interval < 0 or timeout < 0:
        print("mansio-agent tmux-bridge: interval/timeout values are out of range", file=stream)
        return 1

    tmux_path = tmux_available() if runner is None else "tmux"
    if tmux_path is None:
        print("mansio-agent tmux-bridge: unsupported: tmux is not on PATH", file=stream)
        return 1

    url, user_id = runtimes.resolve_connection("plain", cwd=cwd)
    token = runtimes.resolve_token("plain", cwd=cwd, token=token)
    if not url or not user_id:
        print(
            "mansio-agent tmux-bridge: MANSIO_URL and MANSIO_USER_ID are required "
            "(environment or installed config)",
            file=stream,
        )
        return 1
    try:
        entry = select_entry(load_map(map_path), name, user_id)
    except BridgeError as exc:
        print(f"mansio-agent tmux-bridge: {exc}", file=stream)
        return 1

    active = runner
    try:
        with watcher_lock(entry.user, entry.session) as acquired:
            if not acquired:
                print(
                    "mansio-agent tmux-bridge: another watcher already owns this "
                    f"({entry.user}, {entry.session}) session; refusing a second wake path",
                    file=stream,
                )
                return 1
            with MansioClient(
                url,
                entry.user,
                token=token,
                session_id=entry.session,
                derive_session_id=False,
                announce=False,
            ) as client:
                socket_name = None
                meta_cwd = None
                if entry.target is None:
                    target, socket_name, meta_cwd = resolve_auto_target(client.users(), entry)
                    entry = replace(entry, target=target)
                if active is None:
                    active = make_runner(tmux_path, socket_name)
                if meta_cwd is not None:
                    probe = active(
                        ["display-message", "-p", "-t", entry.target, "#{pane_current_path}"]
                    )
                    if probe.returncode != 0:
                        raise BridgeError(
                            f"tmux cannot find {entry.target}: {probe.stderr.strip()}"
                        )
                    if probe.stdout.strip() != meta_cwd:
                        raise BridgeError(
                            f"{entry.name}: pane {entry.target} runs in {probe.stdout.strip()!r}, "
                            f"but presence reported {meta_cwd!r}; set target explicitly"
                        )
                return run_loop(
                    entry,
                    ClientSource(client),
                    active,
                    SeenState.load(entry.user, entry.session),
                    interval=interval,
                    min_wake_interval=min_wake_interval,
                    timeout=timeout,
                    max_cycles=1 if once else None,
                    stderr=stream,
                    sleep=sleep,
                    monotonic=monotonic,
                )
    except Exception as exc:
        detail = config.redact(str(exc), (token,) if token else ())
        print(f"mansio-agent tmux-bridge: {type(exc).__name__}: {detail}", file=stream)
        return 1


def _resolve_for_doctor(
    url: str | None,
    user_id: str | None,
    entry: MapEntry,
    token: str | None,
) -> tuple[MapEntry, str | None, str | None] | str:
    """Resolve an auto target for ``doctor``; returns an error string on failure."""
    if not (url and user_id and entry.user == user_id):
        return "cannot resolve target: connection or identity is not set"
    try:
        with MansioClient(
            url,
            entry.user,
            token=token,
            session_id=entry.session,
            derive_session_id=False,
            announce=False,
        ) as client:
            target, socket_name, meta_cwd = resolve_auto_target(client.users(), entry)
    except BridgeError as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
        return f"{type(exc).__name__}: {exc}"
    return replace(entry, target=target), socket_name, meta_cwd


def _pane_path_mismatch(active: Runner, entry: MapEntry, meta_cwd: str | None) -> str | None:
    """Return an error when the resolved pane runs in a different directory."""
    if meta_cwd is None:
        return None
    probe = active(["display-message", "-p", "-t", entry.target, "#{pane_current_path}"])
    if probe.returncode != 0:
        return f"tmux cannot find {entry.target}: {probe.stderr.strip()}"
    if probe.stdout.strip() == meta_cwd:
        return None
    return f"pane {entry.target} runs in {probe.stdout.strip()!r}, presence reported {meta_cwd!r}"


# ── doctor ──────────────────────────────────────────────────────────────


def doctor(
    *,
    map_path: Path,
    name: str | None,
    token: str | None,
    out: Callable[[str], None] = print,
    runner: Runner | None = None,
    source_factory: Callable[[MapEntry, str, str | None], Any] | None = None,
    cwd: Path | None = None,
) -> int:
    """Verify binary, map, target, identity and prompt match.

    Nothing is typed into the pane and no state is written.  A missing tmux
    is reported as ``unsupported`` and exits non-zero.
    """
    results: list[tuple[str, bool, str]] = []

    def record(label: str, ok: bool, detail: str) -> None:
        results.append((label, ok, detail))

    tmux_path = tmux_available() if runner is None else "tmux"
    if tmux_path is None:
        record("tmux", False, "unsupported: tmux is not on PATH")
        return _emit(results, out, token)
    record("tmux", True, tmux_path)

    try:
        entries = load_map(map_path)
        record("map", True, f"{map_path} ({len(entries)} entries)")
    except BridgeError as exc:
        record("map", False, str(exc))
        return _emit(results, out, token)

    url, user_id = runtimes.resolve_connection("plain", cwd=cwd)
    token = runtimes.resolve_token("plain", cwd=cwd, token=token)
    try:
        entry = select_entry(entries, name, None)
    except BridgeError as exc:
        record("entry", False, str(exc))
        return _emit(results, out, token)
    record("entry", True, f"{entry.name} -> {entry.target or 'auto'} ({entry.runtime})")

    if user_id and entry.user == user_id:
        record("identity", True, f"user {user_id}")
    else:
        record("identity", False, f"entry maps {entry.user!r} but MANSIO_USER_ID is {user_id!r}")

    socket_name = None
    meta_cwd = None
    if entry.target is None:
        resolved = _resolve_for_doctor(url, user_id, entry, token)
        if isinstance(resolved, str):
            record("target", False, resolved)
            return _emit(results, out, token)
        entry, socket_name, meta_cwd = resolved
        record("target_source", True, f"presence metadata ({entry.target})")

    active = runner if runner is not None else make_runner(tmux_path, socket_name)
    mismatch = _pane_path_mismatch(active, entry, meta_cwd)
    if mismatch is not None:
        record("target", False, mismatch)
        return _emit(results, out, token)
    listed = active(["list-panes", "-t", entry.target, "-F", "#{pane_id} #{pane_dead}"])
    if listed.returncode != 0:
        record("target", False, f"tmux cannot find {entry.target}: {listed.stderr.strip()}")
        return _emit(results, out, token)
    if any(line.split()[-1:] == ["1"] for line in listed.stdout.splitlines()):
        record("target", False, f"{entry.target} pane is dead")
        return _emit(results, out, token)
    record("target", True, entry.target)

    try:
        idle, reason = pane_state(active, entry)
    except BridgeError as exc:
        record("prompt", False, str(exc))
    else:
        record(
            "prompt",
            idle,
            reason
            if idle
            else f"{reason}; run doctor while the agent sits at an empty prompt "
            "so prompt_pattern can be checked",
        )

    if url and user_id and entry.user == user_id:
        try:
            factory = source_factory or _default_source
            source = factory(entry, url, token)
            for channel in entry.channels:
                source.head(channel)
            record("channels", True, f"{len(entry.channels)} readable")
        except Exception as exc:
            record("channels", False, f"{type(exc).__name__}: {exc}")
    else:
        record("channels", False, "skipped: connection or identity is not set")
    return _emit(results, out, token)


def _default_source(entry: MapEntry, url: str, token: str | None) -> MessageSource:
    client = MansioClient(
        url,
        entry.user,
        token=token,
        session_id=entry.session,
        derive_session_id=False,
        announce=False,
    )
    return ClientSource(client)


def _emit(
    results: list[tuple[str, bool, str]],
    out: Callable[[str], None],
    token: str | None,
) -> int:
    secrets = (token,) if token else ()
    for label, ok, detail in results:
        out(f"[{'ok' if ok else 'FAIL'}] {label}: {config.redact(detail, secrets)}")
    return 0 if all(ok for _, ok, _ in results) else 1
