"""Tests for the ``mansio-agent wake-probe`` command."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from mansio_client.agent import cli, wake_drivers, wake_probe
from mansio_client.agent.wake_drivers.base import WakeResult


class FakeDriver:
    """Driver stub that records its single invocation."""

    name = "fake"

    def __init__(self, status: str = "enqueued") -> None:
        self.status = status
        self.calls: list[str] = []

    def available(self, *, session_id: str, workspace: Path | None) -> bool:
        return True

    def wake(
        self,
        text: str,
        *,
        session_id: str,
        tier: str,
        workspace: Path | None,
    ) -> WakeResult:
        self.calls.append(text)
        return WakeResult(status=self.status, detail="fake enqueue")


def test_probe_defaults_to_dry_run(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    cli.main(
        [
            "wake-probe",
            "--runtime",
            "pi",
            "--session-id",
            "s1",
            "--evidence-dir",
            str(tmp_path),
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["outcome"] == "skipped"
    assert payload["driver"] in ("", "none", "pi")
    assert (tmp_path / "evidence.jsonl").exists()
    rows = wake_probe.read_evidence(tmp_path / "evidence.jsonl")
    assert len(rows) == 1
    assert rows[0].outcome == "skipped"


def test_live_probe_needs_ack_to_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    driver = FakeDriver()
    monkeypatch.setitem(wake_drivers.DRIVERS, "pi", driver)
    monkeypatch.setattr(cli.EchoFileAckWaiter, "wait", lambda *_a, **_k: None)
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "wake-probe",
                "--runtime",
                "pi",
                "--session-id",
                "s2",
                "--live",
                "--timeout",
                "0.1",
                "--evidence-dir",
                str(tmp_path),
                "--format",
                "json",
            ]
        )
    assert excinfo.value.code == 4
    payload = json.loads(capsys.readouterr().out)
    assert payload["outcome"] == "failed"
    assert payload["ack_source"] == "none"
    assert len(driver.calls) == 1


def test_live_probe_passes_on_echo(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setitem(wake_drivers.DRIVERS, "pi", FakeDriver())
    monkeypatch.setattr(cli.EchoFileAckWaiter, "wait", lambda *_a, **_k: "echo")
    cli.main(
        [
            "wake-probe",
            "--runtime",
            "pi",
            "--session-id",
            "s3",
            "--live",
            "--evidence-dir",
            str(tmp_path),
            "--format",
            "json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["outcome"] == "passed"
    assert payload["ack_source"] == "echo"


def test_dry_probe_writes_exactly_one_evidence_row(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    cli.main(
        [
            "wake-probe",
            "--runtime",
            "claude",
            "--session-id",
            "s1",
            "--evidence-dir",
            str(tmp_path),
            "--format",
            "json",
        ]
    )
    capsys.readouterr()
    lines = (tmp_path / "evidence.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
