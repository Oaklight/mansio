"""Stream pattern grammar and stream registry contract helpers."""

from __future__ import annotations

import pytest
from mansio_core.contracts import ContractError, parse_streams
from mansio_core.types import (
    is_valid_namespace_name,
    looks_like_stream_pattern,
    parse_stream_pattern,
)


@pytest.mark.parametrize(
    ("selector", "template", "target", "wildcard"),
    [
        ("project:team/*", "project", "team", False),
        ("tenant:acme/*", "tenant", "acme", False),
        ("self:alice/*", "self", "alice", False),
        ("project:*/*", "project", "*", True),
    ],
)
def test_valid_patterns_parse(selector: str, template: str, target: str, wildcard: bool) -> None:
    pattern = parse_stream_pattern(selector)
    assert pattern.template == template
    assert pattern.target == target
    assert pattern.wildcard is wildcard
    assert pattern.selector == selector


@pytest.mark.parametrize(
    "selector",
    [
        "project:team/coordination",
        "project:team/**",
        "project:team/foo*",
        "project:tea*/*",
        "project:team/*/*",
        "ns:team/*",
        "project:/*",
        "dm:alice:bob/*",
        "broadcast:news/*",
        "_system:agents/*",
        "self:*/*",
        "tenant:*/*",
        "self:Bad_User/*",
        "project:bad--name/*",
        "tenant:a/*",
        "tenant:-bad/*",
        "tenant:acme-/*",
        "tenant:ACME/*",
        "project:team/*/x",
        "",
        "project:team",
    ],
)
def test_invalid_patterns_are_rejected(selector: str) -> None:
    with pytest.raises(ValueError):
        parse_stream_pattern(selector)


def test_pattern_matches_namespaces_not_raw_channel_names() -> None:
    pattern = parse_stream_pattern("project:team/*")
    assert pattern.matches_namespace("project:team")
    assert not pattern.matches_namespace("project:other")
    assert not pattern.matches_namespace("project:team-extra")
    assert not pattern.matches_namespace(None)

    wildcard = parse_stream_pattern("project:*/*")
    assert wildcard.matches_namespace("project:alpha")
    assert not wildcard.matches_namespace("tenant:alpha")
    assert not wildcard.matches_namespace("self:alpha")


def test_looks_like_stream_pattern_only_flags_star() -> None:
    assert looks_like_stream_pattern("project:team/*")
    assert looks_like_stream_pattern("foo*")
    assert not looks_like_stream_pattern("project:team/coordination")


def test_namespace_validation() -> None:
    assert is_valid_namespace_name("project:team")
    assert is_valid_namespace_name("tenant:acme")
    assert is_valid_namespace_name("self:alice")
    assert not is_valid_namespace_name("project:*")
    assert not is_valid_namespace_name("dm:alice:bob")
    assert not is_valid_namespace_name("general")


def test_parse_streams_filters_and_validates() -> None:
    request = parse_streams({"namespace": "project:team", "type": "queue"})
    assert request.namespace == "project:team"
    assert request.type == "queue"
    assert parse_streams({}).namespace is None

    for params in (
        {"namespace": "bad"},
        {"namespace": "project:*"},
        {"namespace": ""},
        {"type": "unknown"},
        {"type": ""},
    ):
        with pytest.raises(ContractError):
            parse_streams(params)
