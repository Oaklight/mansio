"""Static, opt-in probe profiles for the five wake runtimes.

A profile records where a runtime gets its session id, what a live probe must
install or observe, and how a live probe can obtain an acknowledgement.  Echo
path builders only compute a path from an injected workspace and a sanitized
session id: they never read or write files, inspect the environment, or start
a process.  A live harness owns all side effects.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mansio_client.agent import config

EchoPathBuilder = Callable[[str, Path], Path]

_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_SESSION_PART = 64


@dataclass(frozen=True)
class WakeProbeProfile:
    """Frozen description of one runtime's wake-probe inputs.

    Attributes:
        name: Runtime id used by ``mansio-agent`` and the probe CLI.
        session_source: One of ``config.SESSION_SOURCES``; where the runtime
            session id comes from.
        echo_path_builder: Pure ``(session_id, workspace) -> Path`` builder
            for the generic echo file a live harness may watch.
        prerequisites: Conditions a live probe needs before it can run.
        notes: How a live probe obtains an acknowledgement for this runtime,
            and which signals do not count as acknowledgement.
    """

    name: str
    session_source: str
    echo_path_builder: EchoPathBuilder
    prerequisites: tuple[str, ...]
    notes: str


def _sanitize_session_id(session_id: str) -> str:
    """Return a single safe path component derived from *session_id*.

    Args:
        session_id: Runtime session id, possibly malformed or absolute.

    Returns:
        Letters, digits, dots, underscores and hyphens only, at most 64
        characters, or ``"unknown"`` when nothing usable remains.
    """
    safe = _UNSAFE_RE.sub("-", session_id).strip("-.")[:_MAX_SESSION_PART].rstrip("-.")
    return safe or "unknown"


def _echo_path_builder(runtime: str) -> EchoPathBuilder:
    """Build the pure echo-path builder for one runtime.

    Args:
        runtime: Runtime id embedded in the echo file name.

    Returns:
        A function that derives a path under the injected workspace from a
        sanitized session id, without touching the filesystem.
    """

    def build(session_id: str, workspace: Path) -> Path:
        """Return the echo path for one session and workspace.

        Args:
            session_id: Runtime session id to embed in the file name.
            workspace: Directory that owns the session; may be a ``Path`` or
                a path-like string.

        Returns:
            A path below ``workspace/.mansio/wake-probe``.
        """
        safe = _sanitize_session_id(session_id)
        return Path(workspace) / ".mansio" / "wake-probe" / f"{runtime}-{safe}.echo"

    return build


PROFILES: dict[str, WakeProbeProfile] = {
    "claude": WakeProbeProfile(
        name="claude",
        session_source="hook_payload",
        echo_path_builder=_echo_path_builder("claude"),
        prerequisites=(
            "managed Stop wake hook installed",
            "SessionStart hook publishing the session id",
            "session transcript readable after the wake",
        ),
        notes=(
            "Live ack source: the Claude transcript for the session. After the managed "
            "Stop hook re-arms and a new turn runs, read the session transcript and look "
            "for the probe text in a later entry; a hook exit status alone only proves "
            "enqueue. The transcript path is discovered from the runtime, not from a "
            "hard-coded home directory."
        ),
    ),
    "codex": WakeProbeProfile(
        name="codex",
        session_source="hook_payload",
        echo_path_builder=_echo_path_builder("codex"),
        prerequisites=(
            "managed Stop wake hook installed",
            "SessionStart handoff for the session id",
            "`codex queue --thread` available",
            "thread event stream exposing turn/completed",
        ),
        notes=(
            "Live ack source: the `turn/completed` event for the thread. Enqueue with "
            "`codex queue --thread <session_id>`, then follow the thread's event stream "
            "and wait for `turn/completed` after the send; a successful queue exit alone "
            "only proves enqueue."
        ),
    ),
    "opencode": WakeProbeProfile(
        name="opencode",
        session_source="env",
        echo_path_builder=_echo_path_builder("opencode"),
        prerequisites=(
            "managed opencode wake plugin configured",
            "session id available from the runtime environment",
            "session messages readable for the target session",
        ),
        notes=(
            "Live ack source: opencode session messages for the session id. After the "
            "managed plugin injects context at `session.idle`, read the session messages "
            "and look for a new part containing the probe text; a 204 response from the "
            "message endpoint alone only proves enqueue."
        ),
    ),
    "agy": WakeProbeProfile(
        name="agy",
        session_source="env",
        echo_path_builder=_echo_path_builder("agy"),
        prerequisites=(
            "managed ACP Stop handler installed",
            "ACP stdio session/resume available",
            "subscription to session/update notifications",
            "session id available from the runtime environment",
        ),
        notes=(
            "Live ack source: ACP `session/update` notifications on the stdio connection. "
            "Resume the ACP session, send `session/prompt` with the probe text, and wait "
            "for a `session/update` carrying the echoed text; the prompt response alone "
            "only proves enqueue."
        ),
    ),
    "pi": WakeProbeProfile(
        name="pi",
        session_source="env",
        echo_path_builder=_echo_path_builder("pi"),
        prerequisites=(
            "installed pi extension bridge",
            "live pi session with session_start registered",
            "extension echo enabled for the wake custom message",
            "session id available from the runtime environment",
        ),
        notes=(
            "Live ack source: an extension echo. The installed pi extension handles the "
            "`mansio-wake` custom message and writes the probe text to the echo path; "
            "wait for that path to contain the text after delivery. A successful RPC "
            "send alone only proves enqueue."
        ),
    ),
}


def profile_for(name: str) -> WakeProbeProfile:
    """Return the frozen probe profile for one runtime.

    Args:
        name: Runtime id, one of ``claude``, ``codex``, ``opencode``, ``agy``
            or ``pi``.

    Returns:
        The profile registered for *name*.

    Raises:
        config.ConfigError: If *name* has no probe profile.
    """
    try:
        return PROFILES[name]
    except KeyError:
        raise config.ConfigError(f"no wake probe profile for {name!r}") from None


__all__ = ["PROFILES", "WakeProbeProfile", "profile_for"]
