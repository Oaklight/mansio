"""Idle-wake driver for agy over its ACP stdio interface.

agy 1.5.25 speaks JSON-RPC lines on ``agy acp``.  This driver sends
``initialize``, resumes (or loads) one conversation, then posts one
``session/prompt`` with a text part.  No permission approval is ever sent,
and a successful prompt result only acknowledges enqueue, not turn
completion.  Both the executable and the transport are injectable.
"""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any, Protocol

from mansio_client.env import validate_session_id

from .base import WakeResult

MAX_WAKE_BYTES = 32_000


class AcpTransport(Protocol):
    """Minimal line-oriented ACP transport used by this driver."""

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message."""

    def recv(self, timeout: float) -> dict[str, Any]:
        """Read one JSON-RPC message within *timeout* seconds."""

    def close(self) -> None:
        """Release the transport."""


class _RpcError(Exception):
    """An ACP error response or a malformed response."""


class _SubprocessAcpTransport:
    """ACP transport backed by a ``agy acp`` child process."""

    def __init__(self, argv: list[str]) -> None:
        """Start the child and pump stdout into a bounded-thread queue.

        Args:
            argv: Argument list; never passed through a shell.

        Raises:
            RuntimeError: If the child has no stdin or stdout pipe.
        """
        self._process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )
        stdin, stdout = self._process.stdin, self._process.stdout
        if stdin is None or stdout is None:
            self.close()
            raise RuntimeError("agy acp did not provide stdio pipes")
        self._stdin = stdin
        self._messages: queue.Queue[str | None] = queue.Queue()
        self._reader = threading.Thread(target=self._read, args=(stdout,), daemon=True)
        self._reader.start()

    def _read(self, stdout: Any) -> None:
        """Forward stdout lines, then signal EOF to readers."""
        try:
            for line in stdout:
                self._messages.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self._messages.put(None)

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON line to the child's stdin."""
        self._stdin.write(json.dumps(message, ensure_ascii=True) + "\n")
        self._stdin.flush()

    def recv(self, timeout: float) -> dict[str, Any]:
        """Read and decode one JSON line within *timeout* seconds."""
        try:
            line = self._messages.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError("no ACP response before timeout") from exc
        if line is None:
            raise EOFError("agy acp closed stdout")
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError("ACP response is not an object")
        return value

    def close(self) -> None:
        """Stop the reader and terminate the child if it is still running."""
        stdin = getattr(self, "_stdin", None)
        if stdin is not None:
            with suppress(OSError):
                stdin.close()
        process = getattr(self, "_process", None)
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                process.kill()
                process.wait(timeout=1)
        reader = getattr(self, "_reader", None)
        if reader is not None:
            reader.join(timeout=1)


def _validated_text(text: str) -> str:
    """Return *text* after size and control-character checks."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("wake text must be a non-empty string")
    if any(ord(char) < 32 and char not in "\n\t\r" for char in text):
        raise ValueError("wake text contains a control character")
    if len(text.encode("utf-8")) > MAX_WAKE_BYTES:
        raise ValueError(f"wake text exceeds {MAX_WAKE_BYTES} bytes")
    return text


def _rpc(
    transport: AcpTransport,
    request_id: int,
    method: str,
    params: dict[str, Any],
    timeout: float,
) -> dict[str, Any]:
    """Send one request and return its result, ignoring notifications.

    Permission requests from the agent are never answered: that would
    auto-approve tool calls.  Only messages with the matching id are handled.
    """
    transport.send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"no ACP response to {method}")
        response = transport.recv(remaining)
        if response.get("id") != request_id:
            continue
        if "error" in response:
            raise _RpcError(f"{method}: {response['error']}")
        result = response.get("result")
        if not isinstance(result, dict):
            raise _RpcError(f"{method}: missing object result")
        return result


class AgyDriver:
    """Queue one wake in an agy conversation through ACP stdio.

    The executable and transport factory are injectable so tests never start
    a real CLI.  A successful ``session/prompt`` result means the prompt was
    accepted; it is never reported as ``processed``.
    """

    name = "agy"

    def __init__(
        self,
        *,
        executable: str = "agy",
        transport_factory: Callable[[list[str]], AcpTransport] | None = None,
        timeout: float = 5.0,
    ) -> None:
        """Configure the driver.

        Args:
            executable: Executable name or absolute path; no shell is used.
            transport_factory: Optional factory receiving the argv list.
            timeout: Bound for each ACP read, in seconds.
        """
        if not executable or any(char.isspace() for char in executable):
            raise ValueError("agy executable must be a non-empty token")
        self._executable = executable
        self._transport_factory = transport_factory
        self._timeout = timeout

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        """Whether a conversation id and an agy executable are available."""
        try:
            if not validate_session_id(session_id or ""):
                return False
        except ValueError:
            return False
        if self._transport_factory is not None:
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
        """Resume one agy conversation and post one prompt part.

        Args:
            text: Peer-authored wake text; JSON-encoded by this method.
            session_id: Required agy conversation id.
            tier: Delivery tier; not part of the ACP prompt payload.
            workspace: Optional cwd for ``session/load``.

        Returns:
            ``enqueued`` on a successful prompt result, otherwise ``failed``.
        """
        try:
            sid = validate_session_id(session_id or "")
            body = _validated_text(text)
        except ValueError as exc:
            return WakeResult("failed", f"unavailable: invalid wake request: {exc}")

        argv = [self._executable, "acp"]
        factory = (
            self._transport_factory
            if self._transport_factory is not None
            else _SubprocessAcpTransport
        )
        transport: AcpTransport | None = None
        try:
            transport = factory(argv)
            _rpc(
                transport,
                1,
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientInfo": {"name": "mansio-agent", "version": "1"},
                    "clientCapabilities": {},
                },
                self._timeout,
            )
            load_params: dict[str, Any] = {"sessionId": sid}
            if workspace is not None:
                load_params["cwd"] = str(workspace)
            try:
                _rpc(transport, 2, "session/resume", {"sessionId": sid}, self._timeout)
            except _RpcError:
                _rpc(transport, 3, "session/load", load_params, self._timeout)
            _rpc(
                transport,
                4,
                "session/prompt",
                {"sessionId": sid, "prompt": [{"type": "text", "text": body}]},
                self._timeout,
            )
        except Exception as exc:
            return WakeResult("failed", f"{type(exc).__name__}: {exc}")
        finally:
            if transport is not None:
                transport.close()
        return WakeResult("enqueued", f"ACP prompt accepted in session {sid}")
