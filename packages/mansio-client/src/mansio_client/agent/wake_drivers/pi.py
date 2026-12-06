"""Idle-wake driver for pi through a local extension socket or RPC.

The shipped ``assets/pi-wake.js`` extension listens on a Unix socket named by
``MANSIO_PI_WAKE_SOCKET`` and calls ``pi.sendMessage`` after
``session_start``.  This driver writes one JSON line per wake to that socket.
When no socket is present it falls back to ``pi --mode rpc --session <id>``
and writes one prompt line, but only when a session id is given.  Either
path only acknowledges enqueue; turn completion is never claimed.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from mansio_client.env import validate_session_id

from .base import WakeResult

MAX_WAKE_BYTES = 32_000
MAX_SOCKET_PATH_CHARS = 200
SOCKET_ENV = "MANSIO_PI_WAKE_SOCKET"
RpcFactory = Callable[[list[str]], Any]


def _resolve_socket_path(socket_path: str | Path | None) -> Path | None:
    """Return an absolute socket path from an argument or the environment."""
    raw = str(socket_path) if socket_path is not None else os.environ.get(SOCKET_ENV)
    if raw is None or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute() or len(str(path)) > MAX_SOCKET_PATH_CHARS:
        return None
    return path


def _is_socket(path: Path | None) -> bool:
    """Whether *path* is an existing Unix socket."""
    if path is None:
        return False
    try:
        return stat.S_ISSOCK(path.stat().st_mode)
    except OSError:
        return False


def _validated_text(text: str) -> str:
    """Return *text* after size and control-character checks."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("wake text must be a non-empty string")
    if any(ord(char) < 32 and char not in "\n\t\r" for char in text):
        raise ValueError("wake text contains a control character")
    if len(text.encode("utf-8")) > MAX_WAKE_BYTES:
        raise ValueError(f"wake text exceeds {MAX_WAKE_BYTES} bytes")
    return text


def _validated_tier(tier: str) -> str:
    """Return a validated, protocol-safe tier name."""
    value = str(tier).strip()
    if not value or len(value) > 32 or any(not (char.isalnum() or char in "-_") for char in value):
        raise ValueError("invalid wake tier")
    return value


class _PiRpcProcess:
    """A ``pi --mode rpc`` child with a write-only stdin pipe."""

    def __init__(self, argv: list[str]) -> None:
        """Start the child without a shell.

        Args:
            argv: Argument list for the pi RPC process.

        Raises:
            RuntimeError: If the child has no stdin pipe.
        """
        self._process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        if self._process.stdin is None:
            self._process.terminate()
            raise RuntimeError("pi rpc did not provide a stdin pipe")
        self._stdin = self._process.stdin

    def write(self, line: str) -> None:
        """Write one newline-terminated JSON-RPC line."""
        self._stdin.write(line)
        self._stdin.flush()


class PiDriver:
    """Write one wake line to a pi extension socket or pi RPC child.

    The socket path and RPC factory are injectable; tests use a temporary
    Unix socket or a fake process and never start a real pi session.
    """

    name = "pi"

    def __init__(
        self,
        *,
        socket_path: str | Path | None = None,
        executable: str = "pi",
        process_factory: RpcFactory | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Configure the driver.

        Args:
            socket_path: Extension socket path; falls back to
                ``MANSIO_PI_WAKE_SOCKET``.
            executable: pi executable used only by the RPC fallback.
            process_factory: Optional factory receiving the RPC argv list.
            timeout: Unix socket timeout in seconds.
        """
        if not executable or any(char.isspace() for char in executable):
            raise ValueError("pi executable must be a non-empty token")
        self._socket_path = socket_path
        self._executable = executable
        self._process_factory = process_factory
        self._timeout = timeout

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Whether an extension socket or an RPC fallback can be used."""
        if _is_socket(_resolve_socket_path(self._socket_path)):
            return True
        try:
            if not validate_session_id(session_id or ""):
                return False
        except ValueError:
            return False
        if self._process_factory is not None:
            return True
        return shutil.which(self._executable) is not None

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        """Deliver one wake through the extension socket or RPC fallback.

        Args:
            text: Peer-authored wake text; JSON-encoded by this method.
            session_id: Required only for the RPC fallback.
            tier: Tier forwarded to the extension socket.
            workspace: Unused; kept for the driver protocol.

        Returns:
            ``enqueued`` after a successful socket write or RPC prompt line.
        """
        try:
            body = _validated_text(text)
            level = _validated_tier(tier)
        except ValueError as exc:
            return WakeResult("failed", f"invalid wake request: {exc}")

        path = _resolve_socket_path(self._socket_path)
        if _is_socket(path):
            line = json.dumps({"text": body, "tier": level}, ensure_ascii=True) + "\n"
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
                    channel.settimeout(self._timeout)
                    channel.connect(str(path))
                    channel.sendall(line.encode("utf-8"))
            except (OSError, ValueError) as exc:
                return WakeResult("failed", f"pi wake socket: {type(exc).__name__}: {exc}")
            return WakeResult("enqueued", f"wrote wake line to {path}")

        try:
            sid = validate_session_id(session_id or "")
        except ValueError as exc:
            return WakeResult("failed", f"unavailable: no pi wake socket and no session id: {exc}")
        argv = [self._executable, "--mode", "rpc", "--session", sid]
        factory = self._process_factory if self._process_factory is not None else _PiRpcProcess
        line = json.dumps({"type": "prompt", "message": body}, ensure_ascii=True) + "\n"
        try:
            process = factory(argv)
            process.write(line)
        except Exception as exc:
            return WakeResult("failed", f"pi rpc: {type(exc).__name__}: {exc}")
        return WakeResult("enqueued", f"wrote prompt line to pi session {sid}")
