"""Forwarding of metadata tag filters through the client transport."""

from __future__ import annotations

import urllib.parse

import pytest
from mansio_client import MansioClient
from mansio_client.delivery.agent import AgentDelivery
from mansio_client.transport import HttpTransport
from mansio_core.types import Message


class _FakeResponse:
    status_code = 200
    content = b'{"messages": []}'

    def json(self) -> dict:
        return {"messages": []}


class _RecordingHttp:
    def __init__(self) -> None:
        self.url = ""

    def get(self, url: str) -> _FakeResponse:
        self.url = url
        return _FakeResponse()

    def close(self) -> None:
        pass


def _transport() -> tuple[HttpTransport, _RecordingHttp]:
    transport = HttpTransport("http://example.invalid", user_id="agent")
    real_http = transport._http
    fake_http = _RecordingHttp()
    vars(transport)["_http"] = fake_http
    real_http.close()
    return transport, fake_http


class TestTransportQueryTags:
    def test_all_tag_filters_are_url_encoded(self) -> None:
        transport, http = _transport()
        try:
            transport.query(
                "ch",
                kind="task",
                project="mansio",
                task="01a2",
                assignee="alice",
                reviewer="bob",
                schema_version=1,
            )
        finally:
            transport.close()
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(http.url).query)
        assert params["channel"] == ["ch"]
        assert params["kind"] == ["task"]
        assert params["project"] == ["mansio"]
        assert params["task"] == ["01a2"]
        assert params["assignee"] == ["alice"]
        assert params["reviewer"] == ["bob"]
        assert params["schema_version"] == ["1"]

    def test_tag_filters_are_absent_by_default(self) -> None:
        transport, http = _transport()
        try:
            transport.query("ch")
        finally:
            transport.close()
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(http.url).query)
        for field in ("kind", "project", "task", "assignee", "reviewer", "schema_version"):
            assert field not in params


class _RecordingTransport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def query(self, channel: str, **kwargs) -> list:
        self.calls.append((channel, kwargs))
        return []


def _client() -> tuple[MansioClient, _RecordingTransport]:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "agent"
    client._display_name = "agent"
    client._cursors = {}
    client._persisted = {}
    transport = _RecordingTransport()
    client._transport = transport
    return client, transport


class TestClientQueryTags:
    def test_channel_read_forwards_tag_filters(self) -> None:
        client, transport = _client()
        client.channel_read(
            "ch",
            kind="task",
            project="mansio",
            task="01a2",
            assignee="alice",
            reviewer="bob",
            schema_version=1,
        )
        assert transport.calls == [
            (
                "ch",
                {
                    "after": None,
                    "limit": 10,
                    "order": "newest",
                    "thread_id": None,
                    "intent": None,
                    "kind": "task",
                    "project": "mansio",
                    "task": "01a2",
                    "assignee": "alice",
                    "reviewer": "bob",
                    "schema_version": 1,
                },
            )
        ]

    def test_channel_poll_rejects_tag_filters(self) -> None:
        client, transport = _client()
        with pytest.raises(ValueError, match="channel_poll"):
            client.channel_poll("ch", kind="task")
        assert transport.calls == []
        assert client._cursors == {}


def _msg(message_id: str, kind: str) -> Message:
    return Message(
        id=message_id,
        channel="ch",
        sender="peer",
        msg_type="status",
        payload=message_id,
        timestamp="2026-01-01T00:00:00Z",
        metadata={"kind": kind},
    )


class _StatefulTransport:
    """Transport whose query applies only the cursor, never tag filters."""

    def __init__(self, messages: list[Message]) -> None:
        self.messages = messages
        self.calls: list[tuple[str, str | None, dict]] = []
        self.published: list[tuple] = []

    def query(self, channel: str, after: str | None = None, **kwargs) -> list[Message]:
        self.calls.append((channel, after, kwargs))
        if channel.startswith("_system:cursors:"):
            return []
        return [m for m in self.messages if after is None or m.id > after]

    def publish(self, *args, **kwargs) -> str:
        self.published.append((args, kwargs))
        return "snapshot-id"


def _stateful_client(messages: list[Message]) -> tuple[MansioClient, _StatefulTransport]:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "agent"
    client._display_name = "agent"
    client._session_id = None
    client._cursors = {}
    client._persisted = {}
    client._loop_guard = None
    transport = _StatefulTransport(messages)
    client._transport = transport
    return client, transport


class TestFilteredPollRegression:
    def test_filtered_poll_is_rejected_and_does_not_drop_messages(self) -> None:
        messages = [
            _msg("01", "status"),
            _msg("02", "task"),
            _msg("03", "status"),
            _msg("04", "task"),
            _msg("05", "status"),
        ]
        client, transport = _stateful_client(messages)

        with pytest.raises(ValueError, match="channel_poll"):
            client.channel_poll("ch", kind="task")

        assert transport.calls == []
        assert client._cursors == {}

        # The unfiltered poll must still return every message, including the
        # ones a filtered page would have skipped.
        assert [m.payload for m in client.channel_poll("ch")] == ["01", "02", "03", "04", "05"]
        assert client._cursors["ch"] == "05"

    def test_agent_delivery_pull_rejects_tag_filters(self) -> None:
        client, transport = _stateful_client([])
        with pytest.raises(ValueError, match="pull"):
            AgentDelivery(client).pull("ch", kind="task")
        assert transport.calls == []
