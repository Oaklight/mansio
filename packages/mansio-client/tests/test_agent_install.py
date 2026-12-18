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
    mcp = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    entry = mcp["mcpServers"]["mansio"]
    assert entry["type"] == "stdio"
    assert entry["command"] == "mansio-mcp"
    assert entry["args"] == []
    assert entry["env"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "claude-code-demo-1",
    }
    assert "mcpServers" not in data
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
    path = tmp_path / ".mcp.json"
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
    path = tmp_path / ".mcp.json"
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
    mcp_path = tmp_path / ".mcp.json"
    mcp_path.write_text(
        json.dumps({"mcpServers": {"other": {"command": "x"}}, "other": True}),
        encoding="utf-8",
    )
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text(
        json.dumps({"other": True, "permissions": {"allow": ["Bash"]}}),
        encoding="utf-8",
    )
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")

    _run(tmp_path, monkeypatch, "uninstall", "claude-code")

    data = json.loads(mcp_path.read_text(encoding="utf-8"))
    assert data["mcpServers"] == {"other": {"command": "x"}}
    assert data["other"] is True
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert settings["other"] is True
    assert settings["permissions"] == {"allow": ["Bash"]}
    assert "hooks" not in settings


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
    user = json.loads((tmp_path / ".claude.json").read_text(encoding="utf-8"))
    assert user["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"] == "claude-code-demo-1"
    assert "mcpServers" not in json.loads(
        (tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8")
    )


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
            "--channel",
            "project:demo/tasks",
            "--create-channel",
        )
    assert exc.value.code == 1
    assert "permission denied" in capsys.readouterr().err


def test_backup_keeps_the_pre_install_file_through_uninstall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".mcp.json"
    original = json.dumps({"mcpServers": {"other": {"command": "x"}}}) + "\n"
    path.write_text(original, encoding="utf-8")
    backup = path.with_name(".mcp.json.bak")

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


def test_install_pins_the_subscription_in_claude_hooks(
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
        "--channels",
        "project:example/coordination,project:example/tasks",
    )

    data = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    poll = data["hooks"]["SessionStart"][0]["hooks"][0]
    assert poll["command"].endswith("--channels project:example/coordination,project:example/tasks")
    wake = _wake_hooks(data)[0]
    assert "project:example/coordination,project:example/tasks" in wake["args"]


def test_install_pins_the_subscription_in_codex_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "codex",
        "--url",
        "http://x",
        "--id",
        "id-demo-1",
        "--channels",
        "project:dev-acme/tasks",
    )

    hooks = json.loads((tmp_path / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    poll = hooks["hooks"]["SessionStart"][0]["hooks"][0]
    assert poll["command"].endswith("--channels project:dev-acme/tasks")
    stop = hooks["hooks"]["Stop"][0]["hooks"][0]
    assert stop["command"].endswith("--channels project:dev-acme/tasks")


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
        "dm:claude:peer,project:example/coordination",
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
        "dm:claude:peer,project:example/coordination",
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
    path = tmp_path / ".mcp.json"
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
        data = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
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
    data = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))
    assert data["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"].startswith("claude-code-")


def _opencode_plugins(data: dict, plugin: Path) -> list[object]:
    return [
        entry
        for entry in data.get("plugin", [])
        if config.is_managed_opencode_plugin(entry, plugin)
    ]


def _agy_stop_handlers(data: dict) -> list[dict]:
    return [
        handler
        for hook in data.values()
        if isinstance(hook, dict)
        for handler in hook.get("Stop", [])
        if config.is_mansio_agy_stop_hook(handler)
    ]


def test_opencode_wake_plugin_selects_its_own_runtime() -> None:
    assert '"--runtime", "opencode"' in runtimes.opencode_wake_plugin_text()


def test_install_opencode_project_writes_mcp_plugin_and_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "opencode",
        "--url",
        "http://localhost:8742",
        "--id",
        "opencode-demo-1",
        "--wake-channels",
        "project:example/coordination,project:example/tasks",
        "--wake-timeout",
        "90",
    )

    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    entry = data["mcp"]["mansio"]
    assert entry["type"] == "local"
    assert entry["command"] == ["mansio-mcp"]
    assert entry["environment"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "opencode-demo-1",
    }
    plugin = tmp_path / ".opencode" / config.OPENCODE_PLUGIN_NAME
    assert plugin.read_text(encoding="utf-8") == runtimes.opencode_wake_plugin_text()
    assert _opencode_plugins(data, plugin) == [
        [
            str(plugin),
            {"timeout": 90, "channels": "project:example/coordination,project:example/tasks"},
        ]
    ]
    assert runtimes.has_opencode_wake_plugin(runtimes.RUNTIMES["opencode"], "project")


def test_install_opencode_user_scope_uses_the_user_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "opencode",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "opencode-demo-1",
    )

    data = json.loads((home / ".config" / "opencode" / "opencode.json").read_text(encoding="utf-8"))
    plugin = home / ".config" / "opencode" / config.OPENCODE_PLUGIN_NAME
    assert plugin.exists()
    assert _opencode_plugins(data, plugin) == [
        [str(plugin), {"timeout": config.OPENCODE_WAKE_TIMEOUT_SECONDS}]
    ]
    assert runtimes.has_opencode_wake_plugin(runtimes.RUNTIMES["opencode"], "user")
    assert not (tmp_path / "opencode.json").exists()


def test_install_opencode_is_idempotent_and_uninstall_preserves_foreign_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    path = tmp_path / "opencode.json"
    path.write_text(
        json.dumps(
            {
                "mcp": {"other": {"type": "local", "command": ["other-mcp"]}},
                "plugin": ["foreign-plugin"],
                "theme": "keep",
            }
        ),
        encoding="utf-8",
    )
    args = (
        "install",
        "opencode",
        "--url",
        "http://x",
        "--id",
        "opencode-demo-1",
    )
    _run(tmp_path, monkeypatch, *args)
    plugin = tmp_path / ".opencode" / config.OPENCODE_PLUGIN_NAME
    before = path.read_text(encoding="utf-8")
    plugin_before = plugin.read_text(encoding="utf-8")
    path.with_name("opencode.json.bak").unlink()

    _run(tmp_path, monkeypatch, *args)

    assert path.read_text(encoding="utf-8") == before
    assert plugin.read_text(encoding="utf-8") == plugin_before
    assert not path.with_name("opencode.json.bak").exists()

    _run(tmp_path, monkeypatch, "uninstall", "opencode")

    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcp"] == {"other": {"type": "local", "command": ["other-mcp"]}}
    assert data["plugin"] == ["foreign-plugin"]
    assert data["theme"] == "keep"
    assert not plugin.exists()
    assert not runtimes.has_opencode_wake_plugin(runtimes.RUNTIMES["opencode"], "project")


def test_install_opencode_no_wake_omits_the_plugin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "opencode",
        "--url",
        "http://x",
        "--id",
        "opencode-demo-1",
        "--no-wake",
    )

    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert "plugin" not in data
    assert not (tmp_path / ".opencode" / config.OPENCODE_PLUGIN_NAME).exists()
    assert data["mcp"]["mansio"]["command"] == ["mansio-mcp"]


def test_install_opencode_keeps_the_token_out_of_plugin_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    token = "secret-opencode-token"
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "opencode",
        "--url",
        "http://x",
        "--id",
        "opencode-demo-1",
        "--token",
        token,
        "--write-token",
    )

    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    plugin_text = (tmp_path / ".opencode" / config.OPENCODE_PLUGIN_NAME).read_text(encoding="utf-8")
    assert data["mcp"]["mansio"]["environment"]["MANSIO_TOKEN"] == token
    assert token not in json.dumps(data["plugin"])
    assert token not in plugin_text
    assert "--token" not in plugin_text


def test_install_agy_project_writes_user_mcp_and_project_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "agy",
        "--url",
        "http://localhost:8742",
        "--id",
        "agy-demo-1",
        "--wake-channels",
        "project:example/coordination,project:example/tasks",
        "--wake-timeout",
        "12",
    )

    mcp = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    entry = mcp["mcpServers"]["mansio"]
    assert entry["command"] == "mansio-mcp"
    assert entry["args"] == []
    assert entry["env"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "agy-demo-1",
    }
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert _agy_stop_handlers(hooks) == [
        {
            "type": "command",
            "command": (
                "mansio-agent agy-stop-hook --timeout 12 "
                "--channels project:example/coordination,project:example/tasks"
            ),
            "timeout": 22,
        }
    ]
    assert runtimes.has_agy_stop_hook(runtimes.RUNTIMES["agy"], "project")
    assert not (tmp_path / ".gemini").exists()


def test_install_agy_user_scope_writes_the_user_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "agy",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "agy-demo-1",
    )

    hooks = json.loads((home / ".gemini" / "config" / "hooks.json").read_text(encoding="utf-8"))
    assert _agy_stop_handlers(hooks) == [
        {
            "type": "command",
            "command": (
                f"mansio-agent agy-stop-hook --timeout {config.AGY_STOP_WAKE_TIMEOUT_SECONDS:g}"
            ),
            "timeout": config.AGY_STOP_HOST_TIMEOUT_SECONDS,
        }
    ]
    assert runtimes.has_agy_stop_hook(runtimes.RUNTIMES["agy"], "user")
    assert not (tmp_path / ".agents").exists()


def test_install_agy_is_idempotent_and_uninstall_preserves_foreign_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    mcp_path = home / ".gemini" / "config" / "mcp_config.json"
    mcp_path.parent.mkdir(parents=True)
    mcp_path.write_text(
        json.dumps({"mcpServers": {"other": {"command": "other-mcp"}}}, indent=2),
        encoding="utf-8",
    )
    hooks_path = tmp_path / ".agents" / "hooks.json"
    hooks_path.parent.mkdir()
    hooks_path.write_text(
        json.dumps(
            {
                "foreign-hook": {"Stop": [{"type": "command", "command": "foreign-stop"}]},
                "mansio-wake": {
                    "Stop": [{"type": "command", "command": "mansio-agent agy-stop-hook"}]
                },
            }
        ),
        encoding="utf-8",
    )
    args = (
        "install",
        "agy",
        "--url",
        "http://x",
        "--id",
        "agy-demo-1",
    )
    _run(tmp_path, monkeypatch, *args)
    mcp_before = mcp_path.read_text(encoding="utf-8")
    hooks_before = hooks_path.read_text(encoding="utf-8")
    mcp_path.with_name("mcp_config.json.bak").unlink()
    hooks_path.with_name("hooks.json.bak").unlink()

    _run(tmp_path, monkeypatch, *args)

    assert mcp_path.read_text(encoding="utf-8") == mcp_before
    assert hooks_path.read_text(encoding="utf-8") == hooks_before
    assert not mcp_path.with_name("mcp_config.json.bak").exists()
    assert not hooks_path.with_name("hooks.json.bak").exists()

    _run(tmp_path, monkeypatch, "uninstall", "agy")

    mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
    hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert mcp == {"mcpServers": {"other": {"command": "other-mcp"}}}
    assert hooks == {"foreign-hook": {"Stop": [{"type": "command", "command": "foreign-stop"}]}}
    assert not runtimes.has_agy_stop_hook(runtimes.RUNTIMES["agy"], "project")


def test_install_agy_no_wake_omits_and_removes_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    args = ("install", "agy", "--url", "http://x", "--id", "agy-demo-1")
    _run(tmp_path, monkeypatch, *args, "--no-wake")

    hooks_path = tmp_path / ".agents" / "hooks.json"
    hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert _agy_stop_handlers(hooks) == []
    assert (home / ".gemini" / "config" / "mcp_config.json").exists()

    _run(tmp_path, monkeypatch, *args)
    assert _agy_stop_handlers(json.loads(hooks_path.read_text(encoding="utf-8")))

    _run(tmp_path, monkeypatch, *args, "--no-wake")
    assert _agy_stop_handlers(json.loads(hooks_path.read_text(encoding="utf-8"))) == []


def test_install_agy_keeps_the_token_out_of_the_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    token = "secret-agy-token"
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "agy",
        "--url",
        "http://x",
        "--id",
        "agy-demo-1",
        "--token",
        token,
        "--write-token",
    )

    mcp = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
    hooks = json.loads((tmp_path / ".agents" / "hooks.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["mansio"]["env"]["MANSIO_TOKEN"] == token
    assert token not in json.dumps(hooks)
    assert "--token" not in json.dumps(hooks)


def test_install_file_runtime_skips_mcp_and_writes_local_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "file",
        "--url",
        "http://localhost:8742",
        "--id",
        "file-demo-1",
        "--token",
        "secret-file-token",
        "--write-token",
    )
    local_path = tmp_path / ".mansio" / "config.json"
    local = json.loads(local_path.read_text(encoding="utf-8"))
    assert local["MANSIO_URL"] == "http://localhost:8742"
    assert local["MANSIO_USER_ID"] == "file-demo-1"
    assert local["MANSIO_TOKEN"] == "secret-file-token"
    assert local["tool_surface"] == "file"
    assert local["session_src"] == "local_config"
    assert local["tier_support"] == ["nextTurn"]
    assert local["wake"] == "next_turn_only"
    assert stat.S_IMODE(local_path.stat().st_mode) == 0o600

    hooks = json.loads((tmp_path / ".mansio" / "hooks.json").read_text(encoding="utf-8"))
    assert hooks["hooks"]["SessionStart"][0]["hooks"][0]["command"] == (
        "mansio-agent poll --format plain"
    )
    skill = (tmp_path / ".mansio" / "SKILL.md").read_text(encoding="utf-8")
    assert "mansio_send" in skill
    assert "Exit codes: 0 ok, 2 bad arguments, 3 auth/connection, 4 operation error." in skill
    assert (
        runtimes.read_user_id(runtimes.RUNTIMES["file"], "project", cwd=tmp_path) == "file-demo-1"
    )
    assert runtimes.resolve_connection("plain", cwd=tmp_path) == (
        "http://localhost:8742",
        "file-demo-1",
    )


def test_file_install_is_idempotent_and_preserves_foreign_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks_path = tmp_path / ".mansio" / "hooks.json"
    hooks_path.parent.mkdir(parents=True)
    hooks_path.write_text(
        json.dumps({"hooks": {"SessionStart": [{"hooks": [{"command": "foreign"}]}]}}),
        encoding="utf-8",
    )
    args = ("install", "file", "--url", "http://x", "--id", "file-demo-1")
    _run(tmp_path, monkeypatch, *args)
    config_text = (tmp_path / ".mansio" / "config.json").read_text(encoding="utf-8")
    hooks_text = hooks_path.read_text(encoding="utf-8")
    skill_text = (tmp_path / ".mansio" / "SKILL.md").read_text(encoding="utf-8")
    hooks_path.with_name("hooks.json.bak").unlink()

    _run(tmp_path, monkeypatch, *args)

    assert (tmp_path / ".mansio" / "config.json").read_text(encoding="utf-8") == config_text
    assert hooks_path.read_text(encoding="utf-8") == hooks_text
    assert (tmp_path / ".mansio" / "SKILL.md").read_text(encoding="utf-8") == skill_text
    assert not hooks_path.with_name("hooks.json.bak").exists()
    hooks = json.loads(hooks_text)
    commands = [
        hook.get("command") for group in hooks["hooks"]["SessionStart"] for hook in group["hooks"]
    ]
    assert "foreign" in commands
    assert commands.count("mansio-agent poll --format plain") == 1


def test_install_no_mcp_skips_registration_but_keeps_hook_and_skill(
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
        "--no-mcp",
    )
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "mcpServers" not in settings
    assert settings["hooks"]["SessionStart"][0]["hooks"][0]["command"] == (
        "mansio-agent poll --format claude"
    )
    assert (tmp_path / ".mansio" / "config.json").exists()
    assert "mansio_send" in (tmp_path / ".mansio" / "SKILL.md").read_text(encoding="utf-8")


def test_uninstall_file_removes_local_artifacts_and_preserves_foreign_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hooks_path = tmp_path / ".mansio" / "hooks.json"
    hooks_path.parent.mkdir(parents=True)
    hooks_path.write_text(
        json.dumps({"hooks": {"Stop": [{"hooks": [{"command": "foreign-stop"}]}]}}),
        encoding="utf-8",
    )
    _run(tmp_path, monkeypatch, "install", "file", "--url", "http://x", "--id", "file-demo-1")
    _run(tmp_path, monkeypatch, "uninstall", "file")

    assert not (tmp_path / ".mansio" / "config.json").exists()
    assert not (tmp_path / ".mansio" / "SKILL.md").exists()
    hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
    assert hooks == {"hooks": {"Stop": [{"hooks": [{"command": "foreign-stop"}]}]}}


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ("project", ("project",)),
        ("user", ("user",)),
        ("both", ("project", "user")),
    ],
)
def test_expand_scopes_maps_each_supported_scope(scope: str, expected: tuple[str, ...]) -> None:
    assert runtimes.expand_scopes(scope) == expected


def test_expand_scopes_rejects_an_unknown_scope() -> None:
    with pytest.raises(config.ConfigError, match="unsupported scope"):
        runtimes.expand_scopes("workspace")


def test_install_pi_writes_project_mcp_config_and_uninstalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "pi",
        "--url",
        "http://localhost:8742",
        "--id",
        "pi-demo-1",
    )

    mcp = json.loads((tmp_path / ".pi" / "mcp.json").read_text(encoding="utf-8"))
    entry = mcp["mcpServers"]["mansio"]
    assert entry["command"] == "mansio-mcp"
    assert entry["env"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "pi-demo-1",
    }
    assert not (tmp_path / ".mansio" / "hooks.json").exists()
    assert runtimes.read_user_id(runtimes.RUNTIMES["pi"], "project") == "pi-demo-1"

    _run(tmp_path, monkeypatch, "uninstall", "pi")

    remaining = json.loads((tmp_path / ".pi" / "mcp.json").read_text(encoding="utf-8"))
    assert "mcpServers" not in remaining


def test_install_pi_user_scope_uses_pi_agent_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        work,
        monkeypatch,
        "install",
        "pi",
        "--scope",
        "user",
        "--url",
        "http://x",
        "--id",
        "pi-demo-1",
    )

    path = home / ".pi" / "agent" / "mcp.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["mansio"]["env"]["MANSIO_USER_ID"] == "pi-demo-1"
    assert not (work / ".pi").exists()


def test_uninstall_claude_cleans_legacy_settings_mcp_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings_path = tmp_path / ".claude" / "settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text(
        json.dumps({"mcpServers": {"mansio": {"command": "mansio-mcp"}}}),
        encoding="utf-8",
    )
    _run(tmp_path, monkeypatch, "install", "claude-code", "--url", "http://x", "--id", "id-demo-1")
    _run(tmp_path, monkeypatch, "uninstall", "claude-code")

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "mcpServers" not in settings
    assert "hooks" not in settings


def test_install_opencode_no_mcp_keeps_wake_plugin_without_mcp_registration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _run(
        tmp_path,
        monkeypatch,
        "install",
        "opencode",
        "--url",
        "http://x",
        "--id",
        "opencode-demo-1",
        "--no-mcp",
    )
    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert "mcp" not in data
    plugin = tmp_path / ".opencode" / config.OPENCODE_PLUGIN_NAME
    assert plugin.exists()
    assert _opencode_plugins(data, plugin)
    assert "hooks" not in data
    assert (tmp_path / ".mansio" / "config.json").exists()
