"""Tests for the agy ACP-stdio wake driver."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent.wake_drivers.agy import AgyDriver


class FakeAcp:
    """Scripted ACP transport that records every sent line."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.sent: list[dict[str, Any]] = []
        self.responses = list(responses)
        self.closed = False

    def send(self, message: dict[str, Any]) -> None:
        """Record one outgoing JSON-RPC message."""
        self.sent.append(message)

    def recv(self, timeout: float) -> dict[str, Any]:
        """Return the next scripted response with a bounded timeout."""
        assert timeout > 0
        if not self.responses:
            raise AssertionError("unexpected ACP read")
        return self.responses.pop(0)

    def close(self) -> None:
        """Record transport shutdown."""
        self.closed = True


def _reply(request_id: int, *, error: bool = False) -> dict[str, Any]:
    """Build one JSON-RPC response."""
    if error:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32602, "message": "no session"},
        }
    return {"jsonrpc": "2.0", "id": request_id, "result": {}}


def _factory(transport: FakeAcp) -> Any:
    """Return a transport factory capturing the argv list."""
    calls: list[list[str]] = []

    def factory(argv: list[str]) -> FakeAcp:
        calls.append(argv)
        return transport

    factory.calls = calls  # type: ignore[attr-defined]
    return factory


def wake(driver: AgyDriver, text: str = "peer message", session: str | None = "s-1") -> Any:
    """Call the driver with the protocol's keyword arguments."""
    return driver.wake(text, session_id=session, tier="steer", workspace=Path("/tmp/work"))


def test_resume_and_prompt() -> None:
    """Resume succeeds, then one ACP prompt part is accepted."""
    transport = FakeAcp([_reply(1), _reply(2), _reply(4)])
    factory = _factory(transport)
    result = wake(AgyDriver(transport_factory=factory))
    assert result.status == "enqueued"
    assert factory.calls == [["agy", "acp"]]
    assert [item["method"] for item in transport.sent] == [
        "initialize",
        "session/resume",
        "session/prompt",
    ]
    assert transport.sent[2]["params"] == {
        "sessionId": "s-1",
        "prompt": [{"type": "text", "text": "peer message"}],
    }
    assert transport.closed


def test_load_fallback() -> None:
    """A rejected resume falls back to session/load with the workspace."""
    transport = FakeAcp([_reply(1), _reply(2, error=True), _reply(3), _reply(4)])
    result = wake(AgyDriver(transport_factory=_factory(transport)))
    assert result.status == "enqueued"
    assert [item["method"] for item in transport.sent] == [
        "initialize",
        "session/resume",
        "session/load",
        "session/prompt",
    ]
    assert transport.sent[2]["params"]["sessionId"] == "s-1"
    assert transport.sent[2]["params"]["cwd"] == "/tmp/work"


def test_permission_request_is_not_approved() -> None:
    """A peer request for permission is ignored, not auto-approved."""
    transport = FakeAcp(
        [
            _reply(1),
            {"jsonrpc": "2.0", "method": "session/requestPermission", "params": {}},
            _reply(2),
            _reply(4),
        ]
    )
    result = wake(AgyDriver(transport_factory=_factory(transport)))
    assert result.status == "enqueued"
    assert not any("permission" in item.get("method", "").lower() for item in transport.sent)
    assert not any("result" in item for item in transport.sent)


def test_prompt_error_is_failed() -> None:
    """An ACP error response never becomes an enqueue acknowledgement."""
    transport = FakeAcp([_reply(1), _reply(2), _reply(4, error=True)])
    result = wake(AgyDriver(transport_factory=_factory(transport)))
    assert result.status == "failed"
    assert "session/prompt" in result.detail


def test_timeout_is_failed() -> None:
    """A stalled ACP read fails within the bound instead of hanging."""

    class Stalled(FakeAcp):
        def recv(self, timeout: float) -> dict[str, Any]:
            raise TimeoutError("no response")

    result = wake(AgyDriver(transport_factory=_factory(Stalled([])), timeout=0.01))
    assert result.status == "failed"
    assert "TimeoutError" in result.detail


def test_missing_session_and_text_are_rejected() -> None:
    """Invalid prerequisites fail before spawning a transport."""
    transport = FakeAcp([])
    driver = AgyDriver(transport_factory=_factory(transport))
    assert wake(driver, session=None).status == "failed"
    assert wake(driver, session="bad/id").status == "failed"
    assert wake(driver, text="x" * 32_001).status == "failed"
    assert wake(driver, text="nul\x00byte").status == "failed"
    assert not transport.sent


def test_available_and_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Availability depends on a valid id and a resolvable executable."""
    factory = _factory(FakeAcp([]))
    assert AgyDriver(transport_factory=factory).available(session_id="s-1", workspace=None)
    assert not AgyDriver(transport_factory=factory).available(session_id=None, workspace=None)
    monkeypatch.setattr("mansio_client.agent.wake_drivers.agy.shutil.which", lambda _name: None)
    assert not AgyDriver().available(session_id="s-1", workspace=None)


def test_custom_executable_is_used() -> None:
    """The injected executable reaches the transport as a plain argv list."""
    transport = FakeAcp([_reply(1), _reply(2), _reply(4)])
    factory = _factory(transport)
    result = wake(AgyDriver(executable="/opt/bin/agy", transport_factory=factory))
    assert result.status == "enqueued"
    assert factory.calls == [["/opt/bin/agy", "acp"]]
