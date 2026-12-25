"""Offline Amendment-9 unpriced scientific runner tests; no rates/network/live launch."""
import json
import threading
from pathlib import Path

import pytest

from research.v1_scale.snugpy import live_agent, p1_matrix as M, p1_report, run_p1
from research.v1_scale.snugpy.run_snugpy import CallBudgetReached
from research.v1_scale.stage_c.client import governed_chat
from research.v1_scale.stage_c.ledger import BudgetExceeded, Governor

REPO = Path(__file__).resolve().parents[3]
PIN = "c1a9491b1aa8364cf3369e86a1e395de1a3cb5b064adcc14fd0a3799146d2c2b"


def live(tmp_path, cap=2):
    return {"models": ["mansio/nemochonk-flash"], "limit": 2, "ledger": str(tmp_path / "ledger.jsonl"),
            "unpriced": True, "usd_basis": "unpriced_scientific", "cap_usd": 0.0,
            "max_in_tokens": 10000, "max_out_tokens": 10000, "max_tokens": 16,
            "timeout_s": 1.0, "max_model_calls": cap, "dry": {}}


def transport(model, text, max_tokens, timeout):
    return 200, {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 3, "completion_tokens": 2,
                           "prompt_tokens_details": {"cached_tokens": 1},
                           "completion_tokens_details": {"reasoning_tokens": 1}}}


def test_unpriced_governor_records_usage_without_price_file(tmp_path):
    gov = Governor(str(tmp_path / "ledger.jsonl"), 0.0, {}, max_in_tokens=100, max_out_tokens=100, unpriced=True)
    result = governed_chat(gov, "mansio/nemochonk-flash", "hello", 10, transport=transport)
    assert result["usd"] == 0.0 and result["usd_basis"] == "unpriced_scientific"
    assert result["in"] == 3 and result["out"] == 2 and result["cached"] == 1 and result["reasoning"] == 1
    summary = gov.summary()
    assert summary["usd_basis"] == "unpriced_scientific" and summary["usd_budget_enforced"] is False
    assert summary["tokens_in_committed"] == 3 and summary["tokens_out_reasoning_committed"] == 3
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert all(row.get("unpriced") is True for row in rows)
    assert not (tmp_path / "free-zero-rates.json").exists()


def test_unpriced_governor_still_enforces_token_cap_before_transport(tmp_path):
    gov = Governor(str(tmp_path / "ledger.jsonl"), 0.0, {}, max_in_tokens=1, max_out_tokens=1, unpriced=True)
    with pytest.raises(BudgetExceeded):
        governed_chat(gov, "mansio/nemochonk-flash", "too large", 10,
                      transport=lambda *args: pytest.fail("network called over cap"))


def test_live_agent_call_cap_is_atomic_across_processes(tmp_path):
    cfg = type("Cfg", (), {})()
    shared = live(tmp_path, cap=7)
    errors = []
    def worker(index):
        try:
            emit = lambda **event: None
            model = live_agent.make_model(cfg, f"ag{index}", "mansio/nemochonk-flash", tmp_path, shared, emit, transport)
            for turn in range(10):
                try:
                    model("hello", aid=f"ag{index}", task="t", turn=turn)
                except CallBudgetReached:
                    return
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert (tmp_path / "call-tickets" / "counter").read_text() == "7"
    tickets = [p for p in (tmp_path / "call-tickets").iterdir() if p.name != "counter"]
    assert len(tickets) == 7
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert len([r for r in rows if r["k"] == "settle"]) == 7


def test_live_agent_failure_also_consumes_one_call_ticket(tmp_path):
    cfg = type("Cfg", (), {})()
    shared = live(tmp_path, cap=1)
    emit_events = []
    model = live_agent.make_model(cfg, "ag0", "mansio/nemochonk-flash", tmp_path, shared,
                                  lambda **event: emit_events.append(event),
                                  lambda *args: (500, {"error": {"type": "busy"}}))
    with pytest.raises(live_agent.ModelFailure):
        model("hello", aid="ag0", task="t", turn=1)
    assert (tmp_path / "call-tickets" / "counter").read_text() == "1"
    event = next(e for e in emit_events if e["ev"] == "model_call")
    assert event["status"] == 500 and event["usd_basis"] == "unpriced_scientific"
    with pytest.raises(CallBudgetReached):
        model("hello", aid="ag0", task="t", turn=2)


def test_price_file_and_bad_scientific_config_are_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    with pytest.raises(SystemExit, match="forbids --price-file"):
        run_p1.main(["--arm", "A3", "--agents", "1", "--difficulty", "D0", "--out", str(tmp_path),
                     "--dry", "--price-file", str(tmp_path / "rates.json")])
    for changed in ({"unpriced": False}, {"usd_basis": "priced"}, {"price_file": "x"}, {"max_model_calls": 0}):
        config = live(tmp_path)
        config.update(changed)
        with pytest.raises(SystemExit):
            live_agent.check_live_cfg(config)


def test_dry_smoke_guard_precedes_price_validation_when_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("MANSIO_ALLOW_LOCAL_SMOKE", raising=False)
    with pytest.raises(SystemExit, match="MANSIO_ALLOW_LOCAL_SMOKE"):
        run_p1.main(["--arm", "A3", "--agents", "1", "--difficulty", "D0", "--out", str(tmp_path),
                     "--dry", "--price-file", str(tmp_path / "rates.json")])


def test_p1d_dry_manifest_has_no_rate_file_and_uses_matrix_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    # Stub only the controller; process configuration and manifest generation are real.
    def fake_run(cfg, backend=None):
        cell = Path(cfg.run_dir)
        assert cfg.protocol_label == "p1d" and cfg.max_model_calls == M.CELL["max_requests"][cfg.agents]
        (cell / "events.jsonl").write_text("")
        (cell / "ledger.jsonl").write_text("")
        return {"arm": cfg.arm, "agents": cfg.agents, "lost_tasks": [], "stop_reason": "wall",
                "in_flight_at_stop": 0, "unstarted_at_stop": 0, "oracle_threads_alive_at_end": 0,
                "accepted": 0, "verified": 0, "model_calls": 0}
    monkeypatch.setattr(run_p1, "run", fake_run)
    rc = run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D2", "--out", str(tmp_path), "--dry",
                      "--run-label", "p1d-test", "--label", "p1-D2-A3-n4-s11"])
    assert rc == 0
    cell = tmp_path / "p1-D2-A3-n4-s11"
    manifest = json.loads((cell / "MANIFEST_P1.json").read_text())
    assert manifest["protocol_label"] == "p1d" and manifest["run_label"] == "p1d-test"
    assert manifest["unpriced"] is True and manifest["usd_basis"] == "unpriced_scientific"
    assert manifest["max_model_calls"] == M.CELL["max_requests"][4]
    assert "price_file" not in manifest and "price_file_sha256" not in manifest
    assert not (cell / "free-zero-rates.json").exists()
    assert p1_report.matrix_pin_status([cell])["ok"] is True


def test_amendment9_pin_and_legacy_manifest_refusal(tmp_path):
    import hashlib
    assert hashlib.sha256(Path(M.__file__).read_bytes()).hexdigest() == PIN == p1_report.PINNED_MATRIX_SHA256
    assert M.PROTOCOL_LABEL == "p1d" and M.LEGACY_PROTOCOL_LABEL == "p1c"
    cell = tmp_path / "p1d-test" / "p1-D2-A3-n4-s11"
    cell.mkdir(parents=True)
    manifest = {"protocol_label": "p1c", "run_label": "p1c-old", "p1_matrix_sha256": p1_report.P1C_PINNED_MATRIX_SHA256,
                "audit_sampling": M.AUDIT_SAMPLING, "unpriced": True, "usd_basis": "unpriced_scientific",
                "max_model_calls": 10}
    (cell / "MANIFEST_P1.json").write_text(json.dumps(manifest))
    assert p1_report.matrix_pin_status([cell])["ok"] is False
