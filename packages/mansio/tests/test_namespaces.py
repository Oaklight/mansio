"""Namespaces: template provisioning, stream typing, ACL, and deletion."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from mansio.authz import ChannelAuthorizer
from mansio.backends import MemoryBackend
from mansio.backends.sqlite import SQLiteBackend
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations.channels import create_channel, list_channels
from mansio.operations.namespaces import (
    add_namespace_acl_entry,
    create_namespace,
    delete_namespace,
    get_namespace,
    list_namespaces,
)
from mansio.principal import Principal
from mansio_core.contracts import (
    ACLAddRequest,
    ChannelCreateRequest,
    NamespaceCreateRequest,
    NamespacesRequest,
)
from mansio_core.types import ACLEntry

ALICE = "alice"
BOB = "bob"


@pytest.fixture(params=("memory", "sqlite"))
def bus(request, tmp_path) -> Iterator[Bus]:
    backend = (
        MemoryBackend()
        if request.param == "memory"
        else SQLiteBackend(str(tmp_path / "namespaces.db"))
    )
    resolved = Bus(backend=backend)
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


def _project(bus: Bus, name: str = "team", owner: str = ALICE):
    return create_namespace(
        _ctx(bus),
        Principal.user(owner),
        NamespaceCreateRequest(template="project", name=name),
    ).namespace


def _streams(bus: Bus, namespace: str) -> dict[str, object]:
    return {
        meta.stream: meta
        for meta in bus.list_channels_meta()
        if meta.namespace == namespace and meta.stream is not None
    }


class TestProjectTemplate:
    def test_provisions_the_four_standard_streams(self, bus: Bus) -> None:
        namespace = _project(bus)

        assert namespace.name == "project:team"
        assert namespace.template == "project"
        assert namespace.allowed_types == ("log", "queue")
        streams = _streams(bus, "project:team")
        assert set(streams) == {"coordination", "tasks", "reviews", "decisions"}
        assert streams["coordination"].type == "log"
        assert streams["tasks"].type == "queue"
        assert streams["reviews"].type == "log"
        assert streams["decisions"].type == "log"
        assert all(meta.namespace == "project:team" for meta in streams.values())
        assert all(meta.name == f"project:team/{stream}" for stream, meta in streams.items())

    def test_empty_streams_appear_in_the_channel_list(self, bus: Bus) -> None:
        _project(bus)

        names = set(list_channels(_ctx(bus), Principal.user(ALICE), detail=False))
        assert {
            "project:team/coordination",
            "project:team/tasks",
            "project:team/reviews",
            "project:team/decisions",
        } <= names

        rows = {
            row["name"]: row for row in list_channels(_ctx(bus), Principal.user(ALICE), detail=True)
        }
        for name in (
            "project:team/coordination",
            "project:team/tasks",
            "project:team/reviews",
            "project:team/decisions",
        ):
            assert rows[name]["message_count"] == 0
            assert rows[name]["namespace"] == "project:team"

    def test_project_accepts_log_and_queue_but_not_record(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        principal = Principal.user(ALICE)

        log = create_channel(
            ctx,
            principal,
            ChannelCreateRequest(name="project:team/notes", type="log"),
        )
        queue = create_channel(
            ctx,
            principal,
            ChannelCreateRequest(name="project:team/jobs", type="queue"),
        )
        assert log.type == "log"
        assert queue.type == "queue"

        with pytest.raises(OperationError) as exc:
            create_channel(
                ctx,
                principal,
                ChannelCreateRequest(name="project:team/private", type="record"),
            )
        assert exc.value.kind == "bad_request"

    def test_a_stream_requires_an_existing_namespace(self, bus: Bus) -> None:
        with pytest.raises(OperationError) as exc:
            create_channel(
                _ctx(bus),
                Principal.supertoken(),
                ChannelCreateRequest(name="project:missing/coordination", type="log", owner=ALICE),
            )
        assert exc.value.kind == "not_found"


class TestTenantTemplate:
    def test_provisions_the_tenant_streams(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        principal = Principal.user(ALICE, account_id="acme")
        namespace = create_namespace(
            ctx, principal, NamespaceCreateRequest(template="tenant")
        ).namespace

        assert namespace.name == "tenant:acme"
        assert namespace.template == "tenant"
        assert namespace.account_id == "acme"
        assert namespace.allowed_types == ("log", "queue")
        streams = _streams(bus, "tenant:acme")
        assert set(streams) == {"roster", "announcements", "audit"}
        assert all(meta.type == "log" for meta in streams.values())

    def test_tenant_rejects_record(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        principal = Principal.user(ALICE, account_id="acme")
        create_namespace(ctx, principal, NamespaceCreateRequest(template="tenant"))

        with pytest.raises(OperationError) as exc:
            create_channel(
                ctx,
                principal,
                ChannelCreateRequest(name="tenant:acme/secret", type="record"),
            )
        assert exc.value.kind == "bad_request"

    def test_a_second_account_is_invisible(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        create_namespace(
            ctx, Principal.user(ALICE, account_id="acme"), NamespaceCreateRequest(template="tenant")
        )
        other = Principal.user(BOB, account_id="other")
        listed = list_namespaces(ctx, other, NamespacesRequest()).namespaces
        assert listed == []
        with pytest.raises(OperationError) as exc:
            get_namespace(ctx, other, "tenant:acme")
        assert exc.value.kind == "not_found"


class TestSelfTemplate:
    def test_provisions_owner_only_record_streams(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        principal = Principal.user(ALICE)
        namespace = create_namespace(
            ctx, principal, NamespaceCreateRequest(template="self")
        ).namespace

        assert namespace.name == "self:alice"
        assert namespace.template == "self"
        assert namespace.allowed_types == ("record",)
        streams = _streams(bus, "self:alice")
        assert set(streams) == {"notebook", "memory"}
        assert all(meta.type == "record" for meta in streams.values())
        assert all(meta.access == "owner" for meta in streams.values())

    def test_self_accepts_record_but_not_log_or_queue(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        principal = Principal.user(ALICE)
        create_namespace(ctx, principal, NamespaceCreateRequest(template="self"))

        record = create_channel(
            ctx,
            principal,
            ChannelCreateRequest(name="self:alice/diary", type="record"),
        )
        assert record.type == "record"

        for stream_type in ("log", "queue"):
            with pytest.raises(OperationError) as exc:
                create_channel(
                    ctx,
                    principal,
                    ChannelCreateRequest(name=f"self:alice/{stream_type}", type=stream_type),
                )
            assert exc.value.kind == "bad_request"

    def test_another_user_cannot_see_the_self_namespace(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        create_namespace(ctx, Principal.user(ALICE), NamespaceCreateRequest(template="self"))

        assert list_namespaces(ctx, Principal.user(BOB), NamespacesRequest()).namespaces == []
        with pytest.raises(OperationError) as exc:
            get_namespace(ctx, Principal.user(BOB), "self:alice")
        assert exc.value.kind == "not_found"


class TestRecordOnlyInSelf:
    def test_record_is_owner_only_and_acl_cannot_widen_it(self, bus: Bus) -> None:
        ctx = _ctx(bus)
        create_namespace(ctx, Principal.user(ALICE), NamespaceCreateRequest(template="self"))
        stream = "self:alice/notebook"
        bus.add_acl_entry(
            ACLEntry(
                channel=stream,
                user_id=BOB,
                permission="owner",
                granted_at="2026-01-01T00:00:00+00:00",
            )
        )
        bus.add_namespace_acl_entry(
            ACLEntry(
                channel="self:alice",
                user_id=BOB,
                permission="owner",
                granted_at="2026-01-01T00:00:00+00:00",
            )
        )
        authz = ChannelAuthorizer(bus)

        assert authz.can_read(ALICE, stream) is True
        assert authz.can_read(BOB, stream) is False
        assert authz.publish_denial(BOB, stream) is not None
        assert authz.can_list_channels(BOB, [stream]) == {stream: False}

    def test_a_project_stream_cannot_be_record(self, bus: Bus) -> None:
        _project(bus)
        with pytest.raises(OperationError) as exc:
            create_channel(
                _ctx(bus),
                Principal.user(ALICE),
                ChannelCreateRequest(name="project:team/private", type="record"),
            )
        assert exc.value.kind == "bad_request"


class TestNamespaceAclInheritance:
    def test_a_namespace_read_grant_is_inherited_by_a_denied_stream(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        add_namespace_acl_entry(
            ctx,
            Principal.user(ALICE),
            "project:team",
            ACLAddRequest(user_id=BOB, permission="read"),
        )
        authz = ChannelAuthorizer(bus)
        stream = "project:team/coordination"

        assert bus.check_access(stream, BOB, "read") is False
        assert authz.can_read(BOB, stream) is True
        assert authz.can_list_channels(BOB, [stream]) == {stream: True}

    def test_a_stream_grant_still_wins(self, bus: Bus) -> None:
        _project(bus)
        ctx = _ctx(bus)
        add_namespace_acl_entry(
            ctx,
            Principal.user(ALICE),
            "project:team",
            ACLAddRequest(user_id=BOB, permission="read"),
        )
        bus.add_acl_entry(
            ACLEntry(
                channel="project:team/coordination",
                user_id=BOB,
                permission="member",
                granted_at="2026-01-01T00:00:00+00:00",
            )
        )
        authz = ChannelAuthorizer(bus)
        assert authz.can_read(BOB, "project:team/coordination") is True
        assert authz.publish_denial(BOB, "project:team/coordination") is None


class TestDeletion:
    def test_deleting_a_namespace_removes_streams_and_messages(self, bus: Bus) -> None:
        _project(bus)
        bus.publish("project:team/coordination", ALICE, "text", "hello")
        assert bus.query("project:team/coordination") != []

        result = delete_namespace(_ctx(bus), Principal.user(ALICE), "project:team")

        assert result.deleted is True
        assert result.namespace == "project:team"
        assert bus.get_namespace("project:team") is None
        assert bus.get_channel_meta("project:team/coordination") is None
        assert bus.query("project:team/coordination") == []
        assert [meta for meta in bus.list_channels_meta() if meta.namespace == "project:team"] == []

    def test_an_outsider_cannot_delete_a_namespace(self, bus: Bus) -> None:
        _project(bus)

        with pytest.raises(OperationError) as exc:
            delete_namespace(_ctx(bus), Principal.user(BOB), "project:team")
        assert exc.value.kind == "forbidden"
        assert bus.get_namespace("project:team") is not None

    def test_deleting_a_missing_namespace_is_not_found(self, bus: Bus) -> None:
        with pytest.raises(OperationError) as exc:
            delete_namespace(_ctx(bus), Principal.user(ALICE), "project:missing")
        assert exc.value.kind == "not_found"


class TestPlainNamesAreRejected:
    @pytest.mark.parametrize("name", ["general", "team", "ops-1", "notebook:alice", "memory:alice"])
    def test_plain_and_legacy_private_names_are_rejected(self, bus: Bus, name: str) -> None:
        with pytest.raises(OperationError) as exc:
            create_channel(
                _ctx(bus),
                Principal.user(ALICE),
                ChannelCreateRequest(name=name, type="log"),
            )
        assert exc.value.kind == "bad_request"

    def test_a_namespaced_name_is_accepted(self, bus: Bus) -> None:
        _project(bus)
        meta = create_channel(
            _ctx(bus),
            Principal.user(ALICE),
            ChannelCreateRequest(name="project:team/notes", type="log"),
        )
        assert meta.name == "project:team/notes"
