"""End-to-end tests for ``mansio-agent install`` and ``uninstall``."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from mansio_client.agent import cli, config, runtimes
from mansio_client.agent.cli import main
from mansio_client.transport import MansioAPIError

_ENV_NAMES = (
    "MANSIO_URL",
    "MANSIO_USER_ID",
    "MANSIO_TOKEN",
    "MANSIO_CHANNELS",
    "MANSIO_AGENT_ID",
    "PIAZZA_URL",
    "PIAZZA_AGENT_ID",
    "PIAZZA_TOKEN",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    monkeypatch.chdir(tmp_path)
    main(list(args))


def test_install_claude_project_writes_entry_and_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://localhost:8742",
        "--id",
        "claude-code-demo-1",
    )
    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entry = data["mcpServers"]["mansio"]
    assert entry["command"] == "mansio-mcp"
    assert entry["args"] == []
    assert entry["env"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "claude-code-demo-1",
    }
    hook = data["hooks"]["SessionStart"][0]["hooks"][0]
    assert hook == {
        "type": "command",
        "command": "mansio-agent poll --format claude",
        "timeout": 15,
    }


def test_reinstall_is_idempotent_and_makes_no_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ("install", "claude-code", "--url", "http://localhost:8742", "--id", "id-demo-1")
    _run(tmp_path, monkeypatch, *args)
    path = tmp_path / ".claude" / "settings.json"
    before = path.read_text(encoding="utf-8")

    _run(tmp_path, monkeypatch, *args)

    assert path.read_text(encoding="utf-8") == before
    assert not (tmp_path / ".claude" / "settings.json.bak").exists()


def test_dry_run_writes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://localhost:8742",
        "--id",
        "claude-code-demo-1",
        "--dry-run",
    )
    out = capsys.readouterr().out
    assert "+++ " in out
    assert "claude-code-demo-1" in out
    assert not (tmp_path / ".claude").exists()


def test_token_not_written_without_write_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://localhost:8742",
        "--id",
        "claude-code-demo-1",
        "--token",
        "secret-token",
    )
    path = tmp_path / ".claude" / "settings.json"
    assert "secret-token" not in path.read_text(encoding="utf-8")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "MANSIO_TOKEN" not in data["mcpServers"]["mansio"]["env"]


def test_write_token_writes_value_and_private_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://localhost:8742",
        "--id",
        "claude-code-demo-1",
        "--token",
        "secret-token",
        "--write-token",
    )
    path = tmp_path / ".claude" / "settings.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["mansio"]["env"]["MANSIO_TOKEN"] == "secret-token"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_dry_run_redacts_the_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://x",
        "--id",
        "id-demo-1",
        "--token",
        "secret-token",
        "--write-token",
        "--dry-run",
    )
    out = capsys.readouterr().out
    assert "<redacted>" in out
    assert "secret-token" not in out


def test_install_codex_writes_config_and_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "codex",
        "--url",
        "http://localhost:8742",
        "--id",
        "codex-demo-1",
    )
    config_text = (tmp_path / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.mansio]" in config_text
    assert 'command = "mansio-mcp"' in config_text
    assert 'MANSIO_USER_ID = "codex-demo-1"' in config_text
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    hook = hooks["hooks"]["SessionStart"][0]["hooks"][0]
    assert hook["command"] == "mansio-agent poll --format codex"


def test_install_codex_preserves_unrelated_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".codex" / "config.toml"
    path.parent.mkdir()
    path.write_text('# keep\nmodel = "gpt-5"\n\n[other]\nkeep = "me"\n', encoding="utf-8")

    _run(tmp_path, monkeypatch, "install", "codex", "--url", "http://x", "--id", "codex-demo-1")

    text = path.read_text(encoding="utf-8")
    assert "# keep" in text
    assert 'model = "gpt-5"' in text
    assert "[other]" in text
    assert 'keep = "me"' in text


def test_uninstall_removes_only_our_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"mcpServers": {"other": {"command": "x"}}, "other": True}),
        encoding="utf-8",
    )
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")

    _run(tmp_path, monkeypatch, "uninstall", "claude-code")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"] == {"other": {"command": "x"}}
    assert data["other"] is True
    assert "hooks" not in data


def test_invalid_user_id_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "Bad ID",
        )
    assert exc.value.code == 1
    assert "invalid user id" in capsys.readouterr().err


def test_write_token_requires_token(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "id-demo-1",
            "--write-token",
        )
    assert exc.value.code == 1


def test_token_and_token_env_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANSIO_TOKEN", "env-token")
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "id-demo-1",
            "--token",
            "secret",
            "--token-env",
        )
    assert exc.value.code == 1


def test_token_env_missing_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "id-demo-1",
            "--token-env",
        )
    assert exc.value.code == 1


def test_user_scope_uses_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "claude-code-demo-1",
    )
    assert (tmp_path / ".claude" / "settings.json").exists()


def test_generated_id_is_reused_on_rerun(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x")
    first = runtimes.read_user_id(runtimes.RUNTIMES["claude-code"], "project")
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x")
    assert runtimes.read_user_id(runtimes.RUNTIMES["claude-code"], "project") == first


def test_generated_id_avoids_a_collision_in_the_other_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    project_root = tmp_path / "project"
    project_root.mkdir()
    project_id = "claude-code-project-1"
    _run(
        project_root,
        monkeypatch,
        "install",
        "claude-code",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        project_id,
    )

    _run(project_root, monkeypatch, "install", "claude-code", "--url", "http://x")

    user_id = runtimes.read_user_id(runtimes.RUNTIMES["claude-code"], "project", cwd=project_root)
    assert user_id is not None
    assert user_id != project_id
    assert user_id.endswith("-2")


def test_create_channel_403_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def deny(self, *args, **kwargs):
        raise MansioAPIError(403, "denied")

    monkeypatch.setattr(cli.HttpTransport, "channel_create", deny)

    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "claude-code-demo-1",
            "--create-channel",
        )
    assert exc.value.code == 1
    assert "permission denied" in capsys.readouterr().err


def test_backup_keeps_the_pre_install_file_through_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".claude" / "settings.json"
    path.parent.mkdir()
    original = json.dumps({"mcpServers": {"other": {"command": "x"}}}) + "\n"
    path.write_text(original, encoding="utf-8")
    backup = path.with_name("settings.json.bak")

    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")
    assert backup.read_text(encoding="utf-8") == original
    assert f"backup: {backup}" in capsys.readouterr().out

    _run(tmp_path, monkeypatch, "uninstall", "claude-code")
    assert backup.read_text(encoding="utf-8") == original
    assert f"backup: {backup}" in capsys.readouterr().out


def _wake_hooks(data: dict) -> list[dict]:
    return [
        hook
        for group in data.get("hooks", {}).get("Stop", [])
        for hook in group.get("hooks", [])
        if config.is_mansio_wake_hook(hook)
    ]


def test_install_claude_writes_stop_wake_hook_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    hooks = _wake_hooks(data)
    assert len(hooks) == 1
    entry = hooks[0]
    assert entry["command"] == "mansio-agent"
    assert entry["asyncRewake"] is True
    assert entry["timeout"] == 86400
    assert entry["args"] == [
        "watch",
        "--format",
        "claude",
        "--timeout",
        "86390",
        "--arm-at-head",
    ]


def test_install_no_wake_omits_the_stop_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://x",
        "--id",
        "id-demo-1",
        "--no-wake",
    )

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert _wake_hooks(data) == []
    assert data["hooks"]["SessionStart"]


def test_reinstall_no_wake_removes_a_previously_installed_stop_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ("install", "claude-code", "--url", "http://x", "--id", "id-demo-1")
    _run(tmp_path, monkeypatch, *args)
    assert _wake_hooks(
        json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    )

    _run(tmp_path, monkeypatch, *args, "--no-wake")

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert _wake_hooks(data) == []
    assert data["hooks"]["SessionStart"]


def test_install_wake_channels_and_timeouts_are_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "claude-code",
        "--url",
        "http://x",
        "--id",
        "id-demo-1",
        "--wake-channels",
        "dm:claude:peer,coordination",
        "--wake-timeout",
        "30",
        "--wake-host-timeout",
        "45",
    )

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    entry = _wake_hooks(data)[0]
    assert entry["args"] == [
        "watch",
        "--format",
        "claude",
        "--channels",
        "dm:claude:peer,coordination",
        "--timeout",
        "30",
        "--arm-at-head",
    ]
    assert entry["timeout"] == 45


def test_install_rejects_a_wake_host_timeout_not_larger_than_the_watcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "id-demo-1",
            "--wake-timeout",
            "30",
            "--wake-host-timeout",
            "30",
        )

    assert exc.value.code == 1
    assert "larger" in capsys.readouterr().err


def test_install_codex_installs_the_stop_hook_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(tmp_path, monkeypatch, "install", "codex", "--url", "http://x", "--id", "id-demo-1")

    assert "warning" not in capsys.readouterr().err
    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert len(_codex_stop_hooks(hooks)) == 1
    assert hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"] == (
        "mansio-agent poll --format codex"
    )


def _codex_stop_hooks(data: dict) -> list[dict]:
    return [
        hook
        for group in data.get("hooks", {}).get("Stop", [])
        for hook in group.get("hooks", [])
        if config.is_mansio_codex_stop_hook(hook)
    ]


def test_install_codex_experimental_stop_hook_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    args = (
        "install",
        "--runtime",
        "codex",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "codex-demo-1",
        "--experimental-stop-hook",
    )
    _run(tmp_path, monkeypatch, *args)
    path = home / ".codex" / "hooks.json"
    before = path.read_text(encoding="utf-8")

    _run(tmp_path, monkeypatch, *args)

    assert path.read_text(encoding="utf-8") == before
    assert not path.with_name("hooks.json.bak").exists()
    data = json.loads(before)
    hooks = _codex_stop_hooks(data)
    assert len(hooks) == 1
    assert hooks[0] == {
        "type": "command",
        "command": "mansio-agent codex-stop-hook",
        "timeout": 600,
        "async": True,
    }
    session_hook = data["hooks"]["SessionStart"][0]["hooks"][0]
    assert session_hook["command"] == "mansio-agent poll --format codex"


def test_install_codex_no_wake_removes_the_stop_hook(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    args = (
        "install",
        "--runtime",
        "codex",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "codex-demo-1",
    )
    _run(tmp_path, monkeypatch, *args)
    assert runtimes.has_codex_stop_hook(runtimes.RUNTIMES["codex"], "user")

    _run(tmp_path, monkeypatch, *args, "--no-wake")

    data = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert _codex_stop_hooks(data) == []
    assert not runtimes.has_codex_stop_hook(runtimes.RUNTIMES["codex"], "user")
    assert data["hooks"]["SessionStart"]


def test_reinstall_preserves_the_installed_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ("install", "claude-code", "--url", "http://x", "--id", "id-demo-1")
    _run(tmp_path, monkeypatch, *args, "--token", "secret-token", "--write-token")
    path = tmp_path / ".claude" / "settings.json"
    assert (
        json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["mansio"]["env"]["MANSIO_TOKEN"]
        == "secret-token"
    )

    _run(tmp_path, monkeypatch, *args)  # no token flag: keep the installed one

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["mansio"]["env"]["MANSIO_TOKEN"] == "secret-token"


def test_codex_reinstall_preserves_the_installed_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = ("install", "codex", "--url", "http://x", "--id", "id-demo-1")
    _run(tmp_path, monkeypatch, *args, "--token", "secret-token", "--write-token")
    path = tmp_path / ".codex" / "config.toml"
    assert 'MANSIO_TOKEN = "secret-token"' in path.read_text(encoding="utf-8")

    _run(tmp_path, monkeypatch, *args)

    assert 'MANSIO_TOKEN = "secret-token"' in path.read_text(encoding="utf-8")


def test_install_codex_experimental_stop_hook_preserves_foreign_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    path = home / ".codex" / "hooks.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": "foreign-session"}]}
                    ],
                    "Stop": [{"hooks": [{"type": "command", "command": "foreign-stop"}]}],
                }
            }
        ),
        encoding="utf-8",
    )

    _run(
        tmp_path,
        monkeypatch,
        "install",
        "--runtime",
        "codex",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "codex-demo-1",
        "--experimental-stop-hook",
    )
    _run(tmp_path, monkeypatch, "uninstall", "codex", "--scope", "user")

    data = json.loads(path.read_text(encoding="utf-8"))
    session = [hook for group in data["hooks"]["SessionStart"] for hook in group["hooks"]]
    stop = [hook for group in data["hooks"]["Stop"] for hook in group["hooks"]]
    assert {"type": "command", "command": "foreign-session"} in session
    assert {"type": "command", "command": "foreign-stop"} in stop
    assert _codex_stop_hooks(data) == []
    assert not runtimes.has_codex_stop_hook(runtimes.RUNTIMES["codex"], "user")


def test_install_codex_experimental_stop_hook_contains_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    token = "secret-codex-token"

    _run(
        tmp_path,
        monkeypatch,
        "install",
        "--runtime",
        "codex",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "codex-demo-1",
        "--token",
        token,
        "--write-token",
        "--experimental-stop-hook",
    )

    data = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    hook = _codex_stop_hooks(data)[0]
    assert hook["command"] == config.CODEX_STOP_HOOK_COMMAND
    assert token not in json.dumps(data)


def test_experimental_stop_hook_rejects_claude_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        _run(
            tmp_path,
            monkeypatch,
            "install",
            "claude-code",
            "--url",
            "http://x",
            "--id",
            "id-demo-1",
            "--experimental-stop-hook",
        )

    assert exc.value.code == 1
    assert "supported only for codex" in capsys.readouterr().err


def test_install_id_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def installed_id() -> str:
        data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
        return data["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"]

    base = ("install", "claude-code", "--url", "http://x")
    monkeypatch.setenv("MANSIO_USER_ID", "env-agent-1")
    _run(tmp_path, monkeypatch, *base)
    assert installed_id() == "env-agent-1"  # env beats generate

    _run(tmp_path, monkeypatch, *base, "--id", "flag-agent-1")
    assert installed_id() == "flag-agent-1"  # flag beats env

    monkeypatch.delenv("MANSIO_USER_ID")
    _run(tmp_path, monkeypatch, *base)
    assert installed_id() == "flag-agent-1"  # installed value beats generate

    monkeypatch.setenv("MANSIO_USER_ID", "env-agent-2")
    _run(tmp_path, monkeypatch, *base)
    assert installed_id() == "env-agent-2"  # env beats the installed value


def test_install_blank_env_user_id_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MANSIO_USER_ID", "   ")
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x")
    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"].startswith("claude-code-")
