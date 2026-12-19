"""Tests for the native Codex queue wake driver."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from mansio_client.agent.wake_drivers import codex as codex_module
from mansio_client.agent.wake_drivers.codex import CodexDriver, redact


def _fake_runner(calls: list, returncode: int = 0, stderr: str = ""):
    def runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append((argv, timeout))
        return subprocess.CompletedProcess(argv, returncode, stdout="", stderr=stderr)

    return runner


def test_enqueues_with_native_list_argv(tmp_path: Path) -> None:
    calls: list = []
    driver = CodexDriver(executable="fake-codex", runner=_fake_runner(calls))

    result = driver.wake("hello", session_id="thread-1", tier="direct", workspace=tmp_path)

    assert result.status == "enqueued"
    assert "thread-1" in result.detail
    assert calls == [(["fake-codex", "queue", "--thread", "thread-1", "--message", "hello"], 30.0)]


def test_default_runner_uses_subprocess_without_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(codex_module.subprocess, "run", fake_run)
    driver = CodexDriver(which=lambda _: "/opt/bin/codex")

    result = driver.wake("hello", session_id="thread-1", tier="direct", workspace=None)

    assert result.status == "enqueued"
    argv, kwargs = calls[0]
    assert argv[0] == "codex"
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["timeout"] == 30.0
    assert "shell" not in kwargs


def test_non_empty_session_required() -> None:
    driver = CodexDriver(executable="fake-codex", runner=_fake_runner([]))
    for session_id in (None, "", "   "):
        assert not driver.available(session_id=session_id, workspace=None)
        result = driver.wake("hello", session_id=session_id, tier="direct", workspace=None)
        assert result.status == "failed"
        assert result.detail.startswith("unavailable:")


def test_executable_lookup_can_block_availability() -> None:
    looked_up: list[str] = []
    driver = CodexDriver(which=lambda name: looked_up.append(name) or None)

    assert not driver.available(session_id="thread-1", workspace=None)
    assert looked_up == ["codex"]
    result = driver.wake("hello", session_id="thread-1", tier="direct", workspace=None)
    assert result.status == "failed"
    assert result.detail == "unavailable: codex executable not found: codex"


def test_nonzero_exit_returns_redacted_failure(tmp_path: Path) -> None:
    stderr = (
        f"failed in {tmp_path}: MANSIO_TOKEN=supersecret mst-abcdefgh1234 "
        "https://user:pass@example.com/x"
    )
    driver = CodexDriver(executable="fake-codex", runner=_fake_runner([], 7, stderr))

    result = driver.wake("payload", session_id="thread-1", tier="direct", workspace=tmp_path)

    assert result.status == "failed"
    assert "codex queue exit 7" in result.detail
    for secret in ("supersecret", "abcdefgh1234", "user:pass", str(tmp_path)):
        assert secret not in result.detail
    assert "<redacted>" in result.detail
    assert "<redacted-token>" in result.detail


def test_timeout_and_spawn_error(tmp_path: Path) -> None:
    def timeout_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    def failing_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        raise OSError("cannot start fake-codex")

    timed_out = CodexDriver(executable="fake-codex", runner=timeout_runner, timeout=1.5)
    result = timed_out.wake("hello", session_id="thread-1", tier="direct", workspace=tmp_path)
    assert result.status == "failed"
    assert result.detail == "codex queue timed out after 1.5s"

    failed = CodexDriver(executable="fake-codex", runner=failing_runner)
    result = failed.wake("hello", session_id="thread-1", tier="direct", workspace=tmp_path)
    assert result.status == "failed"
    assert result.detail.startswith("cannot run codex queue: ")


def test_enqueue_is_never_processed() -> None:
    driver = CodexDriver(executable="fake-codex", runner=_fake_runner([]))
    result = driver.wake("hello", session_id="thread-1", tier="direct", workspace=None)
    assert result.status == "enqueued"
    assert result.status != "processed"


@pytest.mark.parametrize("timeout", [0, -1.0, float("inf"), float("nan")])
def test_invalid_timeout_rejected(timeout: float) -> None:
    with pytest.raises(ValueError):
        CodexDriver(timeout=timeout)


def test_redact_truncates_and_normalizes() -> None:
    detail = redact("  a\n b " + "x" * 500, drop=(" b ",))
    assert detail.endswith("...")
    assert len(detail) == 303
    assert "\n" not in detail
    assert redact("") == "<empty>"
