"""Client pattern streaming: server-side resolution, no local expansion."""

from __future__ import annotations

from mansio_client import MansioClient
from mansio_core.types import Message


def _message(message_id: str, channel: str, sender: str = "peer", payload: str = "x") -> Message:
    return Message(
        id=message_id,
        channel=channel,
        sender=sender,
        msg_type="chat",
        payload=payload,
        timestamp="2026-01-01T00:00:00Z",
    )


class _PatternTransport:
    def __init__(self) -> None:
        self.created: list[tuple[str, str, dict | None]] = []
        self.poll_calls: list[tuple[str, int]] = []
        self.unread_calls: list[tuple[str, bool]] = []
        self.queries: list[str] = []
        self.advances: list[str] = []
        self.streams_calls: list[tuple[str | None, str | None]] = []
        self.poll_messages = [
            _message("m1", "project:team/coordination", sender="me", payload="own"),
            _message("m2", "project:team/reviews", sender="peer", payload="other"),
        ]
        self.unread_result = {
            "unread": {"project:team/reviews": 2},
            "capped": [],
            "covered": [
                "project:team/coordination",
                "project:team/reviews",
                "project:team/tasks",
            ],
        }

    def subscriptions_list(self, user_id: str) -> list[dict]:
        return []

    def subscription_create(
        self,
        user_id: str,
        stream: str,
        mode: str = "pull",
        filter: dict | None = None,
    ) -> dict:
        self.created.append((stream, mode, filter))
        return {
            "id": "sub-pattern",
            "user_id": user_id,
            "session_id": "",
            "stream": stream,
            "mode": mode,
            "filter": filter,
            "cursor": "",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }

    def subscription_poll(self, subscription_id: str, limit: int = 100) -> dict:
        self.poll_calls.append((subscription_id, limit))
        return {
            "messages": list(self.poll_messages),
            "truncated": False,
            "next_position": "m2",
        }

    def subscription_unread(self, subscription_id: str, include_own: bool = False) -> dict:
        self.unread_calls.append((subscription_id, include_own))
        return dict(self.unread_result)

    def query(self, channel: str, **_: object) -> list[Message]:
        self.queries.append(channel)
        raise AssertionError("pattern polling must not query concrete channels client-side")

    def subscription_advance(self, subscription_id: str, cursor: str) -> dict:
        self.advances.append(subscription_id)
        raise AssertionError("pattern polling must not call scalar advance")

    def channels(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return [
            "project:team/coordination",
            "project:team/reviews",
            "project:team/tasks",
        ]

    def streams_list(
        self, namespace: str | None = None, stream_type: str | None = None
    ) -> list[dict]:
        self.streams_calls.append((namespace, stream_type))
        return [{"name": "project:team/coordination"}]

    def close(self) -> None:
        pass


def _client(transport: _PatternTransport) -> MansioClient:
    client = MansioClient.__new__(MansioClient)
    client._user_id = "me"
    client._display_name = "me"
    client._session_id = None
    client._transport = transport
    client._subscriptions = {}
    client._subscription_index = {}
    client._persisted = {}
    client._coalescers = {}
    client._on_loop_suspected = None
    client._loop_guard = None
    return client


def test_pattern_poll_is_fully_server_side() -> None:
    transport = _PatternTransport()
    client = _client(transport)
    batch = client.channel_poll_batch("project:team/*", kind="task", include_own=True, limit=7)
    assert [message.channel for message in batch.messages] == [
        "project:team/coordination",
        "project:team/reviews",
    ]
    # The server's include_own decision is not re-filtered on the client.
    assert batch.messages[0].sender == "me"
    assert transport.created == [("project:team/*", "pull", {"kind": "task", "include_own": True})]
    assert transport.poll_calls == [("sub-pattern", 7)]
    assert transport.queries == []
    assert transport.advances == []


def test_pattern_check_unread_uses_server_counts_and_skips_covered_baseline() -> None:
    transport = _PatternTransport()
    client = _client(transport)
    client._find_or_create_pull_subscription("project:team/*", None)
    report = client.check_unread_report()
    assert report.unread == {"project:team/reviews": 2}
    assert report.capped == []
    assert transport.unread_calls == [("sub-pattern", False)]
    assert transport.queries == []


def test_stream_list_uses_server_registry() -> None:
    transport = _PatternTransport()
    client = _client(transport)
    rows = client.stream_list(namespace="project:team", stream_type="log")
    assert rows == [{"name": "project:team/coordination"}]
    assert transport.streams_calls == [("project:team", "log")]
