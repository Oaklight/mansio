"""Contract parsing tests for the bus HTTP API."""

from __future__ import annotations

import pytest
from mansio_core.contracts import (
    ACLAddRequest,
    ACLSetRequest,
    AdminCleanupRequest,
    AdminCompactRequest,
    ChannelCreateRequest,
    ChannelsRequest,
    ContractError,
    NamespaceCreateRequest,
    NamespacesRequest,
    PresenceHeartbeatRequest,
    PresenceListRequest,
    PublishRequest,
    QueryRequest,
    QueueAckRequest,
    QueueClaimRequest,
    QueueStatusRequest,
    RegistryLookupRequest,
    parse_acl_add,
    parse_acl_set,
    parse_admin_cleanup,
    parse_admin_compact,
    parse_channel_create,
    parse_channels,
    parse_heartbeat,
    parse_namespace_create,
    parse_namespaces,
    parse_presence_list,
    parse_publish,
    parse_query,
    parse_queue_ack,
    parse_queue_claim,
    parse_queue_status,
    parse_registry_lookup,
)
from mansio_core.types import TAG_KINDS, TAG_SCHEMA_VERSION, metadata_matches


def _publish(**overrides):
    body = {
        "channel": "general",
        "sender": "alice",
        "msg_type": "text",
        "payload": "hello",
    }
    body.update(overrides)
    return body


class TestPublishContract:
    def test_valid_request_normalises_fields(self) -> None:
        request = parse_publish(_publish(channel=" general ", msg_type=" text "))
        assert isinstance(request, PublishRequest)
        assert request.channel == "general"
        assert request.msg_type == "text"
        assert request.queue is False

    def test_optional_fields(self) -> None:
        request = parse_publish(
            _publish(
                queue=True,
                parent_id="parent",
                intent="REQUIRES_RESPONSE",
                metadata={"tags": [" a ", "b"]},
            )
        )
        assert request.queue is True
        assert request.parent_id == "parent"
        assert request.intent == "REQUIRES_RESPONSE"
        assert request.metadata == {"tags": ["a", "b"]}

    def test_missing_fields(self) -> None:
        with pytest.raises(ContractError, match="Missing: msg_type, payload"):
            parse_publish({"channel": "general", "sender": "alice"})

    def test_non_object_body(self) -> None:
        with pytest.raises(ContractError, match="Request body must be a JSON object"):
            parse_publish([])

    @pytest.mark.parametrize(
        ("payload", "message"),
        [
            ("", "Payload must be a non-empty string"),
            ("a\x00b", "Payload must not contain null bytes"),
            ("x" * (256 * 1024 + 1), "Payload exceeds maximum size of 256KB"),
        ],
    )
    def test_payload_errors(self, payload: str, message: str) -> None:
        with pytest.raises(ContractError, match=message):
            parse_publish(_publish(payload=payload))

    def test_msg_type_errors(self) -> None:
        with pytest.raises(ContractError, match="msg_type must be a non-empty string"):
            parse_publish(_publish(msg_type=" "))
        with pytest.raises(ContractError, match="msg_type must not contain null bytes"):
            parse_publish(_publish(msg_type="a\x00b"))
        with pytest.raises(ContractError, match="at most 64 characters"):
            parse_publish(_publish(msg_type="x" * 65))

    def test_metadata_errors(self) -> None:
        with pytest.raises(ContractError, match="metadata must be a JSON object or null"):
            parse_publish(_publish(metadata=[]))
        with pytest.raises(ContractError, match="Metadata must be JSON-serializable"):
            parse_publish(_publish(metadata={"x": object()}))
        with pytest.raises(ContractError, match="Metadata exceeds maximum size of 16KB"):
            parse_publish(_publish(metadata={"x": "y" * 16384}))

    def test_tag_errors(self) -> None:
        with pytest.raises(ContractError, match="Tags must be a list of strings"):
            parse_publish(_publish(metadata={"tags": "nope"}))
        with pytest.raises(ContractError, match="Tags must be non-empty strings"):
            parse_publish(_publish(metadata={"tags": [" "]}))
        with pytest.raises(ContractError, match="Maximum 20 tags allowed"):
            parse_publish(_publish(metadata={"tags": [str(i) for i in range(21)]}))
        with pytest.raises(ContractError, match="at most 64 characters"):
            parse_publish(_publish(metadata={"tags": ["x" * 65]}))

    def test_channel_and_sender_types(self) -> None:
        with pytest.raises(ContractError, match="Channel must be a string"):
            parse_publish(_publish(channel=1))
        with pytest.raises(ContractError, match="Channel must not contain null bytes"):
            parse_publish(_publish(channel="a\x00b"))
        with pytest.raises(ContractError, match="Channel must be a non-empty string"):
            parse_publish(_publish(channel=""))
        with pytest.raises(ContractError, match="Channel must be a non-empty string"):
            parse_publish(_publish(channel="   "))
        with pytest.raises(ContractError, match="Sender must be a string without null bytes"):
            parse_publish(_publish(sender=None))
        with pytest.raises(ContractError, match="Sender must be a non-empty string"):
            parse_publish(_publish(sender="   "))

    def test_optional_reference_fields_must_be_strings_or_null(self) -> None:
        request = parse_publish(_publish(parent_id=None, intent=None))
        assert request.parent_id is None
        assert request.intent is None
        with pytest.raises(ContractError, match="'parent_id' must be a string or null"):
            parse_publish(_publish(parent_id=1))
        with pytest.raises(ContractError, match="'intent' must be a string or null"):
            parse_publish(_publish(intent=123))

    def test_valid_tag_metadata_is_normalized(self) -> None:
        request = parse_publish(
            _publish(
                metadata={
                    "kind": " task ",
                    "project": " mansio ",
                    "task": " 01a2 ",
                    "assignee": " alice ",
                    "reviewer": " bob ",
                    "schema_version": TAG_SCHEMA_VERSION,
                    "custom": "kept",
                }
            )
        )
        assert request.metadata == {
            "kind": "task",
            "project": "mansio",
            "task": "01a2",
            "assignee": "alice",
            "reviewer": "bob",
            "schema_version": TAG_SCHEMA_VERSION,
            "custom": "kept",
        }

    @pytest.mark.parametrize("kind", sorted(TAG_KINDS))
    def test_every_declared_kind_is_accepted(self, kind: str) -> None:
        request = parse_publish(
            _publish(metadata={"kind": kind, "schema_version": TAG_SCHEMA_VERSION})
        )
        assert request.metadata == {"kind": kind, "schema_version": TAG_SCHEMA_VERSION}

    def test_metadata_without_schema_version_is_free_form(self) -> None:
        """Legacy metadata keeps its old shape until schema_version opts in."""
        request = parse_publish(
            _publish(metadata={"kind": "incident", "project": 7, "custom": True})
        )
        assert request.metadata == {"kind": "incident", "project": 7, "custom": True}

    def test_unknown_kind_is_rejected_in_a_v1_block(self) -> None:
        with pytest.raises(ContractError, match="'metadata.kind' must be one of"):
            parse_publish(
                _publish(metadata={"kind": "incident", "schema_version": TAG_SCHEMA_VERSION})
            )

    @pytest.mark.parametrize("field", ["kind", "project", "task", "assignee", "reviewer"])
    def test_tag_fields_reject_non_strings(self, field: str) -> None:
        with pytest.raises(ContractError, match=f"'metadata.{field}' must be"):
            parse_publish(_publish(metadata={field: 1, "schema_version": TAG_SCHEMA_VERSION}))

    @pytest.mark.parametrize("field", ["project", "task", "assignee", "reviewer"])
    def test_tag_fields_reject_empty_strings(self, field: str) -> None:
        with pytest.raises(ContractError, match=f"'metadata.{field}' must be"):
            parse_publish(_publish(metadata={field: "   ", "schema_version": TAG_SCHEMA_VERSION}))

    @pytest.mark.parametrize("version", [0, -1, 2, True, "1", 1.0])
    def test_schema_version_must_be_the_supported_version(self, version: object) -> None:
        with pytest.raises(ContractError, match="'metadata.schema_version' must be"):
            parse_publish(_publish(metadata={"schema_version": version}))


class TestQueryContract:
    def test_defaults(self) -> None:
        request = parse_query({"channel": ["general"]}, max_limit=1000)
        assert request == QueryRequest(channel="general")

    def test_all_fields(self) -> None:
        request = parse_query(
            {
                "channel": ["general"],
                "after": ["msg-1"],
                "limit": ["5"],
                "order": ["newest"],
                "offset": ["2"],
                "msg_type": ["text"],
                "thread_id": ["root"],
                "intent": ["FYI_ONLY"],
            },
            max_limit=1000,
        )
        assert request.limit == 5
        assert request.offset == 2
        assert request.order == "newest"
        assert request.thread_id == "root"

    def test_tag_filters(self) -> None:
        request = parse_query(
            {
                "channel": "general",
                "kind": " task ",
                "project": " mansio ",
                "task": " 01a2 ",
                "assignee": " alice ",
                "reviewer": " bob ",
                "schema_version": "1",
            },
            max_limit=1000,
        )
        assert request.kind == "task"
        assert request.project == "mansio"
        assert request.task == "01a2"
        assert request.assignee == "alice"
        assert request.reviewer == "bob"
        assert request.schema_version == TAG_SCHEMA_VERSION

    def test_blank_tag_filters_are_absent(self) -> None:
        request = parse_query(
            {"channel": "general", "kind": "  ", "project": "", "task": " "},
            max_limit=100,
        )
        assert request.kind is None
        assert request.project is None
        assert request.task is None

    def test_tag_filter_errors(self) -> None:
        with pytest.raises(ContractError, match="'kind' must be one of"):
            parse_query({"channel": "general", "kind": "incident"}, max_limit=100)
        with pytest.raises(ContractError, match="'schema_version' must be"):
            parse_query({"channel": "general", "schema_version": "x"}, max_limit=100)
        with pytest.raises(ContractError, match="'schema_version' must be"):
            parse_query({"channel": "general", "schema_version": "0"}, max_limit=100)
        with pytest.raises(ContractError, match="'schema_version' must be"):
            parse_query({"channel": "general", "schema_version": "2"}, max_limit=100)

    def test_limit_is_capped(self) -> None:
        assert parse_query({"channel": "general", "limit": "9999"}, max_limit=100).limit == 100

    def test_errors(self) -> None:
        with pytest.raises(ContractError, match="Query param 'channel' required"):
            parse_query({}, max_limit=100)
        with pytest.raises(ContractError, match="'limit' must be an integer"):
            parse_query({"channel": "general", "limit": "x"}, max_limit=100)
        with pytest.raises(ContractError, match="'limit' must be at least 1"):
            parse_query({"channel": "general", "limit": "0"}, max_limit=100)
        with pytest.raises(ContractError, match="'offset' must be an integer"):
            parse_query({"channel": "general", "offset": "x"}, max_limit=100)
        with pytest.raises(ContractError, match="'offset' must be non-negative"):
            parse_query({"channel": "general", "offset": "-1"}, max_limit=100)
        with pytest.raises(ContractError, match="'order' must be 'oldest' or 'newest'"):
            parse_query({"channel": "general", "order": "sideways"}, max_limit=100)

    def test_channel_validator_runs_before_limits(self) -> None:
        def reject(channel: str) -> None:
            raise ContractError("bad channel")

        with pytest.raises(ContractError, match="bad channel"):
            parse_query({"channel": "dm:x", "limit": "bad"}, max_limit=100, validate_channel=reject)


class TestMetadataMatches:
    METADATA = {
        "kind": "task",
        "project": "mansio",
        "task": "01a2",
        "assignee": "alice",
        "reviewer": "bob",
        "schema_version": 1,
    }

    def test_no_filters_matches_any_metadata(self) -> None:
        assert metadata_matches(self.METADATA)
        assert metadata_matches(None)

    def test_each_filter_matches_its_field(self) -> None:
        assert metadata_matches(self.METADATA, kind="task")
        assert metadata_matches(self.METADATA, project="mansio")
        assert metadata_matches(self.METADATA, task="01a2")
        assert metadata_matches(self.METADATA, assignee="alice")
        assert metadata_matches(self.METADATA, reviewer="bob")
        assert metadata_matches(self.METADATA, schema_version=1)
        assert not metadata_matches(self.METADATA, kind="status")
        assert not metadata_matches(self.METADATA, project="other")
        assert not metadata_matches(self.METADATA, task="01a3")
        assert not metadata_matches(self.METADATA, assignee="carol")
        assert not metadata_matches(self.METADATA, reviewer="dave")
        assert not metadata_matches(self.METADATA, schema_version=2)

    def test_all_filters_must_match(self) -> None:
        assert metadata_matches(self.METADATA, kind="task", project="mansio")
        assert not metadata_matches(self.METADATA, kind="task", project="other")

    def test_absent_field_does_not_match(self) -> None:
        assert not metadata_matches({"kind": "task"}, project="mansio")
        assert not metadata_matches(None, kind="task")

    def test_schema_version_type_is_strict(self) -> None:
        assert not metadata_matches(self.METADATA, schema_version="1")


class TestChannelContracts:
    def test_channels_detail(self) -> None:
        assert parse_channels({"detail": ["true"]}) == ChannelsRequest(detail=True)
        assert parse_channels({"detail": ["TRUE"]}).detail is True
        assert parse_channels({}).detail is False

    def test_channel_create(self) -> None:
        request = parse_channel_create(
            {"name": " ops ", "owner": "alice", "visibility": "private", "type": "queue"}
        )
        assert request == ChannelCreateRequest(
            name="ops", owner="alice", visibility="private", type="queue"
        )

    @pytest.mark.parametrize("stream_type", ["log", "queue", "record"])
    def test_channel_create_accepts_each_stream_type(self, stream_type: str) -> None:
        request = parse_channel_create({"name": "ops", "type": stream_type})
        assert request.type == stream_type

    @pytest.mark.parametrize("stream_type", [None, "", "stream", 1, True])
    def test_channel_create_requires_a_known_type(self, stream_type) -> None:
        with pytest.raises(ContractError, match="'type' is required") as exc:
            parse_channel_create({"name": "ops", "type": stream_type})
        assert exc.value.field == "type"

    def test_channel_create_requires_type(self) -> None:
        with pytest.raises(ContractError, match="'type' is required") as exc:
            parse_channel_create({"name": "ops", "owner": "alice"})
        assert exc.value.field == "type"

    def test_channel_create_request_defaults_to_log(self) -> None:
        assert ChannelCreateRequest(name="ops").type == "log"

    def test_channel_create_name_and_visibility_errors(self) -> None:
        with pytest.raises(ContractError, match="'name' is required"):
            parse_channel_create({"name": " ", "type": "log"})
        with pytest.raises(ContractError, match="visibility must be"):
            parse_channel_create({"name": "ops", "visibility": "secret", "type": "log"})


class TestNamespaceContracts:
    def test_list_defaults_to_all_templates(self) -> None:
        assert parse_namespaces({}) == NamespacesRequest(template=None)

    @pytest.mark.parametrize("template", ["project", "tenant", "self"])
    def test_list_accepts_each_template(self, template: str) -> None:
        assert parse_namespaces({"template": template}).template == template

    def test_list_rejects_an_unknown_template(self) -> None:
        with pytest.raises(ContractError, match="template must be") as exc:
            parse_namespaces({"template": "team"})
        assert exc.value.field == "template"

    def test_create_project_requires_a_name(self) -> None:
        with pytest.raises(ContractError, match="'name' is required") as exc:
            parse_namespace_create({"template": "project"})
        assert exc.value.field == "name"

    def test_create_project_strips_the_name(self) -> None:
        request = parse_namespace_create(
            {"template": "project", "name": " team ", "owner": "alice"}
        )
        assert request == NamespaceCreateRequest(template="project", name="team", owner="alice")

    @pytest.mark.parametrize("template", ["self", "tenant"])
    def test_self_and_tenant_derive_the_name(self, template: str) -> None:
        assert parse_namespace_create({"template": template}).name is None

    @pytest.mark.parametrize("body", [None, [], "project", 1])
    def test_create_rejects_a_non_object_body(self, body) -> None:
        with pytest.raises(ContractError):
            parse_namespace_create(body)

    @pytest.mark.parametrize("template", [None, "", "team", 1])
    def test_create_rejects_an_unknown_template(self, template) -> None:
        with pytest.raises(ContractError, match="template must be") as exc:
            parse_namespace_create({"template": template, "name": "team"})
        assert exc.value.field == "template"

    @pytest.mark.parametrize("name", [1, True, []])
    def test_create_rejects_a_non_string_name(self, name) -> None:
        with pytest.raises(ContractError, match="'name' must be a string") as exc:
            parse_namespace_create({"template": "project", "name": name})
        assert exc.value.field == "name"


class TestACLContracts:
    def test_set(self) -> None:
        request = parse_acl_set(
            {"acl": [{"user_id": "alice", "permission": "member"}, {"user_id": "bob"}]}
        )
        assert isinstance(request, ACLSetRequest)
        assert [entry.user_id for entry in request.entries] == ["alice", "bob"]
        assert request.entries[1].permission == "read"

    def test_set_errors(self) -> None:
        with pytest.raises(ContractError, match="'acl' must be a list"):
            parse_acl_set({"acl": "nope"})
        with pytest.raises(ContractError, match="Each ACL entry must be an object"):
            parse_acl_set({"acl": ["alice"]})
        with pytest.raises(ContractError, match="requires 'user_id'"):
            parse_acl_set({"acl": [{"permission": "read"}]})
        with pytest.raises(ContractError, match="permission must be one of:"):
            parse_acl_set({"acl": [{"user_id": "alice", "permission": "root"}]})

    def test_add(self) -> None:
        assert parse_acl_add({"user_id": " alice "}) == ACLAddRequest(user_id="alice")
        with pytest.raises(ContractError, match="'user_id' is required"):
            parse_acl_add({"user_id": " "})


class TestQueueContracts:
    def test_claim(self) -> None:
        request = parse_queue_claim({"channel": " jobs ", "lease_seconds": "60"})
        assert request == QueueClaimRequest(channel="jobs", lease_seconds=60)
        with pytest.raises(ContractError, match="Missing 'channel'"):
            parse_queue_claim({})
        with pytest.raises(ContractError, match="'lease_seconds' must be an integer"):
            parse_queue_claim({"channel": "jobs", "lease_seconds": "soon"})

    def test_claim_selectors(self) -> None:
        request = parse_queue_claim(
            {"channel": "jobs", "message_id": " m-1 ", "assignee": " alice "}
        )
        assert request.message_id == "m-1"
        assert request.assignee == "alice"

        bare = parse_queue_claim({"channel": "jobs"})
        assert bare.message_id is None
        assert bare.assignee is None

    @pytest.mark.parametrize("field", ["message_id", "assignee"])
    @pytest.mark.parametrize("blank", ["", "   "])
    def test_blank_claim_selector_is_rejected(self, field: str, blank: str) -> None:
        # Not "no selector": that would fall back to an oldest-first claim.
        with pytest.raises(ContractError, match="must not be blank") as exc:
            parse_queue_claim({"channel": "jobs", field: blank})
        assert exc.value.field == field

    @pytest.mark.parametrize("field", ["message_id", "assignee"])
    def test_claim_selector_must_be_a_string(self, field: str) -> None:
        with pytest.raises(ContractError) as exc:
            parse_queue_claim({"channel": "jobs", field: 5})
        assert exc.value.field == field

    def test_ack(self) -> None:
        request = parse_queue_ack({"message_id": "m1", "claimed_by": " alice "})
        assert request == QueueAckRequest(message_id="m1", claimed_by="alice")
        with pytest.raises(ContractError, match="Missing 'message_id'"):
            parse_queue_ack({})

    def test_status(self) -> None:
        assert parse_queue_status({"message_id": ["m1"]}) == QueueStatusRequest(message_id="m1")
        with pytest.raises(ContractError, match="Query param 'message_id' required"):
            parse_queue_status({})


class TestPresenceContracts:
    def test_heartbeat(self) -> None:
        request = parse_heartbeat({"user_id": " alice ", "metadata": {"display_name": "A"}})
        assert request == PresenceHeartbeatRequest(user_id="alice", metadata={"display_name": "A"})
        with pytest.raises(ContractError, match="user_id required"):
            parse_heartbeat({"user_id": " "})

    def test_list(self) -> None:
        assert parse_presence_list({}) == PresenceListRequest()
        assert parse_presence_list({"timeout": ["5"]}).timeout == 5
        with pytest.raises(ContractError, match="'timeout' must be an integer"):
            parse_presence_list({"timeout": "x"})
        with pytest.raises(ContractError, match="'timeout' must be at least 1"):
            parse_presence_list({"timeout": "0"})


class TestAdminContracts:
    def test_registry_lookup(self) -> None:
        assert parse_registry_lookup({"user_id": [" alice "]}) == RegistryLookupRequest(
            user_id="alice"
        )
        with pytest.raises(ContractError, match="Query param 'user_id' required"):
            parse_registry_lookup({})

    def test_cleanup(self) -> None:
        assert parse_admin_cleanup(
            {"pattern": " test:* ", "older_than": "2026-01-01"}
        ) == AdminCleanupRequest(pattern="test:*", older_than="2026-01-01")
        with pytest.raises(ContractError, match="'pattern' field is required"):
            parse_admin_cleanup({"pattern": " "})

    def test_compact(self) -> None:
        assert parse_admin_compact(
            {"channel": " ops ", "max_messages": 10, "keep_latest_per_sender": True}
        ) == AdminCompactRequest(channel="ops", max_messages=10, keep_latest_per_sender=True)
        with pytest.raises(ContractError, match="'channel' field is required"):
            parse_admin_compact({})
        with pytest.raises(ContractError, match="max_messages must be a positive integer"):
            parse_admin_compact({"channel": "ops", "max_messages": 0})
