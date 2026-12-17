"""Claude Code wake driver: arm the installed Stop hook, never inject a turn.

Claude Code has no external user-role injection path.  The supported wake is
the managed Stop hook with ``asyncRewake``: it runs ``mansio-agent watch`` and
re-enters the conversation when the watcher finds a message.  This driver
arms that path by writing a bus-side wake intent to a private state file.  A
written intent is an enqueue, not a processed turn.  The driver never calls
tmux; a router owns that fallback.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from .base import WakeResult

_TRUTHY = frozenset({"1", "true", "yes", "on"})
WATCHER_SIGNAL_ENV = "MANSIO_WAKE_WATCHER"
STATE_DIR_ENV = "MANSIO_WAKE_STATE_DIR"
WATCH_LOCK_DIR_ENV = "MANSIO_WATCH_LOCK_DIR"
TMUX_MAP_ENV = "MANSIO_TMUX_MAP"
WatcherSignal = Callable[[str | None, Path | None], bool]


class ClaudeDriver:
    """Arm Claude Code's Stop hook by writing a local wake-intent file.

    Availability needs a local watcher signal (an injected probe, a truthy
    ``MANSIO_WAKE_WATCHER``, or an existing watcher lock under
    ``MANSIO_WATCH_LOCK_DIR``) or a configured tmux mapping (an injected map
    or a JSON file named by ``MANSIO_TMUX_MAP``).  The tmux mapping is a
    readiness signal only; this driver does not run tmux.  All paths come from
    injected values or the environment.
    """

    name = "claude"
    INTENT_PREFIX = "claude-wake-"

    def __init__(
        self,
        *,
        state_dir: Path | None = None,
        env: Mapping[str, str] | None = None,
        watcher_signal: WatcherSignal | None = None,
        tmux_mapping: Mapping[str, Any] | None = None,
        tmux_map_path: Path | None = None,
    ) -> None:
        """Initialize the driver with injectable dependencies.

        Args:
            state_dir: Private directory for wake intents.  Falls back to
                ``MANSIO_WAKE_STATE_DIR`` or ``XDG_STATE_HOME/mansio/wake``.
            env: Environment mapping; defaults to ``os.environ``.
            watcher_signal: Probe for an active local watcher.
            tmux_mapping: Configured tmux map; presence means a fallback can
                be armed by the router.
            tmux_map_path: Path to a JSON tmux map, used when *tmux_mapping*
                is not given.
        """
        self._state_dir = state_dir
        self._env: Mapping[str, str] = os.environ if env is None else env
        self._watcher_signal = watcher_signal
        self._tmux_mapping = tmux_mapping
        self._tmux_map_path = tmux_map_path

    def _resolve_state_dir(self) -> Path | None:
        """Return the intent directory from injected state or the environment.

        The fallback matches the watcher's state-directory convention:
        ``$XDG_STATE_HOME/mansio/wake`` when that variable is set, then
        ``$HOME/.local/state/mansio/wake``.  A host without either variable
        reports the driver unavailable instead of guessing a directory.
        """
        if self._state_dir is not None:
            return self._state_dir
        configured = self._env.get(STATE_DIR_ENV)
        if configured:
            return Path(configured)
        state_home = self._env.get("XDG_STATE_HOME")
        if state_home:
            return Path(state_home) / "mansio" / "wake"
        home = self._env.get("HOME")
        if home:
            return Path(home) / ".local" / "state" / "mansio" / "wake"
        return None

    def _default_lock_dir(self) -> Path | None:
        """Return the watcher lock directory the ``watch`` command uses."""
        configured = self._env.get(WATCH_LOCK_DIR_ENV)
        if configured:
            return Path(configured)
        runtime_dir = self._env.get("XDG_RUNTIME_DIR")
        if runtime_dir:
            return Path(runtime_dir) / "mansio"
        state_home = self._env.get("XDG_STATE_HOME")
        base = Path(state_home) if state_home else None
        if base is None:
            home = self._env.get("HOME")
            if not home:
                return None
            base = Path(home) / ".local" / "state"
        return base / "mansio" / "watch"

    @staticmethod
    def _lock_is_held(path: Path) -> bool:
        """Whether *path* is currently locked by a live watcher process."""
        if os.name != "posix":
            return True
        import fcntl

        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            return False
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            except OSError:
                return False
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        finally:
            os.close(fd)

    def _has_watcher_signal(self, session_id: str | None, workspace: Path | None) -> bool:
        """Whether a local watcher is advertising a wake path."""
        if self._watcher_signal is not None:
            return bool(self._watcher_signal(session_id, workspace))
        flag = self._env.get(WATCHER_SIGNAL_ENV)
        if flag is not None and flag.strip().lower() in _TRUTHY:
            return True
        lock_dir = self._default_lock_dir()
        if lock_dir is None:
            return False
        try:
            locks = list(Path(lock_dir).glob("*.lock"))
        except OSError:
            return False
        if self._env.get(WATCH_LOCK_DIR_ENV):
            # An explicitly configured lock directory keeps the documented
            # existence probe so operators and tests can force the signal.
            return bool(locks)
        return any(self._lock_is_held(path) for path in locks)

    def _has_tmux_mapping(self) -> bool:
        """Whether a tmux map is configured, without invoking tmux."""
        if self._tmux_mapping:
            return True
        configured = self._env.get(TMUX_MAP_ENV)
        path = self._tmux_map_path if self._tmux_map_path is not None else configured
        if not path:
            return False
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        return isinstance(data, dict) and bool(data)

    def _unavailable_reason(self, session_id: str | None, workspace: Path | None) -> str | None:
        """Return why no Stop-hook arm is possible, or ``None`` when it is."""
        if self._resolve_state_dir() is None:
            return "no wake state directory"
        if not self._has_watcher_signal(session_id, workspace) and not self._has_tmux_mapping():
            return "no local watcher signal and no tmux mapping"
        return None

    def intent_path(self, *, session_id: str | None, workspace: Path | None) -> Path | None:
        """Return the private intent file for one session, if a directory exists.

        The hook side can use this path to consume or clear an armed intent.
        The digest keeps two sessions in one workspace independent.
        """
        root = self._resolve_state_dir()
        if root is None:
            return None
        identity = f"{session_id or ''}\0{workspace or ''}".encode()
        digest = hashlib.sha256(identity).hexdigest()[:16]
        return root / f"{self.INTENT_PREFIX}{digest}.json"

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Return whether a Stop-hook wake can be armed now."""
        return self._unavailable_reason(session_id, workspace) is None

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Write one bus-side wake intent for the installed Stop hook.

        Args:
            text: Payload to hand to the hook.
            session_id: Runtime session id, when known.
            tier: Delivery tier requested by the caller.
            workspace: Workspace that owns the session, when known.

        Returns:
            ``enqueued`` with the intent path on a successful write.  Returns
            ``failed`` with an ``unavailable:`` detail when no arm path exists,
            or with the OSError when the state file cannot be written.  Never
            returns ``processed``: only the hook can report a completed turn.
        """
        reason = self._unavailable_reason(session_id, workspace)
        if reason is not None:
            return WakeResult("failed", f"unavailable: {reason}")
        path = self.intent_path(session_id=session_id, workspace=workspace)
        if path is None:  # defensive: the reason check already covers this
            return WakeResult("failed", "unavailable: no wake state directory")
        payload = {
            "runtime": self.name,
            "intent": "wake",
            "text": text,
            "tier": tier,
            "session_id": session_id,
            "workspace": str(workspace) if workspace is not None else None,
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temporary = tempfile.mkstemp(
                prefix=f"{self.INTENT_PREFIX}", suffix=".tmp", dir=path.parent
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, path)
            except BaseException:
                with suppress(OSError):
                    os.unlink(temporary)
                raise
        except OSError as exc:
            return WakeResult("failed", f"{type(exc).__name__}: {exc}")
        return WakeResult("enqueued", f"Stop hook wake intent armed at {path}")


__all__ = ["ClaudeDriver"]
