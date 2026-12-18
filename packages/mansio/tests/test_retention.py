"""Per-stream retention and TTL semantics (Memory and SQLite)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest
from mansio.admin.view import AdminView
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.backends.sqlite import SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext
from mansio.operations.channels import create_channel, list_channels
from mansio.operations.namespaces import create_namespace
from mansio.principal import Principal
from mansio_core.contracts import (
    ChannelCreateRequest,
    ContractError,
    NamespaceCreateRequest,
    parse_channel_create,
    parse_namespace_create,
)
from mansio_core.types import (
    MAX_RETENTION_TTL_SECONDS,
    ChannelMeta,
    Message,
    RetentionPolicy,
    message_size_bytes,
)

ALICE = "alice"


@pytest.fixture(params=("memory", "sqlite"))
def bus(request, tmp_path) -> Iterator[Bus]:
    backend = (
        MemoryBackend()
        if request.param == "memory"
        else SQLiteBackend(str(tmp_path / "retention.db"))
    )
    resolved = Bus(backend=backend)
    try:
        yield resolved
    finally:
        resolved.close()


def _publish(bus: Bus, channel: str, payload: str, sender: str = "alice", *, queue: bool = False):
    return bus.publish(channel, sender, "text", payload, queue=queue)


class TestRetentionEnforcement:
    def test_max_messages_drops_oldest_on_publish(self, bus: Bus) -> None:
        bus.create_channel("log-ch", ALICE, retention=RetentionPolicy(max_messages=3))
        for i in range(5):
            _publish(bus, "log-ch", f"m{i}")

        assert [m.payload for m in bus.query("log-ch", limit=100)] == ["m2", "m3", "m4"]
        assert bus.message_count("log-ch") == 3

    def test_max_bytes_uses_canonical_wire_size(self, bus: Bus) -> None:
        payloads = ["a" * 100, "b" * 100, "c" * 100]
        bus.create_channel("bytes-ch", ALICE)
        for payload in payloads:
            _publish(bus, "bytes-ch", payload)
        sizes = [message_size_bytes(m) for m in bus.query("bytes-ch", limit=100)]
        limit = sizes[1] + sizes[2]

        assert bus.backend.apply_retention("bytes-ch", max_bytes=limit) == 1
        kept = bus.query("bytes-ch", limit=100)
        assert len(kept) == 2
        assert sum(message_size_bytes(m) for m in kept) <= limit
        assert [m.payload for m in kept] == payloads[1:]

    def test_max_bytes_applies_automatically_on_publish(self, bus: Bus) -> None:
        bus.create_channel("tiny-log", ALICE, retention=RetentionPolicy(max_bytes=1))
        _publish(bus, "tiny-log", "payload")
        assert bus.query("tiny-log", limit=100) == []

    def test_dropped_publish_does_not_notify_subscribers(self, bus: Bus) -> None:
        bus.create_channel("tiny-log", ALICE, retention=RetentionPolicy(max_bytes=1))
        seen: list[str] = []
        bus.subscribe("tiny-log", lambda message: seen.append(message.payload))

        _publish(bus, "tiny-log", "too-big")
        assert seen == []

    def test_retained_publish_still_notifies_subscribers(self, bus: Bus) -> None:
        bus.create_channel("kept-log", ALICE, retention=RetentionPolicy(max_messages=2))
        seen: list[str] = []
        bus.subscribe("kept-log", lambda message: seen.append(message.payload))

        for i in range(3):
            _publish(bus, "kept-log", f"m{i}")
        assert seen == ["m0", "m1", "m2"]
        assert [m.payload for m in bus.query("kept-log", limit=100)] == ["m1", "m2"]

    def test_compaction_keeps_latest_per_sender(self, bus: Bus) -> None:
        bus.create_channel(
            "compact-ch",
            ALICE,
            retention=RetentionPolicy(compaction="keep_latest_per_sender"),
        )
        for sender, payload in (("a", "a1"), ("b", "b1"), ("a", "a2"), ("b", "b2")):
            _publish(bus, "compact-ch", payload, sender=sender)

        assert [m.payload for m in bus.query("compact-ch", limit=100)] == ["a2", "b2"]

    def test_max_messages_and_bytes_combine_with_compaction(self, bus: Bus) -> None:
        budget = message_size_bytes(
            Message(
                id="x",
                channel="ch",
                sender="a",
                msg_type="text",
                payload="p" * 10,
                timestamp="2026-01-01T00:00:00Z",
            )
        )
        bus.create_channel(
            "both",
            ALICE,
            retention=RetentionPolicy(
                max_messages=3,
                max_bytes=budget * 2,
                compaction="keep_latest_per_sender",
            ),
        )
        for sender, payload in (
            ("a", "p" * 10),
            ("a", "p" * 10),
            ("b", "p" * 10),
            ("c", "p" * 10),
        ):
            _publish(bus, "both", payload, sender=sender)
        kept = bus.query("both", limit=100)
        assert len(kept) <= 2
        assert sum(message_size_bytes(m) for m in kept) <= budget * 2


class TestQueueClaimSafety:
    def test_count_retention_never_drops_unacked_claims(self, bus: Bus) -> None:
        bus.create_channel(
            "jobs", ALICE, stream_type="queue", retention=RetentionPolicy(max_messages=2)
        )
        _publish(bus, "jobs", "q1", queue=True)
        first = bus.queue_claim("jobs", "worker-a")
        assert first is not None
        _publish(bus, "jobs", "q2", queue=True)
        second = bus.queue_claim("jobs", "worker-b")
        assert second is not None
        _publish(bus, "jobs", "q3", queue=True)
        _publish(bus, "jobs", "q4", queue=True)

        assert [m.payload for m in bus.query("jobs", limit=100)] == ["q1", "q2"]
        assert bus.queue_ack(first.message.id, "worker-a") is not None
        _publish(bus, "jobs", "q5", queue=True)
        # q1 is now unprotected (oldest), so retention drops it and keeps q2+q5.
        assert [m.payload for m in bus.query("jobs", limit=100)] == ["q2", "q5"]

    def test_byte_retention_never_drops_unacked_claim(self, bus: Bus) -> None:
        bus.create_channel(
            "tiny-jobs",
            ALICE,
            stream_type="queue",
            retention=RetentionPolicy(max_bytes=1),
        )
        # Store directly so the oversized job exists before its lease claim;
        # Bus.publish would apply max_bytes first and drop the unclaimed row.
        msg = Message(
            id="claimed-1",
            channel="tiny-jobs",
            sender=ALICE,
            msg_type="text",
            payload="claimed",
            timestamp="2026-01-01T00:00:00+00:00",
        )
        bus.backend.store_queue(msg)
        claim = bus.queue_claim("tiny-jobs", "worker")
        assert claim is not None
        _publish(bus, "tiny-jobs", "later", queue=True)

        # The claim is protected even though it alone exceeds max_bytes.
        assert [m.payload for m in bus.query("tiny-jobs", limit=100)] == ["claimed"]
        assert bus.queue_ack(claim.message.id, "worker") is not None
        bus.apply_retention("tiny-jobs")
        assert bus.query("tiny-jobs", limit=100) == []

    def test_compaction_does_not_remove_a_claimed_same_sender_older_item(self, bus: Bus) -> None:
        bus.create_channel(
            "sender-jobs",
            ALICE,
            stream_type="queue",
            retention=RetentionPolicy(compaction="keep_latest_per_sender"),
        )
        _publish(bus, "sender-jobs", "first", queue=True)
        claim = bus.queue_claim("sender-jobs", "worker")
        assert claim is not None
        _publish(bus, "sender-jobs", "second", queue=True)

        payloads = {m.payload for m in bus.query("sender-jobs", limit=100)}
        assert {"first", "second"} <= payloads


class TestStreamTTL:
    def test_expired_stream_is_reaped_lazily_and_subscriptions_removed(self, bus: Bus) -> None:
        backend = bus.backend
        backend.create_channel(
            ChannelMeta(
                name="temp",
                owner=ALICE,
                visibility="public",
                created_at="2000-01-01T00:00:00+00:00",
                type="log",
                retention=RetentionPolicy(ttl_seconds=60),
            )
        )
        _publish(bus, "temp", "old")
        bus.create_or_get_subscription(ALICE, "", "temp", "pull", None)

        assert bus.query("temp", limit=100) == []
        assert bus.get_channel_meta("temp") is None
        assert bus.list_subscriptions(ALICE) == []

    def test_stored_extreme_ttl_does_not_overflow_read_or_reap(self, bus: Bus) -> None:
        policy = RetentionPolicy(ttl_seconds=60)
        # Simulate metadata stored before the TTL bound existed.
        object.__setattr__(policy, "ttl_seconds", 10**100)
        bus.backend.create_channel(
            ChannelMeta(
                name="extreme-ttl",
                owner=ALICE,
                visibility="public",
                created_at="2000-01-01T00:00:00+00:00",
                type="log",
                retention=policy,
            )
        )
        _publish(bus, "extreme-ttl", "still-here")

        assert bus.get_channel_meta("extreme-ttl") is not None
        assert any(meta.name == "extreme-ttl" for meta in bus.list_channels_meta())
        assert bus.reap_expired_channels() == []
        assert [m.payload for m in bus.query("extreme-ttl", limit=100)] == ["still-here"]

    def test_unexpired_stream_keeps_messages(self, bus: Bus) -> None:
        bus.create_channel("live", ALICE, retention=RetentionPolicy(ttl_seconds=3600))
        _publish(bus, "live", "hello")
        assert [m.payload for m in bus.query("live", limit=100)] == ["hello"]
        assert bus.get_channel_meta("live") is not None

    def test_expired_queue_stream_defers_until_claim_is_acked(self, bus: Bus) -> None:
        bus.create_channel(
            "queue-ttl",
            ALICE,
            stream_type="queue",
            retention=RetentionPolicy(ttl_seconds=10),
        )
        _publish(bus, "queue-ttl", "job", queue=True)
        claim = bus.queue_claim("queue-ttl", "worker")
        assert claim is not None
        future = datetime.now(timezone.utc) + timedelta(hours=1)

        assert bus.reap_expired_channels(now=future) == []
        assert bus.get_channel_meta("queue-ttl") is not None
        assert bus.queue_ack(claim.message.id, "worker") is not None

        assert bus.reap_expired_channels(now=future) == ["queue-ttl"]
        assert bus.get_channel_meta("queue-ttl") is None
        assert bus.query("queue-ttl", limit=100) == []

    def test_reap_expired_channels_accepts_iso_now(self, bus: Bus) -> None:
        backend = bus.backend
        backend.create_channel(
            ChannelMeta(
                name="iso-temp",
                owner=ALICE,
                visibility="public",
                created_at="2000-01-01T00:00:00+00:00",
                type="log",
                retention=RetentionPolicy(ttl_seconds=60),
            )
        )
        assert bus.reap_expired_channels(now="2000-01-01T00:02:00Z") == ["iso-temp"]


class TestNamespaceInheritance:
    def _ctx(self, bus: Bus) -> OperationContext:
        return OperationContext(
            bus=bus,
            authz=ChannelAuthorizer(bus),
            token_store=None,
            allow_unauthenticated=False,
        )

    def test_template_defaults_are_inherited_and_streams_can_override(self, bus: Bus) -> None:
        ctx = self._ctx(bus)
        principal = Principal.user(ALICE)
        namespace = create_namespace(
            ctx,
            principal,
            NamespaceCreateRequest(
                template="project",
                name="team",
                retention=RetentionPolicy(max_messages=5, ttl_seconds=300),
            ),
        ).namespace
        assert namespace.retention == RetentionPolicy(max_messages=5, ttl_seconds=300)
        provisioned = [
            meta for meta in bus.list_channels_meta() if meta.namespace == "project:team"
        ]
        assert provisioned
        assert all(meta.retention == namespace.retention for meta in provisioned)

        inherited = create_channel(
            ctx, principal, ChannelCreateRequest(name="project:team/inherited", type="log")
        )
        assert inherited.retention == namespace.retention

        overridden = create_channel(
            ctx,
            principal,
            ChannelCreateRequest(
                name="project:team/overridden",
                type="log",
                retention=RetentionPolicy(max_messages=2, compaction="keep_latest_per_sender"),
            ),
        )
        assert overridden.retention == RetentionPolicy(
            max_messages=2, compaction="keep_latest_per_sender"
        )

        unlimited = create_channel(
            ctx,
            principal,
            ChannelCreateRequest(
                name="project:team/unlimited", type="log", retention=RetentionPolicy()
            ),
        )
        assert unlimited.retention == RetentionPolicy()

    def test_structural_channel_can_declare_retention(self, bus: Bus) -> None:
        meta = bus.create_channel(
            "broadcast:ops",
            ALICE,
            retention=RetentionPolicy(max_messages=2),
        )
        assert meta.retention == RetentionPolicy(max_messages=2)


class TestRetentionAPI:
    def test_parse_channel_create_accepts_retention(self) -> None:
        request = parse_channel_create(
            {
                "name": "project:team/log",
                "type": "log",
                "retention": {
                    "max_messages": 10,
                    "max_bytes": 4096,
                    "compaction": "keep_latest_per_sender",
                    "ttl_seconds": 60,
                },
            }
        )
        assert request.retention == RetentionPolicy(
            max_messages=10,
            max_bytes=4096,
            compaction="keep_latest_per_sender",
            ttl_seconds=60,
        )
        assert parse_channel_create({"name": "ch", "type": "log"}).retention is None
        assert (
            parse_channel_create({"name": "ch", "type": "log", "retention": {}}).retention
            == RetentionPolicy()
        )

    @pytest.mark.parametrize(
        "retention",
        [
            "bad",
            {"max_messages": 0},
            {"max_messages": True},
            {"max_bytes": -5},
            {"ttl_seconds": 1.5},
            {"ttl_seconds": MAX_RETENTION_TTL_SECONDS + 1},
            {"ttl_seconds": 10**100},
            {"compaction": "drop_all"},
            {"unknown": 1},
        ],
    )
    def test_parse_channel_create_rejects_invalid_retention(self, retention: object) -> None:
        with pytest.raises(ContractError):
            parse_channel_create({"name": "ch", "type": "log", "retention": retention})

    def test_parse_channel_create_bounds_ttl_field(self) -> None:
        assert (
            parse_channel_create(
                {
                    "name": "ch",
                    "type": "log",
                    "retention": {"ttl_seconds": MAX_RETENTION_TTL_SECONDS},
                }
            ).retention.ttl_seconds
            == MAX_RETENTION_TTL_SECONDS
        )
        with pytest.raises(ContractError) as exc:
            parse_channel_create(
                {
                    "name": "ch",
                    "type": "log",
                    "retention": {"ttl_seconds": MAX_RETENTION_TTL_SECONDS + 1},
                }
            )
        assert exc.value.field == "retention.ttl_seconds"

    def test_parse_namespace_create_bounds_ttl(self) -> None:
        with pytest.raises(ContractError) as exc:
            parse_namespace_create(
                {
                    "template": "project",
                    "name": "team",
                    "retention": {"ttl_seconds": 10**100},
                }
            )
        assert exc.value.field == "retention.ttl_seconds"

    def test_parse_namespace_create_accepts_retention(self) -> None:
        request = parse_namespace_create(
            {
                "template": "project",
                "name": "team",
                "retention": {"max_messages": 5, "ttl_seconds": 30},
            }
        )
        assert request.retention == RetentionPolicy(max_messages=5, ttl_seconds=30)

    def test_http_channel_create_rejects_oversized_ttl(self, server_url) -> None:
        body = json.dumps(
            {
                "name": "project:team/ops",
                "type": "log",
                "owner": ALICE,
                "retention": {"ttl_seconds": 10**100},
            }
        ).encode()
        request = urllib.request.Request(
            server_url + "/v1/channels",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(request, timeout=5)
        assert exc.value.code == 400
        payload = json.loads(exc.value.read().decode())
        assert "ttl_seconds" in payload["message"]

    def test_channel_list_detail_and_admin_expose_retention(self) -> None:
        bus = Bus(backend=MemoryBackend())
        try:
            policy = RetentionPolicy(
                max_messages=4,
                max_bytes=2048,
                compaction="keep_latest_per_sender",
                ttl_seconds=60,
            )
            bus.create_channel(
                "project:team/log",
                ALICE,
                namespace="project:team",
                retention=policy,
            )
            _publish(bus, "project:team/log", "hello")
            ctx = OperationContext(
                bus=bus,
                authz=ChannelAuthorizer(bus),
                token_store=None,
                allow_unauthenticated=False,
            )
            rows = list_channels(ctx, Principal.user(ALICE), detail=True)
            row = next(item for item in rows if item["name"] == "project:team/log")
            assert row["retention"] == policy.to_dict()

            view = AdminView(ctx, None)
            summaries = view.channels(Principal.admin()).to_dict()["channels"]
            summary = next(item for item in summaries if item["name"] == "project:team/log")
            assert summary["retention"] == policy.to_dict()

            detail = view.channel_detail(Principal.admin(), "project:team/log")
            assert detail is not None
            assert detail["retention"] == policy.to_dict()
        finally:
            bus.close()

    def test_admin_channel_rows_omit_unset_retention(self) -> None:
        bus = Bus(backend=MemoryBackend())
        try:
            bus.create_channel("plain", ALICE)
            _publish(bus, "plain", "hello")
            ctx = OperationContext(
                bus=bus,
                authz=ChannelAuthorizer(bus),
                token_store=None,
                allow_unauthenticated=False,
            )
            view = AdminView(ctx, None)
            summaries = view.channels(Principal.admin()).to_dict()["channels"]
            summary = next(item for item in summaries if item["name"] == "plain")
            assert "retention" not in summary

            detail = view.channel_detail(Principal.admin(), "plain")
            assert detail is not None
            assert "retention" not in detail
        finally:
            bus.close()
