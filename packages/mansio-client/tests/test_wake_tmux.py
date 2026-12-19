"""Tests for the tmux wake fallback driver and its CLI routing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mansio_client.agent import cli, wake_drivers
from mansio_client.agent.tmux_bridge import TmuxResult
from mansio_client.agent.wake_drivers.tmux import TmuxDriver, safe_text


class FakeRunner:
    """Scripted tmux runner that records each command."""

    def __init__(self, pane: str = "> ") -> None:
        self.pane = pane
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> TmuxResult:
        self.calls.append(args)
        if args[0] == "capture-pane":
            return TmuxResult(0, stdout=self.pane)
        return TmuxResult(0)


def write_map(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": {
                    "tester2": {
                        "user": "tester2",
                        "session": None,
                        "target": "%3",
                        "runtime": "claude",
                        "prompt_pattern": r"^>\s*$",
                        "channels": ["agents"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return path


def test_tmux_driver_types_full_body_when_pane_is_idle(tmp_path: Path) -> None:
    map_path = write_map(tmp_path / "map.json")
    runner = FakeRunner()
    driver = TmuxDriver(map_path=map_path, entry_name="tester2", user_id="tester2", runner=runner)
    assert driver.available(session_id=None, workspace=tmp_path) is True
    result = driver.wake("full body", session_id=None, tier="steer", workspace=tmp_path)
    assert result.status == "enqueued"
    typed = next(call for call in runner.calls if call[0] == "send-keys" and "-l" in call)
    assert typed[-1] == "full body"
    assert any(call[-1] == "Enter" for call in runner.calls)


def test_tmux_driver_refuses_busy_pane(tmp_path: Path) -> None:
    map_path = write_map(tmp_path / "map.json")
    runner = FakeRunner(pane="working on it")
    driver = TmuxDriver(map_path=map_path, entry_name="tester2", user_id="tester2", runner=runner)
    result = driver.wake("body", session_id=None, tier="steer", workspace=tmp_path)
    assert result.status == "failed"
    assert not any(call[0] == "send-keys" for call in runner.calls)


def test_safe_text_escapes_controls_and_caps_length() -> None:
    assert safe_text("a\x1bb") == "a\\x001bb"
    assert len(safe_text("x" * 20000)) < 9000


def test_wake_cli_uses_tmux_when_native_driver_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    map_path = write_map(tmp_path / "map.json")
    runner = FakeRunner()

    class Unavailable:
        name = "native"

        def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
            return False

        def wake(self, text: str, **kwargs: object) -> object:
            raise AssertionError("native driver must not be called")

    monkeypatch.setitem(wake_drivers.DRIVERS, "pi", Unavailable())
    monkeypatch.setitem(
        wake_drivers.DRIVERS,
        "tmux",
        TmuxDriver(map_path=map_path, entry_name="tester2", user_id="tester2", runner=runner),
    )
    monkeypatch.chdir(tmp_path)
    cli.main(["wake", "--runtime", "pi", "--message", "via tmux", "--format", "json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["route"] == "tmux"
    assert payload["driver"] == "tmux"
    assert payload["status"] == "enqueued"
    assert any(call[-1] == "via tmux" for call in runner.calls if "-l" in call)
