"""Typed streams: channel types, queue enforcement, and record access."""

from __future__ import annotations

import pytest
from conftest import create_project_namespace, create_self_namespace
from mansio.admin.view import _stream_type_fields
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.backends.sqlite import SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations.queue import claim
from mansio.principal import Principal
from mansio_core.contracts import QueueClaimRequest
from mansio_core.types import ACLEntry, ChannelMeta, Namespace

NOW = "2026-01-01T00:00:00+00:00"
NAMESPACE = "team"
LOG = "project:team/coordination"
QUEUE = "project:team/tasks"
RECORD = "self:alice/notebook"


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
    @staticmethod
    def _namespace(backend) -> None:
        backend.create_namespace(
            Namespace(
                name="project:team",
                template="project",
                owner="alice",
                account_id=None,
                created_at=NOW,
            )
        )

    def test_create_read_and_update_type(self, backend) -> None:
        self._namespace(backend)
        backend.create_channel(
            ChannelMeta(
                name="project:team/jobs",
                owner="alice",
                visibility="public",
                created_at=NOW,
                type="queue",
                namespace="project:team",
            )
        )
        meta = backend.get_channel("project:team/jobs")
        assert meta.type == "queue"
        assert meta.namespace == "project:team"
        assert meta.stream == "jobs"
        assert backend.update_channel("project:team/jobs", stream_type="record") is True
        assert backend.get_channel("project:team/jobs").type == "record"

    def test_invalid_type_is_rejected(self, backend) -> None:
        self._namespace(backend)
        with pytest.raises(ValueError):
            backend.create_channel(
                ChannelMeta(
                    name="project:team/bad",
                    owner="alice",
                    visibility="public",
                    created_at=NOW,
                    type="x",
                )
            )
        backend.create_channel(
            ChannelMeta(
                name="project:team/good",
                owner="alice",
                visibility="public",
                created_at=NOW,
                namespace="project:team",
            )
        )
        with pytest.raises(ValueError):
            backend.update_channel("project:team/good", stream_type="x")


class TestSugarChannelTypes:
    def test_dm_is_log_with_two_participants(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("dm:alice:bob", "alice", "text", "hi")
        meta = bus.get_channel_meta("dm:alice:bob")
        assert meta is not None
        assert meta.type == "log"
        assert meta.namespace is None
        assert {entry.user_id for entry in bus.get_acl("dm:alice:bob")} == {"alice", "bob"}

    def test_self_namespace_provisions_record_streams(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_self_namespace(bus, "alice")
        for channel in ("self:alice/notebook", "self:alice/memory"):
            meta = bus.get_channel_meta(channel)
            assert meta is not None
            assert meta.type == "record"
            assert meta.access == "owner"
            assert meta.namespace == "self:alice"

    def test_removed_notebook_and_memory_prefixes_are_not_auto_created(self) -> None:
        bus = Bus(backend=MemoryBackend())
        bus.publish("notebook:alice", "alice", "text", "note")
        bus.publish("memory:alice", "alice", "text", "memory")
        assert bus.get_channel_meta("notebook:alice") is None
        assert bus.get_channel_meta("memory:alice") is None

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
        create_project_namespace(bus, NAMESPACE, "alice")
        bus.publish(QUEUE, "alice", "task", "work", queue=True)
        assert bus.get_channel_meta(QUEUE).type == "queue"
        assert bus.queue_claim(QUEUE, "bob") is not None

    def test_queue_publish_on_log_or_record_raises(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        create_self_namespace(bus, "alice")
        with pytest.raises(ValueError):
            bus.publish(LOG, "alice", "text", "x", queue=True)
        with pytest.raises(ValueError):
            bus.publish(RECORD, "alice", "text", "x", queue=True)

    def test_queue_stream_forces_queue_semantics(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        bus.publish(QUEUE, "alice", "task", "work", queue=True)
        bus.publish(QUEUE, "alice", "task", "more")
        claimed = bus.queue_claim(QUEUE, "bob")
        assert claimed is not None
        assert claimed.message.payload == "work"

    def test_explicit_nonqueue_publish_on_queue_stream_raises(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        bus.publish(QUEUE, "alice", "task", "work", queue=True)
        with pytest.raises(ValueError):
            bus.publish(QUEUE, "alice", "task", "more", queue=False)


class TestQueueClaimTyping:
    def test_bus_refuses_to_claim_from_log_or_record(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        create_self_namespace(bus, "alice")
        with pytest.raises(ValueError):
            bus.queue_claim(LOG, "alice")
        with pytest.raises(ValueError):
            bus.queue_claim(RECORD, "alice")

    def test_operations_maps_log_claim_to_bad_request(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        with pytest.raises(OperationError) as exc:
            claim(_ctx(bus), Principal.user("alice"), QueueClaimRequest(channel=LOG))
        assert exc.value.kind == "bad_request"


class TestRecordAccess:
    def test_record_is_owner_only_even_with_acl(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_self_namespace(bus, "alice")
        bus.add_acl_entry(
            ACLEntry(
                channel=RECORD,
                user_id="bob",
                permission="owner",
                granted_at=NOW,
            )
        )
        authz = ChannelAuthorizer(bus)
        assert authz.can_read("alice", RECORD) is True
        assert authz.can_read("bob", RECORD) is False
        assert authz.publish_denial("bob", RECORD) is not None
        assert authz.publish_denial("alice", RECORD) is None
        assert authz.can_list_channels("bob", [RECORD]) == {RECORD: False}

    def test_log_uses_policy_and_allows_acl_sharing(self) -> None:
        bus = Bus(backend=MemoryBackend())
        create_project_namespace(bus, NAMESPACE, "alice")
        shared = "project:team/shared"
        bus.create_channel(shared, "alice", visibility="private", namespace="project:team")
        bus.add_acl_entry(
            ACLEntry(
                channel=shared,
                user_id="bob",
                permission="member",
                granted_at=NOW,
            )
        )
        authz = ChannelAuthorizer(bus)
        assert authz.can_read("bob", shared) is True
        assert authz.publish_denial("bob", shared) is None
        assert authz.can_list_channels("bob", [shared]) == {shared: True}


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
