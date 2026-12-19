"""Tests for the pi socket/RPC wake driver."""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent.wake_drivers.pi import PiDriver


class FakeProcess:
    """Record the RPC argv and written prompt lines."""

    def __init__(self) -> None:
        self.argv: list[str] | None = None
        self.lines: list[str] = []

    def write(self, line: str) -> None:
        """Record one stdin write."""
        self.lines.append(line)


def _factory(process: FakeProcess) -> Any:
    """Return a factory that captures argv and yields *process*."""
    calls: list[list[str]] = []

    def factory(argv: list[str]) -> FakeProcess:
        calls.append(argv)
        process.argv = argv
        return process

    factory.calls = calls  # type: ignore[attr-defined]
    return factory


@pytest.fixture
def socket_channel(tmp_path: Path) -> Any:
    """Listen on a temporary Unix socket and collect written lines."""
    path = tmp_path / "pi-wake.sock"
    received: list[str] = []
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                received.append(connection.recv(65_536).decode("utf-8"))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield path, received
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=2)


def wait_for(received: list[str]) -> str:
    """Return the first received line within a short bounded wait."""
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if received:
            return received[0]
        time.sleep(0.01)
    raise AssertionError("no socket line was received")


def wake(driver: PiDriver, text: str = "peer message", session: str | None = "s-1") -> Any:
    """Call the driver with the protocol's keyword arguments."""
    return driver.wake(text, session_id=session, tier="steer", workspace=Path("/tmp/work"))


def test_socket_wake_line(socket_channel: Any) -> None:
    """One wake writes one JSON line with the text and tier."""
    path, received = socket_channel
    driver = PiDriver(socket_path=path)
    assert driver.available(session_id=None, workspace=None)
    result = wake(driver)
    assert result.status == "enqueued"
    assert json.loads(wait_for(received).strip()) == {"text": "peer message", "tier": "steer"}


def test_socket_path_from_environment(monkeypatch: pytest.MonkeyPatch, socket_channel: Any) -> None:
    """The driver reads the injected socket path from the environment."""
    path, received = socket_channel
    monkeypatch.setenv("MANSIO_PI_WAKE_SOCKET", str(path))
    result = wake(PiDriver())
    assert result.status == "enqueued"
    assert json.loads(wait_for(received).strip())["text"] == "peer message"


def test_rpc_fallback_line() -> None:
    """Without a socket, a session id enables the RPC prompt fallback."""
    process = FakeProcess()
    factory = _factory(process)
    result = wake(PiDriver(socket_path=None, process_factory=factory))
    assert result.status == "enqueued"
    assert factory.calls == [["pi", "--mode", "rpc", "--session", "s-1"]]
    assert process.lines == ['{"type": "prompt", "message": "peer message"}\n']


def test_missing_socket_and_session_fails() -> None:
    """No socket and no session id is a failure, not a silent no-op."""
    process = FakeProcess()
    result = wake(PiDriver(socket_path=None, process_factory=_factory(process)), session=None)
    assert result.status == "failed"
    assert not process.lines


def test_plain_file_is_not_a_socket(tmp_path: Path) -> None:
    """A regular file at the socket path does not block the RPC fallback."""
    path = tmp_path / "not-a-socket"
    path.write_text("stale", encoding="utf-8")
    process = FakeProcess()
    result = wake(PiDriver(socket_path=path, process_factory=_factory(process)))
    assert result.status == "enqueued"
    assert process.argv == ["pi", "--mode", "rpc", "--session", "s-1"]


def test_invalid_text_and_tier_are_rejected(tmp_path: Path) -> None:
    """Body size and tier names are validated before any write."""
    process = FakeProcess()
    driver = PiDriver(socket_path=tmp_path / "none", process_factory=_factory(process))
    assert wake(driver, "x" * 32_001).status == "failed"
    assert wake(driver, "nul\x00byte").status == "failed"
    assert driver.wake("hi", session_id="s-1", tier="bad tier", workspace=None).status == "failed"
    assert not process.lines


def test_availability(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Availability reflects the socket, a session id, and the executable."""
    monkeypatch.setattr("mansio_client.agent.wake_drivers.pi.shutil.which", lambda _name: None)
    driver = PiDriver(socket_path=tmp_path / "none")
    assert not driver.available(session_id="s-1", workspace=None)
    assert not PiDriver(process_factory=_factory(FakeProcess())).available(
        session_id=None, workspace=None
    )
    assert PiDriver(process_factory=_factory(FakeProcess())).available(
        session_id="s-1", workspace=None
    )
    assert not PiDriver(socket_path="relative.sock").available(session_id="s-1", workspace=None)
