"""Tests for the Claude Code Stop-hook wake driver."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path

import pytest
from mansio_client.agent.wake_drivers.claude import ClaudeDriver


def test_unavailable_without_signal_or_mapping(tmp_path: Path) -> None:
    driver = ClaudeDriver(state_dir=tmp_path / "state", env={"HOME": str(tmp_path)})
    assert not driver.available(session_id="s1", workspace=tmp_path)
    result = driver.wake("hello", session_id="s1", tier="direct", workspace=tmp_path)
    assert result.status == "failed"
    assert result.detail == "unavailable: no local watcher signal and no tmux mapping"


def test_unavailable_without_state_dir() -> None:
    driver = ClaudeDriver(env={}, watcher_signal=lambda *_: True)
    assert not driver.available(session_id="s1", workspace=None)
    result = driver.wake("hello", session_id="s1", tier="direct", workspace=None)
    assert result.status == "failed"
    assert result.detail == "unavailable: no wake state directory"


def test_injected_watcher_signal_receives_session_and_workspace(tmp_path: Path) -> None:
    seen: list[tuple[str | None, Path | None]] = []

    def probe(session_id: str | None, workspace: Path | None) -> bool:
        seen.append((session_id, workspace))
        return True

    driver = ClaudeDriver(state_dir=tmp_path / "state", watcher_signal=probe)
    assert driver.available(session_id="s1", workspace=tmp_path)
    assert seen == [("s1", tmp_path)]


def test_env_watcher_flag_and_lock_dir_enable_availability(tmp_path: Path) -> None:
    env = {"MANSIO_WAKE_STATE_DIR": str(tmp_path / "state"), "MANSIO_WAKE_WATCHER": "1"}
    assert ClaudeDriver(env=env).available(session_id=None, workspace=None)

    locks = tmp_path / "locks"
    locks.mkdir()
    lock_path = locks / "abc.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = {
        "MANSIO_WAKE_STATE_DIR": str(tmp_path / "state"),
        "MANSIO_WATCH_LOCK_DIR": str(locks),
    }
    try:
        assert ClaudeDriver(env=env).available(session_id="s1", workspace=None)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
    # A leftover lock file without an active flock is not a live watcher.
    assert not ClaudeDriver(env=env).available(session_id="s1", workspace=None)


def test_default_xdg_lock_dir_enables_availability(tmp_path: Path) -> None:
    runtime_dir = tmp_path / "runtime"
    locks = runtime_dir / "mansio"
    locks.mkdir(parents=True)
    fd = os.open(locks / "watcher.lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    env = {
        "MANSIO_WAKE_STATE_DIR": str(tmp_path / "state"),
        "XDG_RUNTIME_DIR": str(runtime_dir),
    }
    try:
        assert ClaudeDriver(env=env).available(session_id="s1", workspace=tmp_path)
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_tmux_mapping_is_a_readiness_signal_only(tmp_path: Path) -> None:
    mapping = {"main": {"pane": "%1"}}
    driver = ClaudeDriver(state_dir=tmp_path / "state", tmux_mapping=mapping)
    assert driver.available(session_id="s1", workspace=tmp_path)

    map_path = tmp_path / "tmux-map.json"
    map_path.write_text(json.dumps(mapping), encoding="utf-8")
    driver = ClaudeDriver(
        env={
            "MANSIO_WAKE_STATE_DIR": str(tmp_path / "state"),
            "MANSIO_TMUX_MAP": str(map_path),
        }
    )
    assert driver.available(session_id="s1", workspace=tmp_path)

    map_path.write_text("{}", encoding="utf-8")
    assert not driver.available(session_id="s1", workspace=tmp_path)


def test_wake_writes_intent_and_returns_enqueued(tmp_path: Path) -> None:
    driver = ClaudeDriver(env={"XDG_STATE_HOME": str(tmp_path)}, watcher_signal=lambda *_: True)

    result = driver.wake("wake text", session_id="s1", tier="direct", workspace=tmp_path)

    assert result.status == "enqueued"
    assert result.detail.startswith("Stop hook wake intent armed at ")
    path = driver.intent_path(session_id="s1", workspace=tmp_path)
    assert path is not None
    assert path.parent == tmp_path / "mansio" / "wake"
    assert path.is_file()
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "runtime": "claude",
        "intent": "wake",
        "text": "wake text",
        "tier": "direct",
        "session_id": "s1",
        "workspace": str(tmp_path),
    }


def test_intent_paths_are_session_scoped(tmp_path: Path) -> None:
    driver = ClaudeDriver(state_dir=tmp_path / "state", tmux_mapping={"main": {}})
    first = driver.intent_path(session_id="s1", workspace=tmp_path)
    second = driver.intent_path(session_id="s2", workspace=tmp_path)
    assert first != second
    assert first is not None and second is not None
    assert first.parent == second.parent == tmp_path / "state"


def test_write_failure_is_failed_not_unavailable(tmp_path: Path) -> None:
    blocked = tmp_path / "state"
    blocked.write_text("not a directory", encoding="utf-8")
    driver = ClaudeDriver(state_dir=blocked, watcher_signal=lambda *_: True)

    result = driver.wake("hello", session_id="s1", tier="direct", workspace=None)

    assert result.status == "failed"
    assert not result.detail.startswith("unavailable:")
    assert "Error" in result.detail or "FileExistsError" in result.detail


def test_default_state_dir_falls_back_to_home_local_state(tmp_path: Path) -> None:
    home = tmp_path / "home"
    driver = ClaudeDriver(env={"HOME": str(home)}, watcher_signal=lambda *_: True)
    assert driver.available(session_id="s1", workspace=tmp_path) is True
    result = driver.wake("hello", session_id="s1", tier="direct", workspace=tmp_path)
    assert result.status == "enqueued"
    assert (home / ".local" / "state" / "mansio" / "wake").is_dir()


def test_no_state_dir_without_xdg_or_home() -> None:
    driver = ClaudeDriver(env={}, watcher_signal=lambda *_: True)
    assert not driver.available(session_id="s1", workspace=None)


def test_unlocked_lock_file_is_not_a_watcher_signal(tmp_path: Path) -> None:
    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "stale.lock").write_text("", encoding="utf-8")
    driver = ClaudeDriver(
        state_dir=tmp_path / "state",
        env={"MANSIO_WATCH_LOCK_DIR": str(locks)},
    )
    # An explicitly configured lock directory also requires a live flock;
    # a stale lock file is not a watcher signal.
    assert not driver.available(session_id="s1", workspace=None)
    runtime_dir = tmp_path / "rt"
    lock_dir = runtime_dir / "mansio"
    lock_dir.mkdir(parents=True)
    (lock_dir / "unused.lock").write_text("", encoding="utf-8")
    driver = ClaudeDriver(
        state_dir=tmp_path / "state",
        env={"HOME": str(tmp_path / "home"), "XDG_RUNTIME_DIR": str(runtime_dir)},
    )
    assert not driver.available(session_id="s1", workspace=None)
    # Holding a real flock on the lock file marks it as a live watcher.
    import fcntl
    import os

    fd = os.open(lock_dir / "live.lock", os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert driver.available(session_id="s1", workspace=None)
    finally:
        os.close(fd)


def test_lock_oserror_other_than_contention_is_not_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import fcntl

    locks = tmp_path / "locks"
    locks.mkdir()
    (locks / "stale.lock").write_text("", encoding="utf-8")

    def failing_flock(_fd: int, _operation: int) -> None:
        raise OSError(errno.ENOLCK, "locking unsupported")

    monkeypatch.setattr(fcntl, "flock", failing_flock)
    driver = ClaudeDriver(
        state_dir=tmp_path / "state",
        env={"MANSIO_WATCH_LOCK_DIR": str(locks)},
    )
    assert not driver.available(session_id="s1", workspace=None)
