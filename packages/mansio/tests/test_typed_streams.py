"""Typed streams: channel types, queue enforcement, and record access."""

from __future__ import annotations

import pytest
from mansio.admin.view import _stream_type_fields
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.backends.sqlite import SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations.queue import claim
from mansio.principal import Principal
from mansio_core.contracts import QueueClaimRequest
from mansio_core.types import ACLEntry, ChannelMeta

NOW = "2026-01-01T00:00:00+00:00"


@pytest.fixture(params=("memory", "sqlite"))
def backend(request, tmp_path):
    resolved = (
        MemoryBackend() if request.param == "memory" else SQLiteBackend(str(tmp_path / "typed.db"))
    )
    try:
        yield resolved
    finally:
        resolved.close()


def _ctx(bus: Bus) -> OperationContext:
    return OperationContext(
        bus=bus,
        authz=ChannelAuthorizer(bus),
        token_store=None,
        allow_unauthenticated=False,
    )


class TestChannelTypeCrud:
    def test_create_read_and_update_type(self, backend) -> None:
        backend.create_channel(
            ChannelMeta(
                name="jobs", owner="alice", visibility="public", created_at=NOW, type="queue"
            )
        )
        assert backend.get_channel("jobs").type == "queue"
        assert backend.update_channel("jobs", stream_type="record") is True
        assert backend.get_channel("jobs").type == "record"

    def test_invalid_type_is_rejected(self, backend) -> None:
        with pytest.raises(ValueError):
            backend.create_channel(
                ChannelMeta(
                    name="bad", owner="alice", visibility="public", created_at=NOW, type="x"
                )
            )
        backend.create_channel(
            ChannelMeta(name="good", owner="alice", visibility="public", created_at=NOW)
        )
        with pytest.raises(ValueError):
            backend.update_channel("good", stream_type="x")


class TestSugarChannelTypes:
    def test_dm_is_log_with_two_participants(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("dm:alice:bob", "alice", "text", "hi")
        meta = bus.get_channel_meta("dm:alice:bob")
        assert meta is not None
        assert meta.type == "log"
        assert {entry.user_id for entry in bus.get_acl("dm:alice:bob")} == {"alice", "bob"}

    def test_notebook_and_memory_are_record(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("notebook:alice", "alice", "text", "note")
        bus.publish("memory:alice", "alice", "text", "memory")
        assert bus.get_channel_meta("notebook:alice").type == "record"
        assert bus.get_channel_meta("memory:alice").type == "record"

    def test_broadcast_and_system_are_log(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("broadcast:news", "alice", "text", "news")
        bus.publish("_system:audit", "alice", "text", "audit")
        assert bus.get_channel_meta("broadcast:news").type == "log"
        assert bus.get_channel_meta("_system:audit").type == "log"


class TestChannelMetaPresets:
    @pytest.mark.parametrize(
        ("stream_type", "delivery", "access"),
        [("log", "replay", "policy"), ("record", "replay", "owner"), ("queue", "lease", "policy")],
    )
    def test_delivery_and_access(self, stream_type: str, delivery: str, access: str) -> None:
        meta = ChannelMeta(
            name="stream", owner="alice", visibility="public", created_at=NOW, type=stream_type
        )
        assert meta.delivery == delivery
        assert meta.access == access


class TestPublishQueueRules:
    def test_queue_publish_creates_a_queue_stream(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("jobs", "alice", "task", "work", queue=True)
        assert bus.get_channel_meta("jobs").type == "queue"
        assert bus.queue_claim("jobs", "bob") is not None

    def test_queue_publish_on_log_or_record_raises(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(
            ChannelMeta(name="log", owner="alice", visibility="public", created_at=NOW)
        )
        bus.create_channel(
            ChannelMeta(
                name="record", owner="alice", visibility="public", created_at=NOW, type="record"
            )
        )
        with pytest.raises(ValueError):
            bus.publish("log", "alice", "text", "x", queue=True)
        with pytest.raises(ValueError):
            bus.publish("record", "alice", "text", "x", queue=True)

    def test_queue_stream_forces_queue_semantics(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("jobs", "alice", "task", "work", queue=True)
        bus.publish("jobs", "alice", "task", "more")
        claimed = bus.queue_claim("jobs", "bob")
        assert claimed is not None
        assert claimed.message.payload == "work"

    def test_explicit_nonqueue_publish_on_queue_stream_raises(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("jobs", "alice", "task", "work", queue=True)
        with pytest.raises(ValueError):
            bus.publish("jobs", "alice", "task", "more", queue=False)


class TestQueueClaimTyping:
    def test_bus_refuses_to_claim_from_log_or_record(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(
            ChannelMeta(name="log", owner="alice", visibility="public", created_at=NOW)
        )
        bus.create_channel(
            ChannelMeta(
                name="record", owner="alice", visibility="public", created_at=NOW, type="record"
            )
        )
        with pytest.raises(ValueError):
            bus.queue_claim("log", "alice")
        with pytest.raises(ValueError):
            bus.queue_claim("record", "alice")

    def test_operations_maps_log_claim_to_bad_request(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(
            ChannelMeta(name="log", owner="alice", visibility="public", created_at=NOW)
        )
        with pytest.raises(OperationError) as exc:
            claim(_ctx(bus), Principal.user("bob"), QueueClaimRequest(channel="log"))
        assert exc.value.kind == "bad_request"


class TestRecordAccess:
    def test_record_is_owner_only_even_with_acl(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(
            ChannelMeta(
                name="record", owner="alice", visibility="public", created_at=NOW, type="record"
            )
        )
        bus.add_acl_entry(
            ACLEntry(
                channel="record",
                user_id="bob",
                permission="owner",
                granted_at=NOW,
            )
        )
        authz = ChannelAuthorizer(bus)
        assert authz.can_read("alice", "record") is True
        assert authz.can_read("bob", "record") is False
        assert authz.publish_denial("bob", "record") is not None
        assert authz.publish_denial("alice", "record") is None
        assert authz.can_list_channels("bob", ["record"]) == {"record": False}

    def test_log_uses_policy_and_allows_acl_sharing(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.create_channel(
            ChannelMeta(
                name="shared",
                owner="alice",
                visibility="private",
                created_at=NOW,
                type="log",
            )
        )
        bus.add_acl_entry(
            ACLEntry(
                channel="shared",
                user_id="bob",
                permission="member",
                granted_at=NOW,
            )
        )
        authz = ChannelAuthorizer(bus)
        assert authz.can_read("bob", "shared") is True
        assert authz.publish_denial("bob", "shared") is None
        assert authz.can_list_channels("bob", ["shared"]) == {"shared": True}


class TestAdminTypeFields:
    @pytest.mark.parametrize(
        ("stream_type", "delivery", "access"),
        [("log", "replay", "policy"), ("record", "replay", "owner"), ("queue", "lease", "policy")],
    )
    def test_fields(self, stream_type: str, delivery: str, access: str) -> None:
        assert _stream_type_fields(stream_type) == {
            "type": stream_type,
            "delivery": delivery,
            "access": access,
        }
