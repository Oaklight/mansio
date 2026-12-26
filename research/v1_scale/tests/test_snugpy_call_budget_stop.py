"""Focused offline tests for Amendment-9 call-budget stop semantics."""
import json
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task

from research.v1_scale.snugpy import p1_report, run_p1
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.oracle_backend import SimBackend


def test_classify_unfinished_separates_pending_explore_and_oracle(tmp_path):
    db = tmp_path / "q.db"
    queue = MailboxQueue(db, lease_ms=60000)
    queue.add(Task("x1", "P0", "x1", payload={"kind": "explore"}, requires=[]))
    queue.add(Task("o1", "oracle-T1", "o1", payload={"kind": "build"}, requires=[]))
    cfg = RS.Cfg(run_dir=str(tmp_path))
    ctl = RS.Controller(cfg, tmp_path, db, EvidenceStore(tmp_path / "store"), lambda **kw: None, {}, {})
    ctl.tasks = {
        "x1": {"kind": "explore"},
        "o1": {"kind": "build"},
        "ghost": {"kind": "build"},
    }
    result = ctl.classify_unfinished()
    assert result["pending_explore_at_stop"] == ["x1"]
    assert result["pending_oracle_at_stop"] == ["o1"]
    assert result["unstarted_at_stop"] == ["x1", "o1"]
    assert result["lost"] == ["ghost"]


def test_call_budget_is_normal_stop_but_pending_oracle_fails_closed():
    clean = {"stop_reason": "call_budget", "in_flight_at_stop": [], "unstarted_at_stop": [],
             "pending_oracle_at_stop": [], "oracle_threads_alive_at_end": []}
    assert run_p1.cell_exit_code(clean, []) == 0
    pending_oracle = dict(clean, pending_oracle_at_stop=["o1"])
    assert run_p1.cell_exit_code(pending_oracle, []) == 5
    pending_explore_only = dict(clean, unstarted_at_stop=["x1"], pending_explore_at_stop=["x1"])
    # Legacy conservative accounting still refuses any unstarted task; no work is hidden.
    assert run_p1.cell_exit_code(pending_explore_only, []) == 5
    assert run_p1.cell_exit_code(dict(clean, stop_reason="agents_exited"), []) == 5
    assert "call_budget" in p1_report.NORMAL_STOP


def test_launcher_and_report_accept_call_budget_and_reject_abnormal_stop(tmp_path):
    launcher = (Path(RS.__file__).parent / "protocol" / "p1_launch.sh").read_text()
    assert "wall|max_explore|token_budget|call_budget|oracle_budget" in launcher
    cell = tmp_path / "p1-D0-A1-n1-s11"
    cell.mkdir()
    manifest = {"dry": False}
    (cell / "MANIFEST_P1.json").write_text(json.dumps(manifest))
    (cell / "events.jsonl").write_text(json.dumps({"ev": "start"}) + "\n")
    (cell / "ledger.jsonl").write_text("{}\n")
    summary = {"stop_reason": "call_budget", "in_flight_at_stop": [], "oracle_threads_alive_at_end": []}
    (cell / "summary.json").write_text(json.dumps(summary))
    result = p1_report.integrity_status(tmp_path, [cell])
    assert result["abnormal_stop"] == []
    summary["stop_reason"] = "agents_exited"
    (cell / "summary.json").write_text(json.dumps(summary))
    result = p1_report.integrity_status(tmp_path, [cell])
    assert result["abnormal_stop"] and result["ok"] is False


def test_cap_priority_and_no_new_explore_with_real_controller(monkeypatch, tmp_path):
    """Drive the actual run loop with exited process handles and a reached call cap."""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "events.jsonl").write_text(json.dumps({"ev": "model_call"}) + chr(10))
    cfg = RS.Cfg(run_dir=str(run_dir), arm="A1", agents=1, wall_s=100.0, max_explore=10,
                  drain_s=0.01, max_model_calls=1, agent_mode="process",
                  live={"models": ["mansio/nemochonk-flash"], "dry": {}})
    added = []
    real_add_explore = RS.Controller.add_explore
    def recording_add_explore(self, proj):
        added.append(proj)
        return real_add_explore(self, proj)
    monkeypatch.setattr(RS.Controller, "add_explore", recording_add_explore)
    class Exited:
        returncode = 0
        def poll(self): return 0
        def wait(self, timeout=None): return 0
    monkeypatch.setattr(RS.subprocess, "Popen", lambda *args, **kwargs: Exited())
    monkeypatch.setattr(RS, "runtime_mismatch", lambda *args: [])
    monkeypatch.setattr(RS.Controller, "start_finalize", lambda self: None)
    monkeypatch.setattr(RS.Controller, "drop_all_trees", lambda self: None)
    # No accepted candidates means finalization is a no-op; the initial explore remains pending.
    summary = RS.run(cfg, backend=SimBackend(seed=1), model=None)
    assert summary["stop_reason"] == "call_budget"
    assert added == ["P0"]  # initial task only; cap prevents all subsequent explore creation
    assert summary["pending_explore_at_stop"] == ["x.1"]
    assert summary["pending_oracle_at_stop"] == []
    assert (run_dir / "stop.flag").read_text() == "call_budget"
    assert run_p1.cell_exit_code(summary, []) == 5  # pending work is not hidden


def test_real_halt_has_priority_over_call_cap(monkeypatch, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / "events.jsonl").write_text(json.dumps({"ev": "model_call"}) + chr(10))
    (run_dir / "halt.flag").write_text("error_burst")
    cfg = RS.Cfg(run_dir=str(run_dir), arm="A1", agents=1, wall_s=100.0, max_explore=10,
                  drain_s=0.01, max_model_calls=1, agent_mode="process",
                  live={"models": ["mansio/nemochonk-flash"], "dry": {}})
    monkeypatch.setattr(RS.subprocess, "Popen", lambda *args, **kwargs: type("Exited", (), {
        "returncode": 1, "poll": lambda self: 1, "wait": lambda self, timeout=None: 1})())
    monkeypatch.setattr(RS, "runtime_mismatch", lambda *args: [])
    monkeypatch.setattr(RS.Controller, "start_finalize", lambda self: None)
    monkeypatch.setattr(RS.Controller, "drop_all_trees", lambda self: None)
    summary = RS.run(cfg, backend=SimBackend(seed=1), model=None)
    assert summary["stop_reason"] == "halt_error_burst"
    assert run_p1.cell_exit_code(summary, []) == 5
