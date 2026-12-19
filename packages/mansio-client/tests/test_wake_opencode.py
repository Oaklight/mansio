"""Tests for the opencode local-server wake driver."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent.wake_drivers.opencode import OpenCodeDriver


class _FakeHandler(BaseHTTPRequestHandler):
    """Record requests and answer with a configurable status."""

    requests: list[tuple[str, str, str, dict[str, Any]]] = []
    status = 204

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8")
        self.requests.append(
            (
                self.command,
                self.path,
                self.headers.get("Content-Type", ""),
                json.loads(raw) if raw else {},
            )
        )
        self.send_response(self.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        """Silence the test server's request log."""


@pytest.fixture
def server() -> Any:
    """Run a local fake opencode server on an ephemeral port."""
    _FakeHandler.requests = []
    _FakeHandler.status = 204
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}"
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def wake(driver: OpenCodeDriver, text: str = "peer message", session: str | None = "s-1") -> Any:
    """Call the driver with the protocol's keyword arguments."""
    return driver.wake(text, session_id=session, tier="steer", workspace=Path("/tmp"))


def test_available_requires_url_and_session(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """The driver needs a configured URL and a valid session id."""
    monkeypatch.delenv("OPENCODE_SERVER_URL", raising=False)
    assert not OpenCodeDriver().available(session_id="s-1", workspace=None)
    monkeypatch.setenv("OPENCODE_SERVER_URL", server)
    assert OpenCodeDriver().available(session_id="s-1", workspace=None)
    assert not OpenCodeDriver().available(session_id=None, workspace=None)
    assert not OpenCodeDriver().available(session_id="bad/id", workspace=None)


def test_async_prompt_payload(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """The default path posts one text part to prompt_async."""
    monkeypatch.setenv("OPENCODE_SERVER_URL", server)
    result = wake(OpenCodeDriver())
    assert result.status == "enqueued"
    assert result.detail
    assert len(_FakeHandler.requests) == 1
    method, path, content_type, payload = _FakeHandler.requests[0]
    assert method == "POST"
    assert path == "/session/s-1/prompt_async"
    assert content_type == "application/json"
    assert payload == {"parts": [{"type": "text", "text": "peer message"}]}


def test_sync_message_endpoint(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """The non-async mode uses the message endpoint."""
    monkeypatch.setenv("OPENCODE_SERVER_URL", server)
    result = wake(OpenCodeDriver(async_prompt=False))
    assert result.status == "enqueued"
    assert _FakeHandler.requests[0][1] == "/session/s-1/message"


def test_http_error_is_failure(monkeypatch: pytest.MonkeyPatch, server: str) -> None:
    """A non-2xx response is a failed enqueue, never processed."""
    monkeypatch.setenv("OPENCODE_SERVER_URL", server)
    _FakeHandler.status = 500
    result = wake(OpenCodeDriver())
    assert result.status == "failed"
    assert "HTTP 500" in result.detail
    assert len(_FakeHandler.requests) == 1


def test_missing_session_makes_no_request(server: str) -> None:
    """A missing session id fails before any HTTP call."""
    result = wake(OpenCodeDriver(base_url=server), session=None)
    assert result.status == "failed"
    assert not _FakeHandler.requests


def test_oversized_or_control_text_is_rejected(server: str) -> None:
    """Body text is size-capped and control characters are refused."""
    driver = OpenCodeDriver(base_url=server)
    assert wake(driver, "x" * 32_001).status == "failed"
    assert wake(driver, "bad\x00text").status == "failed"
    assert not _FakeHandler.requests


def test_unsafe_url_is_refused() -> None:
    """Credentials and non-http schemes are never accepted."""
    assert not OpenCodeDriver(base_url="https://user:pw@127.0.0.1").available(
        session_id="s-1", workspace=None
    )
    result = wake(OpenCodeDriver(base_url="file:///tmp/socket"))
    assert result.status == "failed"
