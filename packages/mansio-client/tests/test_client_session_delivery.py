"""Client-side session support: resolution, header, subscriptions, directed DMs."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, Literal, cast

import pytest
from mansio_client import client as client_module
from mansio_client.client import MansioClient
from mansio_client.env import resolve_session_id
from mansio_client.transport import HttpTransport
from mansio_core.transport import Transport
from mansio_core.types import Message, UserPresence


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
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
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
        monkeypatch.setenv("PI_SESSION_ID", "pi-1")
        assert resolve_session_id("pi") == "pi-1"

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


def _subscription_doc(
    subscription_id: str,
    stream: str,
    *,
    cursor: str,
    filter: dict | None = None,
    session_id: str = "s1",
) -> dict:
    return {
        "id": subscription_id,
        "user_id": "alice",
        "session_id": session_id,
        "stream": stream,
        "mode": "pull",
        "filter": filter,
        "cursor": cursor,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }


class _SubscriptionListTransport:
    """Transport stub that returns the subscriptions the server stores."""

    def __init__(self, subscriptions: list[dict]) -> None:
        self.subscriptions = subscriptions
        self.users: list[str] = []

    def subscriptions_list(self, user_id: str) -> list[dict]:
        self.users.append(user_id)
        return list(self.subscriptions)


class TestSubscriptionRestore:
    def test_restore_loads_ids_index_and_persisted_cursors(self) -> None:
        transport = _SubscriptionListTransport(
            [
                _subscription_doc("s1", "project:example/general", cursor="m2"),
                _subscription_doc(
                    "s2", "project:example/ops", cursor="m3", filter={"kind": "task"}
                ),
            ]
        )
        client = _client(session_id="s1")
        client._transport = cast(Transport, transport)

        client._restore_subscriptions()

        assert set(client._subscriptions) == {"s1", "s2"}
        assert client._subscriptions["s2"].filter == {"kind": "task"}
        assert client._persisted == {"s1": "m2", "s2": "m3"}
        assert client._subscription_index[("project:example/general", "pull", "")] == "s1"
        assert (
            client._subscription_index[("project:example/ops", "pull", '{"kind":"task"}')] == "s2"
        )
        assert transport.users == ["alice"]

    def test_restore_failure_propagates(self) -> None:
        class _Broken(_SubscriptionListTransport):
            def subscriptions_list(self, user_id: str) -> list[dict]:
                raise ConnectionError("server down")

        client = _client(session_id="s1")
        client._transport = cast(Transport, _Broken([]))

        with pytest.raises(ConnectionError):
            client._restore_subscriptions()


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
    client._subscriptions = {}
    client._subscription_index = {}
    client._persisted = {}


def _built_client(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> MansioClient:
    """Build a real client without touching the network."""

    monkeypatch.setattr(client_module, "create_transport", lambda *args, **kw: _StubTransport())
    monkeypatch.setattr(MansioClient, "_announce", lambda self: None)
    monkeypatch.setattr(MansioClient, "_restore_subscriptions", _restore_without_network)
    return MansioClient("http://example.invalid", "alice", **kwargs)


class _LegacyTransport(_StubTransport):
    """A third-party Transport written before the claim selectors existed."""

    def __init__(self) -> None:
        super().__init__()
        self.claims: list[tuple] = []

    def queue_claim(self, channel: str, claimed_by: str, *, lease_seconds: int = 300):
        self.claims.append((channel, claimed_by, lease_seconds))
        return None


class TestQueueClaimLegacyTransport:
    def test_plain_claim_does_not_pass_selector_keywords(self, monkeypatch) -> None:
        transport = _LegacyTransport()
        monkeypatch.setattr(client_module, "create_transport", lambda *a, **kw: transport)
        monkeypatch.setattr(MansioClient, "_announce", lambda self: None)
        monkeypatch.setattr(MansioClient, "_restore_subscriptions", _restore_without_network)
        client = MansioClient("http://example.invalid", "alice")

        assert client.queue_claim("work", lease_seconds=45) is None
        assert transport.claims == [("work", "alice", 45)]

    def test_selectors_are_forwarded_when_given(self, monkeypatch) -> None:
        seen: dict = {}

        class _Transport(_StubTransport):
            def queue_claim(self, channel, claimed_by, **kwargs):
                seen.update(kwargs)

        monkeypatch.setattr(client_module, "create_transport", lambda *a, **kw: _Transport())
        monkeypatch.setattr(MansioClient, "_announce", lambda self: None)
        monkeypatch.setattr(MansioClient, "_restore_subscriptions", _restore_without_network)
        client = MansioClient("http://example.invalid", "alice")

        client.queue_claim("work", message_id="m-1", assignee="bob")
        assert seen == {"lease_seconds": 300, "message_id": "m-1", "assignee": "bob"}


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


class _HeartbeatRecorder(BaseHTTPRequestHandler):
    """Record heartbeat POSTs; answer every other request with an empty body."""

    def _reply(self, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        self._reply({"messages": [], "channels": []})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/v1/presence/heartbeat":
            self.server.heartbeats.append(  # type: ignore[attr-defined]
                (self.headers.get("X-Mansio-Session"), body)
            )
        self._reply({})

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def heartbeat_server() -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _HeartbeatRecorder)
    server.heartbeats = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class TestAnnounceSessionScope:
    def _connect(self, server: ThreadingHTTPServer, session_id: str | None) -> None:
        host, port = server.server_address[:2]
        client = MansioClient(
            f"http://{host}:{port}", "alice", session_id=session_id, presence_auto=False
        )
        client.close()

    def test_announce_heartbeat_is_scoped_to_the_session(self, heartbeat_server) -> None:
        self._connect(heartbeat_server, "s1")
        assert heartbeat_server.heartbeats == [
            ("s1", {"user_id": "alice", "metadata": {"display_name": "alice"}})
        ]

    def test_announce_false_writes_no_presence(self, heartbeat_server) -> None:
        host, port = heartbeat_server.server_address[:2]
        client = MansioClient(f"http://{host}:{port}", "alice", presence_auto=False, announce=False)
        client.close()
        assert heartbeat_server.heartbeats == []

    def test_announce_without_session_sends_no_session_header(self, heartbeat_server) -> None:
        self._connect(heartbeat_server, None)
        assert [session for session, _ in heartbeat_server.heartbeats] == [None]
