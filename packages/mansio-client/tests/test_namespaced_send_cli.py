"""Tests for namespaced send resolution in the CLI and MCP tool handlers."""

from __future__ import annotations

import argparse

import pytest
from mansio_client import cli, mcp


class FakeClient:
    """Client stub exposing only channel listing and sending."""

    def __init__(self, channels: list[str]) -> None:
        self.channels = channels
        self.sent: tuple[str, str] | None = None

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return list(self.channels)

    def channel_send(self, channel: str, content: str, **_kwargs: object) -> str:
        self.sent = (channel, content)
        return "msg-1"


def test_cli_send_resolves_plain_name(capsys: pytest.CaptureFixture[str]) -> None:
    client = FakeClient(["project:p/agents", "coordination"])
    args = argparse.Namespace(channel="agents", message="hi", msg_type="chat", intent=None)
    cli._cmd_send(args, client)
    assert client.sent == ("project:p/agents", "hi")
    assert "msg-1" in capsys.readouterr().out


def test_cli_send_rejects_plain_name_without_match(
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = FakeClient(["coordination"])
    args = argparse.Namespace(channel="agents", message="hi", msg_type="chat", intent=None)
    with pytest.raises(SystemExit) as excinfo:
        cli._cmd_send(args, client)
    assert excinfo.value.code == 1
    assert "namespace" in capsys.readouterr().err.lower()
    assert client.sent is None


def test_mcp_send_uses_resolver() -> None:
    client = FakeClient(["project:p/agents"])
    result = mcp._tool_send(client, {"channel": "agents", "content": "hi"})
    assert result == {"message_id": "msg-1"}
    assert client.sent == ("project:p/agents", "hi")
