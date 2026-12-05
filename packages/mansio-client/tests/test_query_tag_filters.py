"""Forwarding of metadata tag filters through the client transport."""

from __future__ import annotations

import urllib.parse

from mansio_client import MansioClient
from mansio_client.transport import HttpTransport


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

    def test_channel_poll_forwards_tag_filters(self) -> None:
        client, transport = _client()
        client.channel_poll(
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
                    "kind": "task",
                    "project": "mansio",
                    "task": "01a2",
                    "assignee": "alice",
                    "reviewer": "bob",
                    "schema_version": 1,
                },
            )
        ]
