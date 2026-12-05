"""Client cursor load/save through ``/v1/cursors``, with the legacy fallback."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from mansio_client.client import MansioClient
from mansio_client.transport import HttpTransport

A1, A2, A3 = "01a2-0001", "01a2-0002", "01a2-0003"


def _client(transport: Any, session_id: str | None = None) -> MansioClient:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "alice"
    client._session_id = session_id
    client._transport = transport
    client._cursors = {}
    client._persisted = {}
    return client


def _merge(a: dict[str, str], b: dict[str, str]) -> dict[str, str]:
    merged = dict(a)
    for channel, cursor in b.items():
        if cursor > merged.get(channel, ""):
            merged[channel] = cursor
    return merged


class _EndpointTransport:
    """A server that has the endpoint and merges like the real one."""

    def __init__(self, stored: dict[str, str] | None = None) -> None:
        self.stored = dict(stored or {})
        self.gets = 0
        self.puts: list[tuple[str, dict[str, str]]] = []

    def cursors_get(self, user_id: str) -> dict[str, str]:
        self.gets += 1
        return dict(self.stored)

    def cursors_put(self, user_id: str, cursors: dict[str, str]) -> dict[str, str]:
        self.puts.append((user_id, dict(cursors)))
        self.stored = _merge(self.stored, cursors)
        return dict(self.stored)


class _LegacyTransport:
    """A server without the endpoint: cursors live in a snapshot channel."""

    def __init__(self, snapshot: dict[str, str] | None = None, endpoint_answer: Any = ...) -> None:
        self.snapshot = snapshot
        self.published: list[tuple[str, str]] = []
        self.gets = 0
        if endpoint_answer is not ...:
            self._answer = endpoint_answer

    def cursors_get(self, user_id: str) -> None:
        self.gets += 1
        return None

    def cursors_put(self, user_id: str, cursors: dict[str, str]) -> None:
        return None

    def query(
        self,
        channel: str,
        limit: int = 1,
        order: str = "newest",
        msg_type: str | None = None,
    ) -> list:
        if self.snapshot is None:
            return []
        return [SimpleNamespace(msg_type="cursor_snapshot", payload=json.dumps(self.snapshot))]

    def publish(self, channel: str, sender: str, msg_type: str, payload: str, **_: Any) -> str:
        self.published.append((channel, payload))
        self.snapshot = json.loads(payload)
        return "m1"


class _NoEndpointTransport(_LegacyTransport):
    """A transport object that has no cursor methods at all."""

    cursors_get = None  # type: ignore[assignment]
    cursors_put = None  # type: ignore[assignment]


class _SnapshotStreamTransport:
    """Legacy transport serving arbitrary messages on the cursor channel."""

    def __init__(self, messages: list[SimpleNamespace]) -> None:
        self.messages = messages
        self.queries: list[tuple[str, int, str, str | None]] = []

    def query(
        self,
        channel: str,
        limit: int = 1,
        order: str = "newest",
        msg_type: str | None = None,
    ) -> list:
        self.queries.append((channel, limit, order, msg_type))
        messages = [m for m in self.messages if msg_type is None or m.msg_type == msg_type]
        messages.sort(key=lambda m: m.id, reverse=order == "newest")
        return messages[:limit]


class TestEndpoint:
    def test_restore_adopts_the_endpoint_map(self) -> None:
        transport = _EndpointTransport({"general": A2})
        client = _client(transport)
        client._restore_cursors()
        assert client._cursors == {"general": A2}
        assert client._persisted == {"general": A2}
        assert client._cursor_endpoint is True

    def test_save_sends_only_moved_channels_and_adopts_the_merged_map(self) -> None:
        transport = _EndpointTransport({"general": A1, "dev": A2})
        client = _client(transport)
        client._restore_cursors()
        # Another session advanced dev on the server after our restore.
        transport.stored["dev"] = A3
        client._cursors["general"] = A2
        client._save_cursors()

        assert transport.puts == [("alice", {"general": A2})]
        assert client._cursors == {"general": A2, "dev": A3}
        assert client._persisted == client._cursors

    def test_save_does_nothing_when_no_cursor_moved(self) -> None:
        transport = _EndpointTransport({"general": A1})
        client = _client(transport)
        client._restore_cursors()
        client._save_cursors()
        assert transport.puts == []

    def test_a_failed_save_is_retried_and_leaves_the_persisted_map_alone(self) -> None:
        transport = _EndpointTransport({"general": A1})
        client = _client(transport)
        client._restore_cursors()
        client._cursors["general"] = A3
        real_put = transport.cursors_put

        def failing_put(user_id: str, cursors: dict[str, str]) -> dict[str, str]:
            raise ConnectionError("server down")

        transport.cursors_put = failing_put  # type: ignore[method-assign]
        client._save_cursors()
        assert client._persisted == {"general": A1}
        assert client._cursors == {"general": A3}

        transport.cursors_put = real_put  # type: ignore[method-assign]
        client._save_cursors()
        assert client._persisted == {"general": A3}
        assert transport.stored == {"general": A3}

    def test_a_failed_restore_propagates(self) -> None:
        transport = _EndpointTransport()

        def failing_get(user_id: str) -> dict[str, str]:
            raise ConnectionError("server down")

        transport.cursors_get = failing_get  # type: ignore[method-assign]
        with pytest.raises(ConnectionError):
            _client(transport)._restore_cursors()

    def test_two_sessions_do_not_roll_each_other_back(self) -> None:
        transport = _EndpointTransport()
        first, second = _client(transport, "s1"), _client(transport, "s1")
        first._restore_cursors()
        second._restore_cursors()
        first._cursors["general"] = A3
        first._save_cursors()
        second._cursors["dev"] = A1
        second._save_cursors()
        assert transport.stored == {"general": A3, "dev": A1}
        assert second._cursors == {"general": A3, "dev": A1}


class TestLegacyFallback:
    def test_restore_falls_back_to_the_snapshot_channel(self) -> None:
        transport = _LegacyTransport({"general": A2})
        client = _client(transport)
        client._restore_cursors()
        assert client._cursors == {"general": A2}
        assert client._cursor_endpoint is False

    def test_the_endpoint_is_asked_only_once(self) -> None:
        transport = _LegacyTransport({"general": A1})
        client = _client(transport)
        client._restore_cursors()
        client._restore_cursors()
        assert transport.gets == 1

    def test_save_publishes_the_merged_snapshot(self) -> None:
        transport = _LegacyTransport({"general": A1})
        client = _client(transport, "s1")
        client._restore_cursors()
        client._cursors["general"] = A3
        client._save_cursors()
        assert transport.published == [("_system:cursors:alice:s1", json.dumps({"general": A3}))]
        assert client._persisted == {"general": A3}

    def test_a_newer_stray_message_does_not_hide_the_snapshot(self) -> None:
        snapshot = SimpleNamespace(
            id=A1,
            msg_type="cursor_snapshot",
            payload=json.dumps({"general": A1}),
        )
        stray = SimpleNamespace(id=A3, msg_type="chat", payload="not a snapshot")
        transport = _SnapshotStreamTransport([snapshot, stray])
        client = _client(transport)

        client._restore_cursors()

        assert client._cursors == {"general": A1}
        assert transport.queries == [("_system:cursors:alice", 1, "newest", "cursor_snapshot")]

    def test_an_older_stray_message_does_not_hide_the_snapshot(self) -> None:
        stray = SimpleNamespace(id=A1, msg_type="chat", payload="not a snapshot")
        snapshot = SimpleNamespace(
            id=A2,
            msg_type="cursor_snapshot",
            payload=json.dumps({"general": A2}),
        )
        transport = _SnapshotStreamTransport([stray, snapshot])
        client = _client(transport)

        client._restore_cursors()

        assert client._cursors == {"general": A2}
        assert transport.queries == [("_system:cursors:alice", 1, "newest", "cursor_snapshot")]

    def test_a_transport_without_cursor_methods_uses_the_legacy_path(self) -> None:
        transport = _NoEndpointTransport({"general": A2})
        client = _client(transport)
        client._restore_cursors()
        assert client._cursors == {"general": A2}
        assert client._cursor_endpoint is False
        client._cursors["general"] = A3
        client._save_cursors()
        assert transport.published == [("_system:cursors:alice", json.dumps({"general": A3}))]

    def test_a_server_that_loses_the_endpoint_mid_session_falls_back(self) -> None:
        transport = _EndpointTransport({"general": A1})
        client = _client(transport)
        client._restore_cursors()
        assert client._cursor_endpoint is True
        transport.cursors_put = lambda user_id, cursors: None  # type: ignore[method-assign]
        transport.query = lambda channel, **kwargs: []  # type: ignore[attr-defined]
        published: list[str] = []
        transport.publish = lambda channel, sender, msg_type, payload, **_: (  # type: ignore[attr-defined]
            published.append(payload) or "m1"
        )
        client._cursors["general"] = A2
        client._save_cursors()
        assert client._cursor_endpoint is False
        assert published == [json.dumps({"general": A2})]


class _CursorHandler(BaseHTTPRequestHandler):
    """``/v1/cursors`` stub; ``server.enabled`` False makes the route a 404."""

    def _reply(self, status: int, body: dict) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _record(self, method: str, body: Any = None) -> None:
        self.server.seen.append(  # type: ignore[attr-defined]
            (method, self.path, self.headers.get("X-Mansio-Session"), body)
        )

    def do_GET(self) -> None:
        self._record("GET")
        if urlparse(self.path).path == "/v1/query":
            # The legacy snapshot read: an empty channel.
            return self._reply(200, {"messages": [], "count": 0})
        if not self.server.enabled or urlparse(self.path).path != "/v1/cursors":  # type: ignore[attr-defined]
            return self._reply(
                self.server.missing_status, {"error": "Missing", "message": "no route"}
            )  # type: ignore[attr-defined]
        self._reply(200, {"cursors": self.server.stored})  # type: ignore[attr-defined]

    def do_PUT(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        self._record("PUT", body)
        if not self.server.enabled:  # type: ignore[attr-defined]
            return self._reply(
                self.server.missing_status, {"error": "Missing", "message": "no route"}
            )  # type: ignore[attr-defined]
        if self.server.fail:  # type: ignore[attr-defined]
            return self._reply(500, {"error": "Internal", "message": "boom"})
        self.server.stored = _merge(self.server.stored, body["cursors"])  # type: ignore[attr-defined]
        self._reply(200, {"cursors": self.server.stored})  # type: ignore[attr-defined]

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture()
def cursor_stub() -> Iterator[ThreadingHTTPServer]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CursorHandler)
    server.enabled = True  # type: ignore[attr-defined]
    server.fail = False  # type: ignore[attr-defined]
    server.missing_status = 404  # type: ignore[attr-defined]
    server.stored = {}  # type: ignore[attr-defined]
    server.seen = []  # type: ignore[attr-defined]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _transport(server: ThreadingHTTPServer, session_id: str | None = None) -> HttpTransport:
    host, port = server.server_address[:2]
    return HttpTransport(f"http://{host}:{port}", user_id="alice", session_id=session_id)


class TestHttpTransport:
    def test_get_sends_the_user_and_the_session_header(self, cursor_stub) -> None:
        cursor_stub.stored = {"general": A1}
        transport = _transport(cursor_stub, "s1")
        try:
            assert transport.cursors_get("alice") == {"general": A1}
        finally:
            transport.close()
        assert cursor_stub.seen == [("GET", "/v1/cursors?user_id=alice", "s1", None)]
        assert parse_qs(urlparse(cursor_stub.seen[0][1]).query) == {"user_id": ["alice"]}

    def test_put_sends_the_user_and_the_positions(self, cursor_stub) -> None:
        transport = _transport(cursor_stub, "s1")
        try:
            assert transport.cursors_put("alice", {"general": A2}) == {"general": A2}
        finally:
            transport.close()
        assert cursor_stub.seen == [
            ("PUT", "/v1/cursors", "s1", {"user_id": "alice", "cursors": {"general": A2}})
        ]

    @pytest.mark.parametrize("status", [404, 405, 501])
    def test_a_server_without_the_route_means_none(self, cursor_stub, status) -> None:
        cursor_stub.enabled = False
        cursor_stub.missing_status = status
        transport = _transport(cursor_stub)
        try:
            assert transport.cursors_get("alice") is None
            assert transport.cursors_put("alice", {"general": A1}) is None
        finally:
            transport.close()

    def test_a_server_error_is_raised_not_mistaken_for_a_missing_route(self, cursor_stub) -> None:
        from mansio_client.transport.http import MansioAPIError

        cursor_stub.fail = True
        transport = _transport(cursor_stub)
        try:
            with pytest.raises(MansioAPIError):
                transport.cursors_put("alice", {"general": A1})
        finally:
            transport.close()

    def test_client_detects_the_capability_over_http(self, cursor_stub) -> None:
        cursor_stub.stored = {"general": A1}
        client = _client(_transport(cursor_stub, "s1"), "s1")
        try:
            client._restore_cursors()
            assert client._cursor_endpoint is True
            client._cursors["general"] = A3
            client._save_cursors()
        finally:
            client._transport.close()
        assert cursor_stub.stored == {"general": A3}

    @pytest.mark.parametrize("status", [404, 501])
    def test_client_falls_back_when_the_route_is_missing(self, cursor_stub, status) -> None:
        cursor_stub.enabled = False
        cursor_stub.missing_status = status
        transport = _transport(cursor_stub)
        client = _client(transport)
        try:
            client._restore_cursors()
        finally:
            transport.close()
        assert client._cursor_endpoint is False
