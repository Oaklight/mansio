"""Delivery semantics: pull/queue/stream guarantees and wait behavior."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from mansio_client.delivery import (
    DEFAULT_WAIT_SECONDS,
    MAX_WAIT_SECONDS,
    WAIT_POLL_INTERVAL_SECONDS,
    AgentDelivery,
)
from mansio_client.delivery import agent as delivery_agent
from mansio_client.subscriptions import PollBatch, UnreadReport


def _message(message_id: str) -> Any:
    return SimpleNamespace(
        id=message_id, sender="agent-1", payload="hello", channel="project:example/general"
    )


class _FakeClient:
    """Model the cursor: a poll moves it, a read does not."""

    def __init__(self, messages: list[Any] | None = None) -> None:
        self.messages = list(messages or [])
        self.cursor = 0
        self.list_calls: list[bool] = []
        self.polls: list[tuple[str, bool]] = []
        self.poll_filters: list[dict[str, Any]] = []
        self.reads: list[dict[str, Any]] = []
        self.unread_calls: list[bool] = []
        self.queue_calls: list[tuple[Any, ...]] = []
        self.subscribe_calls: list[tuple[Any, ...]] = []
        self.warnings: tuple = ()
        self.claim_result: Any = None
        self.ack_result: Any = None
        self.status_result: Any = None

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        self.list_calls.append(detail)
        return ["project:example/general", "_system:agents"]

    def channel_poll(
        self,
        channel: str,
        *,
        include_own: bool = False,
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
        msg_type: str | None = None,
        thread_id: str | None = None,
        intent: str | None = None,
        limit: int = 100,
    ) -> list[Any]:
        return self.channel_poll_batch(
            channel,
            include_own=include_own,
            kind=kind,
            project=project,
            task=task,
            assignee=assignee,
            reviewer=reviewer,
            schema_version=schema_version,
            msg_type=msg_type,
            thread_id=thread_id,
            intent=intent,
            limit=limit,
        ).messages

    def channel_poll_batch(
        self,
        channel: str,
        *,
        include_own: bool = False,
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
        msg_type: str | None = None,
        thread_id: str | None = None,
        intent: str | None = None,
        limit: int = 100,
    ) -> PollBatch:
        self.polls.append((channel, include_own))
        self.poll_filters.append(
            {
                key: value
                for key, value in {
                    "msg_type": msg_type,
                    "thread_id": thread_id,
                    "intent": intent,
                    "kind": kind,
                    "project": project,
                    "task": task,
                    "assignee": assignee,
                    "reviewer": reviewer,
                    "schema_version": schema_version,
                }.items()
                if value is not None
            }
        )
        pending = self.messages[self.cursor :]
        truncated = len(pending) > limit
        page = pending[:limit]
        self.cursor += len(page)
        return PollBatch(
            messages=page,
            truncated=truncated,
            next_position=page[-1].id if page else "",
        )

    def channel_read(self, channel: str, **kwargs: Any) -> list[Any]:
        self.reads.append({"channel": channel, **kwargs})
        return list(self.messages)

    def check_unread(self, *, include_own: bool = False) -> dict[str, int]:
        self.unread_calls.append(include_own)
        return {"project:example/general": len(self.messages) - self.cursor}

    def check_unread_report(self, *, include_own: bool = False) -> UnreadReport:
        return UnreadReport(unread=self.check_unread(include_own=include_own), capped=[])

    def queue_publish(
        self,
        channel: str,
        content: str,
        *,
        msg_type: str = "task",
        metadata: dict | None = None,
    ) -> str:
        self.queue_calls.append(("publish", channel, content, msg_type, metadata))
        return "msg-q1"

    def queue_claim(self, channel: str, *, lease_seconds: int = 300) -> Any:
        self.queue_calls.append(("claim", channel, lease_seconds))
        return self.claim_result

    def queue_ack(self, message_id: str) -> Any:
        self.queue_calls.append(("ack", message_id))
        return self.ack_result

    def queue_status(self, message_id: str) -> Any:
        self.queue_calls.append(("status", message_id))
        return self.status_result

    def subscribe(
        self,
        channel: str,
        callback: Any,
        on_error: Any = None,
        *,
        include_own: bool = False,
        coalesce_ms: int = 0,
    ) -> str:
        self.subscribe_calls.append((channel, callback, on_error, include_own, coalesce_ms))
        return "sub-1"

    @property
    def recent_warnings(self) -> tuple:
        return self.warnings


class _Clock:
    """A deterministic replacement for :mod:`time` in the delivery module."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture()
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    replacement = _Clock()
    monkeypatch.setattr(delivery_agent, "time", replacement)
    return replacement


def _delivery(messages: list[Any] | None = None) -> tuple[_FakeClient, AgentDelivery]:
    client = _FakeClient(messages)
    return client, AgentDelivery(client)


def test_pull_drains_a_backlog_larger_than_one_page() -> None:
    client, delivery = _delivery([_message(f"m{i}") for i in range(205)])

    pulled = delivery.pull("project:example/general")

    assert [m.id for m in pulled] == [f"m{i}" for i in range(205)]
    assert client.cursor == 205
    assert len(client.polls) == 3
    assert delivery.pull("project:example/general") == []
    assert len(client.polls) == 4


def test_pull_respects_limit_as_a_page_size() -> None:
    client, delivery = _delivery([_message(f"m{i}") for i in range(5)])

    pulled = delivery.pull("project:example/general", limit=2)

    assert [m.id for m in pulled] == ["m0", "m1", "m2", "m3", "m4"]
    assert client.cursor == 5
    assert len(client.polls) == 3


def test_pull_advances_the_cursor() -> None:
    client, delivery = _delivery([_message("m1"), _message("m2")])

    assert [m.id for m in delivery.pull("project:example/general")] == ["m1", "m2"]
    assert client.cursor == 2
    assert delivery.pull("project:example/general") == []
    assert client.polls == [("project:example/general", False), ("project:example/general", False)]


def test_pull_passes_include_own() -> None:
    client, delivery = _delivery()
    delivery.pull("project:example/general", include_own=True)
    assert client.polls == [("project:example/general", True)]


def test_pull_forwards_tag_filters() -> None:
    client, delivery = _delivery()
    delivery.pull("project:example/general", project="mansio", schema_version=1)
    assert client.polls == [("project:example/general", False)]
    assert client.poll_filters == [{"project": "mansio", "schema_version": 1}]


def test_read_does_not_advance_the_cursor() -> None:
    client, delivery = _delivery([_message("m1"), _message("m2")])

    assert [m.id for m in delivery.read("project:example/general")] == ["m1", "m2"]
    assert client.cursor == 0
    assert [m.id for m in delivery.read("project:example/general")] == ["m1", "m2"]
    assert client.cursor == 0
    assert [m.id for m in delivery.pull("project:example/general")] == ["m1", "m2"]
    assert client.reads[-1] == {
        "channel": "project:example/general",
        "limit": 10,
        "after": None,
        "order": "newest",
        "thread_id": None,
        "intent": None,
        "msg_type": None,
        "include_own": False,
        "kind": None,
        "project": None,
        "task": None,
        "assignee": None,
        "reviewer": None,
        "schema_version": None,
    }


def test_read_forwards_every_filter() -> None:
    client, delivery = _delivery()
    delivery.read(
        "project:example/dev",
        limit=5,
        after="m0",
        order="oldest",
        thread_id="t1",
        intent="FYI_ONLY",
        include_own=True,
    )
    assert client.reads == [
        {
            "channel": "project:example/dev",
            "limit": 5,
            "after": "m0",
            "order": "oldest",
            "thread_id": "t1",
            "intent": "FYI_ONLY",
            "msg_type": None,
            "include_own": True,
            "kind": None,
            "project": None,
            "task": None,
            "assignee": None,
            "reviewer": None,
            "schema_version": None,
        }
    ]


def test_check_unread_does_not_advance_the_cursor() -> None:
    client, delivery = _delivery([_message("m1"), _message("m2")])

    assert delivery.check_unread() == {"project:example/general": 2}
    assert client.unread_calls == [False]
    assert client.cursor == 0
    assert [m.id for m in delivery.pull("project:example/general")] == ["m1", "m2"]


def test_channels_does_not_advance_any_cursor() -> None:
    client, delivery = _delivery([_message("m1")])

    assert delivery.channels() == ["project:example/general", "_system:agents"]
    assert delivery.channels(detail=True) == ["project:example/general", "_system:agents"]
    assert client.list_calls == [False, True]
    assert client.cursor == 0


@pytest.mark.parametrize("value", [True, False, "5", None, [1]])
def test_wait_rejects_a_non_number_timeout(value: Any) -> None:
    _, delivery = _delivery()
    with pytest.raises(ValueError) as exc:
        delivery.wait("project:example/general", value)
    assert str(exc.value) == "timeout_seconds must be a number"


def test_wait_rejects_a_negative_timeout() -> None:
    _, delivery = _delivery()
    with pytest.raises(ValueError) as exc:
        delivery.wait("project:example/general", -1)
    assert str(exc.value) == "timeout_seconds must be non-negative"


def test_wait_rejects_a_timeout_above_the_maximum() -> None:
    _, delivery = _delivery()
    with pytest.raises(ValueError) as exc:
        delivery.wait("project:example/general", MAX_WAIT_SECONDS + 1)
    assert str(exc.value) == f"timeout_seconds must be at most {MAX_WAIT_SECONDS}"


def test_wait_returns_every_pending_page(clock: _Clock) -> None:
    client, delivery = _delivery([_message(f"m{i}") for i in range(205)])

    result = delivery.wait("project:example/agents", 5)

    assert result.timed_out is False
    assert [m.id for m in result.messages] == [f"m{i}" for i in range(205)]
    assert client.cursor == 205
    assert len(client.polls) == 3
    assert clock.sleeps == []


def test_wait_returns_as_soon_as_messages_arrive(clock: _Clock) -> None:
    class _Scripted(_FakeClient):
        def __init__(self) -> None:
            super().__init__()
            self.batches = [[], [_message("m1")]]

        def channel_poll_batch(
            self, channel: str, *, include_own: bool = False, **_: Any
        ) -> PollBatch:
            self.polls.append((channel, include_own))
            return PollBatch(messages=self.batches.pop(0), truncated=False, next_position="")

    client = _Scripted()

    result = AgentDelivery(client).wait("project:example/agents", 5)

    assert result.timed_out is False
    assert [m.id for m in result.messages] == ["m1"]
    assert clock.sleeps == [WAIT_POLL_INTERVAL_SECONDS]
    assert client.polls == [("project:example/agents", False), ("project:example/agents", False)]


def test_wait_times_out_exactly_at_the_deadline(clock: _Clock) -> None:
    client, delivery = _delivery()

    result = delivery.wait("project:example/agents", 3)

    assert result.timed_out is True
    assert result.messages == []
    assert clock.sleeps == [1.0, 1.0, 1.0]
    assert clock.now == 3.0
    assert len(client.polls) == 4


def test_wait_uses_the_default_timeout(clock: _Clock) -> None:
    _, delivery = _delivery()

    delivery.wait("project:example/agents")

    assert clock.now == DEFAULT_WAIT_SECONDS
    assert len(clock.sleeps) == DEFAULT_WAIT_SECONDS


def test_wait_zero_polls_once(clock: _Clock) -> None:
    client, delivery = _delivery()

    result = delivery.wait("project:example/agents", 0)

    assert result.timed_out is True
    assert clock.sleeps == []
    assert len(client.polls) == 1


def test_wait_passes_include_own() -> None:
    client, delivery = _delivery([_message("m1")])

    delivery.wait("project:example/agents", 5, include_own=True)

    assert client.polls == [("project:example/agents", True)]


def test_queue_methods_delegate() -> None:
    client, delivery = _delivery()
    claimed = SimpleNamespace(status="claimed")
    completed = SimpleNamespace(status="completed")
    state = {"status": "claimed"}
    client.claim_result = claimed
    client.ack_result = completed
    client.status_result = state

    assert delivery.queue_publish("project:example/tasks", "do it") == "msg-q1"
    assert (
        delivery.queue_publish("project:example/tasks", "job", msg_type="job", metadata={"p": 1})
        == "msg-q1"
    )
    assert delivery.queue_claim("project:example/tasks") is claimed
    assert delivery.queue_claim("project:example/tasks", lease_seconds=45) is claimed
    assert delivery.queue_ack("msg-q1") is completed
    assert delivery.queue_status("msg-q1") is state
    assert client.queue_calls == [
        ("publish", "project:example/tasks", "do it", "task", None),
        ("publish", "project:example/tasks", "job", "job", {"p": 1}),
        ("claim", "project:example/tasks", 300),
        ("claim", "project:example/tasks", 45),
        ("ack", "msg-q1"),
        ("status", "msg-q1"),
    ]


def test_stream_is_advisory_and_delegated() -> None:
    client, delivery = _delivery()
    callback = lambda message: None  # noqa: E731 - identity matters for the assert

    assert (
        delivery.subscribe("project:example/general", callback, include_own=True, coalesce_ms=25)
        == "sub-1"
    )
    assert client.subscribe_calls == [("project:example/general", callback, None, True, 25)]
    assert delivery.recent_warnings == client.warnings


def test_docstring_names_every_entry_point_and_guarantee() -> None:
    doc = AgentDelivery.__doc__ or ""
    for guarantee in ("at-most-once", "at-least-once", "advisory"):
        assert guarantee in doc, f"the delivery contract does not state {guarantee}"
    for name in (
        "pull",
        "read",
        "check_unread",
        "wait",
        "queue_publish",
        "queue_claim",
        "queue_ack",
        "queue_status",
        "subscribe",
        "recent_warnings",
    ):
        assert name in doc, f"{name} is not named in the delivery contract"
