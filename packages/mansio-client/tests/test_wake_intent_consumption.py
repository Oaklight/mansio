"""Tests for the runtime wake registry and Claude wake-intent consumption."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from mansio_client.agent import wake_drivers, watch
from mansio_client.agent.wake_drivers.claude import ClaudeDriver


class FakeHost:
    """Host stub that resolves a session but never injects bus messages."""

    def resolve_session(self, *, explicit: str | None = None, stdin: object = None) -> str | None:
        return explicit

    def inject(self, *args: object, **kwargs: object) -> int:
        raise AssertionError("the intent path must not fall through to bus injection")


def test_registry_has_all_five_runtimes() -> None:
    for name in ("claude", "codex", "opencode", "agy", "pi"):
        assert wake_drivers.get_driver(name) is not None
    assert wake_drivers.get_driver("claude-code").name == "claude"
    assert wake_drivers.get_driver("missing") is None


def test_take_claude_intent_consumes_once(tmp_path: Path) -> None:
    state_dir = tmp_path / "mansio" / "wake"
    driver = ClaudeDriver(state_dir=state_dir, watcher_signal=lambda *_: True)
    result = driver.wake("wake body", session_id="s1", tier="steer", workspace=tmp_path)
    assert result.status == "enqueued"

    intent = watch.take_claude_intent(session_id="s1", workspace=tmp_path, state_dir=state_dir)
    assert intent is not None
    assert intent["text"] == "wake body"
    assert intent["tier"] == "steer"
    assert (
        watch.take_claude_intent(session_id="s1", workspace=tmp_path, state_dir=state_dir) is None
    )


def test_watch_uses_intent_before_bus_poll(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    state_dir = tmp_path / "mansio" / "wake"
    driver = ClaudeDriver(state_dir=state_dir, watcher_signal=lambda *_: True)
    driver.wake("external wake", session_id="s2", tier="steer", workspace=tmp_path)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(watch.wake, "host_for", lambda _fmt: FakeHost())
    monkeypatch.setattr(watch.runtimes, "resolve_connection", lambda *_a, **_k: ("http://x", "u"))
    monkeypatch.setattr(watch.runtimes, "resolve_token", lambda *_a, **_k: None)

    def no_poll(**_kwargs: object) -> object:
        raise AssertionError("bus poll must not run when an intent is armed")

    monkeypatch.setattr(watch, "_watch_session", no_poll)
    stderr = io.StringIO()
    code = watch.run(
        poll_format="claude",
        channels=[],
        token=None,
        session_id="s2",
        cwd=tmp_path,
        stderr=stderr,
    )
    assert code == watch.WAKE_EXIT_CODE
    assert "external wake" in stderr.getvalue()


def test_running_watcher_surfaces_an_intent_arriving_during_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state_dir = tmp_path / "mansio" / "wake"
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(watch.wake, "host_for", lambda _fmt: FakeHost())
    monkeypatch.setattr(watch.runtimes, "resolve_connection", lambda *_a, **_k: ("http://x", "u"))
    monkeypatch.setattr(watch.runtimes, "resolve_token", lambda *_a, **_k: None)

    class Delivery:
        def channels(self) -> list[str]:
            return ["project:example/general"]

        def pull(self, channel: str) -> list[object]:
            return []

    def sleep_then_arm(_seconds: float) -> None:
        driver = ClaudeDriver(state_dir=state_dir, watcher_signal=lambda *_: True)
        driver.wake("late wake", session_id="s3", tier="steer", workspace=tmp_path)

    def run_session(**kwargs: object) -> list[tuple[str, object]]:
        return watch.wait_for_messages(
            Delivery(),
            ["project:example/general"],
            timeout=0,
            interval=1,
            stderr=io.StringIO(),
            sleep=sleep_then_arm,
            monotonic=lambda: 0.0,
            intent_check=kwargs["intent_check"],
        )

    monkeypatch.setattr(watch, "_watch_session", run_session)
    stderr = io.StringIO()
    code = watch.run(
        poll_format="claude",
        channels=["project:example/general"],
        token=None,
        session_id="s3",
        cwd=tmp_path,
        stderr=stderr,
    )
    assert code == watch.WAKE_EXIT_CODE
    assert "late wake" in stderr.getvalue()


def test_waiting_watcher_consumes_intent_armed_later(tmp_path: Path) -> None:
    """An intent armed during a poll is consumed before the timeout return."""
    state_dir = tmp_path / "mansio" / "wake"
    clock = {"t": 0.0}
    armed = {"done": False}

    class Delivery:
        def pull(self, channel: str) -> list[object]:
            # Simulate a poll that finishes after the 0.5s timeout deadline.
            clock["t"] += 1.0
            if not armed["done"]:
                armed["done"] = True
                driver = ClaudeDriver(state_dir=state_dir, watcher_signal=lambda *_: True)
                driver.wake("late wake", session_id="s3", tier="steer", workspace=tmp_path)
            return []

    def intent_check() -> dict[str, object] | None:
        return watch.take_claude_intent(session_id="s3", workspace=tmp_path, state_dir=state_dir)

    with pytest.raises(watch.WakeIntentArmed) as exc:
        watch.wait_for_messages(
            Delivery(),  # type: ignore[arg-type]
            ["project:example/general"],
            timeout=0.5,
            interval=1.0,
            stderr=io.StringIO(),
            sleep=lambda seconds: clock.__setitem__("t", clock["t"] + seconds),
            monotonic=lambda: clock["t"],
            intent_check=intent_check,
        )
    assert exc.value.payload["text"] == "late wake"
