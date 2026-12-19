"""Tests for the workspace JSONL file surface and bus bridge."""

from __future__ import annotations

import json
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from mansio_client.agent import file_surface
from mansio_core.types import Message


def _record(**kwargs: Any) -> file_surface.FileMessage:
    values = {
        "id": "file-1",
        "channel": "agents",
        "sender": "alice",
        "content": "hello",
        **kwargs,
    }
    return file_surface.FileMessage(**values)


def test_append_is_idempotent_by_message_id_and_private(tmp_path: Path) -> None:
    _, outbox = file_surface.paths(tmp_path)
    assert file_surface.append(outbox, _record()) is True
    assert file_surface.append(outbox, _record(content="duplicate")) is False

    messages = file_surface.read(outbox)
    assert len(messages) == 1
    assert messages[0].content == "hello"
    assert stat.S_IMODE(outbox.stat().st_mode) == 0o600


def test_concurrent_appends_keep_every_id(tmp_path: Path) -> None:
    _, outbox = file_surface.paths(tmp_path)

    def append(index: int) -> bool:
        return file_surface.append(outbox, _record(id=f"msg-{index}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(append, range(24)))

    assert all(results)
    assert len(file_surface.read(outbox)) == 24


def test_malformed_record_is_reported(tmp_path: Path) -> None:
    _, outbox = file_surface.paths(tmp_path)
    outbox.parent.mkdir(parents=True)
    outbox.write_text("not json\n", encoding="utf-8")
    try:
        file_surface.read(outbox)
    except file_surface.FileRecordError:
        pass
    else:
        raise AssertionError("expected FileRecordError")


class FakeBus:
    """Shared message log with per-user poll cursors."""

    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.seen: dict[str, set[str]] = {}
        self.counter = 0

    def publish(self, channel: str, sender: str, content: str, metadata: dict) -> Message:
        self.counter += 1
        message = Message(
            id=f"bus-{self.counter}",
            channel=channel,
            sender=sender,
            msg_type="chat",
            payload=content,
            timestamp="2026-01-01T00:00:00Z",
            metadata=metadata,
        )
        self.messages.append(message)
        return message


class FakeClient:
    """Client shape used by the bridge."""

    def __init__(self, user_id: str, bus: FakeBus) -> None:
        self.user_id = user_id
        self.bus = bus

    def channel_send(self, channel: str, content: str, *, metadata: dict | None = None) -> str:
        return self.bus.publish(channel, self.user_id, content, metadata or {}).id

    def channel_poll(self, channel: str) -> list[Message]:
        seen = self.bus.seen.setdefault(self.user_id, set())
        result = [
            message
            for message in self.bus.messages
            if message.channel == channel
            and message.sender != self.user_id
            and message.id not in seen
        ]
        seen.update(message.id for message in result)
        return result

    def close(self) -> None:
        return None


def test_bridge_exchanges_messages_between_two_identities(tmp_path: Path) -> None:
    bus = FakeBus()
    alice = tmp_path / "alice"
    bob = tmp_path / "bob"
    _, alice_outbox = file_surface.paths(alice)
    bob_inbox, _ = file_surface.paths(bob)
    file_surface.append(
        alice_outbox,
        _record(id="local-1", channel="agents", sender="alice", content="ping"),
    )

    first = file_surface.bridge_once(FakeClient("alice", bus), alice, channels=["agents"])
    assert (first.published, first.received) == (1, 0)
    replay = file_surface.bridge_once(FakeClient("alice", bus), alice, channels=["agents"])
    assert (replay.published, replay.received) == (0, 0)

    delivery = file_surface.bridge_once(FakeClient("bob", bus), bob, channels=["agents"])
    assert (delivery.published, delivery.received) == (0, 1)
    inbox = file_surface.read(bob_inbox)
    assert [message.id for message in inbox] == ["bus-1"]
    assert inbox[0].content == "ping"
    assert inbox[0].metadata["mansio_file_id"] == "local-1"

    again = file_surface.bridge_once(FakeClient("bob", bus), bob, channels=["agents"])
    assert again.received == 0
    assert len(file_surface.read(bob_inbox)) == 1


def test_messages_survive_after_the_bridge_stops(tmp_path: Path) -> None:
    bus = FakeBus()
    file_surface.append(tmp_path / ".mansio" / "outbox.jsonl", _record())
    result = file_surface.bridge_loop(
        FakeClient("alice", bus), tmp_path, channels=["agents"], once=True
    )
    assert result.published == 1
    assert file_surface.read(tmp_path / ".mansio" / "outbox.jsonl")[0].bridged is True

    stop = threading.Event()
    stop.set()
    after = file_surface.bridge_loop(
        FakeClient("alice", bus), tmp_path, channels=["agents"], stop=stop
    )
    assert after.published == 0
    assert file_surface.read(tmp_path / ".mansio" / "outbox.jsonl")[0].bridged is True


def test_jsonl_records_are_plain_json(tmp_path: Path) -> None:
    _, outbox = file_surface.paths(tmp_path)
    file_surface.append(outbox, _record(tier="nextTurn", session_id="session-1"))
    line = json.loads(outbox.read_text(encoding="utf-8").splitlines()[0])
    assert line["tier"] == "nextTurn"
    assert line["session_id"] == "session-1"
