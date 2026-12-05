"""Tests for NATS JetStream backend.

These tests require a running NATS server with JetStream enabled.
Skip if nats-py is not installed or server is unavailable.

Run NATS for testing::

    docker run -d --name nats-test -p 4222:4222 nats:latest -js

Or with nats-server directly::

    nats-server --jetstream
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.parse

import pytest

nats_py = pytest.importorskip("nats")  # noqa: E402

from mansio.backends.nats import NATSBackend  # noqa: E402
from mansio_core.types import Message  # noqa: E402

NATS_URL = os.environ.get("NATS_URL", "nats://localhost:4222")

# Unique stream name per test run to avoid collisions
_RUN_ID = f"test_{int(time.time() * 1000)}"


def _make_backend(stream_suffix: str = "") -> NATSBackend:
    """Create a test backend with a unique stream name."""
    stream_name = f"MANSIO_TEST_{_RUN_ID}{stream_suffix}"
    return NATSBackend(
        url=NATS_URL,
        stream_name=stream_name,
        subject_prefix=f"mansio_test_{_RUN_ID}{stream_suffix}",
        storage="memory",  # Use memory storage for test speed
    )


def _is_nats_available() -> bool:
    """Check if NATS server is reachable via TCP socket probe.

    Uses a plain socket connection instead of ``asyncio.run()`` to avoid
    creating/destroying an event loop at module collection time, which
    can interfere with async test fixtures.
    """
    parsed = urllib.parse.urlparse(NATS_URL)
    host = parsed.hostname or "localhost"
    port = parsed.port or 4222
    try:
        sock = socket.create_connection((host, port), timeout=2)
        sock.close()
        return True
    except OSError:
        return False


# Skip all tests if NATS unavailable
pytestmark = pytest.mark.skipif(
    not _is_nats_available(),
    reason=f"NATS server not available at {NATS_URL}",
)


@pytest.fixture
def backend():
    """Create a connected NATS backend for testing."""
    b = _make_backend()
    b.connect()
    yield b
    # Cleanup: purge the stream and KV bucket then close
    try:

        async def _purge():
            assert b._js is not None
            await b._js.purge_stream(b._stream_name)
            if b._kv is not None:
                try:
                    keys = await b._kv.keys()
                    for key in keys:
                        await b._kv.delete(key)
                except Exception:
                    pass

        b._run_async(_purge())
    except Exception:
        pass
    b.close()


def _make_msg(
    channel: str = "test-channel",
    sender: str = "agent-a",
    msg_type: str = "text",
    payload: str = "hello",
    msg_id: str | None = None,
    metadata: dict | None = None,
) -> Message:
    """Create a test Message."""
    from datetime import datetime, timezone

    return Message(
        id=msg_id or f"msg-{time.time_ns()}",
        channel=channel,
        sender=sender,
        msg_type=msg_type,
        payload=payload,
        timestamp=datetime.now(timezone.utc).isoformat(),
        metadata=metadata,
    )


class TestNATSBackendStore:
    """Tests for store operation."""

    def test_store_single_message(self, backend: NATSBackend):
        msg = _make_msg(payload="test store")
        backend.store(msg)
        results = backend.query("test-channel")
        assert len(results) == 1
        assert results[0].payload == "test store"

    def test_store_preserves_all_fields(self, backend: NATSBackend):
        msg = _make_msg(
            channel="ch1",
            sender="bot-x",
            msg_type="context_sync",
            payload='{"key": "val"}',
            metadata={"priority": "high"},
        )
        backend.store(msg)
        results = backend.query("ch1")
        assert len(results) == 1
        r = results[0]
        assert r.channel == "ch1"
        assert r.sender == "bot-x"
        assert r.msg_type == "context_sync"
        assert r.payload == '{"key": "val"}'
        assert r.metadata == {"priority": "high"}

    def test_store_multiple_channels(self, backend: NATSBackend):
        backend.store(_make_msg(channel="ch-a", payload="a"))
        backend.store(_make_msg(channel="ch-b", payload="b"))
        assert len(backend.query("ch-a")) == 1
        assert len(backend.query("ch-b")) == 1


class TestNATSBackendQuery:
    """Tests for query operation."""

    def test_query_empty_channel(self, backend: NATSBackend):
        results = backend.query("nonexistent")
        assert results == []

    def test_query_newest_empty_channel(self, backend: NATSBackend):
        assert backend.query("nonexistent", order="newest") == []

    def test_query_with_after_cursor(self, backend: NATSBackend):
        msg1 = _make_msg(msg_id="00001")
        msg2 = _make_msg(msg_id="00002")
        msg3 = _make_msg(msg_id="00003")
        backend.store(msg1)
        backend.store(msg2)
        backend.store(msg3)

        results = backend.query("test-channel", after="00001")
        assert len(results) == 2
        assert results[0].id == "00002"
        assert results[1].id == "00003"

    def test_query_with_limit(self, backend: NATSBackend):
        for i in range(5):
            backend.store(_make_msg(msg_id=f"msg-{i:05d}"))

        results = backend.query("test-channel", limit=3)
        assert len(results) == 3

    def test_query_chronological_order(self, backend: NATSBackend):
        ids = [f"msg-{i:05d}" for i in range(5)]
        for mid in ids:
            backend.store(_make_msg(msg_id=mid))

        results = backend.query("test-channel")
        result_ids = [m.id for m in results]
        assert result_ids == ids

    def test_query_newest_returns_the_last_n(self, backend: NATSBackend):
        ids = [f"msg-{i:05d}" for i in range(5)]
        for mid in ids:
            backend.store(_make_msg(msg_id=mid))

        results = backend.query("test-channel", limit=3, order="newest")
        assert [m.id for m in results] == ids[2:]

    def test_query_newest_with_after(self, backend: NATSBackend):
        ids = [f"msg-{i:05d}" for i in range(6)]
        for mid in ids:
            backend.store(_make_msg(msg_id=mid))

        results = backend.query("test-channel", after=ids[1], limit=2, order="newest")
        assert [m.id for m in results] == ids[4:]

    def test_query_newest_with_offset(self, backend: NATSBackend):
        ids = [f"msg-{i:05d}" for i in range(5)]
        for mid in ids:
            backend.store(_make_msg(msg_id=mid))

        results = backend.query("test-channel", limit=2, offset=2, order="newest")
        assert [m.id for m in results] == ids[1:3]

    def test_query_newest_skips_other_subjects(self, backend: NATSBackend):
        backend.store(_make_msg("test-channel", msg_id="m1"))
        backend.store(_make_msg("other-channel", msg_id="x1"))
        backend.store(_make_msg("test-channel", msg_id="m2"))
        backend.store(_make_msg("other-channel", msg_id="x2"))
        backend.store(_make_msg("test-channel", msg_id="m3"))

        results = backend.query("test-channel", limit=2, order="newest")
        assert [m.id for m in results] == ["m2", "m3"]

    def test_query_newest_sparse_stream_fewer_matches_than_limit(
        self, backend: NATSBackend, monkeypatch
    ):
        get_msg_calls = 0
        real_get_msg = backend._js.get_msg

        async def counting_get_msg(*args, **kwargs):
            nonlocal get_msg_calls
            get_msg_calls += 1
            return await real_get_msg(*args, **kwargs)

        monkeypatch.setattr(backend._js, "get_msg", counting_get_msg)

        backend.store(_make_msg("test-channel", msg_id="target-1"))
        for index in range(300):
            backend.store(_make_msg("other-channel", msg_id=f"filler-{index:04d}"))
        backend.store(_make_msg("test-channel", msg_id="target-2"))

        results = backend.query("test-channel", limit=50, order="newest")

        assert [m.id for m in results] == ["target-1", "target-2"]
        # Linear sequence walking would need ~300 get_msg calls for this gap.
        assert get_msg_calls < 50


class TestNATSBackendListChannels:
    """Tests for list_channels operation."""

    def test_list_channels_empty(self, backend: NATSBackend):
        channels = backend.list_channels()
        assert channels == []

    def test_list_channels_multiple(self, backend: NATSBackend):
        backend.store(_make_msg(channel="alpha"))
        backend.store(_make_msg(channel="beta"))
        backend.store(_make_msg(channel="gamma"))
        channels = backend.list_channels()
        assert channels == ["alpha", "beta", "gamma"]


class TestNATSBackendQueryAll:
    """Tests for search with filters."""

    def test_search_filter_by_sender(self, backend: NATSBackend):
        backend.store(_make_msg(sender="alice", msg_id="m1"))
        backend.store(_make_msg(sender="bob", msg_id="m2"))
        backend.store(_make_msg(sender="alice", msg_id="m3"))

        results = backend.search(sender="alice")
        assert len(results) == 2
        assert all(m.sender == "alice" for m in results)

    def test_search_filter_by_msg_type(self, backend: NATSBackend):
        backend.store(_make_msg(msg_type="text", msg_id="m1"))
        backend.store(_make_msg(msg_type="notification", msg_id="m2"))

        results = backend.search(msg_type="notification")
        assert len(results) == 1
        assert results[0].msg_type == "notification"

    def test_search_filter_by_channel(self, backend: NATSBackend):
        backend.store(_make_msg(channel="ch1", msg_id="m1"))
        backend.store(_make_msg(channel="ch2", msg_id="m2"))

        results = backend.search(channel="ch1")
        assert len(results) == 1
        assert results[0].channel == "ch1"


class TestNATSBackendCountMessages:
    """Tests for message_count."""

    def test_count_all(self, backend: NATSBackend):
        backend.store(_make_msg(channel="c1", msg_id="m1"))
        backend.store(_make_msg(channel="c2", msg_id="m2"))
        backend.store(_make_msg(channel="c1", msg_id="m3"))
        assert backend.message_count() == 3

    def test_count_by_channel(self, backend: NATSBackend):
        backend.store(_make_msg(channel="c1", msg_id="m1"))
        backend.store(_make_msg(channel="c2", msg_id="m2"))
        backend.store(_make_msg(channel="c1", msg_id="m3"))
        assert backend.message_count(channel="c1") == 2
        assert backend.message_count(channel="c2") == 1


class TestNATSBackendInfo:
    """Tests for info."""

    def test_backend_info_connected(self, backend: NATSBackend):
        info = backend.info()
        assert info["type"] == "nats"
        assert info["connected"] is True
        assert info["stream"] == backend._stream_name

    def test_backend_info_disconnected(self):
        b = _make_backend("_disconnected")
        info = b.info()
        assert info["type"] == "nats"
        assert info["connected"] is False


class TestNATSBackendRepr:
    """Tests for repr."""

    def test_repr(self, backend: NATSBackend):
        r = repr(backend)
        assert "NATSBackend" in r
        assert NATS_URL in r


class TestNATSBackendUnicode:
    """Tests for unicode/special character handling."""

    def test_unicode_payload(self, backend: NATSBackend):
        msg = _make_msg(payload="你好世界 🌍 こんにちは")
        backend.store(msg)
        results = backend.query("test-channel")
        assert len(results) == 1
        assert results[0].payload == "你好世界 🌍 こんにちは"

    def test_unicode_channel_name(self, backend: NATSBackend):
        msg = _make_msg(channel="频道-test")
        backend.store(msg)
        results = backend.query("频道-test")
        assert len(results) == 1

    def test_json_payload(self, backend: NATSBackend):
        payload = '{"nested": {"key": "value"}, "list": [1, 2, 3]}'
        msg = _make_msg(payload=payload)
        backend.store(msg)
        results = backend.query("test-channel")
        assert results[0].payload == payload


class TestNATSBackendChannelEncoding:
    """Tests for lossless channel name encoding."""

    def test_underscore_channel_roundtrip(self, backend: NATSBackend):
        """Underscore channels must not be mangled."""
        msg = _make_msg(channel="dev_mansio")
        backend.store(msg)
        results = backend.query("dev_mansio")
        assert len(results) == 1
        assert results[0].channel == "dev_mansio"

    def test_dotted_channel_roundtrip(self, backend: NATSBackend):
        """Dots must be encoded to avoid NATS subject hierarchy."""
        msg = _make_msg(channel="config.v2.beta")
        backend.store(msg)
        results = backend.query("config.v2.beta")
        assert len(results) == 1
        assert results[0].channel == "config.v2.beta"

    def test_space_channel_roundtrip(self, backend: NATSBackend):
        msg = _make_msg(channel="my channel")
        backend.store(msg)
        results = backend.query("my channel")
        assert len(results) == 1
        assert results[0].channel == "my channel"

    def test_dm_colon_channel_roundtrip(self, backend: NATSBackend):
        msg = _make_msg(channel="dm:alice:bob")
        backend.store(msg)
        results = backend.query("dm:alice:bob")
        assert len(results) == 1
        assert results[0].channel == "dm:alice:bob"


class TestNATSBackendQueue:
    """Queue operations via JetStream KV."""

    def test_store_queue_and_claim(self, backend: NATSBackend):
        msg = _make_msg(channel="tasks", msg_id="q1")
        backend.store_queue(msg)
        result = backend.queue_claim("tasks", "worker-1")
        assert result is not None
        assert result.message.id == "q1"
        assert result.status == "claimed"
        assert result.claimed_by == "worker-1"
        assert result.claimed_at is not None
        assert result.lease_until is not None

    def test_claim_empty_channel(self, backend: NATSBackend):
        assert backend.queue_claim("empty", "worker-1") is None

    def test_claim_fifo_order(self, backend: NATSBackend):
        for i in range(3):
            backend.store_queue(_make_msg(channel="q", msg_id=f"q{i:04d}"))
        r1 = backend.queue_claim("q", "w1")
        r2 = backend.queue_claim("q", "w2")
        assert r1 is not None and r2 is not None
        assert r1.message.id == "q0000"
        assert r2.message.id == "q0001"

    def test_ack_success(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="a1"))
        claimed = backend.queue_claim("tasks", "worker-1")
        assert claimed is not None
        acked = backend.queue_ack("a1", "worker-1")
        assert acked is not None
        assert acked.status == "completed"
        assert acked.lease_until is None

    def test_ack_wrong_agent(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="a2"))
        backend.queue_claim("tasks", "worker-1")
        assert backend.queue_ack("a2", "wrong-worker") is None

    def test_ack_unclaimed(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="a3"))
        assert backend.queue_ack("a3", "worker-1") is None

    def test_ack_nonexistent(self, backend: NATSBackend):
        assert backend.queue_ack("nonexistent", "worker-1") is None

    def test_double_ack(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="a4"))
        backend.queue_claim("tasks", "worker-1")
        backend.queue_ack("a4", "worker-1")
        assert backend.queue_ack("a4", "worker-1") is None

    def test_queue_status(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="s1"))
        status = backend.queue_status("s1")
        assert status is not None
        assert status["status"] == "unclaimed"
        assert set(status.keys()) == {
            "status",
            "claimed_by",
            "claimed_at",
            "lease_until",
            "acked_at",
        }

        backend.queue_claim("tasks", "worker-1")
        status = backend.queue_status("s1")
        assert status is not None
        assert status["status"] == "claimed"
        assert status["claimed_by"] == "worker-1"

    def test_assignee_claim_skips_a_kv_row_whose_stream_message_is_gone(self, backend: NATSBackend):
        def _task(msg_id: str, assignee: str) -> Message:
            return _make_msg(
                channel="tasks",
                msg_id=msg_id,
                msg_type="task",
                metadata={
                    "kind": "task",
                    "project": "mansio",
                    "task": msg_id,
                    "assignee": assignee,
                    "schema_version": 1,
                },
            )

        backend.store_queue(_task("stale", "b"))
        backend.store_queue(_task("live", "b"))

        async def _drop_stream_message() -> None:
            assert backend._kv is not None and backend._js is not None
            entry = await backend._kv.get("stale")
            seq = json.loads(entry.value)["seq"]
            await backend._js.delete_msg(backend._stream_name, seq)

        backend._run_async(_drop_stream_message())

        result = backend.queue_claim("tasks", "b", assignee="b")

        assert result is not None
        assert result.message.id == "live"

    def test_claim_by_id_and_assignee_selectors(self, backend: NATSBackend):
        for msg_id, who in (("n1", "a"), ("n2", "b")):
            backend.store_queue(
                _make_msg(
                    channel="tasks",
                    msg_id=msg_id,
                    msg_type="task",
                    metadata={
                        "kind": "task",
                        "project": "mansio",
                        "task": msg_id,
                        "assignee": who,
                        "schema_version": 1,
                    },
                )
            )
        assert backend.queue_claim("tasks", "b", assignee="c") is None
        assert backend.queue_claim("other", "b", message_id="n2") is None
        by_assignee = backend.queue_claim("tasks", "b", assignee="b")
        assert by_assignee is not None and by_assignee.message.id == "n2"
        by_id = backend.queue_claim("tasks", "a", message_id="n1")
        assert by_id is not None and by_id.message.id == "n1"
        acked = backend.queue_ack("n1", "a")
        assert acked is not None and acked.acked_at is not None
        status = backend.queue_status("n1")
        assert status is not None
        assert status["acked_at"] == acked.acked_at

    def test_owner_restricts_claims_to_unassigned_or_self_assigned(self, backend: NATSBackend):
        def _store(msg_id: str, assignee: str | None) -> None:
            metadata = (
                {
                    "kind": "task",
                    "project": "mansio",
                    "task": msg_id,
                    "assignee": assignee,
                    "schema_version": 1,
                }
                if assignee
                else None
            )
            backend.store_queue(
                _make_msg(channel="tasks", msg_id=msg_id, msg_type="task", metadata=metadata)
            )

        _store("o-a", "a")
        _store("o-free", None)
        _store("o-b", "b")

        assert backend.queue_claim("tasks", "b", message_id="o-a", owner="b") is None
        first = backend.queue_claim("tasks", "b", owner="b")
        assert first is not None and first.message.id == "o-free"
        second = backend.queue_claim("tasks", "b", owner="b")
        assert second is not None and second.message.id == "o-b"
        assert backend.queue_claim("tasks", "b", owner="b") is None
        still = backend.queue_status("o-a")
        assert still is not None and still["status"] == "unclaimed"
        # No owner (privileged) is unrestricted.
        dispatched = backend.queue_claim("tasks", "dispatcher", message_id="o-a")
        assert dispatched is not None and dispatched.message.id == "o-a"

    def test_queue_status_nonexistent(self, backend: NATSBackend):
        assert backend.queue_status("nonexistent") is None

    def test_queue_status_regular_msg(self, backend: NATSBackend):
        backend.store(_make_msg(msg_id="regular"))
        assert backend.queue_status("regular") is None

    def test_queue_stats(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="st1"))
        backend.store_queue(_make_msg(channel="tasks", msg_id="st2"))
        backend.store_queue(_make_msg(channel="tasks", msg_id="st3"))
        backend.queue_claim("tasks", "w1")
        backend.queue_claim("tasks", "w2")
        backend.queue_ack("st1", "w1")

        stats = backend.queue_stats("tasks")
        assert stats["unclaimed"] == 1
        assert stats["claimed"] == 1
        assert stats["completed"] == 1

    def test_queue_stats_global(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="ch1", msg_id="g1"))
        backend.store_queue(_make_msg(channel="ch2", msg_id="g2"))
        stats = backend.queue_stats()
        assert stats["unclaimed"] == 2

    def test_claim_all_returns_none(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="c1"))
        backend.queue_claim("tasks", "w1")
        assert backend.queue_claim("tasks", "w2") is None

    def test_expired_lease_reclaimable(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="el1"))
        backend.queue_claim("tasks", "w1", lease_seconds=0)
        reclaimed = backend.queue_claim("tasks", "w2")
        assert reclaimed is not None
        assert reclaimed.message.id == "el1"
        assert reclaimed.claimed_by == "w2"

    def test_retire_completed(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="r1"))
        backend.store_queue(_make_msg(channel="tasks", msg_id="r2"))
        backend.queue_claim("tasks", "w1")
        backend.queue_claim("tasks", "w2")
        backend.queue_ack("r1", "w1")
        backend.queue_ack("r2", "w2")

        retired = backend.queue_retire(max_age_seconds=0)
        assert retired == 2
        assert backend.queue_status("r1") is None
        assert backend.queue_status("r2") is None
        assert backend.queue_stats()["completed"] == 0

    def test_retire_doesnt_touch_unclaimed(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="u1"))
        retired = backend.queue_retire(max_age_seconds=0)
        assert retired == 0
        assert backend.queue_status("u1") is not None

    def test_query_returns_queue_messages(self, backend: NATSBackend):
        backend.store_queue(_make_msg(channel="tasks", msg_id="qr1"))
        results = backend.query("tasks")
        assert len(results) == 1
        assert results[0].id == "qr1"

    def test_claim_atomic_two_threads(self, backend: NATSBackend):
        import threading

        for i in range(5):
            backend.store_queue(_make_msg(channel="work", msg_id=f"at{i:04d}"))

        claimed: list = []
        lock = threading.Lock()

        def worker():
            while True:
                r = backend.queue_claim("work", f"w-{threading.current_thread().name}")
                if r is None:
                    break
                with lock:
                    claimed.append(r.message.id)

        threads = [threading.Thread(target=worker, name=f"t{i}") for i in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert len(claimed) == 5
        assert len(set(claimed)) == 5


class TestNATSBackendPresence:
    """Tests for presence (heartbeat / roster)."""

    def test_heartbeat_records_agent(self, backend: NATSBackend):
        backend.heartbeat("agent-a")
        agents = backend.users()
        assert len(agents) == 1
        assert agents[0].user_id == "agent-a"
        assert agents[0].status == "online"

    def test_heartbeat_with_metadata(self, backend: NATSBackend):
        backend.heartbeat("agent-a", metadata={"name": "Alice"})
        result = backend.user_status("agent-a")
        assert result is not None
        assert result.metadata == {"name": "Alice"}

    def test_agent_unknown(self, backend: NATSBackend):
        assert backend.user_status("nonexistent") is None

    def test_agent_offline_by_timeout(self, backend: NATSBackend):
        backend.heartbeat("agent-a")
        result = backend.user_status("agent-a", timeout_seconds=0)
        assert result is not None
        assert result.status == "offline"

    def test_agents_sorted(self, backend: NATSBackend):
        backend.heartbeat("charlie")
        backend.heartbeat("alice")
        backend.heartbeat("bob")
        agents = backend.users()
        assert [a.user_id for a in agents] == ["alice", "bob", "charlie"]


class TestNATSBackendGetStats:
    """Tests for stats."""

    def test_stats_empty_stream(self, backend: NATSBackend):
        stats = backend.stats()
        assert stats["total_messages"] == 0
        assert stats["total_senders"] == 0
        assert stats["channel_breakdown"] == []
        assert stats["msg_type_distribution"] == []

    def test_stats_with_messages(self, backend: NATSBackend):
        backend.store(_make_msg(channel="ch1", sender="alice", msg_type="chat", msg_id="s1"))
        backend.store(_make_msg(channel="ch1", sender="bob", msg_type="chat", msg_id="s2"))
        backend.store(_make_msg(channel="ch2", sender="alice", msg_type="note", msg_id="s3"))

        stats = backend.stats()
        assert stats["total_messages"] == 3
        assert stats["total_senders"] == 2
        assert len(stats["channel_breakdown"]) == 2

        # ch1 has 2 msgs, ch2 has 1 — ch1 should be first (sorted by count desc)
        assert stats["channel_breakdown"][0]["channel"] == "ch1"
        assert stats["channel_breakdown"][0]["message_count"] == 2
        assert stats["channel_breakdown"][0]["sender_count"] == 2
        assert stats["channel_breakdown"][1]["channel"] == "ch2"
        assert stats["channel_breakdown"][1]["message_count"] == 1

        # msg_type_distribution
        type_map = {d["msg_type"]: d["count"] for d in stats["msg_type_distribution"]}
        assert type_map["chat"] == 2
        assert type_map["note"] == 1


class TestNATSBackendQueryRecentTimestamps:
    """Tests for recent_timestamps."""

    def test_recent_timestamps_returns_current(self, backend: NATSBackend):
        """Messages stored just now should appear in a 60s window."""
        backend.store(_make_msg(msg_id="rt1"))
        backend.store(_make_msg(msg_id="rt2"))
        time.sleep(0.3)  # allow NATS to persist

        timestamps = backend.recent_timestamps(seconds=60)
        assert len(timestamps) == 2
        # Timestamps should be sorted ascending
        assert timestamps == sorted(timestamps)

    def test_recent_timestamps_empty(self, backend: NATSBackend):
        """Empty stream returns no timestamps."""
        timestamps = backend.recent_timestamps(seconds=60)
        assert timestamps == []


class TestNATSCrossServerDelivery:
    """Live delivery of messages published by another process on the cluster."""

    @pytest.fixture
    def peer(self, backend: NATSBackend):
        """A second backend on the same stream, standing in for another server."""
        b = _make_backend()
        b.connect()
        yield b
        b.close()

    @staticmethod
    def _wait_for(received: list, count: int, timeout: float = 5.0) -> None:
        """Block until *received* holds *count* items, or the timeout expires."""
        deadline = time.monotonic() + timeout
        while len(received) < count and time.monotonic() < deadline:
            time.sleep(0.05)

    def test_bus_subscriber_sees_other_process_publish(
        self, backend: NATSBackend, peer: NATSBackend
    ):
        """A subscriber on one bus receives messages published through another."""
        from mansio.bus import Bus

        bus_a = Bus(backend=backend)
        bus_b = Bus(backend=peer)
        received: list[Message] = []
        bus_a.subscribe("cross-1", received.append)

        bus_b.publish("cross-1", "agent-beta", "text", "from the other server")

        self._wait_for(received, 1)
        assert [(m.sender, m.payload) for m in received] == [
            ("agent-beta", "from the other server")
        ]

    def test_local_publish_delivered_exactly_once(self, backend: NATSBackend, peer: NATSBackend):
        """The publishing bus delivers its own message once, not twice."""
        from mansio.bus import Bus

        bus_a = Bus(backend=backend)
        Bus(backend=peer)  # a peer watcher must not affect local dispatch
        received: list[Message] = []
        bus_a.subscribe("cross-2", received.append)

        bus_a.publish("cross-2", "agent-alpha", "text", "local")

        # Give any duplicate echo time to arrive before asserting.
        time.sleep(1.5)
        assert [m.payload for m in received] == ["local"]

    def test_subscribe_does_not_replay_history(self, backend: NATSBackend, peer: NATSBackend):
        """A new subscription starts at the live edge, not at stored history."""
        from mansio.bus import Bus

        bus_a = Bus(backend=backend)
        bus_b = Bus(backend=peer)
        bus_b.publish("cross-3", "agent-beta", "text", "before subscribe")
        time.sleep(0.3)

        received: list[Message] = []
        bus_a.subscribe("cross-3", received.append)
        bus_b.publish("cross-3", "agent-beta", "text", "after subscribe")

        self._wait_for(received, 1)
        time.sleep(0.5)
        assert [m.payload for m in received] == ["after subscribe"]

    def test_unsubscribe_stops_cross_server_delivery(self, backend: NATSBackend, peer: NATSBackend):
        """unsubscribe() releases the backend watch."""
        from mansio.bus import Bus

        bus_a = Bus(backend=backend)
        bus_b = Bus(backend=peer)
        received: list[Message] = []
        sub_id = bus_a.subscribe("cross-4", received.append)

        bus_b.publish("cross-4", "agent-beta", "text", "first")
        self._wait_for(received, 1)

        bus_a.unsubscribe(sub_id)
        assert backend._watchers == {}

        bus_b.publish("cross-4", "agent-beta", "text", "second")
        time.sleep(1.0)
        assert [m.payload for m in received] == ["first"]

    def test_close_releases_watches(self, backend: NATSBackend):
        """close() cancels outstanding watches."""
        watch_id = backend.watch("cross-5", lambda msg: None)
        assert watch_id in backend._watchers
        backend.close()
        assert backend._watchers == {}


class TestNATSBackendTagFilters:
    """Metadata tag filters are applied client-side after JetStream fetch."""

    def test_query_tag_filters(self, backend: NATSBackend):
        backend.store(
            _make_msg(
                channel="tag-nats",
                payload="tagged",
                metadata={
                    "kind": "task",
                    "project": "mansio",
                    "task": "01a2",
                    "assignee": "alice",
                    "reviewer": "bob",
                    "schema_version": 1,
                },
            )
        )
        backend.store(
            _make_msg(
                channel="tag-nats",
                payload="other",
                metadata={"kind": "status", "project": "other", "task": "01a3"},
            )
        )
        backend.store(_make_msg(channel="tag-nats", payload="untagged"))

        assert [m.payload for m in backend.query("tag-nats", kind="task", project="mansio")] == [
            "tagged"
        ]
        assert [m.payload for m in backend.query("tag-nats", schema_version=1)] == ["tagged"]
        assert [m.payload for m in backend.query("tag-nats", assignee="alice")] == ["tagged"]
        assert backend.query("tag-nats", project="missing") == []
        assert backend.query("tag-nats", kind="task", msg_type="status") == []
