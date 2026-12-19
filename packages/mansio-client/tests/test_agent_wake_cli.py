"""Tests for the ``mansio-agent wake`` command and its fallback path."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mansio_client.agent import cli, config, wake_drivers
from mansio_client.agent.wake_drivers.base import WakeResult


class FakeDriver:
    """A driver whose availability and result are controlled by the test."""

    def __init__(self, *, available: bool = True, status: str = "enqueued") -> None:
        self.name = "fake"
        self.available_flag = available
        self.status = status
        self.calls: list[dict] = []

    def available(self, *, session_id: str | None, workspace: Path | None) -> bool:
        self.calls.append({"available": session_id, "workspace": workspace})
        return self.available_flag

    def wake(
        self,
        text: str,
        *,
        session_id: str | None,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        self.calls.append(
            {"text": text, "session_id": session_id, "tier": tier, "workspace": workspace}
        )
        return WakeResult(status=self.status, detail="fake result")


@pytest.fixture
def fake_driver(monkeypatch: pytest.MonkeyPatch) -> FakeDriver:
    driver = FakeDriver()
    monkeypatch.setitem(wake_drivers.DRIVERS, "pi", driver)
    monkeypatch.setitem(wake_drivers.DRIVERS, "codex", driver)
    return driver


def test_pi_manifest_declares_native_wake_driver() -> None:
    manifest = config.manifest_for("pi")
    assert manifest.wake == "native_turn"
    assert manifest.wake_driver == "pi"
    assert "steer" in manifest.tier_support


def test_wake_uses_native_driver_with_json_output(
    fake_driver: FakeDriver, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    cli.main(
        [
            "wake",
            "--runtime",
            "pi",
            "--message",
            "full body",
            "--session-id",
            "s1",
            "--tier",
            "steer",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["status"] == "enqueued"
    assert payload["route"] == "native_turn"
    wake_call = next(call for call in fake_driver.calls if "text" in call)
    assert wake_call["text"] == "full body"
    assert wake_call["session_id"] == "s1"
    assert wake_call["tier"] == "steer"


def test_wake_falls_back_to_next_turn_outbox(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    driver = FakeDriver(available=False)
    monkeypatch.setitem(wake_drivers.DRIVERS, "codex", driver)
    monkeypatch.chdir(tmp_path)
    cli.main(
        [
            "wake",
            "--runtime",
            "codex",
            "--message",
            "fallback body",
            "--session-id",
            "s2",
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["route"] == "next_turn_only"
    assert payload["status"] == "enqueued"
    _, outbox = (tmp_path / ".mansio" / "inbox.jsonl", tmp_path / ".mansio" / "outbox.jsonl")
    records = [json.loads(line) for line in outbox.read_text(encoding="utf-8").splitlines()]
    assert len(records) == 1
    assert records[0]["content"] == "fallback body"
    assert records[0]["tier"] == "steer"
    assert records[0]["metadata"]["wake_route"] == "next_turn_only"


def test_wake_failed_driver_status_exits_four(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setitem(wake_drivers.DRIVERS, "pi", FakeDriver(status="failed"))
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["wake", "--runtime", "pi", "--message", "body"])
    assert excinfo.value.code == 4
    assert "failed" in capsys.readouterr().out
