"""Tests for intent field (GitHub issue #102, Phase 1).

Verifies that the ``intent`` field round-trips through publish/query
across all backends and the HTTP adapter, and supports query filtering.
"""

from __future__ import annotations

import urllib.parse

import pytest
from conftest import http_create_channel, http_create_namespace
from mansio.backends import MemoryBackend
from mansio.backends.memory import MemoryBackend as MemoryBackendDirect
from mansio.backends.sqlite import SQLiteBackend
from mansio.bus import Bus

_NS = "intent"
_PUBLISH_STREAM = "project:intent/test-intent"
_FILTER_STREAM = "project:intent/test-intent-filter"
_NONE_STREAM = "project:intent/test-intent-none"
_TRANSPORT_STREAM = "project:intent/test-intent-transport"

# ── MemoryBackend ─────────────────────────────────────────────


class TestMemoryBackendIntent:
    """Test intent field on MemoryBackend."""

    def test_intent_round_trips(self):
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "agent", "text", "hello", intent="FYI_ONLY")

        msgs = backend.query("project:intent/ch")
        assert len(msgs) == 1
        assert msgs[0].intent == "FYI_ONLY"

    def test_intent_none_by_default(self):
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "agent", "text", "hello")

        msgs = backend.query("project:intent/ch")
        assert msgs[0].intent is None

    def test_query_filter_by_intent(self):
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "a", "text", "fyi", intent="FYI_ONLY")
        bus.publish("project:intent/ch", "b", "text", "question", intent="DIRECT_QUESTION")
        bus.publish("project:intent/ch", "c", "text", "plain")

        result = backend.query("project:intent/ch", intent="DIRECT_QUESTION")
        assert len(result) == 1
        assert result[0].payload == "question"

    def test_query_filter_intent_no_match(self):
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "a", "text", "hello", intent="FYI_ONLY")

        result = backend.query("project:intent/ch", intent="REQUIRES_RESPONSE")
        assert result == []

    def test_multiple_intents_coexist(self):
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "a", "text", "msg1", intent="FYI_ONLY")
        bus.publish("project:intent/ch", "b", "text", "msg2", intent="REQUIRES_RESPONSE")
        bus.publish("project:intent/ch", "c", "text", "msg3", intent="PASS_FLOOR")
        bus.publish("project:intent/ch", "d", "text", "msg4")  # no intent

        all_msgs = backend.query("project:intent/ch")
        assert len(all_msgs) == 4

        fyi = backend.query("project:intent/ch", intent="FYI_ONLY")
        assert len(fyi) == 1
        assert fyi[0].payload == "msg1"

        resp = backend.query("project:intent/ch", intent="REQUIRES_RESPONSE")
        assert len(resp) == 1
        assert resp[0].payload == "msg2"

    def test_intent_with_thread_filter(self):
        """Intent and thread_id filters compose correctly."""
        backend = MemoryBackendDirect()
        bus = Bus(backend=backend)
        root_id = bus.publish("project:intent/ch", "a", "text", "root", intent="DIRECT_QUESTION")
        bus.publish("project:intent/ch", "b", "text", "reply", intent="FYI_ONLY", parent_id=root_id)
        bus.publish("project:intent/ch", "c", "text", "other", intent="FYI_ONLY")

        # Filter by thread + intent
        result = backend.query("project:intent/ch", thread_id=root_id, intent="FYI_ONLY")
        assert len(result) == 1
        assert result[0].payload == "reply"


# ── SQLiteBackend ─────────────────────────────────────────────


class TestSQLiteBackendIntent:
    """Test intent field on SQLiteBackend."""

    def test_intent_round_trips(self):
        backend = SQLiteBackend()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "agent", "text", "hello", intent="REQUIRES_RESPONSE")

        msgs = backend.query("project:intent/ch")
        assert len(msgs) == 1
        assert msgs[0].intent == "REQUIRES_RESPONSE"
        backend.close()

    def test_intent_none_by_default(self):
        backend = SQLiteBackend()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "agent", "text", "hello")

        msgs = backend.query("project:intent/ch")
        assert msgs[0].intent is None
        backend.close()

    def test_query_filter_by_intent(self):
        backend = SQLiteBackend()
        bus = Bus(backend=backend)
        bus.publish("project:intent/ch", "a", "text", "fyi", intent="FYI_ONLY")
        bus.publish("project:intent/ch", "b", "text", "question", intent="DIRECT_QUESTION")
        bus.publish("project:intent/ch", "c", "text", "plain")

        result = backend.query("project:intent/ch", intent="DIRECT_QUESTION")
        assert len(result) == 1
        assert result[0].payload == "question"
        backend.close()

    def test_query_filter_intent_with_offset(self):
        """Intent filter composes with offset pagination."""
        backend = SQLiteBackend()
        bus = Bus(backend=backend)
        for i in range(5):
            bus.publish("project:intent/ch", "a", "text", f"fyi-{i}", intent="FYI_ONLY")
        bus.publish("project:intent/ch", "b", "text", "noise")

        result = backend.query("project:intent/ch", intent="FYI_ONLY", limit=2, offset=2)
        assert len(result) == 2
        assert [m.payload for m in result] == ["fyi-2", "fyi-3"]
        backend.close()

    def test_intent_survives_get_message(self):
        backend = SQLiteBackend()
        bus = Bus(backend=backend)
        msg_id = bus.publish("project:intent/ch", "a", "text", "hello", intent="PASS_FLOOR")

        msg = backend.get_message(msg_id)
        assert msg is not None
        assert msg.intent == "PASS_FLOOR"
        backend.close()


# ── Bus.query() ───────────────────────────────────────────────


class TestBusQueryIntent:
    """Test intent parameter on Bus.query()."""

    def test_query_filter_intent(self):
        with Bus(backend=MemoryBackend()) as bus:
            bus.publish("project:intent/ch", "a", "text", "fyi", intent="FYI_ONLY")
            bus.publish("project:intent/ch", "b", "text", "q", intent="DIRECT_QUESTION")

            msgs = bus.query("project:intent/ch", intent="FYI_ONLY")
            assert len(msgs) == 1
            assert msgs[0].payload == "fyi"

    def test_publish_intent_round_trip(self):
        with Bus(backend=MemoryBackend()) as bus:
            msg_id = bus.publish("project:intent/ch", "a", "text", "hello", intent="PASS_FLOOR")
            msg = bus.get_message(msg_id)
            assert msg is not None
            assert msg.intent == "PASS_FLOOR"


# ── HTTP Adapter ─────────────────────────────────────────────


class TestHttpAdapterIntent:
    """Test intent via HTTP publish and query endpoints."""

    @pytest.fixture(autouse=True)
    def _streams(self, server_url):
        status, _ = http_create_namespace(server_url, name=_NS, owner="agent")
        assert status == 201
        for stream in (_PUBLISH_STREAM, _FILTER_STREAM, _NONE_STREAM, _TRANSPORT_STREAM):
            status, _ = http_create_channel(server_url, stream, owner="agent")
            assert status == 201
        return server_url

    def test_publish_with_intent(self, server_url):
        from mansio._vendor.httpclient import Client

        client = Client()
        resp = client.post(
            f"{server_url}/v1/publish",
            json={
                "channel": _PUBLISH_STREAM,
                "sender": "agent",
                "msg_type": "text",
                "payload": "hello",
                "intent": "REQUIRES_RESPONSE",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        msg_id = data["message_id"]

        # Query back
        params = urllib.parse.urlencode({"channel": _PUBLISH_STREAM})
        resp = client.get(f"{server_url}/v1/query?{params}")
        data = resp.json()
        client.close()

        assert data["count"] == 1
        assert data["messages"][0]["intent"] == "REQUIRES_RESPONSE"
        assert data["messages"][0]["id"] == msg_id

    def test_query_filter_by_intent(self, server_url):
        from mansio._vendor.httpclient import Client

        client = Client()
        for intent in ("FYI_ONLY", "DIRECT_QUESTION", "FYI_ONLY"):
            client.post(
                f"{server_url}/v1/publish",
                json={
                    "channel": _FILTER_STREAM,
                    "sender": "agent",
                    "msg_type": "text",
                    "payload": f"msg-{intent}",
                    "intent": intent,
                },
            )

        params = urllib.parse.urlencode({"channel": _FILTER_STREAM, "intent": "DIRECT_QUESTION"})
        resp = client.get(f"{server_url}/v1/query?{params}")
        data = resp.json()
        client.close()

        assert data["count"] == 1
        assert data["messages"][0]["intent"] == "DIRECT_QUESTION"

    def test_publish_without_intent_returns_null(self, server_url):
        from mansio._vendor.httpclient import Client

        client = Client()
        client.post(
            f"{server_url}/v1/publish",
            json={
                "channel": _NONE_STREAM,
                "sender": "agent",
                "msg_type": "text",
                "payload": "plain",
            },
        )

        params = urllib.parse.urlencode({"channel": _NONE_STREAM})
        resp = client.get(f"{server_url}/v1/query?{params}")
        data = resp.json()
        client.close()

        assert data["count"] == 1
        # intent omitted from response when None (sparse serialization)
        assert "intent" not in data["messages"][0]

    def test_transport_intent(self, server_url):
        """HttpTransport passes intent through publish and query."""
        from mansio_client.transport import HttpTransport

        transport = HttpTransport(server_url)
        transport.publish(_TRANSPORT_STREAM, "agent", "text", "hello", intent="PASS_FLOOR")

        result = transport.query(_TRANSPORT_STREAM)
        assert len(result) == 1
        assert result[0].intent == "PASS_FLOOR"

        # Filter
        empty = transport.query(_TRANSPORT_STREAM, intent="FYI_ONLY")
        assert empty == []
        transport.close()
