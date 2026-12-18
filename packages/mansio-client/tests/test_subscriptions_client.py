"""Subscription-backed polling for :class:`MansioClient`."""

from __future__ import annotations

import json
from collections import defaultdict

import pytest
from mansio_client import MansioClient, subscriptions
from mansio_client.transport import HttpTransport
from mansio_core.types import Message


def _message(
    message_id: str,
    kind: str,
    *,
    channel: str = "ch",
    sender: str = "peer",
    msg_type: str = "status",
    intent: str | None = None,
    thread_id: str | None = None,
) -> Message:
    return Message(
        id=message_id,
        channel=channel,
        sender=sender,
        msg_type=msg_type,
        payload=message_id,
        timestamp="2026-01-01T00:00:00Z",
        metadata={"kind": kind},
        intent=intent,
        thread_id=thread_id,
    )


def _canonical(filter: dict | None) -> str:
    return json.dumps(filter, sort_keys=True, separators=(",", ":")) if filter else ""


class _FakeServer:
    """In-memory message store plus subscription rows."""

    def __init__(self, messages: list[Message] | None = None) -> None:
        self.messages: dict[str, list[Message]] = defaultdict(list)
        for message in messages or []:
            self.messages[message.channel].append(message)
        self.subscriptions: dict[str, dict] = {}
        self.created: list[tuple[str, str, dict | None]] = []
        self.advances: list[tuple[str, str]] = []
        self.fail_advance_once = False
        self._next_subscription = 0

    def add(self, message: Message) -> None:
        self.messages[message.channel].append(message)

    def subscriptions_list(self, user_id: str) -> list[dict]:
        return [dict(row) for row in self.subscriptions.values()]

    def subscription_create(
        self, user_id: str, stream: str, mode: str = "pull", filter: dict | None = None
    ) -> dict:
        for row in self.subscriptions.values():
            if (
                row["stream"] == stream
                and row["mode"] == mode
                and _canonical(row["filter"]) == _canonical(filter)
            ):
                return dict(row)
        self._next_subscription += 1
        subscription_id = f"sub-{self._next_subscription}"
        row = {
            "id": subscription_id,
            "user_id": user_id,
            "session_id": "",
            "stream": stream,
            "mode": mode,
            "filter": filter,
            "cursor": "",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        self.subscriptions[subscription_id] = row
        self.created.append((stream, mode, filter))
        return dict(row)

    def subscription_advance(self, subscription_id: str, cursor: str) -> dict:
        if self.fail_advance_once:
            self.fail_advance_once = False
            raise ConnectionError("server down")
        row = self.subscriptions[subscription_id]
        row["cursor"] = cursor
        row["updated_at"] = "2026-01-01T00:00:01Z"
        self.advances.append((subscription_id, cursor))
        return dict(row)

    def subscription_delete(self, subscription_id: str) -> bool:
        return self.subscriptions.pop(subscription_id, None) is not None

    def query(
        self,
        channel: str,
        after: str | None = None,
        limit: int = 100,
        msg_type: str | None = None,
        order: str = "oldest",
        thread_id: str | None = None,
        intent: str | None = None,
        offset: int = 0,
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
    ) -> list[Message]:
        messages = list(self.messages.get(channel, []))
        if after is not None:
            messages = [message for message in messages if message.id > after]
        if msg_type is not None:
            messages = [message for message in messages if message.msg_type == msg_type]
        for field, value in (
            ("kind", kind),
            ("project", project),
            ("task", task),
            ("assignee", assignee),
            ("reviewer", reviewer),
            ("schema_version", schema_version),
        ):
            if value is not None:
                messages = [
                    message for message in messages if (message.metadata or {}).get(field) == value
                ]
        if order == "newest":
            messages.reverse()
        messages = messages[offset:]
        return messages[:limit]

    def channels(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return list(self.messages)

    def close(self) -> None:
        pass


def _client(server: _FakeServer) -> MansioClient:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "me"
    client._display_name = "me"
    client._session_id = None
    client._transport = server
    client._subscriptions = {}
    client._subscription_index = {}
    client._persisted = {}
    client._coalescers = {}
    client._on_loop_suspected = None
    client._loop_guard = None
    return client


def _cursor_of(server: _FakeServer, subscription_id: str) -> str:
    return server.subscriptions[subscription_id]["cursor"]


class _RawPageServer(_FakeServer):
    """Return the whole page and let the client filter it, for high-water tests."""

    def query(
        self,
        channel: str,
        after: str | None = None,
        limit: int = 100,
        order: str = "oldest",
        **_: object,
    ) -> list[Message]:
        return super().query(channel, after=after, limit=limit, order=order)


class _ClampingServer(_FakeServer):
    """Clamp query limits like the HTTP adapter does at its maximum."""

    def __init__(self, messages: list[Message], max_limit: int) -> None:
        super().__init__(messages)
        self.max_limit = max_limit
        self.query_limits: list[int] = []

    def query(
        self,
        channel: str,
        after: str | None = None,
        limit: int = 100,
        **_: object,
    ) -> list[Message]:
        self.query_limits.append(limit)
        return super().query(channel, after=after, limit=min(limit, self.max_limit))


class TestFilteredSubscriptions:
    def test_two_filters_on_one_stream_advance_independently(self) -> None:
        server = _FakeServer(
            [
                _message("01", "status"),
                _message("02", "task"),
                _message("03", "status"),
                _message("04", "task"),
                _message("05", "status"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["02", "04"]
        assert [message.id for message in client.channel_poll("ch", kind="status")] == [
            "01",
            "03",
            "05",
        ]
        assert len(client._subscriptions) == 2
        task_id = client._subscription_index[("ch", "pull", '{"kind":"task"}')]
        status_id = client._subscription_index[("ch", "pull", '{"kind":"status"}')]
        # The cursor is a scan high-water mark: it advances to the last
        # message in the page, including messages another filter matched.
        assert _cursor_of(server, task_id) == "05"
        assert _cursor_of(server, status_id) == "05"

        server.add(_message("06", "task"))
        server.add(_message("07", "status"))

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["06"]
        assert [message.id for message in client.channel_poll("ch", kind="status")] == ["07"]
        assert _cursor_of(server, task_id) == "07"
        assert _cursor_of(server, status_id) == "07"

    def test_filtered_poll_skips_nonmatching_and_does_not_repeat_them(self) -> None:
        server = _FakeServer(
            [
                _message("01", "status"),
                _message("02", "task"),
                _message("03", "status"),
                _message("04", "task"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["02", "04"]
        assert client.channel_poll("ch", kind="task") == []

        server.add(_message("05", "status"))
        server.add(_message("06", "task"))

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["06"]

    def test_include_own_uses_a_separate_subscription_and_cursor(self) -> None:
        server = _FakeServer(
            [
                _message("01", "task", sender="me"),
                _message("02", "task", sender="peer"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["02"]
        assert [
            message.id for message in client.channel_poll("ch", kind="task", include_own=True)
        ] == [
            "01",
            "02",
        ]
        filters = sorted(
            json.dumps(row["filter"], sort_keys=True) for row in server.subscriptions.values()
        )
        assert filters == [
            json.dumps({"include_own": True, "kind": "task"}, sort_keys=True),
            json.dumps({"kind": "task"}, sort_keys=True),
        ]

        server.add(_message("03", "task", sender="peer"))
        server.add(_message("04", "task", sender="me"))
        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["03"]
        assert [
            message.id for message in client.channel_poll("ch", kind="task", include_own=True)
        ] == [
            "03",
            "04",
        ]

    def test_include_own_subscription_is_restored_without_recreate(self) -> None:
        server = _FakeServer([_message("01", "task", sender="me")])
        first = _client(server)
        assert [message.id for message in first.channel_poll("ch", include_own=True)] == ["01"]
        created = len(server.created)
        assert created == 1

        second = _client(server)
        second._restore_subscriptions()
        assert second.channel_poll("ch", include_own=True) == []
        assert len(server.created) == created

    def test_high_water_includes_nonmatching_messages_in_the_page(self) -> None:
        server = _RawPageServer(
            [
                _message("01", "status"),
                _message("02", "task"),
                _message("03", "status"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["02"]
        assert _cursor_of(server, "sub-1") == "03"

        server.add(_message("04", "task"))
        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["04"]

    def test_restored_subscription_is_reused_without_create(self) -> None:
        server = _FakeServer([_message("01", "task"), _message("02", "task")])
        server.subscriptions["sub-existing"] = {
            "id": "sub-existing",
            "user_id": "me",
            "session_id": "",
            "stream": "ch",
            "mode": "pull",
            "filter": {"kind": "task"},
            "cursor": "01",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        client = _client(server)
        client._restore_subscriptions()

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["02"]
        assert server.created == []
        assert server.subscriptions["sub-existing"]["cursor"] == "02"


class TestUnreadAndClose:
    def test_check_unread_uses_subscriptions_without_advancing(self) -> None:
        server = _FakeServer(
            [
                _message("01", "task"),
                _message("02", "status"),
                _message("10", "chat", channel="other"),
            ]
        )
        client = _client(server)
        client.channel_poll("ch", kind="task")

        assert client.check_unread() == {"other": 1}
        assert client.channel_poll("ch", kind="task") == []
        assert client.check_unread() == {"other": 1}

        server.add(_message("03", "task"))
        assert client.check_unread() == {"ch": 1, "other": 1}
        assert client.check_unread() == {"ch": 1, "other": 1}
        assert _cursor_of(server, "sub-1") == "02"

    def test_check_unread_uses_the_caller_include_own_flag(self) -> None:
        server = _FakeServer([_message("01", "task", sender="me")])
        client = _client(server)

        assert [
            message.id for message in client.channel_poll("ch", kind="task", include_own=True)
        ] == ["01"]
        server.add(_message("02", "task", sender="peer"))
        server.add(_message("03", "task", sender="me"))

        assert client.check_unread() == {"ch": 1}
        assert client.check_unread(include_own=True) == {"ch": 2}

    def test_close_retries_a_failed_advance(self) -> None:
        server = _FakeServer([_message("01", "task"), _message("02", "task")])
        server.fail_advance_once = True
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", kind="task")] == ["01", "02"]
        assert server.subscriptions["sub-1"]["cursor"] == ""

        client.close()

        assert server.subscriptions["sub-1"]["cursor"] == "02"
        assert server.advances == [("sub-1", "02")]


class _Response:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code
        self.content = b"{}"

    def json(self) -> dict:
        return self._payload


class _FakeHttp:
    def __init__(self, responses: dict[tuple[str, str], _Response]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, dict | None]] = []

    def get(self, url: str) -> _Response:
        self.calls.append(("GET", url, None))
        return self.responses[("GET", url)]

    def post(self, url: str, json: dict | None = None) -> _Response:
        self.calls.append(("POST", url, json))
        return self.responses[("POST", url)]

    def delete(self, url: str) -> _Response:
        self.calls.append(("DELETE", url, None))
        return self.responses[("DELETE", url)]

    def close(self) -> None:
        pass


def _subscription_payload(subscription_id: str = "sub-1") -> dict:
    return {
        "id": subscription_id,
        "user_id": "agent",
        "session_id": "",
        "stream": "ch",
        "mode": "pull",
        "filter": {"kind": "task"},
        "cursor": "01",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }


class TestHttpSubscriptions:
    def test_list_create_advance_and_delete(self) -> None:
        subscription = _subscription_payload()
        fake_http = _FakeHttp(
            {
                ("GET", "http://example.invalid/v1/subscriptions?user_id=agent"): _Response(
                    {"subscriptions": [subscription]}
                ),
                ("POST", "http://example.invalid/v1/subscriptions"): _Response(
                    {"subscription": subscription}
                ),
                (
                    "POST",
                    "http://example.invalid/v1/subscriptions/sub-1/advance",
                ): _Response({"subscription": {**subscription, "cursor": "09"}}),
                ("DELETE", "http://example.invalid/v1/subscriptions/sub-1"): _Response(
                    {"deleted": True}
                ),
            }
        )
        transport = HttpTransport("http://example.invalid", user_id="agent")
        real_http = transport._http
        transport._http = fake_http
        real_http.close()
        try:
            assert transport.subscriptions_list("agent") == [subscription]
            assert (
                transport.subscription_create("agent", "ch", filter={"kind": "task"})
                == subscription
            )
            assert transport.subscription_advance("sub-1", "09")["cursor"] == "09"
            assert transport.subscription_delete("sub-1") is True
        finally:
            transport.close()

        assert fake_http.calls == [
            ("GET", "http://example.invalid/v1/subscriptions?user_id=agent", None),
            (
                "POST",
                "http://example.invalid/v1/subscriptions",
                {"user_id": "agent", "stream": "ch", "mode": "pull", "filter": {"kind": "task"}},
            ),
            (
                "POST",
                "http://example.invalid/v1/subscriptions/sub-1/advance",
                {"cursor": "09"},
            ),
            ("DELETE", "http://example.invalid/v1/subscriptions/sub-1", None),
        ]

    def test_delete_of_a_missing_subscription_is_false(self) -> None:
        fake_http = _FakeHttp(
            {
                (
                    "DELETE",
                    "http://example.invalid/v1/subscriptions/missing",
                ): _Response({"error": "Not Found", "message": "missing"}, status_code=404)
            }
        )
        transport = HttpTransport("http://example.invalid", user_id="agent")
        real_http = transport._http
        transport._http = fake_http
        real_http.close()
        try:
            assert transport.subscription_delete("missing") is False
        finally:
            transport.close()

    def test_subscription_ids_are_path_quoted(self) -> None:
        fake_http = _FakeHttp(
            {
                (
                    "DELETE",
                    "http://example.invalid/v1/subscriptions/sub%2F1",
                ): _Response({"deleted": True})
            }
        )
        transport = HttpTransport("http://example.invalid", user_id="agent")
        real_http = transport._http
        transport._http = fake_http
        real_http.close()
        try:
            assert transport.subscription_delete("sub/1") is True
        finally:
            transport.close()


class TestChannelReadCompatibility:
    def test_positional_include_own_slot_is_not_shifted(self) -> None:
        server = _FakeServer(
            [
                _message("01", "x", sender="me"),
                _message("02", "x", sender="peer"),
            ]
        )
        client = _client(server)

        # Legacy positional order ends with include_own before the tag
        # filters; msg_type must stay appended after them.
        messages = client.channel_read("ch", 10, None, "oldest", None, None, False)
        assert [message.id for message in messages] == ["02"]


class TestPollSelector:
    def test_poll_selects_message_fields(self) -> None:
        server = _FakeServer(
            [
                _message("01", "status", msg_type="chat", intent="FYI_ONLY", thread_id="t1"),
                _message(
                    "02",
                    "status",
                    msg_type="task",
                    intent="REQUIRES_RESPONSE",
                    thread_id="t2",
                ),
                _message("03", "status", msg_type="task", intent="FYI_ONLY", thread_id="t2"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", intent="FYI_ONLY")] == [
            "01",
            "03",
        ]
        assert client.channel_poll("ch", intent="FYI_ONLY") == []

        assert [message.id for message in client.channel_poll("ch", thread_id="t2")] == [
            "02",
            "03",
        ]
        assert client.channel_poll("ch", thread_id="t2") == []

        assert [message.id for message in client.channel_poll("ch", msg_type="task")] == [
            "02",
            "03",
        ]
        assert len(client._subscriptions) == 3

    def test_message_field_selectors_have_independent_positions(self) -> None:
        server = _FakeServer(
            [
                _message("01", "x", msg_type="chat", intent="FYI_ONLY"),
                _message("02", "x", msg_type="task", intent="REQUIRES_RESPONSE"),
                _message("03", "x", msg_type="task", intent="FYI_ONLY"),
            ]
        )
        client = _client(server)

        assert [message.id for message in client.channel_poll("ch", msg_type="task")] == [
            "02",
            "03",
        ]
        # Each selector owns its own scan high-water mark.
        assert [message.id for message in client.channel_poll("ch", intent="FYI_ONLY")] == [
            "01",
            "03",
        ]
        assert [message.id for message in client.channel_poll("ch", msg_type="task")] == []
        assert [message.id for message in client.channel_poll("ch", intent="FYI_ONLY")] == []


class TestPollBatch:
    def test_truncated_page_resumes_at_the_next_message(self) -> None:
        server = _FakeServer([_message("01", "x"), _message("02", "x"), _message("03", "x")])
        client = _client(server)

        first = client.channel_poll_batch("ch", limit=2)
        assert [message.id for message in first.messages] == ["01", "02"]
        assert first.truncated is True
        assert first.next_position == "02"
        # The look-ahead row only signals truncation; it is not consumed.
        assert _cursor_of(server, "sub-1") == "02"

        second = client.channel_poll_batch("ch", limit=2)
        assert [message.id for message in second.messages] == ["03"]
        assert second.truncated is False
        assert _cursor_of(server, "sub-1") == "03"

    def test_filtered_page_is_a_scan_window_and_keeps_the_extra_row(self) -> None:
        server = _FakeServer(
            [
                _message("01", "status"),
                _message("02", "task"),
                _message("03", "task"),
                _message("04", "task"),
            ]
        )
        client = _client(server)

        first = client.channel_poll_batch("ch", kind="task", limit=2)
        assert [message.id for message in first.messages] == ["02"]
        assert first.truncated is True
        assert first.next_position == "02"
        # Rows 01 (non-matching) and 02 (matching) were examined; 03 was
        # fetched only to detect truncation and stays unread.
        assert _cursor_of(server, "sub-1") == "02"

        second = client.channel_poll_batch("ch", kind="task", limit=2)
        assert [message.id for message in second.messages] == ["03", "04"]
        assert second.truncated is False
        assert _cursor_of(server, "sub-1") == "04"

    def test_full_page_at_the_query_limit_uses_a_lookahead_row(self) -> None:
        messages = [_message(f"{index:05d}", "x") for index in range(1, 10002)]
        server = _ClampingServer(messages, max_limit=subscriptions.MAX_POLL_LIMIT)
        client = _client(server)

        first = client.channel_poll_batch("ch", limit=subscriptions.MAX_POLL_LIMIT)
        assert len(first.messages) == subscriptions.MAX_POLL_LIMIT
        assert first.messages[-1].id == "10000"
        assert first.truncated is True
        assert first.next_position == "10000"
        assert _cursor_of(server, "sub-1") == "10000"
        assert server.query_limits == [10001, 1]

        second = client.channel_poll_batch("ch", limit=subscriptions.MAX_POLL_LIMIT)
        assert [message.id for message in second.messages] == ["10001"]
        assert second.truncated is False
        # The single-row final page also gets one confirming look-ahead probe.
        assert server.query_limits == [10001, 1, 10001, 1]

    def test_clamped_full_page_at_stream_end_is_not_truncated(self) -> None:
        messages = [_message(f"{index:05d}", "x") for index in range(1, 6)]
        server = _ClampingServer(messages, max_limit=5)
        client = _client(server)

        batch = client.channel_poll_batch("ch", limit=5)
        assert [message.id for message in batch.messages] == [
            "00001",
            "00002",
            "00003",
            "00004",
            "00005",
        ]
        assert batch.truncated is False
        assert server.query_limits == [6, 1]

    def test_short_page_clamped_below_limit_stays_truncated(self) -> None:
        server = _ClampingServer(
            [_message(f"{index:02d}", "x") for index in range(1, 6)], max_limit=2
        )
        client = _client(server)

        first = client.channel_poll_batch("ch", limit=3)
        assert [message.id for message in first.messages] == ["01", "02"]
        assert first.truncated is True
        assert _cursor_of(server, "sub-1") == "02"

        second = client.channel_poll_batch("ch", limit=3)
        assert [message.id for message in second.messages] == ["03", "04"]
        assert second.truncated is True
        assert _cursor_of(server, "sub-1") == "04"

        third = client.channel_poll_batch("ch", limit=3)
        assert [message.id for message in third.messages] == ["05"]
        assert third.truncated is False
        assert _cursor_of(server, "sub-1") == "05"

    def test_lookahead_row_is_not_remembered_for_loop_detection(self) -> None:
        server = _FakeServer([_message("01", "x"), _message("02", "x"), _message("03", "x")])
        client = _client(server)
        seen: list[str] = []
        client._remember_messages = lambda messages: seen.extend(m.id for m in messages)

        page = client.channel_poll_batch("ch", limit=2)
        assert [message.id for message in page.messages] == ["01", "02"]
        assert page.truncated is True
        assert seen == ["01", "02"]

    def test_limit_must_be_positive(self) -> None:
        client = _client(_FakeServer())
        with pytest.raises(ValueError):
            client.channel_poll_batch("ch", limit=0)
        with pytest.raises(ValueError):
            client.channel_poll_batch("ch", limit=True)
        with pytest.raises(ValueError):
            client.channel_poll_batch("ch", limit=subscriptions.MAX_POLL_LIMIT + 1)


class TestUnreadPagination:
    def test_counts_past_one_transport_page(self) -> None:
        server = _FakeServer([_message(f"{index:04d}", "x") for index in range(1, 151)])
        client = _client(server)

        report = client.check_unread_report()
        assert report.unread == {"ch": 150}
        assert report.capped == []

    def test_reports_a_channel_that_hits_the_page_cap(self, monkeypatch) -> None:
        monkeypatch.setattr(subscriptions, "UNREAD_MAX_PAGES", 2)
        server = _FakeServer([_message(f"{index:04d}", "x") for index in range(1, 251)])
        client = _client(server)

        report = client.check_unread_report()
        assert report.unread == {"ch": 200}
        assert report.capped == ["ch"]

    def test_exact_page_cap_count_is_not_marked_capped(self, monkeypatch) -> None:
        monkeypatch.setattr(subscriptions, "UNREAD_PAGE_LIMIT", 2)
        monkeypatch.setattr(subscriptions, "UNREAD_MAX_PAGES", 2)
        server = _FakeServer([_message(f"{index:04d}", "x") for index in range(1, 5)])
        client = _client(server)

        report = client.check_unread_report()
        assert report.unread == {"ch": 4}
        assert report.capped == []

    def test_rows_after_the_page_cap_are_marked_capped(self, monkeypatch) -> None:
        monkeypatch.setattr(subscriptions, "UNREAD_PAGE_LIMIT", 2)
        monkeypatch.setattr(subscriptions, "UNREAD_MAX_PAGES", 2)
        server = _FakeServer([_message(f"{index:04d}", "x") for index in range(1, 6)])
        client = _client(server)

        report = client.check_unread_report()
        assert report.unread == {"ch": 4}
        assert report.capped == ["ch"]

    def test_unread_scan_survives_a_server_query_clamp(self, monkeypatch) -> None:
        monkeypatch.setattr(subscriptions, "UNREAD_PAGE_LIMIT", 3)
        monkeypatch.setattr(subscriptions, "UNREAD_MAX_PAGES", 2)
        server = _ClampingServer(
            [_message(f"{index:04d}", "x") for index in range(1, 5)], max_limit=2
        )
        client = _client(server)

        report = client.check_unread_report()
        assert report.unread == {"ch": 4}
        assert report.capped == []

    def test_report_scan_does_not_advance_the_subscription(self) -> None:
        server = _FakeServer([_message(f"{index:04d}", "x") for index in range(1, 151)])
        client = _client(server)
        client.channel_poll_batch("ch", limit=50)
        assert _cursor_of(server, "sub-1") == "0050"

        assert client.check_unread_report().unread == {"ch": 100}
        assert client.check_unread_report().unread == {"ch": 100}
        assert _cursor_of(server, "sub-1") == "0050"
        assert server.advances == [("sub-1", "0050")]
