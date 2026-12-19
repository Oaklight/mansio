"""Tests for channel name validation in ``mansio.operations.validation``.

Verifies:
- Policy streams are ``<namespace>/<stream>``; a plain name is rejected
- Namespace grammar for project, ``self:<user>`` and ``tenant:<account>``
- Stream grammar (length, character set, no ``..``)
- Reserved structural prefixes keep their own grammar
- Legacy ``notebook:`` / ``memory:`` prefixes are gone
"""

from __future__ import annotations

import pytest
from mansio.operations import OperationError
from mansio.operations.validation import validate_channel_name


def _assert_rejected(name: str) -> None:
    with pytest.raises(OperationError) as exc:
        validate_channel_name(name)
    assert exc.value.kind == "bad_request"


class TestValidateChannelName:
    """Unit tests for validate_channel_name."""

    # --- Valid policy streams ---

    @pytest.mark.parametrize(
        "name",
        [
            "project:team/abc",  # minimum stream length
            "project:team/general",  # typical name
            "project:team/dev-log",  # hyphens
            "project:team/test.channel",  # dots
            "project:team/test_channel",  # underscores
            "project:team/" + "a" * 64,  # maximum stream length accepted by the regex
            "project:team/ab1",  # starts with a letter, ends with a digit
            "project:team/1starts-digit",  # stream may start with a digit
            "project:team/my_test.chan-1",  # mixed separators
            "self:alice/notebook",
            "tenant:acme/roster",
        ],
    )
    def test_valid_policy_stream(self, name: str) -> None:
        validate_channel_name(name)

    # --- Invalid: plain names ---

    @pytest.mark.parametrize(
        "name",
        [
            "abc",
            "general",
            "dev-log",
            "a" * 64,
            "UPPERCASE",
            "café",
            "中文频道",
        ],
    )
    def test_plain_names_are_rejected(self, name: str) -> None:
        _assert_rejected(name)

    # --- Invalid: length ---

    @pytest.mark.parametrize(
        "name",
        [
            "",
            "/",
            "project:team/",
            "/stream",
            "project:" + "a" * 65 + "/stream",
            "project:team/" + "a" * 65,
            "project:" + "a" * 100 + "/" + "b" * 100,
        ],
    )
    def test_reject_bad_length(self, name: str) -> None:
        _assert_rejected(name)

    # --- Invalid: bad namespace ---

    @pytest.mark.parametrize(
        "name",
        [
            "team/stream",  # bare namespace without a template prefix
            "project:1team/stream",  # namespace starts with a digit
            "project:-team/stream",  # namespace starts with a hyphen
            "project:.team/stream",  # namespace starts with a dot
            "project:_team/stream",  # namespace starts with an underscore
            "project:team-/stream",  # namespace ends with a hyphen
            "project:team./stream",  # namespace ends with a dot
            "project:team_/stream",  # namespace ends with an underscore
            "project:team--name/stream",  # consecutive hyphens
            "project:TEAM/stream",  # uppercase namespace
            "project:has spaces/stream",
            "project:team:other/stream",  # unknown colon prefix
            "self:/stream",  # empty self user
            "self:Alice/stream",  # invalid user id
            "tenant:/stream",  # empty tenant account
            "tenant:ACME/stream",  # uppercase account
        ],
    )
    def test_reject_bad_namespace(self, name: str) -> None:
        _assert_rejected(name)

    # --- Invalid: bad stream ---

    @pytest.mark.parametrize(
        "name",
        [
            "project:team/test::double",
            "project:team/test..double",
            "project:team/has spaces",
            "project:team/has\ttab",
            "project:team/UPPER",
            "project:team/stream:",
        ],
    )
    def test_reject_bad_stream(self, name: str) -> None:
        _assert_rejected(name)

    # --- Reserved prefixes pass name validation (auth enforced elsewhere) ---

    def test_reserved_prefix_passes_name_validation(self) -> None:
        """broadcast: is admin-only, but validate_channel_name only checks format.

        The publish operation enforces the ACL rule.
        """
        validate_channel_name("broadcast:test")

    # --- Valid structural channels ---

    @pytest.mark.parametrize(
        "name",
        [
            "_system:agents",
            "dm:alice:bob",
            "broadcast:releases",
        ],
    )
    def test_valid_structural_channel(self, name: str) -> None:
        validate_channel_name(name)

    # --- Removed private prefixes ---

    @pytest.mark.parametrize("name", ["notebook:elena", "memory:elena"])
    def test_legacy_private_prefixes_are_rejected(self, name: str) -> None:
        _assert_rejected(name)

    # --- Invalid: trailing newline ---

    @pytest.mark.parametrize(
        "name",
        [
            "project:team/general\n",
            "_system:agents\n",
            "broadcast:releases\n",
            "dm:alice:bob\n",
        ],
    )
    def test_reject_trailing_newline(self, name: str) -> None:
        """#384: a ``$`` anchor also matches before a trailing newline."""
        _assert_rejected(name)

    # --- Boundary: exactly 64 chars in the stream ---

    def test_stream_length_boundary(self) -> None:
        """The stream segment accepts 64 chars; 65 is rejected."""
        validate_channel_name("project:team/" + "a" * 64)
        _assert_rejected("project:team/" + "a" * 65)
