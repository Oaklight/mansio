"""Tests for mansio-agent config merging and atomic writes."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from mansio_client.agent import config


def test_merge_claude_mcp_and_hooks_preserve_unknown_keys_and_are_idempotent() -> None:
    mcp_root = {
        "mcpServers": {"other": {"command": "x"}},
        "permissions": {"allow": ["Bash"]},
    }
    config.merge_claude_mcp(
        mcp_root, url="http://localhost:8742", user_id="claude-code-demo-1", token=None
    )
    first_mcp = json.dumps(mcp_root, sort_keys=True)
    config.merge_claude_mcp(
        mcp_root, url="http://localhost:8742", user_id="claude-code-demo-1", token=None
    )
    assert json.dumps(mcp_root, sort_keys=True) == first_mcp
    assert mcp_root["mcpServers"]["other"] == {"command": "x"}
    assert mcp_root["permissions"] == {"allow": ["Bash"]}
    entry = mcp_root["mcpServers"]["mansio"]
    assert entry["type"] == "stdio"
    assert entry["command"] == "mansio-mcp"
    assert entry["args"] == []
    assert entry["env"] == {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "claude-code-demo-1",
    }

    hooks_root = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent poll --format claude",
                            "timeout": 1,
                            "statusMessage": "keep",
                        },
                        {"type": "command", "command": "other-tool"},
                    ],
                }
            ]
        },
        "permissions": {"allow": ["Bash"]},
    }
    config.merge_claude_hooks(hooks_root, wake=None, channels=None)
    first_hooks = json.dumps(hooks_root, sort_keys=True)
    config.merge_claude_hooks(hooks_root, wake=None, channels=None)
    assert json.dumps(hooks_root, sort_keys=True) == first_hooks
    hooks = hooks_root["hooks"]["SessionStart"][0]["hooks"]
    assert hooks[0]["statusMessage"] == "keep"
    assert hooks[1] == {"type": "command", "command": "other-tool"}


def test_remove_claude_mcp_and_hooks_remove_only_mansio() -> None:
    mcp_root = {
        "mcpServers": {
            "mansio": {"command": "mansio-mcp"},
            "other": {"command": "x"},
        },
        "permissions": {"allow": ["Bash"]},
    }
    config.remove_claude_mcp(mcp_root)
    assert mcp_root == {
        "mcpServers": {"other": {"command": "x"}},
        "permissions": {"allow": ["Bash"]},
    }

    hooks_root = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [
                        {"type": "command", "command": "mansio-agent poll --format claude"},
                        {"type": "command", "command": "other-tool"},
                    ],
                }
            ],
            "Stop": [{"hooks": [{"type": "command", "command": "keep"}]}],
        },
    }
    config.remove_claude_hooks(hooks_root)
    hooks = hooks_root["hooks"]["SessionStart"][0]["hooks"]
    assert hooks == [{"type": "command", "command": "other-tool"}]
    assert hooks_root["hooks"]["Stop"] == [{"hooks": [{"type": "command", "command": "keep"}]}]


def test_token_is_written_or_removed_as_a_managed_key() -> None:
    root: dict = {}
    config.merge_claude_mcp(root, url="u", user_id="i", token="secret")
    assert root["mcpServers"]["mansio"]["env"]["MANSIO_TOKEN"] == "secret"
    config.merge_claude_mcp(root, url="u", user_id="i", token=None)
    assert "MANSIO_TOKEN" not in root["mcpServers"]["mansio"]["env"]


def test_write_if_changed_dry_run_writes_nothing(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    result = config.write_if_changed(path, "{}\n", dry_run=True)

    assert result.changed is True
    assert result.diff
    assert not path.exists()


def test_write_if_changed_backup_only_on_change(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}\n", encoding="utf-8")

    unchanged = config.write_if_changed(path, "{}\n")
    assert unchanged.changed is False
    assert not (tmp_path / "config.json.bak").exists()

    changed = config.write_if_changed(path, '{"a": 1}\n')
    assert changed.changed is True
    assert (tmp_path / "config.json.bak").read_text(encoding="utf-8") == "{}\n"
    assert path.read_text(encoding="utf-8") == '{"a": 1}\n'


def test_write_if_changed_keeps_the_first_backup(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}\n", encoding="utf-8")

    first = config.write_if_changed(path, '{"a": 1}\n')
    assert first.backup is not None
    assert first.backup.read_text(encoding="utf-8") == "{}\n"

    second = config.write_if_changed(path, '{"a": 2}\n')
    assert second.changed is True
    assert second.backup == first.backup
    assert first.backup.read_text(encoding="utf-8") == "{}\n"
    assert path.read_text(encoding="utf-8") == '{"a": 2}\n'


def test_write_with_secret_sets_private_mode(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    config.write_if_changed(path, '{"MANSIO_TOKEN": "secret"}\n', secrets=("secret",))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_redact_hides_tokens_in_both_formats() -> None:
    text = 'MANSIO_TOKEN = "secret"\n{"MANSIO_TOKEN": "other"}'
    redacted = config.redact(text, ("secret",))
    assert "secret" not in redacted
    assert "other" not in redacted
    assert "<redacted>" in redacted


def test_project_slug_and_generated_ids() -> None:
    assert config.project_slug(Path("/tmp/My Project!")) == "my-project"
    used = {"claude-code-my-project-1"}
    assert config.generate_user_id("claude-code", "my-project", used) == (
        "claude-code-my-project-2"
    )
    assert config.is_valid_user_id("claude-code-my-project-2")
    assert not config.is_valid_user_id("Claude Code")
    assert not config.is_valid_user_id("-bad-")


def test_hook_merge_replaces_only_the_managed_entry() -> None:
    root = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [
                        {"type": "command", "command": "mansio-agent poll --format claude"},
                        {"type": "command", "command": "other-tool"},
                    ],
                }
            ]
        }
    }
    config.merge_session_start_hook(root, "mansio-agent poll --format codex")
    hooks = root["hooks"]["SessionStart"][0]["hooks"]
    assert hooks[0]["command"] == "mansio-agent poll --format codex"
    assert hooks[1]["command"] == "other-tool"


def test_hook_merge_collapses_duplicate_managed_entries() -> None:
    root = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent poll --format claude",
                            "statusMessage": "keep",
                        },
                        {"type": "command", "command": "other-tool"},
                    ],
                },
                {
                    "matcher": "other",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent poll --format codex",
                        }
                    ],
                },
            ]
        }
    }

    config.merge_session_start_hook(root, "mansio-agent poll --format claude")

    groups = root["hooks"]["SessionStart"]
    assert len(groups) == 1
    managed = [hook for hook in groups[0]["hooks"] if config.is_mansio_poll_hook(hook)]
    assert len(managed) == 1
    assert managed[0]["command"] == "mansio-agent poll --format claude"
    assert managed[0]["statusMessage"] == "keep"
    assert any(hook.get("command") == "other-tool" for hook in groups[0]["hooks"])


def test_merge_stop_wake_hook_is_idempotent_and_preserves_unrelated() -> None:
    root = {
        "hooks": {
            "Stop": [
                {"hooks": [{"type": "command", "command": "other-stop"}]},
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent",
                            "args": ["watch", "--format", "old"],
                            "asyncRewake": True,
                            "timeout": 600,
                        }
                    ]
                },
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent",
                            "args": ["watch", "--format", "duplicate"],
                        }
                    ]
                },
            ]
        }
    }
    wake = config.WakeHookConfig(channels="dm:claude:peer", watch_timeout=10, host_timeout=20)

    config.merge_stop_wake_hook(root, wake)
    first = json.dumps(root, sort_keys=True)
    config.merge_stop_wake_hook(root, wake)

    assert json.dumps(root, sort_keys=True) == first
    groups = root["hooks"]["Stop"]
    managed = [
        hook for group in groups for hook in group["hooks"] if config.is_mansio_wake_hook(hook)
    ]
    assert len(managed) == 1
    assert managed[0]["command"] == "mansio-agent"
    assert managed[0]["args"] == [
        "watch",
        "--format",
        "claude",
        "--channels",
        "dm:claude:peer",
        "--timeout",
        "10",
        "--arm-at-head",
    ]
    assert managed[0]["asyncRewake"] is True
    assert managed[0]["timeout"] == 20
    assert any(hook.get("command") == "other-stop" for group in groups for hook in group["hooks"])


def test_remove_stop_wake_hooks_preserves_unrelated_stop_hooks() -> None:
    root = {
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {"type": "command", "command": "other-stop"},
                        {
                            "type": "command",
                            "command": "mansio-agent",
                            "args": ["watch", "--format", "claude"],
                        },
                    ]
                }
            ]
        }
    }

    config.remove_stop_wake_hooks(root)

    hooks = root["hooks"]["Stop"][0]["hooks"]
    assert hooks == [{"type": "command", "command": "other-stop"}]


def test_remove_claude_hooks_removes_both_managed_hooks() -> None:
    root = {
        "hooks": {
            "SessionStart": [
                {
                    "matcher": "startup|resume",
                    "hooks": [{"type": "command", "command": "mansio-agent poll --format claude"}],
                }
            ],
            "Stop": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent",
                            "args": ["watch", "--format", "claude"],
                            "asyncRewake": True,
                        }
                    ]
                }
            ],
        },
    }

    config.remove_claude_hooks(root)

    assert "hooks" not in root


def test_wake_hook_config_rejects_a_host_timeout_that_cannot_contain_the_watcher() -> None:
    with pytest.raises(config.ConfigError, match="larger"):
        config.WakeHookConfig(watch_timeout=600, host_timeout=600)
    with pytest.raises(config.ConfigError, match="positive"):
        config.WakeHookConfig(watch_timeout=0, host_timeout=10)


def test_merge_claude_settings_with_no_wake_removes_only_the_managed_stop_hook() -> None:
    root = {
        "hooks": {
            "Stop": [
                {"hooks": [{"type": "command", "command": "other-stop"}]},
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "mansio-agent",
                            "args": ["watch", "--format", "claude"],
                        }
                    ]
                },
            ]
        }
    }

    config.merge_claude_hooks(root, wake=None, channels=None)

    stop_groups = root["hooks"]["Stop"]
    assert [group["hooks"] for group in stop_groups] == [
        [{"type": "command", "command": "other-stop"}]
    ]
    assert config.is_mansio_poll_hook(root["hooks"]["SessionStart"][0]["hooks"][0])


def test_merge_codex_stop_hook_is_idempotent_and_preserves_foreign_hooks() -> None:
    root = {
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {"type": "command", "command": "foreign-stop"},
                        {"type": "command", "command": "mansio-agent codex-stop-hook"},
                        {"type": "command", "command": "mansio-agent codex-stop-hook"},
                    ]
                }
            ]
        }
    }

    config.merge_codex_stop_hook(root)
    first = json.dumps(root, sort_keys=True)
    config.merge_codex_stop_hook(root)

    assert json.dumps(root, sort_keys=True) == first
    hooks = [hook for group in root["hooks"]["Stop"] for hook in group["hooks"]]
    managed = [hook for hook in hooks if config.is_mansio_codex_stop_hook(hook)]
    assert len(managed) == 1
    assert managed[0]["async"] is True
    assert managed[0]["timeout"] == 600
    assert {"type": "command", "command": "foreign-stop"} in hooks


def test_remove_codex_stop_hooks_preserves_foreign_hooks() -> None:
    root = {
        "hooks": {
            "Stop": [
                {
                    "hooks": [
                        {"type": "command", "command": "foreign-stop"},
                        {"type": "command", "command": "mansio-agent codex-stop-hook"},
                    ]
                }
            ]
        }
    }

    config.remove_codex_stop_hooks(root)

    hooks = [hook for group in root["hooks"]["Stop"] for hook in group["hooks"]]
    assert hooks == [{"type": "command", "command": "foreign-stop"}]
    assert not config.is_mansio_any_wake_hook(hooks[0])


def test_merge_opencode_settings_preserves_foreign_entries_and_is_idempotent(
    tmp_path: Path,
) -> None:
    plugin = tmp_path / "mansio-wake.js"
    root = {
        "mcp": {
            "other": {"type": "local", "command": ["other-mcp"]},
            "mansio": {
                "type": "local",
                "command": ["old-command"],
                "environment": {"KEEP": "yes", "MANSIO_TOKEN": "old-token"},
            },
        },
        "plugin": [
            "foreign-plugin",
            [str(plugin), {"stale": True}],
            [str(plugin), {"duplicate": True}],
        ],
        "theme": "keep",
    }

    config.merge_opencode_settings(
        root,
        url="http://localhost:8742",
        user_id="opencode-demo-1",
        token=None,
        plugin_path=plugin,
        plugin_options={"timeout": 3600},
    )
    first = json.dumps(root, sort_keys=True)
    config.merge_opencode_settings(
        root,
        url="http://localhost:8742",
        user_id="opencode-demo-1",
        token=None,
        plugin_path=plugin,
        plugin_options={"timeout": 3600},
    )

    assert json.dumps(root, sort_keys=True) == first
    assert root["theme"] == "keep"
    assert root["mcp"]["other"] == {"type": "local", "command": ["other-mcp"]}
    entry = root["mcp"]["mansio"]
    assert entry["type"] == "local"
    assert entry["command"] == ["mansio-mcp"]
    assert entry["environment"] == {
        "KEEP": "yes",
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "opencode-demo-1",
    }
    managed = [item for item in root["plugin"] if config.is_managed_opencode_plugin(item, plugin)]
    assert managed == [[str(plugin), {"timeout": 3600}]]
    assert root["plugin"].count("foreign-plugin") == 1


def test_remove_opencode_settings_removes_only_the_managed_plugin(tmp_path: Path) -> None:
    plugin = tmp_path / "mansio-wake.js"
    root = {
        "mcp": {"mansio": {"command": ["mansio-mcp"]}, "other": {"command": ["x"]}},
        "plugin": ["foreign-plugin", [str(plugin), {"timeout": 1}]],
    }

    config.remove_opencode_settings(root, plugin_path=plugin)

    assert root == {
        "mcp": {"other": {"command": ["x"]}},
        "plugin": ["foreign-plugin"],
    }


def test_merge_and_remove_agy_mcp_preserve_other_servers() -> None:
    root = {
        "mcpServers": {
            "other": {"command": "other-mcp"},
            "mansio": {"command": "old", "env": {"KEEP": "yes", "MANSIO_TOKEN": "old"}},
        },
        "theme": "keep",
    }

    config.merge_agy_mcp(root, url="http://localhost:8742", user_id="agy-demo-1", token=None)
    first = json.dumps(root, sort_keys=True)
    config.merge_agy_mcp(root, url="http://localhost:8742", user_id="agy-demo-1", token=None)

    assert json.dumps(root, sort_keys=True) == first
    assert root["mcpServers"]["other"] == {"command": "other-mcp"}
    entry = root["mcpServers"]["mansio"]
    assert entry["command"] == "mansio-mcp"
    assert entry["args"] == []
    assert entry["env"] == {
        "KEEP": "yes",
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "agy-demo-1",
    }

    config.remove_agy_mcp(root)
    assert root["mcpServers"] == {"other": {"command": "other-mcp"}}
    assert root["theme"] == "keep"


def test_merge_agy_stop_hook_is_idempotent_and_preserves_foreign_handlers() -> None:
    root = {
        "other-hook": {
            "Stop": [
                {"type": "command", "command": "foreign-stop"},
                {"type": "command", "command": "mansio-agent agy-stop-hook --timeout 1"},
            ]
        },
        "mansio-wake": {
            "Stop": [
                {"type": "command", "command": "mansio-agent agy-stop-hook"},
                {"type": "command", "command": "mansio-agent agy-stop-hook --timeout 2"},
            ],
            "SessionStart": [{"type": "command", "command": "keep"}],
        },
    }
    wake = config.WakeHookConfig(
        channels="project:example/coordination,project:example/tasks",
        watch_timeout=20,
        host_timeout=30,
        arm_at_head=False,
    )

    config.merge_agy_stop_hook(root, wake)
    first = json.dumps(root, sort_keys=True)
    config.merge_agy_stop_hook(root, wake)

    assert json.dumps(root, sort_keys=True) == first
    managed = [
        handler
        for hook in root.values()
        for handler in hook.get("Stop", [])
        if config.is_mansio_agy_stop_hook(handler)
    ]
    assert managed == [
        {
            "type": "command",
            "command": (
                "mansio-agent agy-stop-hook --timeout 20 "
                "--channels project:example/coordination,project:example/tasks"
            ),
            "timeout": 30,
        }
    ]
    assert {"type": "command", "command": "foreign-stop"} in root["other-hook"]["Stop"]
    assert root["mansio-wake"]["SessionStart"] == [{"type": "command", "command": "keep"}]


def test_remove_agy_stop_hooks_removes_only_managed_handlers() -> None:
    root = {
        "other-hook": {
            "Stop": [
                {"type": "command", "command": "foreign-stop"},
                {"type": "command", "command": "mansio-agent agy-stop-hook --timeout 1"},
            ]
        },
        "mansio-wake": {
            "Stop": [{"type": "command", "command": "mansio-agent agy-stop-hook"}],
        },
        "keep-hook": {"Stop": [{"type": "command", "command": "foreign-keep"}]},
    }

    config.remove_agy_stop_hooks(root)

    assert root == {
        "other-hook": {"Stop": [{"type": "command", "command": "foreign-stop"}]},
        "keep-hook": {"Stop": [{"type": "command", "command": "foreign-keep"}]},
    }
    assert config.is_mansio_any_wake_hook(
        {"type": "command", "command": "mansio-agent agy-stop-hook --timeout 1"}
    )


def test_agy_stop_hook_command_is_shell_quoted_and_has_no_token() -> None:
    wake = config.WakeHookConfig(
        channels="project:example/coordination,project:example/tasks with space",
        watch_timeout=20,
        host_timeout=30,
        arm_at_head=False,
    )
    entry = config.agy_stop_hook_entry(wake)

    assert entry["command"] == (
        "mansio-agent agy-stop-hook --timeout 20 "
        "--channels 'project:example/coordination,project:example/tasks with space'"
    )
    assert "MANSIO_TOKEN" not in entry["command"]
    assert "secret" not in entry["command"]


def test_runtime_manifest_has_the_contract_fields_and_is_frozen() -> None:
    manifest = config.manifest_for("claude-code")
    assert manifest.name == "claude-code"
    assert manifest.tool_surface == "mcp"
    assert manifest.mcp is True
    assert manifest.hooks_file == Path(".claude") / "settings.json"
    assert manifest.session_src == "hook_payload"
    assert "steer" not in manifest.tier_support
    assert manifest.wake == "hook_rearm"
    assert "wake-with-context" in manifest.degradation
    with pytest.raises(AttributeError):
        manifest.mcp = False  # type: ignore[misc]


def test_every_existing_runtime_has_an_mcp_manifest() -> None:
    for name in ("claude-code", "codex", "opencode", "agy"):
        manifest = config.manifest_for(name)
        assert manifest.mcp is True
        assert manifest.tool_surface == "mcp"
        assert manifest.hooks_file is not None
        assert manifest.degradation
    assert config.manifest_for("claude") is config.manifest_for("claude-code")
    assert config.manifest_for("codex").min_cli_version == "0.149.1"


def test_pi_manifest_uses_mcp_and_native_wake() -> None:
    manifest = config.manifest_for("pi")
    assert manifest.tool_surface == "mcp"
    assert manifest.mcp is True
    assert manifest.hooks_file is None
    assert manifest.session_src == "env"
    assert manifest.wake == "native_turn"
    assert manifest.wake_driver == "pi"


def test_file_manifest_skips_mcp_and_uses_local_config() -> None:
    manifest = config.manifest_for("file")
    assert manifest.tool_surface == "file"
    assert manifest.mcp is False
    assert manifest.session_src == "local_config"
    assert manifest.wake == "next_turn_only"
    assert manifest.tier_support == frozenset({"nextTurn"})
    assert ".mansio/outbox.jsonl" in manifest.degradation


def test_manifest_validation_rejects_unknown_values() -> None:
    base = {
        "name": "bad",
        "tool_surface": "mcp",
        "mcp": True,
        "hooks_file": None,
        "session_src": "env",
        "tier_support": frozenset({"steer"}),
        "wake": "daemon",
    }
    with pytest.raises(config.ConfigError, match="tool surface"):
        config.RuntimeManifest(**{**base, "tool_surface": "other"})
    with pytest.raises(config.ConfigError, match="session source"):
        config.RuntimeManifest(**{**base, "session_src": "guess"})
    with pytest.raises(config.ConfigError, match="wake mode"):
        config.RuntimeManifest(**{**base, "wake": "magic"})
    with pytest.raises(config.ConfigError, match="unknown tier"):
        config.RuntimeManifest(**{**base, "tier_support": frozenset({"also"})})
    with pytest.raises(config.ConfigError, match="no runtime manifest"):
        config.manifest_for("missing-runtime")
