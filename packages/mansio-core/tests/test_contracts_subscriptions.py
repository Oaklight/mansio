"""Subscription contracts: create/list/advance parsing and wire documents."""

from __future__ import annotations

import pytest
from mansio_core.contracts import (
    ContractError,
    SubscriptionAdvanceRequest,
    SubscriptionCreateRequest,
    SubscriptionListRequest,
    SubscriptionResult,
    SubscriptionsResult,
    parse_subscription_advance,
    parse_subscription_create,
    parse_subscription_id,
    parse_subscription_list,
)
from mansio_core.types import Subscription

ID = "01a24696-0828-74ec-897a-a5d5934367e2"


class TestParseList:
    def test_no_user_id_is_none(self) -> None:
        assert parse_subscription_list({}) == SubscriptionListRequest(user_id=None)

    def test_user_id_is_stripped(self) -> None:
        assert parse_subscription_list({"user_id": " alice "}).user_id == "alice"

    def test_blank_user_id_is_none(self) -> None:
        assert parse_subscription_list({"user_id": "   "}).user_id is None

    def test_a_repeated_parameter_uses_the_first_value(self) -> None:
        assert parse_subscription_list({"user_id": ["alice", "bob"]}).user_id == "alice"


class TestParseCreate:
    def test_a_valid_body(self) -> None:
        request = parse_subscription_create(
            {
                "stream": " general ",
                "mode": "queue",
                "filter": {"msg_type": "text", "schema_version": 1, "include_own": True},
                "user_id": " alice ",
            }
        )
        assert request == SubscriptionCreateRequest(
            stream="general",
            mode="queue",
            filter={"msg_type": "text", "schema_version": 1, "include_own": True},
            user_id="alice",
        )

    def test_defaults(self) -> None:
        request = parse_subscription_create({"stream": "general"})
        assert request.mode == "pull"
        assert request.filter is None
        assert request.user_id is None

    @pytest.mark.parametrize("mode", ["pull", "queue", "stream"])
    def test_each_mode_is_accepted(self, mode: str) -> None:
        assert parse_subscription_create({"stream": "general", "mode": mode}).mode == mode

    def test_an_explicit_null_mode_defaults_to_pull(self) -> None:
        assert parse_subscription_create({"stream": "general", "mode": None}).mode == "pull"

    @pytest.mark.parametrize("mode", ["", "push", "PULL", 1, True])
    def test_an_invalid_mode_is_rejected(self, mode) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": "general", "mode": mode})
        assert exc.value.field == "mode"

    @pytest.mark.parametrize("body", [None, [], "subscription", 3])
    def test_a_non_object_body_is_rejected(self, body) -> None:
        with pytest.raises(ContractError):
            parse_subscription_create(body)

    @pytest.mark.parametrize("stream", [None, "", "   ", 1, "\n", "x" * 257])
    def test_stream_must_be_a_short_printable_name(self, stream) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": stream})
        assert exc.value.field == "stream"

    def test_a_stream_of_the_maximum_length_is_accepted(self) -> None:
        stream = "c" * 256
        assert parse_subscription_create({"stream": stream}).stream == stream

    def test_an_empty_filter_becomes_none(self) -> None:
        assert parse_subscription_create({"stream": "general", "filter": {}}).filter is None

    @pytest.mark.parametrize("filter", [[], "msg_type", 1, [["msg_type", "text"]]])
    def test_filter_must_be_an_object(self, filter) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": "general", "filter": filter})
        assert exc.value.field == "filter"

    def test_an_unknown_filter_key_is_rejected(self) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": "general", "filter": {"unknown": "x"}})
        assert exc.value.field == "filter.unknown"

    def test_too_many_filter_keys_are_rejected(self) -> None:
        too_many = {f"key{n}": "x" for n in range(33)}
        with pytest.raises(ContractError, match="more than 32 keys") as exc:
            parse_subscription_create({"stream": "general", "filter": too_many})
        assert exc.value.field == "filter"

    def test_a_filter_value_of_the_maximum_length_is_accepted(self) -> None:
        value = "x" * 256
        request = parse_subscription_create({"stream": "general", "filter": {"msg_type": value}})
        assert request.filter == {"msg_type": value}

    def test_a_filter_value_that_is_too_long_is_rejected(self) -> None:
        with pytest.raises(ContractError, match="'filter.msg_type' is too long") as exc:
            parse_subscription_create({"stream": "general", "filter": {"msg_type": "x" * 257}})
        assert exc.value.field == "filter.msg_type"

    @pytest.mark.parametrize("value", [None, [], {}, 1.5])
    def test_a_filter_value_must_be_scalar(self, value) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": "general", "filter": {"msg_type": value}})
        assert exc.value.field == "filter.msg_type"

    @pytest.mark.parametrize("user_id", [7, ["alice"], {"id": "alice"}])
    def test_user_id_must_be_a_string(self, user_id) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_create({"stream": "general", "user_id": user_id})
        assert exc.value.field == "user_id"

    def test_blank_user_id_is_none(self) -> None:
        assert parse_subscription_create({"stream": "general", "user_id": "  "}).user_id is None


class TestParseAdvance:
    def test_a_valid_body(self) -> None:
        request = parse_subscription_advance({"cursor": ID, "user_id": " alice "})
        assert request == SubscriptionAdvanceRequest(cursor=ID, user_id="alice")

    @pytest.mark.parametrize("cursor", ["a", "x" * 128, "01a2-0001", "a_b-C9"])
    def test_message_id_boundaries_are_accepted(self, cursor: str) -> None:
        assert parse_subscription_advance({"cursor": cursor}).cursor == cursor

    @pytest.mark.parametrize("cursor", [None, 1, ["x"], "", "has space", "a/b", "é", "x" * 129])
    def test_cursor_must_be_a_message_id(self, cursor) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_advance({"cursor": cursor})
        assert exc.value.field == "cursor"

    @pytest.mark.parametrize("body", [None, [], "subscription", 3])
    def test_a_non_object_body_is_rejected(self, body) -> None:
        with pytest.raises(ContractError):
            parse_subscription_advance(body)

    @pytest.mark.parametrize("user_id", [7, ["alice"], {"id": "alice"}])
    def test_user_id_must_be_a_string(self, user_id) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_advance({"cursor": ID, "user_id": user_id})
        assert exc.value.field == "user_id"

    def test_blank_user_id_is_none(self) -> None:
        assert parse_subscription_advance({"cursor": ID, "user_id": "  "}).user_id is None


class TestParseId:
    @pytest.mark.parametrize("subscription_id", ["a", "x" * 128, ID, "a_b-C9"])
    def test_valid_ids_are_accepted(self, subscription_id: str) -> None:
        assert parse_subscription_id(subscription_id) == subscription_id

    @pytest.mark.parametrize("subscription_id", [None, "", 1, "has space", "a/b", "é", "x" * 129])
    def test_invalid_ids_are_rejected(self, subscription_id) -> None:
        with pytest.raises(ContractError) as exc:
            parse_subscription_id(subscription_id)
        assert exc.value.field == "subscription_id"


def _subscription(**overrides) -> Subscription:
    fields = {
        "id": ID,
        "user_id": "alice",
        "session_id": "s1",
        "stream": "general",
        "mode": "pull",
        "filter": {"msg_type": "text"},
        "cursor": ID,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-02T00:00:00+00:00",
    }
    fields.update(overrides)
    return Subscription(**fields)


def _subscription_dict(**overrides) -> dict:
    fields = {
        "id": ID,
        "user_id": "alice",
        "session_id": "s1",
        "stream": "general",
        "mode": "pull",
        "filter": {"msg_type": "text"},
        "cursor": ID,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-02T00:00:00+00:00",
    }
    fields.update(overrides)
    return fields


class TestWireDocuments:
    def test_one_subscription_serializes_every_field(self) -> None:
        assert SubscriptionResult(subscription=_subscription()).to_dict() == {
            "subscription": _subscription_dict()
        }

    def test_a_subscription_list_serializes_in_order(self) -> None:
        second = _subscription(id="sub-2", stream="jobs", mode="queue", filter=None)
        document = SubscriptionsResult(subscriptions=[_subscription(), second]).to_dict()
        assert document == {
            "subscriptions": [
                _subscription_dict(),
                _subscription_dict(
                    id="sub-2",
                    stream="jobs",
                    mode="queue",
                    filter=None,
                ),
            ]
        }
        assert [item["id"] for item in document["subscriptions"]] == [ID, "sub-2"]
