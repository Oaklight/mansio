"""Tests for send channel address resolution."""

from __future__ import annotations

from typing import Any

import pytest
from mansio_client.channel_address import ChannelAddressError, resolve_send_channel


class FakeClient:
    """Client that records ``channel_list`` calls and returns fixed names."""

    def __init__(self, channels: list[str]) -> None:
        self.channels = channels
        self.calls: list[dict[str, Any]] = []

    def channel_list(self, **kwargs: Any) -> list[str]:
        """Record keyword arguments and return the configured names."""
        self.calls.append(kwargs)
        return list(self.channels)


@pytest.mark.parametrize(
    "channel",
    [
        "project:mansio/agents",
        "self:alice/notes",
        "tenant:acct-1/general",
        "namespace/stream:with-colon",
    ],
)
def test_namespaced_address_is_unchanged(channel: str) -> None:
    client = FakeClient([])

    assert resolve_send_channel(client, channel) == channel
    assert client.calls == []


@pytest.mark.parametrize(
    "channel",
    [
        "dm:alice:bob",
        "dm:alice:bob:session-1",
        "broadcast:news",
        "_system:cursors:alice",
        "_system:notifications:alice:session-1",
    ],
)
def test_structural_address_is_unchanged(channel: str) -> None:
    client = FakeClient(["project:mansio/agents"])

    assert resolve_send_channel(client, channel) == channel
    assert client.calls == []


def test_plain_name_resolves_to_unique_namespaced_stream() -> None:
    client = FakeClient(
        ["agents", "project:mansio/agents", "project:mansio/general", "team/people"]
    )

    assert resolve_send_channel(client, "agents") == "project:mansio/agents"


def test_channel_list_kwargs_are_exact() -> None:
    client = FakeClient(["project:mansio/agents"])

    resolve_send_channel(client, "agents")

    assert client.calls == [{"detail": False, "include_system": False}]


def test_unknown_plain_name_raises_actionable_error() -> None:
    client = FakeClient(["agents", "project:mansio/general"])

    with pytest.raises(ChannelAddressError) as exc:
        resolve_send_channel(client, "missing")

    message = str(exc.value)
    assert isinstance(exc.value, ValueError)
    assert "missing" in message
    assert "<namespace>/<stream>" in message
    assert "mansio namespace list" in message


def test_ambiguous_plain_name_lists_all_candidates() -> None:
    client = FakeClient(["tenant:b/agents", "agents", "project:a/agents", "project:a/other"])

    with pytest.raises(ChannelAddressError) as exc:
        resolve_send_channel(client, "agents")

    message = str(exc.value)
    assert "agents" in message
    assert "project:a/agents" in message
    assert "tenant:b/agents" in message
    assert "2 visible namespaced streams match" in message
