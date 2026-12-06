"""Auto-collected presence metadata for a client's heartbeat.

``collect_presence_metadata`` reads a small, fixed set of facts about the
running process (runtime, working directory, pid, host, tmux pane) so an
operator can tell agents apart in ``mansio_agents`` and the admin roster.
Safety rules: only the fields below are ever collected, nothing is read from
the environment beyond the named variables, every value is a bounded string or
integer, and no token, user path other than ``cwd``, or environment dump is
included. Explicit metadata always wins, key by key, and
``MANSIO_PRESENCE_AUTO=0`` turns collection off.
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
from collections.abc import Mapping
from typing import Any

MAX_VALUE_LENGTH = 512
_OFF_VALUES = frozenset({"0", "false", "no", "off"})
_PANE_RE = re.compile(r"^%[0-9]+\Z")
_RUNTIME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}\Z")

# Runtime inferred from a variable the host runtime sets, when
# ``MANSIO_RUNTIME`` is not given.
_RUNTIME_MARKERS: tuple[tuple[str, str], ...] = (
    ("CLAUDE_CODE_SESSION_ID", "claude"),
    ("CLAUDECODE", "claude"),
    ("CODEX_SESSION_ID", "codex"),
    ("CODEX_THREAD_ID", "codex"),
)


def auto_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether auto-collection is on (``MANSIO_PRESENCE_AUTO`` is not an off value)."""
    env = os.environ if env is None else env
    return env.get("MANSIO_PRESENCE_AUTO", "1").strip().lower() not in _OFF_VALUES


def _bounded(value: str) -> str:
    return value[:MAX_VALUE_LENGTH]


def _runtime(env: Mapping[str, str]) -> str | None:
    explicit = env.get("MANSIO_RUNTIME", "").strip().lower()
    if explicit:
        return explicit if _RUNTIME_RE.match(explicit) else None
    for variable, runtime in _RUNTIME_MARKERS:
        if env.get(variable):
            return runtime
    return None


def _tmux(env: Mapping[str, str]) -> dict[str, str] | None:
    pane = env.get("TMUX_PANE", "")
    if not env.get("TMUX") or not _PANE_RE.match(pane):
        return None
    info = {"pane": pane}
    socket_path = env["TMUX"].split(",", 1)[0]
    if socket_path:
        info["socket"] = _bounded(os.path.basename(socket_path))
    return info


def collect_presence_metadata(
    env: Mapping[str, str] | None = None,
    *,
    display_name: str | None = None,
    auto: bool | None = None,
) -> dict[str, Any]:
    """Return the presence metadata a heartbeat carries by default.

    Always contains ``display_name`` when given. With auto-collection on it
    adds ``name`` (the same display name), ``runtime`` (from ``MANSIO_RUNTIME`` or a host marker), ``cwd``,
    ``pid``, ``host`` and, inside tmux, ``tmux`` (``pane`` and ``socket``).
    A field that cannot be determined is omitted rather than guessed. *auto*,
    when given, decides collection instead of ``MANSIO_PRESENCE_AUTO`` (a
    client built with ``presence_auto`` resolves it once and passes it here).
    """
    env = os.environ if env is None else env
    metadata: dict[str, Any] = {}
    if display_name is not None:
        metadata["display_name"] = display_name
    if not (auto_enabled(env) if auto is None else auto):
        return metadata
    if display_name is not None:
        metadata["name"] = display_name
    runtime = _runtime(env)
    if runtime is not None:
        metadata["runtime"] = runtime
    with contextlib.suppress(OSError):
        metadata["cwd"] = _bounded(os.getcwd())
    metadata["pid"] = os.getpid()
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    if host:
        metadata["host"] = _bounded(host)
    tmux = _tmux(env)
    if tmux is not None:
        metadata["tmux"] = tmux
    return metadata


def merge_presence_metadata(
    auto: Mapping[str, Any], explicit: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Merge *explicit* over *auto*, key by key (explicit wins)."""
    merged = dict(auto)
    if explicit:
        merged.update(explicit)
    return merged
