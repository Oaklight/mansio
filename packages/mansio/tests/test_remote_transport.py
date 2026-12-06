"""Tests for HTTP remote transport — HttpAdapter + HttpTransport.

Verifies:
- MansioServer + HttpAdapter serves the Bus over HTTP
- HttpTransport implements Transport protocol correctly
- MansioClient("http://...") resolves to HttpTransport
- DM round-trip between two remote clients
- SSE push notifications
- Channel listing and query
"""

from __future__ import annotations

import threading
import time

import pytest
from conftest import create_project_namespace, namespace_stream
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio_client import MansioClient
from mansio_client.transport import HttpTransport
from mansio_core.types import project_namespace_name

_REMOTE_NS = "remote"
_REMOTE_CANONICAL_NS = project_namespace_name(_REMOTE_NS)
_REMOTE_STREAMS = (
    ("test-ch", "log"),
    ("alpha", "log"),
    ("beta", "log"),
    ("queue-ch", "queue"),
    ("updates", "log"),
    ("intents", "log"),
    ("own-ch", "log"),
    ("sse-test", "log"),
    ("chan-a", "log"),
    ("chan-b", "log"),
    ("self-sse-ch", "log"),
    ("self-sse-own-ch", "log"),
    ("unsub-ch", "log"),
    ("test-limit", "log"),
    ("test-limit-ok", "log"),
    ("abc", "log"),
    ("abc_", "log"),
    ("abc-", "log"),
    ("abc.", "log"),
    ("test-hyphens", "log"),
    ("test.dots", "log"),
    ("test_under", "log"),
    ("aaa", "log"),
    ("a" * 63, "log"),
)


@pytest.fixture()
def server_url():
    """Start a MansioServer with HttpAdapter on a random port, yield URL."""
    bus = Bus(backend=MemoryBackend())
    create_project_namespace(bus, _REMOTE_NS, owner="test-agent")
    for stream, stream_type in _REMOTE_STREAMS:
        bus.create_channel(
            namespace_stream(_REMOTE_CANONICAL_NS, stream),
            "test-agent",
            visibility="public",
            stream_type=stream_type,
            namespace=_REMOTE_CANONICAL_NS,
        )
    adapter = HttpAdapter(host="127.0.0.1", port=0, allow_unauthenticated=True)  # OS-assigned port
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    # Wait for server to start
    time.sleep(0.3)
    host, port = adapter.address
    url = f"http://{host}:{port}"

    yield url

    server.shutdown()


@pytest.fixture()
def closed_server_url():
    """Adapter with neither a token store nor the unauthenticated opt-out."""
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    host, port = adapter.address

    yield f"http://{host}:{port}"

    server.shutdown()
    bus.close()


# ── Transport Protocol Tests ─────────────────────────────────────


class TestHttpTransport:
    """Test HttpTransport implements Transport protocol."""

    def test_publish_and_query(self, server_url: str) -> None:
        transport = HttpTransport(server_url, user_id="test-agent")
        msg_id = transport.publish(
            channel="project:remote/test-ch",
            sender="test-agent",
            msg_type="chat",
            payload="hello remote",
        )
        assert msg_id

        msgs = transport.query("project:remote/test-ch")
        assert len(msgs) == 1
        assert msgs[0].payload == "hello remote"
        assert msgs[0].sender == "test-agent"
        assert msgs[0].id == msg_id

        transport.close()

    def test_query_with_cursor(self, server_url: str) -> None:
        transport = HttpTransport(server_url, user_id="test-agent")

        id1 = transport.publish("project:remote/test-ch", "a", "chat", "first")
        id2 = transport.publish("project:remote/test-ch", "a", "chat", "second")
        id3 = transport.publish("project:remote/test-ch", "a", "chat", "third")

        msgs = transport.query("project:remote/test-ch", after=id1)
        assert len(msgs) == 2
        assert msgs[0].id == id2
        assert msgs[1].id == id3

        transport.close()

    def test_channels(self, server_url: str) -> None:
        transport = HttpTransport(server_url, user_id="test-agent")

        transport.publish("project:remote/alpha", "a", "chat", "x")
        transport.publish("project:remote/beta", "a", "chat", "y")

        channels = transport.channels()
        assert "project:remote/alpha" in channels
        assert "project:remote/beta" in channels

        transport.close()

    def test_queue_status_roundtrip(self, server_url: str) -> None:
        """queue_status() returns correct dict through HTTP transport."""
        transport = HttpTransport(server_url, user_id="test-agent")

        # Publish a queue message
        msg_id = transport.publish(
            channel="project:remote/queue-ch",
            sender="test-agent",
            msg_type="task",
            payload="do work",
            queue=True,
        )
        assert msg_id

        # Unclaimed status
        status = transport.queue_status(msg_id)
        assert status is not None
        assert isinstance(status, dict)
        assert status["status"] == "unclaimed"

        # Claim the message
        result = transport.queue_claim("project:remote/queue-ch", "test-agent")
        assert result is not None
        assert result.message.id == msg_id

        # Claimed status
        status = transport.queue_status(msg_id)
        assert status is not None
        assert status["status"] == "claimed"
        assert status["claimed_by"] == "test-agent"

        # Nonexistent message returns None (not raises)
        assert transport.queue_status("nonexistent-id-12345") is None

        transport.close()


# ── MansioClient over HTTP Tests ─────────────────────────────────


class TestClientOverHttp:
    """Test MansioClient with http:// connection string."""

    def test_client_connects_via_url(self, server_url: str) -> None:
        """MansioClient("http://...") should use HttpTransport."""
        client = MansioClient(server_url, "remote-agent")
        assert "HttpTransport" in repr(client._transport)
        client.close()

    def test_dm_round_trip(self, server_url: str) -> None:
        """Two clients connected to the same server can DM each other."""
        alice = MansioClient(server_url, "alice")
        bob = MansioClient(server_url, "bob")

        alice.dm_send("bob", "hey bob!")
        msgs = bob.dm_read("alice", limit=10)
        assert len(msgs) == 1
        assert msgs[0].payload == "hey bob!"
        assert msgs[0].sender == "alice"

        bob.dm_send("alice", "hey alice!")
        msgs = alice.dm_read("bob", limit=10)
        assert len(msgs) == 2  # both messages in same DM channel
        assert msgs[1].payload == "hey alice!"

        alice.close()
        bob.close()

    def test_broadcast(self, server_url: str) -> None:
        """Broadcast send + read over HTTP."""
        sender = MansioClient(server_url, "broadcaster")
        reader = MansioClient(server_url, "listener")

        sender.channel_send("broadcast:news", "breaking news!", msg_type="announcement")

        msgs = reader.channel_read("broadcast:news", limit=10)
        assert len(msgs) >= 1
        assert any(m.payload == "breaking news!" for m in msgs)

        sender.close()
        reader.close()

    def test_channel_poll_with_cursor(self, server_url: str) -> None:
        """channel_poll advances cursor so repeated polls don't re-read."""
        client = MansioClient(server_url, "poller")

        client.channel_send("project:remote/updates", "msg-1")
        client.channel_send("project:remote/updates", "msg-2")

        # This test is about the cursor, so include the client's own sends.
        batch1 = client.channel_poll("project:remote/updates", include_own=True)
        assert len(batch1) >= 2

        client.channel_send("project:remote/updates", "msg-3")
        batch2 = client.channel_poll("project:remote/updates", include_own=True)
        assert len(batch2) == 1
        assert batch2[0].payload == "msg-3"

        client.close()

    def test_note_write_read(self, auth_server) -> None:
        """Note (private record) via HTTP."""
        url, store = auth_server
        token = store.create_token("noter", "Noter's token")["token"]
        client = MansioClient(url, "noter", token=token)
        client.note_write("remember this")
        notes = client.note_read()
        assert len(notes) >= 1
        assert any(n.payload == "remember this" for n in notes)
        client.close()

    def test_channel_read_filters_by_intent(self, server_url: str) -> None:
        """intent round-trips and channel_read(intent=) filters on it."""
        client = MansioClient(server_url, "intent-agent")

        client.channel_send("project:remote/intents", "ask", intent="REQUIRES_RESPONSE")
        client.channel_send("project:remote/intents", "fyi", intent="FYI_ONLY")
        client.channel_send("project:remote/intents", "plain")

        fyi = client.channel_read("project:remote/intents", limit=10, intent="FYI_ONLY")
        assert len(fyi) == 1
        assert fyi[0].payload == "fyi"
        assert fyi[0].intent == "FYI_ONLY"

        asks = client.channel_read("project:remote/intents", limit=10, intent="REQUIRES_RESPONSE")
        assert len(asks) == 1
        assert asks[0].payload == "ask"

        client.close()

    def test_own_messages_are_excluded_by_default(self, server_url: str) -> None:
        """poll/subscribe/check_unread omit own messages; read keeps them."""
        me = MansioClient(server_url, "self-agent")
        other = MansioClient(server_url, "other-agent")

        me.channel_send("project:remote/own-ch", "mine")
        other.channel_send("project:remote/own-ch", "theirs")

        # check_unread runs before the poll advances the cursor.
        assert me.check_unread()["project:remote/own-ch"] == 1
        assert me.check_unread(include_own=True)["project:remote/own-ch"] == 2

        assert [m.payload for m in me.channel_poll("project:remote/own-ch")] == ["theirs"]
        assert [m.payload for m in me.channel_read("project:remote/own-ch", include_own=False)] == [
            "theirs"
        ]
        assert {m.payload for m in me.channel_read("project:remote/own-ch")} == {"mine", "theirs"}

        me.close()
        other.close()


# ── SSE Push Tests ────────────────────────────────────────────────


class TestSsePush:
    """Test SSE real-time notifications."""

    def test_sse_receives_new_messages(self, server_url: str) -> None:
        """Subscribe via SSE and receive push when a message is published."""
        received: list = []
        event = threading.Event()

        transport = HttpTransport(server_url, user_id="sse-listener")

        def on_msg(msg):
            received.append(msg)
            event.set()

        transport.subscribe("project:remote/sse-test", on_msg)
        time.sleep(0.5)  # let SSE connection establish

        # Publish from a different transport
        sender = HttpTransport(server_url, user_id="sse-sender")
        sender.publish("project:remote/sse-test", "sse-sender", "chat", "live push!")

        assert event.wait(timeout=5), "SSE event not received within 5s"
        assert len(received) == 1
        assert received[0].payload == "live push!"
        assert received[0].sender == "sse-sender"

        sender.close()
        transport.close()

    def test_sse_multiple_channels(self, server_url: str) -> None:
        """SSE can subscribe to multiple channels."""
        received_a: list = []
        received_b: list = []
        done = threading.Event()

        transport = HttpTransport(server_url, user_id="multi-sub")
        transport.subscribe("project:remote/chan-a", lambda m: received_a.append(m))

        def _on_b(m):
            received_b.append(m)
            done.set()

        transport.subscribe("project:remote/chan-b", _on_b)
        time.sleep(0.5)

        sender = HttpTransport(server_url, user_id="multi-pub")
        sender.publish("project:remote/chan-a", "multi-pub", "chat", "to A")
        sender.publish("project:remote/chan-b", "multi-pub", "chat", "to B")

        assert done.wait(timeout=5)
        time.sleep(0.2)  # let chan-a event arrive too

        assert len(received_a) == 1
        assert received_a[0].payload == "to A"
        assert len(received_b) == 1
        assert received_b[0].payload == "to B"

        sender.close()
        transport.close()

    def test_client_subscribe_excludes_own_by_default(self, server_url: str) -> None:
        """MansioClient.subscribe() drops messages the subscriber sent."""
        received: list = []
        own_seen = threading.Event()
        other_seen = threading.Event()

        client = MansioClient(server_url, "self-sse")
        other = MansioClient(server_url, "other-sse")

        def on_msg(msg):
            received.append(msg)
            if msg.sender == "self-sse":
                own_seen.set()
            else:
                other_seen.set()

        sub_id = client.subscribe("project:remote/self-sse-ch", on_msg)
        time.sleep(0.5)

        client.channel_send("project:remote/self-sse-ch", "mine")
        other.channel_send("project:remote/self-sse-ch", "theirs")

        assert other_seen.wait(timeout=5), "other message not delivered"
        time.sleep(0.3)  # give a wrongly delivered own event time to arrive
        assert not own_seen.is_set()
        assert [m.payload for m in received] == ["theirs"]

        client.unsubscribe(sub_id)
        client.close()
        other.close()

    def test_client_subscribe_include_own_delivers_own(self, server_url: str) -> None:
        received: list = []
        own_seen = threading.Event()

        client = MansioClient(server_url, "self-sse-own")

        def on_msg(msg):
            received.append(msg)
            own_seen.set()

        sub_id = client.subscribe("project:remote/self-sse-own-ch", on_msg, include_own=True)
        time.sleep(0.5)
        client.channel_send("project:remote/self-sse-own-ch", "mine")

        assert own_seen.wait(timeout=5), "own message not delivered"
        assert [m.payload for m in received] == ["mine"]

        client.unsubscribe(sub_id)
        client.close()

    def test_unsubscribe_stops_delivery(self, server_url: str) -> None:
        """After unsubscribe, no more events are delivered."""
        received: list = []

        transport = HttpTransport(server_url, user_id="unsub-test")
        sub_id = transport.subscribe("project:remote/unsub-ch", lambda m: received.append(m))
        time.sleep(0.5)

        sender = HttpTransport(server_url, user_id="unsub-sender")
        sender.publish("project:remote/unsub-ch", "unsub-sender", "chat", "before unsub")
        time.sleep(0.5)
        assert len(received) == 1

        transport.unsubscribe(sub_id)
        time.sleep(0.3)

        sender.publish("project:remote/unsub-ch", "unsub-sender", "chat", "after unsub")
        time.sleep(0.5)
        # Should not receive the second message (callback removed)
        # Note: the SSE stream may still be connected, but dispatch won't find callback
        assert len(received) == 1

        sender.close()
        transport.close()


class TestRequireAuth:
    """Test HttpTransport.require_auth (issue #303)."""

    def test_first_access_does_not_raise(self, server_url: str) -> None:
        """__init__ never set self._require_auth, so the first property
        access raised AttributeError instead of returning a value."""
        transport = HttpTransport(server_url, user_id="test-agent")

        result = transport.require_auth

        assert isinstance(result, bool)
        transport.close()

    def test_value_is_cached_after_first_access(self, server_url: str) -> None:
        """Second access should reuse the cached value instead of
        issuing another request to the server."""
        transport = HttpTransport(server_url, user_id="test-agent")

        call_count = 0
        real_get = transport._http.get

        def counting_get(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            return real_get(*args, **kwargs)

        transport._http.get = counting_get

        first = transport.require_auth
        second = transport.require_auth

        assert first == second
        assert call_count == 1

        transport.close()

    def test_required_server_reports_true(self, mansio_server) -> None:
        url, _store, _bus, _server = mansio_server
        transport = HttpTransport(url, user_id="test-agent")
        try:
            assert transport.require_auth is True
        finally:
            transport.close()

    def test_required_without_token_store_reports_true(self, closed_server_url: str) -> None:
        """An adapter that lacks a token store still requires auth."""
        transport = HttpTransport(closed_server_url, user_id="test-agent")
        try:
            assert transport.require_auth is True
        finally:
            transport.close()

    def test_disabled_server_reports_false(self, server_url: str) -> None:
        transport = HttpTransport(server_url, user_id="test-agent")
        try:
            assert transport.require_auth is False
        finally:
            transport.close()


# ── Server Lifecycle Tests ────────────────────────────────────────


class TestServerLifecycle:
    """Test MansioServer lifecycle."""

    def test_health_endpoint(self, server_url: str) -> None:
        import json
        import urllib.request

        resp = urllib.request.urlopen(f"{server_url}/health", timeout=3)
        data = json.loads(resp.read())
        assert data["status"] == "ok"

    def test_no_adapter_raises(self) -> None:
        bus = Bus(backend=MemoryBackend())
        server = MansioServer(bus)
        with pytest.raises(RuntimeError, match="No adapters"):
            server.serve_forever()

    def test_adapter_not_attached_raises(self) -> None:
        adapter = HttpAdapter()
        with pytest.raises(RuntimeError, match="Must call attach"):
            adapter.serve_forever()


# ── Channel Ownership Auth Tests ─────────────────────────────────


@pytest.fixture()
def auth_server(tmp_path):
    """Start a MansioServer with token auth enabled, yield (url, token_store)."""
    from mansio.token_store import TokenStore

    db_path = str(tmp_path / "auth_test.db")
    token_store = TokenStore(db_path)

    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=token_store)
    server = MansioServer(bus)
    server.add_adapter(adapter)

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)

    host, port = adapter.address
    url = f"http://{host}:{port}"

    yield url, token_store

    server.shutdown()


class TestChannelNameValidation:
    """Channel naming rules enforcement."""

    def test_63_char_stream_accepted(self, server_url: str) -> None:
        """A 63-char stream segment is the longest accepted boundary."""
        client = MansioClient(server_url, "validator")
        name = "project:remote/" + "a" * 63
        client.channel_send(name, "boundary test")
        msgs = client.channel_read(name)
        assert len(msgs) == 1
        assert msgs[0].payload == "boundary test"
        client.close()

    def test_64_char_stream_rejected(self, server_url: str) -> None:
        """A 64-char stream segment exceeds the max and should be rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_send("project:remote/" + "a" * 64, "too long")
        assert exc_info.value.status_code == 400
        client.close()

    def test_trailing_underscore_allowed(self, server_url: str) -> None:
        """A trailing underscore is a valid stream segment."""
        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/abc_", "trailing underscore")
        msgs = client.channel_read("project:remote/abc_")
        assert any(m.payload == "trailing underscore" for m in msgs)
        client.close()

    def test_trailing_hyphen_allowed(self, server_url: str) -> None:
        """A trailing hyphen is a valid stream segment."""
        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/abc-", "trailing hyphen")
        msgs = client.channel_read("project:remote/abc-")
        assert any(m.payload == "trailing hyphen" for m in msgs)
        client.close()

    def test_trailing_dot_allowed(self, server_url: str) -> None:
        """A trailing dot is a valid stream segment."""
        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/abc.", "trailing dot")
        msgs = client.channel_read("project:remote/abc.")
        assert any(m.payload == "trailing dot" for m in msgs)
        client.close()

    def test_valid_names_accepted(self, server_url: str) -> None:
        """Valid stream names with various allowed chars should pass."""
        client = MansioClient(server_url, "validator")
        for name in ["abc", "test-hyphens", "test.dots", "test_under", "aaa"]:
            channel = f"project:remote/{name}"
            client.channel_send(channel, f"valid: {name}")
            msgs = client.channel_read(channel)
            assert len(msgs) >= 1, f"{name} should be accepted"
        client.close()

    def test_unscoped_short_names_rejected(self, server_url: str) -> None:
        """Names without a namespace (including 1-2 char names) are rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        for name in ["a", "ab"]:
            with pytest.raises(MansioAPIError) as exc_info:
                client.channel_send(name, "too short")
            assert exc_info.value.status_code == 400
        client.close()


class TestInputValidation:
    """Input validation for publish and query endpoints."""

    def test_empty_payload_rejected(self, server_url: str) -> None:
        """Empty string payload should be rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_send("project:remote/test-ch", "")
        assert exc_info.value.status_code == 400
        client.close()

    def test_whitespace_payload_rejected(self, server_url: str) -> None:
        """Whitespace-only payload should be rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_send("project:remote/test-ch", "   \n\t  ")
        assert exc_info.value.status_code == 400
        client.close()

    def test_nonempty_payload_accepted(self, server_url: str) -> None:
        """Normal text payload should be accepted."""
        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/test-ch", "hello world")
        msgs = client.channel_read("project:remote/test-ch")
        assert any(m.payload == "hello world" for m in msgs)
        client.close()

    def test_negative_limit_rejected(self, server_url: str) -> None:
        """Negative limit in channel_read should be rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/test-limit", "msg")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_read("project:remote/test-limit", limit=-1)
        assert exc_info.value.status_code == 400
        client.close()

    def test_zero_limit_rejected(self, server_url: str) -> None:
        """Zero limit in channel_read should be rejected."""
        from mansio_client.transport import MansioAPIError

        client = MansioClient(server_url, "validator")
        client.channel_send("project:remote/test-limit", "msg")
        with pytest.raises(MansioAPIError) as exc_info:
            client.channel_read("project:remote/test-limit", limit=0)
        assert exc_info.value.status_code == 400
        client.close()

    def test_positive_limit_works(self, server_url: str) -> None:
        """Positive limit should work normally."""
        client = MansioClient(server_url, "validator")
        for i in range(5):
            client.channel_send("project:remote/test-limit-ok", f"msg-{i}")
        msgs = client.channel_read("project:remote/test-limit-ok", limit=3)
        assert len(msgs) == 3
        client.close()


class TestSystemChannelAuth:
    """System channel write protection."""

    def test_system_arbitrary_write_blocked(self, auth_server) -> None:
        """Regular agents cannot write to arbitrary _system: channels."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server
        token = store.create_token("agent-x", "X's token")["token"]

        http = HttpClient(
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            }
        )
        # Every legacy cursor channel is closed, including another user's.
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:cursors:other-agent",
                "sender": "agent-x",
                "msg_type": "cursor_snapshot",
                "payload": "injected",
            },
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "Forbidden"

        # _system:notifications:other-agent should also be blocked
        resp2 = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "_system:notifications:other-agent",
                "sender": "agent-x",
                "msg_type": "notification",
                "payload": "injected",
            },
        )
        assert resp2.status_code == 403
        http.close()

    def test_own_system_cursors_closed(self, auth_server) -> None:
        """Legacy cursor channels are permanently closed; use /v1/subscriptions."""
        url, store = auth_server
        token = store.create_token("cursor-agent", "Cursor agent's token")["token"]

        transport = HttpTransport(url, user_id="cursor-agent", token=token)
        with pytest.raises(Exception, match="reserved for system use"):
            transport.publish(
                "_system:cursors:cursor-agent", "cursor-agent", "cursor_snapshot", "{}"
            )
        transport.close()

    def test_supertoken_can_write_system(self, auth_server) -> None:
        """Supertokens can write to _system channels."""
        url, store = auth_server
        super_token = store.create_token(user_id=None, label="admin")["token"]

        transport = HttpTransport(url, user_id="admin", token=super_token)
        msg_id = transport.publish("_system:agents", "admin", "presence", "admin check")
        assert msg_id
        transport.close()

    def test_sdk_announce_writes_presence_not_system_channel(self, auth_server) -> None:
        """Connect writes a presence row via heartbeat, not a _system:agents message."""
        url, store = auth_server
        token = store.create_token("announcer", "Announcer's token")["token"]
        super_token = store.create_token(user_id=None, label="admin")["token"]
        admin = HttpTransport(url, user_id="admin", token=super_token)

        client = MansioClient(url, "announcer", token=token)
        try:
            assert client.user_status("announcer").status == "online"
            assert "_system:agents" not in admin.channels(include_system=True)
        finally:
            client.close()
            admin.close()


class TestChannelOwnership:
    """Owner-only record streams in ``self:<user>`` namespaces."""

    def test_cross_agent_notebook_write_blocked(self, auth_server) -> None:
        """Elena cannot write to self:milo/notebook — must get 403."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server

        milo_token = store.create_token("milo", "Milo's token")["token"]
        elena_token = store.create_token("elena", "Elena's token")["token"]

        # Milo provisions his self namespace and writes to his own notebook.
        milo_transport = HttpTransport(url, user_id="milo", token=milo_token)
        milo_transport.namespace_create(template="self")
        msg_id = milo_transport.publish("self:milo/notebook", "milo", "note", "my private note")
        assert msg_id
        milo_transport.close()

        # Elena tries to write to Milo's notebook — should get 403
        http = HttpClient(
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {elena_token}",
            }
        )
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "self:milo/notebook",
                "sender": "elena",
                "msg_type": "note",
                "payload": "snooping",
            },
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "Forbidden"
        assert "self:milo/notebook" in body["message"]
        assert "record stream" in body["message"]
        http.close()

    def test_cross_agent_memory_write_blocked(self, auth_server) -> None:
        """An agent cannot write to another agent's memory record stream."""
        from mansio._vendor.httpclient import Client as HttpClient

        url, store = auth_server

        alice_token = store.create_token("alice", "Alice's token")["token"]
        bob_token = store.create_token("bob", "Bob's token")["token"]

        # Alice provisions her self namespace and writes to her own memory.
        alice_transport = HttpTransport(url, user_id="alice", token=alice_token)
        alice_transport.namespace_create(template="self")
        msg_id = alice_transport.publish("self:alice/memory", "alice", "memo", "remember this")
        assert msg_id
        alice_transport.close()

        # Bob tries to write to Alice's memory — should get 403
        http = HttpClient(
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {bob_token}",
            }
        )
        resp = http.post(
            f"{url}/v1/publish",
            json={
                "channel": "self:alice/memory",
                "sender": "bob",
                "msg_type": "memo",
                "payload": "injecting",
            },
        )
        assert resp.status_code == 403
        body = resp.json()
        assert body["error"] == "Forbidden"
        assert "self:alice/memory" in body["message"]
        assert "record stream" in body["message"]
        http.close()

    def test_own_notebook_write_allowed(self, auth_server) -> None:
        """An agent can write to its own notebook record stream."""
        url, store = auth_server
        token = store.create_token("agent-x", "X's token")["token"]

        transport = HttpTransport(url, user_id="agent-x", token=token)
        transport.namespace_create(template="self")
        msg_id = transport.publish("self:agent-x/notebook", "agent-x", "note", "my note")
        assert msg_id

        msgs = transport.query("self:agent-x/notebook")
        assert len(msgs) == 1
        assert msgs[0].payload == "my note"
        transport.close()

    def test_supertoken_bypasses_ownership(self, auth_server) -> None:
        """Supertokens can write to any private record stream."""
        url, store = auth_server
        super_token = store.create_token(user_id=None, label="admin")["token"]
        milo_token = store.create_token("milo", "Milo's token")["token"]

        milo_transport = HttpTransport(url, user_id="milo", token=milo_token)
        milo_transport.namespace_create(template="self")
        milo_transport.close()

        transport = HttpTransport(url, user_id="admin", token=super_token)
        msg_id = transport.publish("self:milo/notebook", "admin", "note", "admin override")
        assert msg_id
        transport.close()
