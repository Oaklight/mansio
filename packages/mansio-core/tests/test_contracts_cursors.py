"""Cursor contracts: query and body parsing, and the wire documents."""

from __future__ import annotations

import pytest
from mansio_core.contracts import (
    ContractError,
    CursorGetRequest,
    CursorGetResult,
    CursorPutRequest,
    CursorPutResult,
    parse_cursor_get,
    parse_cursor_put,
)

ID = "01a24696-0828-74ec-897a-a5d5934367e2"


class TestParseGet:
    def test_no_user_id_is_none(self) -> None:
        assert parse_cursor_get({}) == CursorGetRequest(user_id=None)

    def test_user_id_is_stripped(self) -> None:
        assert parse_cursor_get({"user_id": " alice "}).user_id == "alice"

    def test_blank_user_id_is_none(self) -> None:
        assert parse_cursor_get({"user_id": "   "}).user_id is None

    def test_a_repeated_parameter_uses_the_first_value(self) -> None:
        assert parse_cursor_get({"user_id": ["alice", "bob"]}).user_id == "alice"


class TestParsePut:
    def test_a_valid_body(self) -> None:
        request = parse_cursor_put(
            {"user_id": " alice ", "cursors": {"general": ID, "dm:a:b": "x"}}
        )
        assert request == CursorPutRequest(cursors={"general": ID, "dm:a:b": "x"}, user_id="alice")

    def test_user_id_is_optional(self) -> None:
        assert parse_cursor_put({"cursors": {"general": ID}}).user_id is None

    def test_an_empty_map_is_valid(self) -> None:
        assert parse_cursor_put({"cursors": {}}).cursors == {}

    @pytest.mark.parametrize("body", [None, [], "cursors", 3])
    def test_a_non_object_body_is_rejected(self, body) -> None:
        with pytest.raises(ContractError):
            parse_cursor_put(body)

    @pytest.mark.parametrize("cursors", [None, [], "x", 1, [["general", ID]]])
    def test_cursors_must_be_an_object(self, cursors) -> None:
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"cursors": cursors})
        assert exc.value.field == "cursors"

    def test_a_missing_cursors_field_is_rejected(self) -> None:
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"user_id": "alice"})
        assert exc.value.field == "cursors"

    @pytest.mark.parametrize("cursor", [1, None, ["x"], "", "has space", "a/b", "é", "x" * 129])
    def test_a_cursor_must_be_a_message_id(self, cursor) -> None:
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"cursors": {"general": cursor}})
        assert exc.value.field == "cursors"

    @pytest.mark.parametrize("cursor", ["a", "x" * 128, "01a2-0001", "a_b-C9"])
    def test_message_id_boundaries_are_accepted(self, cursor) -> None:
        assert parse_cursor_put({"cursors": {"general": cursor}}).cursors == {"general": cursor}

    @pytest.mark.parametrize("channel", ["", "x" * 257, "bad\nname", "bad\tname", "bad\x00name"])
    def test_a_channel_must_be_a_short_printable_name(self, channel) -> None:
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"cursors": {channel: ID}})
        assert exc.value.field == "cursors"

    def test_a_channel_of_the_maximum_length_is_accepted(self) -> None:
        channel = "c" * 256
        assert parse_cursor_put({"cursors": {channel: ID}}).cursors == {channel: ID}

    def test_the_channel_count_boundary(self) -> None:
        at_limit = {f"c{n}": ID for n in range(1000)}
        assert len(parse_cursor_put({"cursors": at_limit}).cursors) == 1000
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"cursors": {**at_limit, "one-more": ID}})
        assert exc.value.field == "cursors"

    @pytest.mark.parametrize("user_id", [7, ["alice"], {"id": "alice"}])
    def test_user_id_must_be_a_string(self, user_id) -> None:
        with pytest.raises(ContractError) as exc:
            parse_cursor_put({"cursors": {}, "user_id": user_id})
        assert exc.value.field == "user_id"

    def test_blank_user_id_is_none(self) -> None:
        assert parse_cursor_put({"cursors": {}, "user_id": "  "}).user_id is None


class TestWireDocuments:
    def test_results_serialize_the_map_under_cursors(self) -> None:
        assert CursorGetResult(cursors={"general": ID}).to_dict() == {"cursors": {"general": ID}}
        assert CursorPutResult(cursors={}).to_dict() == {"cursors": {}}
