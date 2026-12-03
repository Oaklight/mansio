"""Client-side session support: resolution, header, cursors, directed DMs."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from mansio_client import client as client_module
from mansio_client.client import MansioClient
from mansio_client.env import resolve_session_id
from mansio_client.transport import HttpTransport
from mansio_core.transport import Transport
from mansio_core.types import Message, UserPresence


class _CursorTransport:
    """Transport stub that serves one snapshot per channel."""

    def __init__(self, snapshots: dict[str, dict[str, str]]) -> None:
        self._snapshots = snapshots
        self.queried: list[str] = []

    def query(self, channel: str, limit: int = 1, order: str = "newest") -> list:
        self.queried.append(channel)
        payload = self._snapshots.get(channel)
        if payload is None:
            return []
        return [SimpleNamespace(msg_type="cursor_snapshot", payload=json.dumps(payload))]


def _client(user_id: str = "alice", session_id: str | None = None) -> MansioClient:
    client = MansioClient.__new__(MansioClient)
    client._user_id = user_id
    client._session_id = session_id
    return client


class _SendClient(MansioClient):
    """Client whose ``channel_send`` records the channel it was given."""

    def __init__(self, seen: dict[str, str], user_id: str = "alice") -> None:
        self._user_id = user_id
        self._session_id = None
        self._seen = seen

    def channel_send(
        self,
        channel: str,
        content: str,
        msg_type: str = "chat",
        metadata: dict | None = None,
        parent_id: str | None = None,
        intent: str | None = None,
    ) -> str:
        self._seen["channel"] = channel
        return "m1"


class _ReadClient(MansioClient):
    """Client whose ``channel_read`` records the channel it was given."""

    def __init__(self, seen: dict[str, str], user_id: str, session_id: str) -> None:
        self._user_id = user_id
        self._session_id = session_id
        self._seen = seen

    def channel_read(
        self,
        channel: str,
        limit: int = 10,
        after: str | None = None,
        order: Literal["oldest", "newest"] = "newest",
        thread_id: str | None = None,
        intent: str | None = None,
        include_own: bool = True,
    ) -> list[Message]:
        self._seen["channel"] = channel
        return []


class TestResolution:
    def test_explicit_mansio_session_wins(self, monkeypatch) -> None:
        monkeypatch.setenv("MANSIO_SESSION_ID", "explicit")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude")
        assert resolve_session_id("claude") == "explicit"

    def test_runtime_variable_is_used(self, monkeypatch) -> None:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-1")
        assert resolve_session_id("claude") == "claude-1"
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-1")
        assert resolve_session_id("codex") == "codex-1"

    def test_codex_session_variable_wins_over_thread_id(self, monkeypatch) -> None:
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session")
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread")
        assert resolve_session_id("codex") == "codex-session"

    def test_plain_runtime_tries_codex_session_before_thread_id(self, monkeypatch) -> None:
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session")
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-thread")
        assert resolve_session_id() == "codex-session"

    def test_explicit_wins_over_codex_session(self, monkeypatch) -> None:
        monkeypatch.setenv("MANSIO_SESSION_ID", "explicit")
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session")
        assert resolve_session_id("codex") == "explicit"

    def test_plain_runtime_tries_both(self, monkeypatch) -> None:
        monkeypatch.setenv("CODEX_THREAD_ID", "codex-1")
        assert resolve_session_id() == "codex-1"

    def test_unset_environment_means_no_session(self) -> None:
        assert resolve_session_id() is None

    def test_invalid_value_raises(self, monkeypatch) -> None:
        monkeypatch.setenv("MANSIO_SESSION_ID", "not valid")
        with pytest.raises(ValueError, match="invalid session id"):
            resolve_session_id()

    def test_explicit_client_session_is_validated(self) -> None:
        with pytest.raises(ValueError, match="Invalid session_id"):
            MansioClient._resolve_session_id("bad session")

    def test_explicit_client_session_is_returned(self) -> None:
        assert MansioClient._resolve_session_id("s-1") == "s-1"


class TestTransportHeader:
    def test_session_is_sent_on_every_request(self) -> None:
        transport = HttpTransport("http://example.invalid", user_id="alice", session_id="s1")
        try:
            assert transport._http._base_headers["X-Mansio-Session"] == "s1"
        finally:
            transport.close()

    def test_no_session_adds_no_header(self) -> None:
        transport = HttpTransport("http://example.invalid", user_id="alice")
        try:
            assert "X-Mansio-Session" not in transport._http._base_headers
        finally:
            transport.close()


class TestCursorChannel:
    def test_session_appends_its_segment(self) -> None:
        assert _client(session_id="s1")._cursor_channel == "_system:cursors:alice:s1"

    def test_no_session_keeps_the_user_channel(self) -> None:
        assert _client()._cursor_channel == "_system:cursors:alice"


class TestCursorFallback:
    def test_first_session_resumes_the_user_level_position(self) -> None:
        transport = _CursorTransport({"_system:cursors:alice": {"general": "m2"}})
        client = _client(session_id="s1")
        client._transport = cast(Transport, transport)

        client._restore_cursors()

        assert client._cursors == {"general": "m2"}
        assert transport.queried == [
            "_system:cursors:alice:s1",
            "_system:cursors:alice",
        ]

    def test_session_snapshot_wins_and_user_level_fills_gaps(self) -> None:
        transport = _CursorTransport(
            {
                "_system:cursors:alice:s1": {"general": "m5"},
                "_system:cursors:alice": {"general": "m2", "ops": "m3"},
            }
        )
        client = _client(session_id="s1")
        client._transport = cast(Transport, transport)

        client._restore_cursors()

        assert client._cursors == {"general": "m5", "ops": "m3"}

    def test_no_session_reads_only_the_user_channel(self) -> None:
        transport = _CursorTransport({"_system:cursors:alice": {"general": "m2"}})
        client = _client()
        client._transport = cast(Transport, transport)

        client._restore_cursors()

        assert client._cursors == {"general": "m2"}
        assert transport.queried == ["_system:cursors:alice"]


class TestDirectedDM:
    def test_send_keeps_the_recipient_second(self) -> None:
        seen: dict[str, str] = {}
        client = _SendClient(seen)
        assert client.dm_send("bob", "hi", session_id="b1") == "m1"
        assert seen["channel"] == "dm:alice:bob:b1"

    def test_user_level_send_stays_sorted(self) -> None:
        seen: dict[str, str] = {}
        client = _SendClient(seen, user_id="zoe")
        client.dm_send("alice", "hi")
        assert seen["channel"] == "dm:alice:zoe"

    def test_directed_read_requires_a_session(self) -> None:
        with pytest.raises(ValueError, match="requires a session_id"):
            _client().dm_read("bob", directed=True)

    def test_directed_read_uses_the_own_session(self) -> None:
        seen: dict[str, str] = {}
        client = _ReadClient(seen, user_id="bob", session_id="b1")
        client.dm_read("alice", directed=True)
        assert seen["channel"] == "dm:alice:bob:b1"


class _FakeHttp:
    def __init__(self, body: dict) -> None:
        self._body = body

    def get(self, url: str) -> SimpleNamespace:
        return SimpleNamespace(status_code=200, json=lambda: self._body)

    def close(self) -> None:
        pass


class _PresenceClient(MansioClient):
    def __init__(self, rows: list[UserPresence]) -> None:
        self._user_id = "alice"
        self._session_id = None
        self._rows = rows

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        return self._rows


class TestPresenceSessions:
    def test_transport_users_keeps_session_id(self) -> None:
        transport = HttpTransport("http://example.invalid", user_id="alice")
        transport._http = cast(
            Any,
            _FakeHttp(
                {
                    "agents": [
                        {
                            "user_id": "alice",
                            "status": "online",
                            "last_seen": "2026-01-01T00:00:00Z",
                            "metadata": None,
                            "session_id": "s1",
                        }
                    ]
                }
            ),
        )
        try:
            rows = transport.users()
        finally:
            transport.close()
        assert rows[0].session_id == "s1"

    def test_transport_user_status_keeps_session_id(self) -> None:
        transport = HttpTransport("http://example.invalid", user_id="alice")
        transport._http = cast(
            Any,
            _FakeHttp(
                {
                    "user_id": "alice",
                    "status": "online",
                    "last_seen": "2026-01-01T00:00:00Z",
                    "metadata": None,
                    "session_id": "s1",
                }
            ),
        )
        try:
            row = transport.user_status("alice")
        finally:
            transport.close()
        assert row is not None
        assert row.session_id == "s1"

    def test_client_user_status_selects_the_requested_session(self) -> None:
        rows = [
            UserPresence(
                user_id="alice",
                status="online",
                last_seen="2026-01-01T00:00:00Z",
                session_id="s1",
            ),
            UserPresence(
                user_id="alice",
                status="offline",
                last_seen="2026-01-02T00:00:00Z",
                session_id="s2",
            ),
        ]
        client = _PresenceClient(rows)

        selected = client.user_status("alice", session_id="s2")
        assert selected is not None
        assert selected.status == "offline"
        assert client.user_status("alice", session_id="missing") is None


class _StubTransport:
    def close(self) -> None:
        pass


def _restore_without_network(client: MansioClient) -> None:
    client._cursors = {}
    client._persisted = {}


def _built_client(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> MansioClient:
    """Build a real client without touching the network."""

    monkeypatch.setattr(client_module, "create_transport", lambda *args, **kw: _StubTransport())
    monkeypatch.setattr(MansioClient, "_announce", lambda self: None)
    monkeypatch.setattr(MansioClient, "_restore_cursors", _restore_without_network)
    return MansioClient("http://example.invalid", "alice", **kwargs)


class TestDeriveSession:
    def test_default_reads_the_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "claude-session")
        client = _built_client(monkeypatch)
        assert client.session_id == "claude-session"

    def test_disabled_derivation_ignores_the_environment(self, monkeypatch) -> None:
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session")
        client = _built_client(monkeypatch, derive_session_id=False)
        assert client.session_id is None

    def test_disabled_derivation_keeps_an_explicit_value(self, monkeypatch) -> None:
        monkeypatch.setenv("CODEX_SESSION_ID", "codex-session")
        client = _built_client(monkeypatch, session_id="s1", derive_session_id=False)
        assert client.session_id == "s1"
