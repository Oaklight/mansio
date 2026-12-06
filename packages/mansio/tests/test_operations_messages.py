"""Operation-level tests for ``mansio.operations.messages`` (M6b)."""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from mansio.operations import OperationContext, OperationError
from mansio.operations.messages import (
    DeleteMessageRequest,
    _dm_unregistered_warning,
    cleanup,
    compact,
    delete_message,
    publish,
    query,
    require_privileged,
)
from mansio.operations.validation import RESOURCE_JSON_MAX_BYTES
from mansio.principal import Principal
from mansio_core.contracts import (
    AdminCleanupRequest,
    AdminCompactRequest,
    PublishRequest,
    QueryRequest,
)
from mansio_core.types import TAG_KINDS, TAG_SCHEMA_VERSION, ChannelMeta, Message


def _message(message_id: str, channel: str, sender: str) -> Message:
    return Message(
        id=message_id,
        channel=channel,
        sender=sender,
        msg_type="chat",
        payload="hi",
        timestamp="2026-01-01T00:00:00Z",
    )


class _FakeAuthz:
    def __init__(self) -> None:
        self.publish_denial_result: str | None = None
        self.can_read_result = True
        self.can_delete_result = True
        self.calls: list[tuple] = []

    def publish_denial(
        self, user_id: str, channel: str, msg_type: str = "", *, session_id: str | None = None
    ) -> str | None:
        self.calls.append(("publish_denial", user_id, channel))
        return self.publish_denial_result

    def can_read(self, user_id: str, channel: str, *, session_id: str | None = None) -> bool:
        self.calls.append(("can_read", user_id, channel))
        return self.can_read_result

    def can_delete_message(self, user_id: str, message: Message | None) -> bool:
        self.calls.append(("can_delete_message", user_id))
        return self.can_delete_result


class _FakeBus:
    def __init__(self) -> None:
        self.published: dict | None = None
        self.publish_result = "msg-1"
        self.publish_error: Exception | None = None
        self.user_status_result: object | None = None
        self.user_status_error: Exception | None = None
        self.query_result: list[Message] = []
        self.query_calls: list[tuple] = []
        self.total = 0
        self.get_message_result: Message | None = None
        self.delete_message_result = True
        self.deleted_message_ids: list[str] = []
        self.channels_result: list[str] = []
        self.detail_result: list[dict] = []
        self.deleted_channels: list[str] = []
        self.delete_channel_error: Exception | None = None
        self.compact_result = 0
        self.compact_error: Exception | None = None

    def publish(self, **kwargs) -> str:
        if self.publish_error is not None:
            raise self.publish_error
        self.published = kwargs
        return self.publish_result

    def user_status(self, user_id: str) -> object | None:
        if self.user_status_error is not None:
            raise self.user_status_error
        return self.user_status_result

    def query(self, channel: str, **kwargs) -> list[Message]:
        self.query_calls.append((channel, kwargs))
        return self.query_result

    def message_count(self, channel: str) -> int:
        return self.total

    def get_channel_meta(self, name: str) -> ChannelMeta | None:
        return ChannelMeta(
            name=name,
            owner="agent-1",
            visibility="public",
            created_at="2026-01-01T00:00:00Z",
            type="log",
            namespace=name.split("/", 1)[0] if "/" in name else None,
        )

    def get_message(self, message_id: str) -> Message | None:
        return self.get_message_result

    def delete_message(self, message_id: str) -> bool:
        self.deleted_message_ids.append(message_id)
        return self.delete_message_result

    def channels(self, detail: bool = False) -> list[str]:
        return self.channels_result

    def channels_detail(self) -> list[dict]:
        return self.detail_result

    def delete_channel(self, channel: str) -> int:
        if self.delete_channel_error is not None:
            raise self.delete_channel_error
        self.deleted_channels.append(channel)
        return 1

    def compact(self, channel: str, **kwargs) -> int:
        if self.compact_error is not None:
            raise self.compact_error
        return self.compact_result


@pytest.fixture()
def bus() -> _FakeBus:
    return _FakeBus()


@pytest.fixture()
def authz() -> _FakeAuthz:
    return _FakeAuthz()


@pytest.fixture()
def ctx(bus: _FakeBus, authz: _FakeAuthz) -> OperationContext:
    return OperationContext(
        bus=bus,
        authz=authz,
        token_store=None,
        allow_unauthenticated=False,
    )


def _publish_dto(**overrides) -> PublishRequest:
    values = {
        "channel": "project:test/agents",
        "sender": "agent-1",
        "msg_type": "chat",
        "payload": "hello",
    }
    values.update(overrides)
    return PublishRequest(**values)


_CONTROL_KIND_FIELDS: dict[str, dict[str, object]] = {
    "task": {},
    "status": {},
    "review": {"reviewer": "bob", "verdict": "changes"},
    "decision": {"verdict": "accept"},
    "resource.request": {
        "job_id": "job-1",
        "status": "requested",
        "requester": "agent-1",
        "resource": "tool",
        "reply_to": "dm:hub-1:agent-1:sess-1",
        "params": {"x": 1},
    },
    "resource.result": {
        "job_id": "job-1",
        "status": "succeeded",
        "requester": "agent-1",
        "resource": "tool",
        "request_msg_id": "01a00000-0000-7000-8000-000000000000",
        "attempt": 1,
        "manager_job_id": "job-1",
        "result": {"ok": True},
    },
}

_RESOURCE_KINDS = ("resource.request", "resource.result")
_NON_RESOURCE_KINDS = sorted(TAG_KINDS - set(_RESOURCE_KINDS))
_RESOURCE_REQUEST_ID = "01a00000-0000-7000-8000-000000000000"


def _control_metadata(kind: str) -> dict:
    return {
        "kind": kind,
        "schema_version": TAG_SCHEMA_VERSION,
        **_CONTROL_KIND_FIELDS[kind],
    }


class TestPublish:
    def test_rejects_an_invalid_channel(self, ctx, bus) -> None:
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(channel="BAD"))
        assert exc.value.kind == "bad_request"
        assert "Channel name must be" in exc.value.message
        assert bus.published is None

    def test_rejects_a_sender_the_token_does_not_own(self, ctx, bus) -> None:
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(sender="agent-2"))
        assert exc.value.kind == "forbidden"
        assert exc.value.message == "Token bound to 'agent-1', cannot publish as 'agent-2'"
        assert bus.published is None

    def test_rejects_a_publish_the_acl_denies(self, ctx, bus, authz) -> None:
        authz.publish_denial_result = "read-only channel"
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto())
        assert exc.value.kind == "forbidden"
        assert exc.value.message == "read-only channel"
        assert bus.published is None

    def test_maps_a_missing_channel_to_not_found(self, ctx, bus) -> None:
        bus.publish_error = ValueError("channel 'agents' not found")
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto())
        assert exc.value.kind == "not_found"
        assert exc.value.message == "channel 'agents' not found"

    def test_maps_any_other_value_error_to_bad_request(self, ctx, bus) -> None:
        bus.publish_error = ValueError("metadata must be an object")
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto())
        assert exc.value.kind == "bad_request"

    def test_privileged_publish_skips_sender_and_acl(self, ctx, bus, authz) -> None:
        outcome = publish(ctx, Principal.supertoken(), _publish_dto(sender="anyone"))
        assert outcome.message_id == "msg-1"
        assert authz.calls == []
        assert bus.published is not None
        assert bus.published["sender"] == "anyone"

    def test_dm_to_an_unregistered_agent_carries_the_warning(self, ctx, bus) -> None:
        bus.user_status_result = None
        outcome = publish(
            ctx,
            Principal.user("agent-1"),
            _publish_dto(channel="dm:agent-1:agent-9"),
        )
        assert outcome.warning == (
            "target agent 'agent-9' is not registered; message stored but may never be read"
        )

    def test_dm_to_a_registered_agent_has_no_warning(self, ctx, bus) -> None:
        bus.user_status_result = {"user_id": "agent-9"}
        outcome = publish(
            ctx,
            Principal.user("agent-1"),
            _publish_dto(channel="dm:agent-1:agent-9"),
        )
        assert outcome.warning is None

    def test_dm_ignores_a_backend_without_presence(self, ctx, bus) -> None:
        bus.user_status_error = NotImplementedError
        outcome = publish(
            ctx,
            Principal.user("agent-1"),
            _publish_dto(channel="dm:agent-1:agent-9"),
        )
        assert outcome.warning is None

    def test_a_plain_channel_never_warns(self, ctx, bus) -> None:
        outcome = publish(ctx, Principal.user("agent-1"), _publish_dto())
        assert outcome.warning is None


class TestPublishKindMetadata:
    @pytest.mark.parametrize("kind", sorted(TAG_KINDS))
    def test_valid_control_metadata_is_published(self, ctx, bus, kind: str) -> None:
        metadata = _control_metadata(kind)

        outcome = publish(
            ctx,
            Principal.user("agent-1"),
            _publish_dto(msg_type=kind, metadata=metadata),
        )

        assert outcome.message_id == "msg-1"
        assert bus.published is not None
        assert bus.published["metadata"] == metadata

    @pytest.mark.parametrize(
        ("kind", "field"),
        [
            ("review", "reviewer"),
            ("review", "verdict"),
            ("decision", "verdict"),
            ("resource.request", "job_id"),
            ("resource.request", "status"),
            ("resource.result", "job_id"),
            ("resource.result", "status"),
        ],
    )
    def test_required_fields_must_be_present(self, ctx, bus, kind: str, field: str) -> None:
        metadata = _control_metadata(kind)
        metadata.pop(field)

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert f"metadata.{field}" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize(
        ("kind", "field"),
        [
            ("review", "reviewer"),
            ("review", "verdict"),
            ("decision", "verdict"),
            ("resource.request", "job_id"),
            ("resource.request", "status"),
            ("resource.result", "job_id"),
            ("resource.result", "status"),
        ],
    )
    @pytest.mark.parametrize("value", [1, "   "])
    def test_required_fields_must_be_non_empty_strings(
        self, ctx, bus, kind: str, field: str, value: object
    ) -> None:
        metadata = _control_metadata(kind)
        metadata[field] = value

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert f"metadata.{field}" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("kind", _NON_RESOURCE_KINDS)
    def test_non_resource_control_kind_without_schema_version_stays_legacy(
        self, ctx, bus, kind: str
    ) -> None:
        metadata = _control_metadata(kind)
        metadata.pop("schema_version")
        for field in ("reviewer", "verdict"):
            metadata.pop(field, None)

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["kind"] == kind

    @pytest.mark.parametrize("kind", _RESOURCE_KINDS)
    def test_resource_kind_without_schema_version_is_rejected(self, ctx, bus, kind: str) -> None:
        metadata = _control_metadata(kind)
        metadata.pop("schema_version")

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.schema_version" in exc.value.message
        assert bus.published is None

    def test_unknown_kind_without_schema_version_stays_free_form(self, ctx, bus) -> None:
        metadata = {"kind": "incident", "project": 7, "custom": True}

        publish(
            ctx,
            Principal.user("agent-1"),
            _publish_dto(msg_type="chat", metadata=metadata),
        )

        assert bus.published is not None
        assert bus.published["metadata"] == metadata

    def test_free_text_chat_is_unaffected(self, ctx, bus) -> None:
        publish(ctx, Principal.user("agent-1"), _publish_dto(payload="free text"))

        assert bus.published is not None
        assert bus.published["metadata"] is None


class TestResourceMetadataRules:
    @pytest.mark.parametrize("kind", _RESOURCE_KINDS)
    def test_status_must_be_in_the_envelope_vocabulary(self, ctx, bus, kind: str) -> None:
        metadata = _control_metadata(kind)
        metadata["status"] = "done"
        metadata.pop("result", None)

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.status" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("field", ["result", "result_ref"])
    def test_request_forbids_result_fields(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata[field] = {"ok": True} if field == "result" else "artifact:out"

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert f"metadata.{field}" in exc.value.message
        assert bus.published is None

    def test_succeeded_requires_a_result_field(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop("result")

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("field", ["result", "result_ref"])
    def test_succeeded_accepts_either_result_field(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop("result")
        metadata[field] = {"ok": True} if field == "result" else "artifact:out"

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"][field] == metadata[field]

    def test_result_and_result_ref_are_mutually_exclusive(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["result_ref"] = "artifact:out"

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "mutually exclusive" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("status", ["failed", "cancelled"])
    def test_failed_and_cancelled_may_omit_result(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = status
        metadata.pop("result")

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["status"] == status

    def test_running_result_forbids_result(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize(
        ("kind", "status"),
        [
            ("resource.request", "running"),
            ("resource.request", "succeeded"),
            ("resource.request", "failed"),
            ("resource.request", "cancelled"),
            ("resource.result", "requested"),
            ("resource.result", "cancel"),
        ],
    )
    def test_cross_kind_status_is_rejected(self, ctx, bus, kind: str, status: str) -> None:
        metadata = _control_metadata(kind)
        metadata["status"] = status
        metadata.pop("result", None)

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.status" in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("status", ["requested", "cancel"])
    def test_request_accepts_its_statuses(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata["status"] = status
        if status == "cancel":
            metadata.pop("params", None)

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["status"] == status

    @pytest.mark.parametrize("status", ["running", "failed", "cancelled"])
    def test_result_accepts_non_succeeded_statuses(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = status
        metadata.pop("result")

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["status"] == status

    @pytest.mark.parametrize("value", ["text", [], 1, True])
    def test_result_must_be_an_object(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["result"] = value

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result" in exc.value.message
        assert bus.published is None

    def test_result_bytes_are_capped(self, ctx, bus) -> None:
        overhead = len(json.dumps({"data": ""}, ensure_ascii=False).encode())
        exact = {"data": "x" * (RESOURCE_JSON_MAX_BYTES - overhead)}
        assert len(json.dumps(exact, ensure_ascii=False).encode()) == RESOURCE_JSON_MAX_BYTES

        metadata = _control_metadata("resource.result")
        metadata["result"] = exact
        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))
        assert bus.published is not None

        metadata["result"] = {"data": exact["data"] + "x"}
        bus.published = None
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result" in exc.value.message
        assert str(RESOURCE_JSON_MAX_BYTES) in exc.value.message
        assert bus.published is None

    @pytest.mark.parametrize("value", [1, "", "   ", []])
    def test_result_ref_must_be_a_non_empty_string(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop("result")
        metadata["result_ref"] = value

        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result_ref" in exc.value.message
        assert bus.published is None

    def test_result_ref_bytes_are_capped(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop("result")
        metadata["result_ref"] = "x" * RESOURCE_JSON_MAX_BYTES
        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))
        assert bus.published is not None

        metadata["result_ref"] = "x" * (RESOURCE_JSON_MAX_BYTES + 1)
        bus.published = None
        with pytest.raises(OperationError) as exc:
            publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert exc.value.kind == "bad_request"
        assert "metadata.result_ref" in exc.value.message
        assert str(RESOURCE_JSON_MAX_BYTES) in exc.value.message
        assert bus.published is None


def _expect_envelope_error(
    ctx,
    bus,
    metadata: dict,
    *,
    principal: Principal | None = None,
    expected_kind: str = "bad_request",
) -> str:
    with pytest.raises(OperationError) as exc:
        publish(ctx, principal or Principal.user("agent-1"), _publish_dto(metadata=metadata))
    assert exc.value.kind == expected_kind
    assert bus.published is None
    return exc.value.message


class TestResourceEnvelopePhase2:
    @pytest.mark.parametrize("kind", _RESOURCE_KINDS)
    def test_requester_is_required(self, ctx, bus, kind: str) -> None:
        metadata = _control_metadata(kind)
        metadata.pop("requester")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.requester" in message

    @pytest.mark.parametrize("value", ["", "A", "bad id", "agent_1", 1, None])
    def test_requester_must_be_a_valid_user_id(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["requester"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.requester" in message

    def test_user_cannot_name_another_requester(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["requester"] = "agent-2"

        message = _expect_envelope_error(ctx, bus, metadata, expected_kind="forbidden")

        assert "cannot set requester" in message

    def test_privileged_caller_may_name_another_requester(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["requester"] = "agent-2"
        metadata["reply_to"] = "dm:agent-1:agent-2:sess-1"

        publish(ctx, Principal.supertoken(), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["requester"] == "agent-2"

    def test_request_requester_must_equal_sender(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["requester"] = "agent-2"

        message = _expect_envelope_error(ctx, bus, metadata, principal=Principal.supertoken())

        assert "must equal the sender" in message

    @pytest.mark.parametrize("kind", _RESOURCE_KINDS)
    def test_resource_is_required(self, ctx, bus, kind: str) -> None:
        metadata = _control_metadata(kind)
        metadata.pop("resource")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.resource" in message

    def test_resource_enum_is_validated(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["resource"] = "gpu"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.resource" in message

    @pytest.mark.parametrize("resource", ["tool", "board", "hpc"])
    def test_resource_enum_accepts_documented_values(self, ctx, bus, resource: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["resource"] = resource

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None
        assert bus.published["metadata"]["resource"] == resource

    @pytest.mark.parametrize("kind", _RESOURCE_KINDS)
    def test_job_id_uses_the_design_grammar(self, ctx, bus, kind: str) -> None:
        accepted = _control_metadata(kind)
        accepted["job_id"] = "A" * 128
        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=accepted))
        assert bus.published is not None

        for value in ("x" * 129, "A" * 128 + "\n", "job-1\n", "job id", "job/1", "job:1"):
            bus.published = None
            metadata = _control_metadata(kind)
            metadata["job_id"] = value
            message = _expect_envelope_error(ctx, bus, metadata)
            assert "metadata.job_id" in message

    def test_result_requires_request_msg_id(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop("request_msg_id")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.request_msg_id" in message

    def test_request_forbids_request_msg_id(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["request_msg_id"] = _RESOURCE_REQUEST_ID

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.request_msg_id" in message

    @pytest.mark.parametrize(
        "value",
        [
            "msg-1",
            "01a00000-0000-7000-8000",
            "01a00000-0000-7000-8000-00000000000g",
            "01a00000-0000-7000-8000-000000000000\n",
            "",
            1,
        ],
    )
    def test_request_msg_id_must_be_uuid_shaped(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["request_msg_id"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.request_msg_id" in message

    def test_requested_request_requires_reply_to(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata.pop("reply_to")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.reply_to" in message

    @pytest.mark.parametrize(
        "reply_to",
        [
            "dm:hub-1:agent-1",
            "agents",
            "dm:hub-1:agent-1:bad session",
        ],
    )
    def test_request_reply_to_must_be_a_directed_dm(self, ctx, bus, reply_to: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata["reply_to"] = reply_to

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.reply_to" in message

    def test_request_reply_to_must_target_sender(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["reply_to"] = "dm:hub-1:other-1:sess-1"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "must target the sender" in message

    def test_cancel_request_may_omit_reply_to(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["status"] = "cancel"
        metadata.pop("params")
        metadata.pop("reply_to")

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None

    @pytest.mark.parametrize(
        "reply_to",
        ["dm:other-1:agent-1:sess-1", "dm:agent-1:other-1:sess-1"],
    )
    def test_result_reply_to_echo_must_match_hub_and_requester(
        self, ctx, bus, reply_to: str
    ) -> None:
        metadata = _control_metadata("resource.result")
        metadata["reply_to"] = reply_to

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.reply_to" in message

    def test_result_reply_to_echo_is_optional(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        assert "reply_to" not in metadata

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))
        assert bus.published is not None

        bus.published = None
        metadata["reply_to"] = "dm:agent-1:agent-1:sess-1"
        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))
        assert bus.published is not None

    def test_result_rejects_user_level_reply_to(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["reply_to"] = "dm:agent-1:agent-1"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "directed DM" in message

    @pytest.mark.parametrize("field", ["attempt", "manager_job_id"])
    def test_request_forbids_attempt_fields(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata[field] = 1 if field == "attempt" else "job-1"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.attempt" in message

    @pytest.mark.parametrize("field", ["attempt", "manager_job_id"])
    def test_result_attempt_and_manager_must_pair(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata.pop(field)

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "must be present together" in message

    @pytest.mark.parametrize("value", [True, False, -1, 1.5, "1"])
    def test_attempt_must_be_a_non_negative_int(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["attempt"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.attempt" in message

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_manager_job_id_must_be_a_non_empty_string(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["manager_job_id"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.manager_job_id" in message

    def test_running_result_requires_attempt_fields(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"
        metadata.pop("result")
        metadata.pop("attempt")
        metadata.pop("manager_job_id")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.status='running'" in message

    @pytest.mark.parametrize("resource", ["tool", "board"])
    def test_sync_result_may_omit_attempt_fields(self, ctx, bus, resource: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["resource"] = resource
        metadata.pop("attempt")
        metadata.pop("manager_job_id")

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None

    @pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
    def test_hpc_result_requires_attempt_fields(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["resource"] = "hpc"
        metadata["status"] = status
        metadata.pop("attempt")
        metadata.pop("manager_job_id")

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "resource='hpc'" in message

    def test_requested_request_requires_exactly_one_params(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata.pop("params")
        message = _expect_envelope_error(ctx, bus, metadata)
        assert "exactly one of" in message

        metadata["params"] = {"x": 1}
        metadata["params_ref"] = "artifact:params"
        message = _expect_envelope_error(ctx, bus, metadata)
        assert "exactly one of" in message

    @pytest.mark.parametrize("value", ["text", [], 1, True])
    def test_params_must_be_an_object(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.request")
        metadata["params"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.params" in message

    def test_params_bytes_are_capped(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["params"] = {"data": "x" * RESOURCE_JSON_MAX_BYTES}

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "8192" in message

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_params_ref_must_be_a_non_empty_string(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.request")
        metadata.pop("params")
        metadata["params_ref"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.params_ref" in message

    def test_params_ref_bytes_are_capped(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata.pop("params")
        metadata["params_ref"] = "x" * (RESOURCE_JSON_MAX_BYTES + 1)

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "8192" in message

    @pytest.mark.parametrize("field", ["params", "params_ref"])
    def test_cancel_forbids_params(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata["status"] = "cancel"
        metadata.pop("params")
        metadata[field] = {"x": 1} if field == "params" else "artifact:params"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.params" in message

    def test_result_forbids_params(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["params"] = {"x": 1}

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.params" in message

    @pytest.mark.parametrize("field", ["progress_done", "progress_total", "progress_unit"])
    def test_request_forbids_progress_fields(self, ctx, bus, field: str) -> None:
        metadata = _control_metadata("resource.request")
        metadata[field] = 1 if field != "progress_unit" else "bytes"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "progress" in message

    def test_request_forbids_error(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.request")
        metadata["error"] = "boom"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.error" in message

    @pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled"])
    def test_progress_only_on_running_results(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = status
        if status != "succeeded":
            metadata.pop("result")
        metadata["progress_done"] = 1

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "progress" in message

    def test_running_result_accepts_valid_progress(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"
        metadata.pop("result")
        metadata["progress_done"] = 3
        metadata["progress_total"] = 10
        metadata["progress_unit"] = "bytes"

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None

    @pytest.mark.parametrize("value", [True, -1, 1.5, "1"])
    def test_progress_counters_must_be_non_negative_ints(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"
        metadata.pop("result")
        metadata["progress_done"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.progress_done" in message

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_progress_unit_must_be_a_non_empty_string(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"
        metadata.pop("result")
        metadata["progress_unit"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.progress_unit" in message

    def test_progress_unit_bytes_are_capped(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "running"
        metadata.pop("result")
        metadata["progress_unit"] = "x" * (RESOURCE_JSON_MAX_BYTES + 1)

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "8192" in message

    def test_failed_result_accepts_error(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "failed"
        metadata.pop("result")
        metadata["error"] = "worker crashed"

        publish(ctx, Principal.user("agent-1"), _publish_dto(metadata=metadata))

        assert bus.published is not None

    @pytest.mark.parametrize("status", ["succeeded", "running", "cancelled"])
    def test_error_only_on_failed_results(self, ctx, bus, status: str) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = status
        if status != "succeeded":
            metadata.pop("result")
        metadata["error"] = "boom"

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.error" in message

    @pytest.mark.parametrize("value", ["", "   ", 1])
    def test_error_must_be_a_non_empty_string(self, ctx, bus, value: object) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "failed"
        metadata.pop("result")
        metadata["error"] = value

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "metadata.error" in message

    def test_error_bytes_are_capped(self, ctx, bus) -> None:
        metadata = _control_metadata("resource.result")
        metadata["status"] = "failed"
        metadata.pop("result")
        metadata["error"] = "x" * (RESOURCE_JSON_MAX_BYTES + 1)

        message = _expect_envelope_error(ctx, bus, metadata)

        assert "8192" in message


class TestQuery:
    def test_denies_a_channel_the_token_cannot_read(self, ctx, bus, authz) -> None:
        authz.can_read_result = False
        with pytest.raises(OperationError) as exc:
            query(ctx, Principal.user("agent-1"), QueryRequest(channel="project:private/room"))
        assert exc.value.kind == "forbidden"
        assert (
            exc.value.message == "Token for 'agent-1' cannot query channel 'project:private/room'"
        )
        assert bus.query_calls == []

    def test_filters_a_scoped_caller_to_involved_messages(self, ctx, bus) -> None:
        visible = _message("m1", "dm:agent-2:agent-1:sess-1", "agent-1")
        hidden = _message("m2", "dm:agent-2:agent-1:sess-1", "agent-3")
        bus.query_result = [visible, hidden]
        bus.total = 2

        outcome = query(
            ctx, Principal.user("agent-1"), QueryRequest(channel="dm:agent-2:agent-1:sess-1")
        )

        assert [m.id for m in outcome.messages] == ["m1"]
        assert outcome.total == 2

    def test_privileged_query_sees_everything(self, ctx, bus, authz) -> None:
        bus.query_result = [
            _message("m1", "dm:agent-1:agent-2", "agent-1"),
            _message("m2", "dm:agent-1:agent-2", "agent-3"),
        ]
        outcome = query(ctx, Principal.supertoken(), QueryRequest(channel="project:test/agents"))
        assert len(outcome.messages) == 2
        assert authz.calls == []

    def test_rejects_a_malformed_dm_name(self, ctx) -> None:
        with pytest.raises(OperationError) as exc:
            query(ctx, Principal.user("agent-1"), QueryRequest(channel="dm:onlyone"))
        assert exc.value.kind == "bad_request"


class TestDeleteMessage:
    def test_reports_a_missing_message(self, ctx, bus) -> None:
        with pytest.raises(OperationError) as exc:
            delete_message(ctx, Principal.user("agent-1"), DeleteMessageRequest("m1"))
        assert exc.value.kind == "not_found"
        assert exc.value.message == "Message 'm1' not found"

    def test_denies_a_message_the_token_does_not_own(self, ctx, bus, authz) -> None:
        bus.get_message_result = _message("m1", "project:test/agents", "agent-2")
        authz.can_delete_result = False
        with pytest.raises(OperationError) as exc:
            delete_message(ctx, Principal.user("agent-1"), DeleteMessageRequest("m1"))
        assert exc.value.kind == "forbidden"
        assert exc.value.message == (
            "Token for 'agent-1' cannot delete messages from sender 'agent-2'"
        )
        assert bus.deleted_message_ids == []

    def test_deletes_the_message(self, ctx, bus, authz) -> None:
        bus.get_message_result = _message("m1", "project:test/agents", "agent-1")
        outcome = delete_message(ctx, Principal.user("agent-1"), DeleteMessageRequest("m1"))
        assert outcome.message_id == "m1"
        assert bus.deleted_message_ids == ["m1"]

    def test_privileged_delete_skips_the_lookup(self, ctx, bus) -> None:
        delete_message(ctx, Principal.supertoken(), DeleteMessageRequest("m1"))
        assert bus.deleted_message_ids == ["m1"]

    def test_a_false_delete_is_not_found(self, ctx, bus) -> None:
        bus.delete_message_result = False
        with pytest.raises(OperationError) as exc:
            delete_message(ctx, Principal.supertoken(), DeleteMessageRequest("m1"))
        assert exc.value.kind == "not_found"


class TestPrivilegedGate:
    def test_a_scoped_principal_is_forbidden(self) -> None:
        with pytest.raises(OperationError) as exc:
            require_privileged(Principal.user("agent-1"))
        assert exc.value.kind == "forbidden"
        assert exc.value.message == "Admin endpoints require a supertoken"

    @pytest.mark.parametrize(
        "principal", [Principal.supertoken(), Principal.admin(), Principal.no_auth()]
    )
    def test_every_privileged_kind_passes(self, principal) -> None:
        require_privileged(principal)


class TestCleanup:
    def test_requires_a_privileged_principal(self, ctx, bus) -> None:
        with pytest.raises(OperationError) as exc:
            cleanup(ctx, Principal.user("agent-1"), AdminCleanupRequest(pattern="*"))
        assert exc.value.kind == "forbidden"
        assert bus.deleted_channels == []

    def test_deletes_matching_channels_but_not_system_channels(self, ctx, bus) -> None:
        bus.channels_result = ["test:a", "_system:registry", "other"]
        result = cleanup(ctx, Principal.supertoken(), AdminCleanupRequest(pattern="test:*"))
        assert bus.deleted_channels == ["test:a"]
        assert result.channels_deleted == 1
        assert result.messages_deleted == 1
        assert result.channels == ["test:a"]

    def test_older_than_filters_by_last_activity(self, ctx, bus) -> None:
        bus.channels_result = ["old", "fresh"]
        bus.detail_result = [
            {"name": "old", "last_activity": "2026-01-01T00:00:00Z"},
            {"name": "fresh", "last_activity": "2026-06-01T00:00:00Z"},
        ]
        cleanup(
            ctx,
            Principal.supertoken(),
            AdminCleanupRequest(pattern="*", older_than="2026-03-01T00:00:00Z"),
        )
        assert bus.deleted_channels == ["old"]

    def test_backend_without_channel_detail_deletes_nothing(self, ctx, bus) -> None:
        bus.channels_result = ["old"]

        def unsupported() -> list[dict]:
            raise NotImplementedError

        bus.channels_detail = unsupported  # type: ignore[method-assign]
        cleanup(
            ctx,
            Principal.supertoken(),
            AdminCleanupRequest(pattern="*", older_than="2026-03-01T00:00:00Z"),
        )
        # No activity data means no channel can be shown to be old enough.
        assert bus.deleted_channels == []

    def test_a_backend_without_deletion_leaves_the_error_to_the_adapter(self, ctx, bus) -> None:
        bus.channels_result = ["test:a"]
        bus.delete_channel_error = NotImplementedError
        with pytest.raises(NotImplementedError):
            cleanup(ctx, Principal.supertoken(), AdminCleanupRequest(pattern="test:*"))


class TestCompact:
    def test_requires_a_privileged_principal(self, ctx) -> None:
        with pytest.raises(OperationError) as exc:
            compact(
                ctx, Principal.user("agent-1"), AdminCompactRequest(channel="project:test/agents")
            )
        assert exc.value.kind == "forbidden"

    def test_returns_the_removed_count(self, ctx, bus) -> None:
        bus.compact_result = 7
        result = compact(
            ctx,
            Principal.supertoken(),
            AdminCompactRequest(
                channel="project:test/agents", max_messages=10, keep_latest_per_sender=True
            ),
        )
        assert result.channel == "project:test/agents"
        assert result.messages_removed == 7

    def test_a_backend_without_compaction_leaves_the_error_to_the_adapter(self, ctx, bus) -> None:
        bus.compact_error = NotImplementedError
        with pytest.raises(NotImplementedError):
            compact(ctx, Principal.supertoken(), AdminCompactRequest(channel="project:test/agents"))


class TestDirectedDMWarning:
    def _calls(self, bus: _FakeBus) -> list[tuple]:
        calls: list[tuple] = []

        def user_status(user_id: str, *, session_id: str | None = None) -> object:
            calls.append((user_id, session_id))
            return object()

        bus.user_status = cast(Any, user_status)
        return calls

    def test_sender_side_checks_the_target_session(self) -> None:
        bus = _FakeBus()
        calls = self._calls(bus)

        assert _dm_unregistered_warning(cast(Any, bus), "dm:alice:bob:b1", "alice") is None
        assert calls == [("bob", "b1")]

    def test_target_reply_does_not_apply_its_session_to_the_peer(self) -> None:
        bus = _FakeBus()
        calls = self._calls(bus)

        assert _dm_unregistered_warning(cast(Any, bus), "dm:alice:bob:b1", "bob") is None
        assert calls == [("alice", None)]
