"""Tests for msg_type filter support in query/poll and /v1/query."""

from __future__ import annotations

import pytest
from conftest import http_create_channel, http_create_namespace
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.bus import Bus


class TestMsgTypeFilterMemoryBackend:
    """msg_type filtering via MemoryBackend."""

    def _make_bus(self) -> Bus:
        return Bus(backend=MemoryBackend())

    def test_query_with_msg_type_returns_matching(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")
        bus.publish("ch", "alice", "note", "remember this")

        msgs = bus.query("ch", msg_type="task")
        assert len(msgs) == 1
        assert msgs[0].msg_type == "task"
        assert msgs[0].payload == "do stuff"

    def test_query_without_msg_type_returns_all(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")
        bus.publish("ch", "alice", "note", "remember this")

        msgs = bus.query("ch")
        assert len(msgs) == 3

    def test_query_with_nonexistent_msg_type_returns_empty(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")

        msgs = bus.query("ch", msg_type="nonexistent")
        assert msgs == []

    def test_query_msg_type_combined_with_after(self):
        bus = self._make_bus()
        id1 = bus.publish("ch", "alice", "task", "first task")
        bus.publish("ch", "alice", "chat", "hello")
        bus.publish("ch", "alice", "task", "second task")

        msgs = bus.query("ch", after=id1, msg_type="task")
        assert len(msgs) == 1
        assert msgs[0].payload == "second task"


class TestMsgTypeFilterSQLiteBackend:
    """msg_type filtering via SQLiteBackend."""

    def _make_bus(self) -> Bus:
        return Bus(backend=SQLiteBackend(":memory:"))

    def test_query_with_msg_type_returns_matching(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")
        bus.publish("ch", "alice", "note", "remember this")

        msgs = bus.query("ch", msg_type="task")
        assert len(msgs) == 1
        assert msgs[0].msg_type == "task"
        assert msgs[0].payload == "do stuff"

    def test_query_without_msg_type_returns_all(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")
        bus.publish("ch", "alice", "note", "remember this")

        msgs = bus.query("ch")
        assert len(msgs) == 3

    def test_query_with_nonexistent_msg_type_returns_empty(self):
        bus = self._make_bus()
        bus.publish("ch", "alice", "chat", "hi")
        bus.publish("ch", "alice", "task", "do stuff")

        msgs = bus.query("ch", msg_type="nonexistent")
        assert msgs == []

    def test_query_msg_type_combined_with_after(self):
        bus = self._make_bus()
        id1 = bus.publish("ch", "alice", "task", "first task")
        bus.publish("ch", "alice", "chat", "hello")
        bus.publish("ch", "alice", "task", "second task")

        msgs = bus.query("ch", after=id1, msg_type="task")
        assert len(msgs) == 1
        assert msgs[0].payload == "second task"


class TestMsgTypeFilterHTTP:
    """msg_type filter via /v1/query HTTP endpoint."""

    @pytest.fixture()
    def msg_server(self, server_url):
        status, _ = http_create_namespace(server_url, name="types", owner="alice")
        assert status in (200, 201)
        for stream in ("filter", "alltype", "nomatch"):
            status, _ = http_create_channel(server_url, f"project:types/{stream}", owner="alice")
            assert status == 201
        return server_url

    def _publish(self, http, server_url, channel, sender, msg_type, payload):
        resp = http.post(
            f"{server_url}/v1/publish",
            json={"channel": channel, "sender": sender, "msg_type": msg_type, "payload": payload},
        )
        assert resp.status_code == 200, f"publish failed: {resp.status_code} {resp.text}"

    def test_query_with_msg_type(self, msg_server):
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        for msg_type, payload in [
            ("chat", "hi there"),
            ("task", "do stuff"),
            ("note", "remember this"),
        ]:
            self._publish(http, msg_server, "project:types/filter", "alice", msg_type, payload)

        resp = http.get(f"{msg_server}/v1/query?channel=project:types/filter&msg_type=task")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 1
        assert data["messages"][0]["msg_type"] == "task"
        assert data["messages"][0]["payload"] == "do stuff"
        http.close()

    def test_query_without_msg_type_returns_all(self, msg_server):
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        for msg_type, payload in [
            ("chat", "hi2"),
            ("task", "do2"),
            ("note", "note2"),
        ]:
            self._publish(http, msg_server, "project:types/alltype", "alice", msg_type, payload)

        resp = http.get(f"{msg_server}/v1/query?channel=project:types/alltype")
        assert resp.status_code == 200
        assert resp.json()["count"] == 3
        http.close()

    def test_query_msg_type_no_matches(self, msg_server):
        from mansio._vendor.httpclient import Client as HttpClient

        http = HttpClient()
        self._publish(http, msg_server, "project:types/nomatch", "alice", "chat", "hello")

        resp = http.get(f"{msg_server}/v1/query?channel=project:types/nomatch&msg_type=nonexistent")
        assert resp.status_code == 200
        data = resp.json()
        assert data["count"] == 0
        assert data["messages"] == []
        http.close()
