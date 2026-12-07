"""tmux fallback wake driver.

Types a wake line into an idle tmux pane after checking that the pane is at an
empty prompt.  The driver is non-consuming: it never reads a bus cursor and
never changes the message store.  A successful ``send-keys`` is only an
enqueue; the receiving agent's reply is the acknowledgement.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from .. import tmux_bridge
from .base import WakeResult

MAP_ENV = "MANSIO_TMUX_MAP"
ENTRY_ENV = "MANSIO_TMUX_ENTRY"
USER_ENV = "MANSIO_USER_ID"
MAX_TEXT = 8000


def safe_text(value: str) -> str:
    """Return text safe to type into a terminal prompt.

    Control characters are escaped and the result is capped so one wake
    cannot flood a pane.  The fixed wake path never uses this for bus cursors.
    """
    text = str(value)
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + "…[truncated]"
    escaped = "".join(
        char
        if char in "\n\t" or char.isprintable()
        else f"\\x{ord(char):04x}"
        if ord(char) <= 0xFFFF
        else f"\\U{ord(char):08x}"
        for char in text
    )
    return escaped.replace("\n", " ")


class TmuxDriver:
    """Type a full wake line into an idle pane from a saved tmux map."""

    name = "tmux"

    def __init__(
        self,
        *,
        map_path: Path | str | None = None,
        entry_name: str | None = None,
        user_id: str | None = None,
        runner: tmux_bridge.Runner | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        """Initialize with injectable map, target and tmux runner.

        Args:
            map_path: JSON map path; falls back to ``MANSIO_TMUX_MAP``.
            entry_name: Map entry name; falls back to ``MANSIO_TMUX_ENTRY``.
            user_id: Identity used for entry selection; falls back to ``MANSIO_USER_ID``.
            runner: tmux command runner; injected for tests.
            env: Environment mapping; defaults to ``os.environ``.
        """
        self._map_path = map_path
        self._entry_name = entry_name
        self._user_id = user_id
        self._runner = runner
        self._env: Mapping[str, str] = os.environ if env is None else env

    def _target(self) -> Path | None:
        """Return the configured map path, if any."""
        configured = self._map_path if self._map_path is not None else self._env.get(MAP_ENV)
        return Path(configured).expanduser() if configured else None

    def _entry(self) -> tuple[tmux_bridge.Runner, tmux_bridge.MapEntry] | None:
        """Resolve a runner and a concrete pane target, or ``None``."""
        path = self._target()
        if path is None:
            return None
        try:
            entries = tmux_bridge.load_map(path)
            name = self._entry_name or self._env.get(ENTRY_ENV)
            user = self._user_id or self._env.get(USER_ENV) or ""
            entry = tmux_bridge.select_entry(entries, name, user)
        except (tmux_bridge.BridgeError, OSError, ValueError):
            return None
        if not entry.target:
            return None
        runner = self._runner
        if runner is None:
            tmux_path = tmux_bridge.tmux_available()
            if tmux_path is None:
                return None
            runner = tmux_bridge.make_runner(tmux_path)
        return runner, entry

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Return whether a mapped idle pane is configured for this session."""
        return self._entry() is not None

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Type one full wake line after verifying the pane is idle.

        Returns ``enqueued`` when both ``send-keys`` calls succeed.  A busy
        pane or a non-empty draft is refused rather than overwritten.
        """
        resolved = self._entry()
        if resolved is None:
            return WakeResult("failed", "unavailable: no mapped tmux pane")
        runner, entry = resolved
        try:
            idle, reason = tmux_bridge.pane_state(runner, entry)
        except tmux_bridge.BridgeError as exc:
            return WakeResult("failed", f"tmux pane check failed: {exc}")
        if not idle:
            return WakeResult("failed", f"tmux pane not idle: {reason}")
        body = safe_text(text)
        try:
            typed = runner(["send-keys", "-t", entry.target, "-l", "--", body])
            if typed.returncode != 0:
                raise tmux_bridge.BridgeError(typed.stderr.strip() or "send-keys failed")
            entered = runner(["send-keys", "-t", entry.target, "Enter"])
            if entered.returncode != 0:
                raise tmux_bridge.BridgeError(entered.stderr.strip() or "Enter failed")
        except tmux_bridge.BridgeError as exc:
            return WakeResult("failed", str(exc))
        return WakeResult("enqueued", f"typed wake into {entry.target}; no processed ACK")


__all__ = ["TmuxDriver", "safe_text"]
