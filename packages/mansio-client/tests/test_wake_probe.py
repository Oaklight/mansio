"""Tests for the opt-in wake acceptance probe (fakes only, no live calls)."""

from __future__ import annotations

import json
import stat
from datetime import datetime, timezone
from pathlib import Path

from mansio_client.agent.wake_drivers.base import WakeResult
from mansio_client.agent.wake_probe import (
    ProbeEvidence,
    append_evidence,
    read_evidence,
    run_probe,
)

FIXED = datetime(2026, 12, 6, 12, 30, tzinfo=timezone.utc)


def clock() -> datetime:
    """Return the injected fixed timestamp."""
    return FIXED


def evidence() -> ProbeEvidence:
    """Return one deterministic evidence row."""
    return ProbeEvidence(
        runtime="codex",
        test_name="wake-probe-codex",
        date=FIXED.isoformat(),
        outcome="passed",
        route="hook_rearm",
        driver="fake",
        ack_source="echo",
        detail="accepted; ack echo",
    )


class FakeDriver:
    """Record one wake call and return a configured result."""

    def __init__(
        self,
        *,
        status: str = "enqueued",
        detail: str = "accepted",
        error: Exception | None = None,
        name: str = "fake",
    ) -> None:
        self.status = status
        self.detail = detail
        self.error = error
        self.name = name
        self.calls: list[tuple[object, ...]] = []

    def wake(self, text, *, session_id, tier, workspace=None):
        self.calls.append((text, session_id, tier, workspace))
        if self.error is not None:
            raise self.error
        return WakeResult(self.status, self.detail)  # type: ignore[arg-type]


class FakeAck:
    """Record one ack wait and return a configured token."""

    def __init__(self, result: str | None = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[str, float]] = []

    def wait(self, session_id: str, timeout: float) -> str | None:
        self.calls.append((session_id, timeout))
        if self.error is not None:
            raise self.error
        return self.result


def probe(**kwargs):
    """Run a probe with a temporary evidence file by default."""
    options = {"now": clock, "evidence_dir": kwargs.pop("evidence_dir", None)}
    options.update(kwargs)
    if options["evidence_dir"] is None:
        options["evidence_dir"] = options.pop("tmp_path") / "probe.jsonl"
    else:
        options.pop("tmp_path", None)
    return run_probe("codex", session_id="s-1", text="ping", **options)


def test_dry_run_skips_without_invoking_dependencies(tmp_path):
    driver = FakeDriver(error=AssertionError("driver must not run"))
    ack = FakeAck(error=AssertionError("ack waiter must not run"))
    result = probe(tmp_path=tmp_path, driver=driver, ack_waiter=ack)
    assert result.outcome == "skipped"
    assert result.detail == "live probe not enabled"
    assert result.ack_source == "none"
    assert result.date == FIXED.isoformat()
    assert result.route == "hook_rearm"
    assert result.driver == "fake"
    assert result.test_name == "wake-probe-codex"
    assert driver.calls == []
    assert ack.calls == []


def test_dry_run_without_injected_dependencies(tmp_path):
    result = probe(tmp_path=tmp_path)
    assert result.outcome == "skipped"
    assert result.driver == "codex"
    assert read_evidence(tmp_path / "probe.jsonl") == [result]


def test_live_echo_counts_as_passed(tmp_path):
    driver = FakeDriver()
    ack = FakeAck("echo")
    result = probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=ack, timeout=3.5)
    assert result.outcome == "passed"
    assert result.ack_source == "echo"
    assert driver.calls == [("ping", "s-1", "steer", Path.cwd())]
    assert ack.calls == [("s-1", 3.5)]
    assert "accepted" in result.detail


def test_live_turn_completed_counts_as_passed(tmp_path):
    result = probe(
        tmp_path=tmp_path,
        live=True,
        driver=FakeDriver(),
        ack_waiter=FakeAck("turn/completed"),
    )
    assert result.outcome == "passed"
    assert result.ack_source == "turn/completed"


def test_live_structured_turn_completed_is_classified(tmp_path):
    result = probe(
        tmp_path=tmp_path,
        live=True,
        driver=FakeDriver(),
        ack_waiter=FakeAck("turn/completed: thread=123"),
    )
    assert result.outcome == "passed"
    assert result.ack_source == "turn/completed"


def test_enqueue_without_ack_fails(tmp_path):
    driver = FakeDriver()
    ack = FakeAck(None)
    result = probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=ack)
    assert result.outcome == "failed"
    assert result.ack_source == "none"
    assert len(driver.calls) == 1
    assert len(ack.calls) == 1


def test_no_ack_waiter_fails(tmp_path):
    result = probe(tmp_path=tmp_path, live=True, driver=FakeDriver(), ack_waiter=None)
    assert result.outcome == "failed"
    assert result.ack_source == "none"


def test_unrelated_ack_fails(tmp_path):
    result = probe(
        tmp_path=tmp_path,
        live=True,
        driver=FakeDriver(),
        ack_waiter=FakeAck("hook-exit-2"),
    )
    assert result.outcome == "failed"
    assert result.ack_source == "none"


def test_failed_driver_result_cannot_pass(tmp_path):
    driver = FakeDriver(status="failed", detail="unavailable: no session")
    ack = FakeAck("echo")
    result = probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=ack)
    assert result.outcome == "failed"
    assert result.ack_source == "echo"
    assert "unavailable" in result.detail


def test_driver_exception_still_waits_once_without_retry(tmp_path):
    driver = FakeDriver(error=RuntimeError("no socket"))
    ack = FakeAck("echo")
    result = probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=ack)
    assert result.outcome == "failed"
    assert result.ack_source == "echo"
    assert "RuntimeError: no socket" in result.detail
    assert len(driver.calls) == 1
    assert len(ack.calls) == 1


def test_ack_waiter_exception_is_failed_without_retry(tmp_path):
    driver = FakeDriver()
    ack = FakeAck(error=TimeoutError("late"))
    result = probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=ack)
    assert result.outcome == "failed"
    assert result.ack_source == "none"
    assert "ack waiter error" in result.detail
    assert len(driver.calls) == 1
    assert len(ack.calls) == 1


def test_live_without_registered_driver_fails(tmp_path):
    result = run_probe(
        "unknown-runtime",
        session_id="s-1",
        text="ping",
        live=True,
        now=clock,
        evidence_dir=tmp_path / "probe.jsonl",
    )
    assert result.outcome == "failed"
    assert result.ack_source == "none"
    assert result.route == "next_turn_only"
    assert "no wake driver" in result.detail


def test_tier_default_and_override(tmp_path):
    driver = FakeDriver()
    probe(tmp_path=tmp_path, live=True, driver=driver, ack_waiter=FakeAck("echo"))
    assert driver.calls[0][2] == "steer"
    override = FakeDriver()
    probe(
        tmp_path=tmp_path,
        evidence_dir=tmp_path / "other.jsonl",
        live=True,
        driver=override,
        ack_waiter=FakeAck("echo"),
        tier="aside",
    )
    assert override.calls[0][2] == "aside"


def test_run_probe_appends_jsonl_with_injected_dir(tmp_path):
    target = tmp_path / "nested" / "probe.jsonl"
    first = probe(tmp_path=tmp_path, evidence_dir=target)
    second = probe(tmp_path=tmp_path, evidence_dir=target)
    assert target.exists()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert read_evidence(target) == [first, second]


def test_append_evidence_uses_explicit_file_and_mode_0600(tmp_path):
    target = tmp_path / "rows.jsonl"
    first = append_evidence(evidence(), path=target)
    second = append_evidence(evidence(), path=target)
    assert first == second == target
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert len(target.read_text(encoding="utf-8").splitlines()) == 2
    assert read_evidence(target) == [evidence(), evidence()]


def test_append_evidence_env_dir_overrides_xdg(tmp_path, monkeypatch):
    configured = tmp_path / "custom"
    monkeypatch.setenv("MANSIO_WAKE_PROBE_DIR", str(configured))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    target = append_evidence(evidence())
    assert target == configured / "evidence.jsonl"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_append_evidence_uses_xdg_state_home(tmp_path, monkeypatch):
    monkeypatch.delenv("MANSIO_WAKE_PROBE_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    target = append_evidence(evidence(), path=tmp_path / "as-dir")
    assert target == tmp_path / "as-dir" / "evidence.jsonl"

    default = append_evidence(evidence())
    assert default == tmp_path / "xdg" / "mansio" / "wake-probe" / "evidence.jsonl"


def test_read_evidence_skips_malformed_lines(tmp_path):
    target = tmp_path / "mixed.jsonl"
    valid = evidence().to_record()
    lines = [
        "",
        "not json",
        json.dumps(["not", "a", "record"]),
        json.dumps({"runtime": "codex"}),
        json.dumps({**valid, "extra": "ignored"}),
        json.dumps(valid),
    ]
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert read_evidence(target) == [evidence(), evidence()]
    directory = tmp_path / "rows"
    append_evidence(evidence(), path=directory)
    assert read_evidence(directory) == [evidence()]


def test_read_evidence_missing_file_returns_empty(tmp_path):
    assert read_evidence(tmp_path / "absent.jsonl") == []


def test_default_clock_is_iso8601(tmp_path):
    result = run_probe(
        "codex",
        session_id="s-1",
        text="ping",
        evidence_dir=tmp_path / "probe.jsonl",
    )
    assert datetime.fromisoformat(result.date).tzinfo is not None


def test_live_probe_passes_workspace_to_driver(tmp_path):
    driver = FakeDriver()
    run_probe(
        "codex",
        session_id="s-1",
        text="ping",
        live=True,
        driver=driver,
        ack_waiter=FakeAck("echo"),
        workspace=tmp_path,
        evidence_dir=tmp_path / "probe.jsonl",
        now=clock,
    )
    assert driver.calls[0][3] == tmp_path


def test_live_probe_defaults_workspace_to_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    driver = FakeDriver()
    run_probe(
        "codex",
        session_id="s-1",
        text="ping",
        live=True,
        driver=driver,
        ack_waiter=FakeAck("echo"),
        evidence_dir=tmp_path / "probe.jsonl",
        now=clock,
    )
    assert driver.calls[0][3] == tmp_path
