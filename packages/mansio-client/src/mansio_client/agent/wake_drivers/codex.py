"""Codex native wake driver: queue a turn with the Codex CLI.

Codex 0.162.1 exposes ``codex queue --thread <id> --message <text>``.  A zero
exit means the message was queued; it is not a ``turn/completed`` signal, so
this driver reports only ``enqueued``.  The executable and the process runner
are injectable, and diagnostics are redacted before they enter a result.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from .base import WakeResult

DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_DETAIL_CHARS = 300
Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
Which = Callable[[str], str | None]

_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b([A-Za-z_][A-Za-z0-9_]*(?:TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL|AUTH)"
    r"[A-Za-z0-9_]*)\s*=\s*\S+"
)
_TOKEN = re.compile(r"\b(?:mst|pzt|act)-[A-Za-z0-9_=-]{8,}")
_CREDENTIAL_URL = re.compile(r"(?i)\b(https?://)[^\s/@]+:[^\s/@]+@")


def redact(text: str, *, drop: tuple[str, ...] = ()) -> str:
    """Return a short diagnostic string with credentials and payloads removed.

    Args:
        text: Raw stderr or an exception message.
        drop: Literal strings to remove first, such as the workspace or the
            queued message text.

    Returns:
        A whitespace-normalized string capped at :data:`MAX_DETAIL_CHARS`, or
        ``"<empty>"`` when nothing remains.
    """
    cleaned = text
    for value in drop:
        if value:
            cleaned = cleaned.replace(value, "<redacted>")
    cleaned = _TOKEN.sub("<redacted-token>", cleaned)
    cleaned = _SECRET_ASSIGNMENT.sub(lambda match: f"{match.group(1)}=<redacted>", cleaned)
    cleaned = _CREDENTIAL_URL.sub(lambda match: f"{match.group(1)}<redacted>@", cleaned)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > MAX_DETAIL_CHARS:
        cleaned = cleaned[:MAX_DETAIL_CHARS] + "..."
    return cleaned or "<empty>"


class CodexDriver:
    """Queue one Codex turn through the native CLI."""

    name = "codex"

    def __init__(
        self,
        *,
        executable: str = "codex",
        runner: Runner | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        which: Which | None = None,
    ) -> None:
        """Initialize the driver with injectable process dependencies.

        Args:
            executable: CLI name or path used as argv[0].
            runner: Callable that receives ``(argv, timeout)``; tests inject a
                fake.  The default calls :func:`subprocess.run` with a list
                argv and no shell.
            timeout: Bounded wait in seconds for one ``codex queue`` call.
            which: Executable lookup; defaults to :func:`shutil.which`.  Not
                consulted when *runner* is injected.

        Raises:
            ValueError: If *timeout* is not positive or finite.
        """
        if timeout <= 0 or timeout != timeout or timeout == float("inf"):
            raise ValueError("timeout must be positive and finite")
        self.executable = executable
        self.timeout = timeout
        self._runner = runner
        self._which = which if which is not None else shutil.which

    def _run(self, argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        """Run one argv via subprocess without a shell."""
        return subprocess.run(
            argv,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Return whether a non-empty thread id and a CLI are available.

        An injected runner bypasses the executable lookup so tests never need
        a real Codex installation.  Availability does not claim that a queued
        turn completed.
        """
        if not session_id or not session_id.strip() or not self.executable:
            return False
        if self._runner is not None:
            return True
        return self._which(self.executable) is not None

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Queue *text* in the Codex thread named by *session_id*.

        Args:
            text: Payload passed as the ``--message`` argv element.
            session_id: Required Codex thread id.
            tier: Delivery tier requested by the caller; recorded only in the
                detail of an enqueue so argv stays the native CLI contract.
            workspace: Workspace used to redact diagnostics.

        Returns:
            ``enqueued`` on CLI exit 0, ``failed`` with a redacted detail on
            timeout, spawn error or non-zero exit.  Never ``processed``.
        """
        if not session_id or not session_id.strip():
            return WakeResult("failed", "unavailable: codex queue needs a non-empty session id")
        if not self.available(session_id=session_id, workspace=workspace):
            return WakeResult(
                "failed", f"unavailable: codex executable not found: {self.executable}"
            )
        argv = [self.executable, "queue", "--thread", session_id, "--message", text]
        runner = self._runner if self._runner is not None else self._run
        drop = (text, str(workspace) if workspace is not None else "")
        try:
            completed = runner(argv, self.timeout)
        except subprocess.TimeoutExpired:
            return WakeResult("failed", f"codex queue timed out after {self.timeout:g}s")
        except OSError as exc:
            return WakeResult("failed", f"cannot run codex queue: {redact(str(exc), drop=drop)}")
        if completed.returncode != 0:
            stderr = redact(completed.stderr or "", drop=drop)
            return WakeResult("failed", f"codex queue exit {completed.returncode}: {stderr}")
        return WakeResult("enqueued", f"codex queue accepted thread {session_id} (tier={tier})")


__all__ = ["CodexDriver", "redact"]
