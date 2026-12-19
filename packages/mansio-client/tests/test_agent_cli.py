"""Tests for the agent CLI flags added by the agent communication layer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from mansio_client.agent import cli, config, file_surface, runtimes
from mansio_client.agent.cli import _build_parser, main
from mansio_core.types import Message

_ENV_NAMES = ("MANSIO_URL", "MANSIO_USER_ID", "MANSIO_TOKEN", "MANSIO_CHANNELS")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _write_result(path: Path) -> config.WriteResult:
    """Return a fake write result for *path*."""
    return config.WriteResult(path=path, changed=True, diff=f"wrote: {path}\n")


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


def test_install_and_uninstall_parser_accept_both_scope_and_scoped_channels() -> None:
    args = _build_parser().parse_args(
        [
            "install",
            "codex",
            "--scope",
            "both",
            "--project-channels",
            "project:demo/general",
            "--user-channels",
            "user:demo/shared",
        ]
    )
    assert args.scope == "both"
    assert args.project_channels == "project:demo/general"
    assert args.user_channels == "user:demo/shared"

    removal = _build_parser().parse_args(["uninstall", "codex", "--scope", "both"])
    assert removal.scope == "both"


def test_install_both_writes_both_config_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))

    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--id",
            "agent-both-1",
            "--project-channels",
            "project:demo/general",
            "--user-channels",
            "user:demo/shared",
        ]
    )

    project_mcp = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))
    user_mcp = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    for data in (project_mcp, user_mcp):
        assert data["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"] == "agent-both-1"
    project_data = json.loads((project / ".claude" / "settings.json").read_text(encoding="utf-8"))
    user_data = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    project_command = project_data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    user_command = user_data["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert "project:demo/general" in project_command
    assert "user:demo/shared" in user_command
    assert "user id: agent-both-1" in capsys.readouterr().out


def test_install_both_shares_identity_but_reads_each_scope_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str, str | None, str]] = []
    ids = {"project": "project-agent-1", "user": "user-agent-1"}
    tokens = {"project": "token-project", "user": "token-user"}

    def fake_install(spec: object, scope: str, **kwargs: object) -> list[config.WriteResult]:
        seen.append((scope, str(kwargs["token"]), kwargs["channels"], str(kwargs["user_id"])))
        return [_write_result(tmp_path / f"{scope}.json")]

    monkeypatch.setattr(runtimes, "install", fake_install)
    monkeypatch.setattr(runtimes, "read_user_id", lambda spec, scope: ids[scope])
    monkeypatch.setattr(runtimes, "read_token", lambda spec, scope: tokens[scope])

    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--project-channels",
            "project:demo/general",
            "--user-channels",
            "user:demo/shared",
        ]
    )

    assert seen == [
        ("project", "token-project", "project:demo/general", "project-agent-1"),
        ("user", "token-user", "user:demo/shared", "project-agent-1"),
    ]


def test_scoped_channels_fall_back_to_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str | None]] = []

    def fake_install(spec: object, scope: str, **kwargs: object) -> list[config.WriteResult]:
        seen.append((scope, kwargs["channels"]))
        return [_write_result(tmp_path / f"{scope}.json")]

    monkeypatch.setattr(runtimes, "install", fake_install)
    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--id",
            "agent-both-2",
            "--channels",
            "project:demo/general",
            "--user-channels",
            "user:demo/shared",
        ]
    )
    assert seen == [
        ("project", "project:demo/general"),
        ("user", "user:demo/shared"),
    ]


@pytest.mark.parametrize(
    "extra",
    [
        [],
        ["--channels", "project:demo/general"],
        [
            "--project-channels",
            "project:demo/general",
            "--user-channels",
            "project:demo/general",
        ],
    ],
)
def test_both_warns_when_effective_channels_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    monkeypatch.setattr(
        runtimes,
        "install",
        lambda spec, scope, **kwargs: [_write_result(tmp_path / f"{scope}.json")],
    )
    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--id",
            "agent-both-3",
            *extra,
        ]
    )
    error = capsys.readouterr().err
    assert "warning:" in error
    assert "same traffic" in error


def test_both_does_not_warn_when_channels_differ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        runtimes,
        "install",
        lambda spec, scope, **kwargs: [_write_result(tmp_path / f"{scope}.json")],
    )
    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--id",
            "agent-both-4",
            "--project-channels",
            "project:demo/general",
            "--user-channels",
            "user:demo/shared",
        ]
    )
    assert capsys.readouterr().err == ""


def test_single_scope_install_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def fake_install(spec: object, scope: str, **kwargs: object) -> list[config.WriteResult]:
        seen.append(scope)
        return [_write_result(tmp_path / f"{scope}.json")]

    monkeypatch.setattr(runtimes, "install", fake_install)
    main(
        [
            "install",
            "claude-code",
            "--scope",
            "user",
            "--url",
            "http://x",
            "--id",
            "agent-user-1",
            "--channels",
            "user:demo/shared",
        ]
    )
    assert seen == ["user"]
    assert capsys.readouterr().err == ""


def test_uninstall_both_removes_both_configs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "project"
    home = tmp_path / "home"
    project.mkdir()
    home.mkdir()
    monkeypatch.chdir(project)
    monkeypatch.setenv("HOME", str(home))
    main(
        [
            "install",
            "claude-code",
            "--scope",
            "both",
            "--url",
            "http://x",
            "--id",
            "agent-both-5",
        ]
    )
    spec = runtimes.get_runtime("claude-code")
    assert runtimes.has_installed_hook(spec, "project", cwd=project)
    assert runtimes.has_installed_hook(spec, "user", cwd=project)

    main(["uninstall", "claude-code", "--scope", "both"])

    assert not runtimes.has_installed_hook(spec, "project", cwd=project)
    assert not runtimes.has_installed_hook(spec, "user", cwd=project)


def test_uninstall_both_prints_combined_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def fake_uninstall(spec: object, scope: str, **kwargs: object) -> list[config.WriteResult]:
        seen.append(scope)
        return [_write_result(tmp_path / f"{scope}.json")]

    monkeypatch.setattr(runtimes, "uninstall", fake_uninstall)
    main(["uninstall", "codex", "--scope", "both"])
    output = capsys.readouterr().out
    assert seen == ["project", "user"]
    assert "project.json" in output
    assert "user.json" in output
