"""Tests for the agent CLI flags added by the agent communication layer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent import cli, file_surface, runtimes
from mansio_client.agent.cli import _build_parser, main
from mansio_core.types import Message


def test_install_parser_has_no_mcp_and_file_runtime() -> None:
    args = _build_parser().parse_args(
        ["install", "file", "--url", "http://x", "--id", "file-demo-1", "--no-mcp"]
    )
    assert args.no_mcp is True
    assert args.runtime == "file"


def test_file_bridge_parser_accepts_sync_flags() -> None:
    args = _build_parser().parse_args(
        ["file-bridge", "--workspace", ".", "--channels", "project:example/general", "--once"]
    )
    assert args.workspace == "."
    assert args.once is True


class FakeClient:
    """Client used by the file-bridge CLI command."""

    def __init__(self, *_: Any, **__: Any) -> None:
        self.closed = False

    def channel_send(self, channel: str, content: str, **_: Any) -> str:
        return "bus-1"

    def channel_poll(self, channel: str) -> list[Message]:
        return []

    def channel_list(self, *, detail: bool = False, include_system: bool = False) -> list[str]:
        return []

    def close(self) -> None:
        self.closed = True


def test_file_bridge_once_publishes_the_outbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "MansioClient", FakeClient)
    _, outbox = file_surface.paths(tmp_path)
    file_surface.append(
        outbox,
        file_surface.FileMessage(id="out-1", channel="agents", sender="a", content="ping"),
    )

    main(["file-bridge", "--once", "--url", "http://x", "--id", "agent-a"])

    assert "published: 1" in capsys.readouterr().out
    assert file_surface.read(outbox)[0].bridged is True


def test_file_bridge_requires_a_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("MANSIO_URL", "MANSIO_USER_ID", "MANSIO_TOKEN", "PIAZZA_URL", "PIAZZA_AGENT_ID"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(SystemExit) as exc:
        main(["file-bridge", "--once"])
    assert exc.value.code == 1
    assert "--url and --id are required" in capsys.readouterr().err


def test_file_runtime_has_no_wake_hook_config() -> None:
    args = _build_parser().parse_args(
        ["install", "file", "--url", "http://x", "--id", "file-demo-1"]
    )
    spec = runtimes.get_runtime("file")
    assert cli._wake_config(args, spec) is None


def test_install_file_runtime_writes_manifest_and_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "workspace"
    target.mkdir()
    monkeypatch.chdir(target)
    main(["install", "file", "--url", "http://x", "--id", "file-demo-1"])

    local = json.loads((target / ".mansio" / "config.json").read_text(encoding="utf-8"))
    assert local["MANSIO_URL"] == "http://x"
    assert local["tool_surface"] == "file"
    assert local["wake"] == "next_turn_only"
    hooks = json.loads((target / ".mansio" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"] == (
        "mansio-agent poll --format plain"
    )
    skill = (target / ".mansio" / "SKILL.md").read_text(encoding="utf-8")
    assert "mansio_send" in skill
