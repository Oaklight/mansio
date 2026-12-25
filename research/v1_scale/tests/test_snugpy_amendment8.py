"""Offline Amendment-8 census/G10/ladder tests. No model, build, network, or launch."""
import copy
import hashlib
import json
from pathlib import Path

import pytest

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy import p1_report, run_p1
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy.oracle_backend import make_candidate
from research.v1_scale.snugpy.protocol import p1_readiness as R

REPO = Path(__file__).resolve().parents[3]


def rejection(rid="ag0:1:" + "a" * 64, **kw):
    return {"ev": "t2_rejection", "rejection_id": rid, "ns": "ag0", "ordinal": 1,
            "hash": "a" * 64, "family": "F2", "cls": "gate:regrtest_dev", **kw}


def audit(rid="ag0:1:" + "a" * 64, **kw):
    return {"ev": "audit", "tier": "T2", "rejection_id": rid, "ns": "ag0", "hash": "a" * 64,
            "family": "F2", "rerun_ok": False, "infra": False, **kw}


def test_census_requires_exactly_one_completed_audit_per_rejection():
    assert R.census_coverage([rejection(), audit()]) == {
        "ok": True, "errors": [], "rejections": 1, "completed": 1, "infra": 0}
    for events in ([rejection()], [rejection(), audit(), audit()], [audit()],
                   [rejection(), audit(rerun_ok=None, infra=True)],
                   [rejection(), audit(hash="b" * 64)], [rejection(), rejection()]):
        assert R.census_coverage(events)["ok"] is False
    assert R.census_coverage([rejection(), audit()], "p1b")["ok"] is False
    for changed in (audit(infra=None), audit(infra=True, rerun_ok=False), audit(infra=False, rerun_ok=None),
                    audit(family="F3"), audit(rerun_ok="false")):
        assert R.census_coverage([rejection(), changed])["ok"] is False
    assert R.census_coverage is M.census_coverage


def test_g10_links_distinct_agent_proposals_to_real_t1_claims():
    events = []
    for index in range(4):
        agent, cand = f"ag{index}", f"{index:064x}"
        events.append({"ev": "proposal", "agent": agent, "ns": "p", "hash": cand})
        events.append({"ev": "job", "tier": "T1", "ns": "p", "cand": cand,
                       "t_claim": 1.0, "reused": False, "proposal_agent": agent})
    result = R.g10_oracle_readiness(events, "A3", 4)
    assert result["ok"] is True and result["active_agents"] == 4
    assert R.g10_oracle_readiness(events[:6], "A3", 4)["ok"] is True
    assert R.g10_oracle_readiness(events[:4], "A3", 4)["ok"] is False
    missing = [e for e in events if not (e.get("ev") == "job" and e.get("cand") == f"{3:064x}")]
    assert R.g10_oracle_readiness(missing, "A3", 4)["ok"] is False
    reused = copy.deepcopy(events)
    for event in reused:
        if event.get("ev") == "job":
            event["reused"] = True
    assert R.g10_oracle_readiness(reused, "A3", 4)["ok"] is False
    unattributed = copy.deepcopy(events)
    for event in unattributed:
        if event.get("ev") == "job":
            event.pop("proposal_agent")
    assert R.g10_oracle_readiness(unattributed, "A3", 4)["ok"] is False
    misattributed = copy.deepcopy(events)
    for event in misattributed:
        if event.get("ev") == "job":
            event["proposal_agent"] = "ag0"
    assert R.g10_oracle_readiness(misattributed, "A3", 4)["ok"] is False
    assert R.g10_oracle_readiness(events, "A3", 1)["applicable"] is False
    assert R.g10_oracle_readiness(events, "A2", 4)["applicable"] is False


def _report(gates_pass=True):
    return {"gates": {"pass": gates_pass}, "protocol_label": "p1c",
            "matrix_pin": {"ok": True, "protocol_label": "p1c", "run_labels": ["p1c-test"]},
            "adapter_pin": {"ok": True}, "integrity": {"ok": True}, "pins": {"ok": True},
            "cell_checks": [{"cell": "p1-D2-A3-n4-s11", "arm": "A3", "agents": 4, "difficulty": "D2", "seed": 11,
                               "protocol_label": "p1c", "census_ok": True, "n_t2_rejections": 0,
                               "n_census_completed": 0, "n_census_infra": 0}]}


def _capacity(n=128):
    return {"owner_approved": True, "source": "owner-capacity-record", "price_file_owner_verified": True,
            "price_file_sha256": "0" * 64, "max_inflight": 2, "verified_active_agents": n}


def _window(n=128):
    return {"assigned": True, "coordinator": "coord-core", "max_agents": n}


def _events_by_cell(report):
    result = {}
    for cell in report["cell_checks"]:
        events = [{"ev": "start", "arm": cell["arm"], "agents": cell["agents"],
                   "run_label": "p1c-test", "cfg": {"protocol_label": "p1c"}}]
        for index in range(cell["agents"]):
            agent = f"ag{index}"
            cand = f"{index + 1:064x}"
            events.append({"ev": "proposal", "agent": agent, "ns": "p", "hash": cand})
            events.append({"ev": "job", "tier": "T1", "ns": "p", "cand": cand,
                           "t_claim": 1.0, "reused": False, "proposal_agent": agent})
        result[cell["cell"]] = events
    return result


def _g10(report=None):
    report = report or _report()
    return R.g10_cells_from_report(report, _events_by_cell(report))


def test_scale_ladder_requires_g10_for_every_eligible_a3_cell():
    report = _report()
    report["cell_checks"].append({"cell": "p1-D1-A3-n8-s11", "arm": "A3", "agents": 8,
                                  "difficulty": "D1", "seed": 11, "protocol_label": "p1c", "census_ok": True,
                                  "n_t2_rejections": 0, "n_census_completed": 0, "n_census_infra": 0})
    events = _events_by_cell(report)
    del events["p1-D1-A3-n8-s11"]
    result = R.scale_ladder_readiness(report, _capacity(), _window(), _g10(report), events)
    assert result["ready"] is False
    assert any("every eligible A3" in reason for reason in result["blocked_reasons"])


def test_scale_ladder_is_non_authorizing_and_checks_every_prerequisite():
    report = _report()
    ready = R.scale_ladder_readiness(report, _capacity(), _window(), _g10(report), _events_by_cell(report))
    assert all(step["ready"] for step in ready["steps"])
    assert ready["launch_authorized"] is False
    mutations = [
        (_report(False), _capacity(), _window(), "P1 gates"),
        (_report(), {**_capacity(), "owner_approved": False}, _window(), "gateway capacity"),
        (_report(), {**_capacity(), "price_file_owner_verified": False}, _window(), "price file"),
        (_report(), {**_capacity(), "max_inflight": 3}, _window(), "max_inflight"),
        (_report(), _capacity(16), _window(), "capacity 16 < 32"),
        (_report(), _capacity(), {"assigned": False}, "A7 window"),
        (_report(), _capacity(), _window(16), "A7 max_agents 16 < 32"),
    ]
    for report, capacity, window, needle in mutations:
        result = R.scale_ladder_readiness(report, capacity, window, _g10(report), _events_by_cell(report))
        assert result["launch_authorized"] is False
        assert any(needle in reason for step in result["steps"] for reason in step["blocked_reasons"]), needle
    assert R.scale_ladder_readiness(_report(), None, None, None)["ready"] is False


def test_scale_ladder_rejects_fabricated_stale_and_unidentified_evidence():
    report = _report()
    events = _events_by_cell(report)
    fabricated = R.scale_ladder_readiness(report, _capacity(), _window(), [{"cell": "p1-D2-A3-n4-s11", "ok": True}])
    assert fabricated["ready"] is False
    assert any("raw cell events" in reason for reason in fabricated["blocked_reasons"])

    stale_g10 = copy.deepcopy(_g10(report))
    stale_g10[0]["active_agents"] = 99
    stale = R.scale_ladder_readiness(report, _capacity(), _window(), stale_g10, events)
    assert stale["ready"] is False
    assert any("disagree with raw events" in reason for reason in stale["blocked_reasons"])

    stale_census_report = copy.deepcopy(report)
    stale_census_report["cell_checks"][0]["n_census_completed"] = 99
    stale_census = R.scale_ladder_readiness(stale_census_report, _capacity(), _window(), None, events)
    assert stale_census["ready"] is False
    assert any("census coverage is incomplete or stale" in reason for reason in stale_census["blocked_reasons"])

    unidentified = copy.deepcopy(report)
    unidentified["matrix_pin"]["run_labels"] = []
    result = R.scale_ladder_readiness(unidentified, _capacity(), _window(), None, events)
    assert result["ready"] is False
    assert any("single-run" in reason for reason in result["blocked_reasons"])

    missing_job_events = copy.deepcopy(events)
    missing_job_events["p1-D2-A3-n4-s11"] = [e for e in missing_job_events["p1-D2-A3-n4-s11"]
                                                   if e.get("ev") != "job"]
    missing = R.scale_ladder_readiness(report, _capacity(), _window(), None, missing_job_events)
    assert missing["ready"] is False
    assert any("G10" in reason for reason in missing["blocked_reasons"])

    wrong_run_events = copy.deepcopy(events)
    wrong_run_events["p1-D2-A3-n4-s11"][0]["run_label"] = "p1c-other"
    wrong_run = R.scale_ladder_readiness(report, _capacity(), _window(), None, wrong_run_events)
    assert wrong_run["ready"] is False
    assert any("start identity/protocol" in reason for reason in wrong_run["blocked_reasons"])

    bad_pin_report = copy.deepcopy(report)
    bad_pin_report["adapter_pin"]["ok"] = False
    bad_pin = R.scale_ladder_readiness(bad_pin_report, _capacity(), _window(), None, events)
    assert bad_pin["ready"] is False

    extra_events = dict(events)
    extra_events["p1-D0-A1-n1-s11"] = []
    extra = R.scale_ladder_readiness(report, _capacity(), _window(), None, extra_events)
    assert extra["ready"] is False
    assert any("cell set does not match" in reason for reason in extra["blocked_reasons"])

    malformed_events = copy.deepcopy(events)
    malformed_events["p1-D2-A3-n4-s11"].append(None)
    malformed = R.scale_ladder_readiness(report, _capacity(), _window(), None, malformed_events)
    assert malformed["ready"] is False
    assert R.g10_oracle_readiness([None], "A3", 4)["ok"] is False


def test_amendment8_matrix_pin_is_explicit_and_legacy_pin_is_retained_only_as_history():
    live = hashlib.sha256(Path(M.__file__).read_bytes()).hexdigest()
    assert p1_report.PINNED_MATRIX_SHA256 == live
    assert p1_report.LEGACY_PINNED_MATRIX_SHA256 == "dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed"
    assert live != p1_report.LEGACY_PINNED_MATRIX_SHA256
    assert M.PROTOCOL_LABEL == "p1c" and M.MIN_T2_AUDITS == 5 and M.NOISE_MAX_FRAC == 0.10


def _manifest(root: Path, label="p1-D2-A3-n4-s11", run_label="p1c-test", protocol="p1c"):
    cell = root / run_label / label
    cell.mkdir(parents=True)
    manifest = {"protocol_label": protocol, "run_label": run_label, "p1_matrix_sha256": p1_report.PINNED_MATRIX_SHA256,
                "audit_sampling": "census_eligible_noninfra_t2_rejections_v1"}
    (cell / "MANIFEST_P1.json").write_text(json.dumps(manifest))
    return cell, manifest


def test_matrix_pin_rejects_legacy_mixed_run_and_sampling_manifests(tmp_path):
    cell, manifest = _manifest(tmp_path)
    assert p1_report.matrix_pin_status([cell])["ok"] is True
    for key, value in (("protocol_label", "p1b"), ("run_label", "p1b-old"),
                       ("p1_matrix_sha256", p1_report.LEGACY_PINNED_MATRIX_SHA256),
                       ("audit_sampling", "rejection_25_percent")):
        changed = dict(manifest)
        changed[key] = value
        (cell / "MANIFEST_P1.json").write_text(json.dumps(changed))
        assert p1_report.matrix_pin_status([cell])["ok"] is False, key
        (cell / "MANIFEST_P1.json").write_text(json.dumps(manifest))
    other, _ = _manifest(tmp_path, label="p1-D2-A3-n2-s11", run_label="p1c-other")
    assert p1_report.matrix_pin_status([cell, other])["ok"] is False


def test_p1_runner_requires_p1c_label_and_records_census_provenance(tmp_path, monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    base = ["--arm", "A3", "--agents", "1", "--difficulty", "D2", "--out", str(tmp_path), "--dry",
            "--wall-s", "0.01", "--max-explore", "0", "--drain-s", "0.01"]
    with pytest.raises(SystemExit, match="p1c-"):
        run_p1.main([*base, "--run-label", "p1b-old"])
    monkeypatch.setattr(run_p1, "run", lambda cfg, backend=None: {
        "arm": cfg.arm, "agents": cfg.agents, "lost_tasks": [], "stop_reason": "wall",
        "in_flight_at_stop": 0, "unstarted_at_stop": 0, "oracle_threads_alive_at_end": 0,
        "accepted": 0, "verified": 0})
    # run() is stubbed, so provide the minimum cell artifacts for cell_checks.
    def fake_run(cfg, backend=None):
        root = Path(cfg.run_dir)
        (root / "events.jsonl").write_text("")
        (root / "ledger.jsonl").write_text("")
        assert cfg.audit_frac == 1.0 and cfg.protocol_label == "p1c"
        return {"arm": cfg.arm, "agents": cfg.agents, "lost_tasks": [], "stop_reason": "wall",
                "in_flight_at_stop": 0, "unstarted_at_stop": 0, "oracle_threads_alive_at_end": 0,
                "accepted": 0, "verified": 0}
    monkeypatch.setattr(run_p1, "run", fake_run)
    assert run_p1.main([*base, "--run-label", "p1c-test", "--label", "p1-D2-A3-n1-s11"]) == 0
    manifest = json.loads((tmp_path / "p1-D2-A3-n1-s11" / "MANIFEST_P1.json").read_text())
    assert manifest["protocol_label"] == "p1c" and manifest["run_label"] == "p1c-test"
    assert manifest["audit_sampling"] == R.M.AUDIT_SAMPLING


def _synthetic_live_cell(tmp_path, monkeypatch, extra_events=()):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    root = tmp_path / "p1c-test"
    root.mkdir()
    def fake_run(cfg, backend=None):
        cell = Path(cfg.run_dir)
        baseline = cfg.baseline
        events = [
            {"ev": "start", "t": 0.0, "arm": cfg.arm, "topology": "intra", "agents": cfg.agents,
             "run_label": cfg.run_label, "cfg": {"protocol_label": cfg.protocol_label}, "baseline": baseline},
            *[{**copy.deepcopy(e), "t": 0.5} for e in extra_events],
            {"ev": "end", "t": 1.0, "stop_reason": "wall", "lost_tasks": [], "unstarted_at_stop": [],
             "in_flight_at_stop": [], "infra_failed": []},
        ]
        (cell / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        (cell / "ledger.jsonl").write_text(json.dumps({"k": "other"}) + "\n")
        summary = {"arm": cfg.arm, "agents": cfg.agents, "lost_tasks": [], "stop_reason": "wall",
                   "in_flight_at_stop": 0, "unstarted_at_stop": 0, "oracle_threads_alive_at_end": 0,
                   "accepted": 0, "verified": 0}
        (cell / "summary.json").write_text(json.dumps(summary))
        return summary
    monkeypatch.setattr(run_p1, "run", fake_run)
    rc = run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D2", "--out", str(root), "--dry",
                      "--run-label", "p1c-test", "--label", "p1-D2-A3-n4-s11", "--wall-s", "0.01",
                      "--drain-s", "0.01", "--max-explore", "1"])
    assert rc == 0
    cell = root / "p1-D2-A3-n4-s11"
    manifest_path = cell / "MANIFEST_P1.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["dry"] = False  # synthetic report fixture; generated manifest and all other pins are real
    manifest_path.write_text(json.dumps(manifest))
    return root, cell, manifest_path


def test_report_recomputes_census_and_refuses_legacy_or_incomplete_cells(tmp_path, monkeypatch):
    held = REPO / "research/v1_scale/results/snugpy/p0/heldout-record.txt"
    rid = "ag0:1:" + "a" * 64
    root, cell, manifest_path = _synthetic_live_cell(tmp_path, monkeypatch, [rejection(rid), audit(rid)])
    report = p1_report.report(root, heldout_record=str(held))
    assert report["matrix_pin"]["ok"] is True
    assert report["cell_checks"][0]["census_ok"] is True
    assert report["cell_checks"][0]["n_census_completed"] == 1
    assert report["cell_checks"][0]["seed"] == 11
    assert "G9_CENSUS_INCOMPLETE" not in report["gates"]["failed"]

    events_path = cell / "events.jsonl"
    events = [json.loads(line) for line in events_path.read_text().splitlines()]
    events = [e for e in events if e.get("ev") != "audit"]
    events_path.write_text("".join(json.dumps(e) + "\n" for e in events))
    report = p1_report.report(root, heldout_record=str(held))
    assert report["cell_checks"][0]["census_ok"] is False
    assert "G9_CENSUS_INCOMPLETE" in report["gates"]["failed"]
    assert report["gates"]["gates"]["G9_oracle_sound"] is False

    manifest = json.loads(manifest_path.read_text())
    manifest["protocol_label"] = "p1b"
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(SystemExit, match="legacy/mixed"):
        p1_report.report(root, heldout_record=str(held))


def test_report_incomplete_cell_cannot_bypass_census(tmp_path, monkeypatch):
    held = REPO / "research/v1_scale/results/snugpy/p0/heldout-record.txt"
    root, cell, _ = _synthetic_live_cell(tmp_path, monkeypatch)
    (cell / "events.jsonl").unlink()
    report = p1_report.report(root, heldout_record=str(held))
    assert report["integrity"]["ok"] is False
    assert report["cell_checks"][0]["census_ok"] is False
    assert "G9_CENSUS_INCOMPLETE" in report["gates"]["failed"]


def _controller(protocol="p1c", audit_frac=1.0):
    ctl = RS.Controller.__new__(RS.Controller)
    ctl.cfg = RS.Cfg(run_dir="unused", protocol_label=protocol, audit_frac=audit_frac, max_infra_retries=2)
    ctl.cands = {}
    ctl.t2_rejections = {}
    ctl.oracle_s = {"explore": 0.0, "audit": 0.0, "final": 0.0}
    ctl.infra = {}
    ctl.infra_failed = []
    ctl.events = []
    ctl.jobs = []
    ctl.emit = lambda **event: ctl.events.append(event)
    ctl.add_job = lambda *args, **kwargs: ctl.jobs.append((args, kwargs))
    ctl._evidence = lambda *args: None
    ctl._drop = lambda *args: None
    return ctl


def _candidate():
    member = {"family": "F2", "description": "offline amendment test", "config_delta": {}, "patch": "",
              "expected_effect": {}, "risk": "medium"}
    return make_candidate([member]), member


def test_controller_census_schedule_and_audit_link_are_one_to_one():
    ctl = _controller()
    cand, _ = _candidate()
    payload = {"tier": "T2", "kind": "verify", "ns": "ag0", "cand": cand, "ctx": {}, "family": "F2"}
    ctl._on_oracle("o.1", payload, {"ok": False, "cls": "gate:regrtest_dev", "cost_s": 0.0})
    assert len(ctl.jobs) == 1
    args, kwargs = ctl.jobs[0]
    assert args[:3] == ("T2", "audit", "ag0")
    rid = kwargs["rejection_id"]
    assert rid and kwargs["audit"] == 1 and kwargs["rerun"] == 1
    assert ctl.events[0]["ev"] == "t2_rejection" and ctl.events[0]["rejection_id"] == rid
    audit_payload = {"tier": "T2", "kind": "audit", "ns": "ag0", "cand": cand,
                     "ctx": {"rejection_id": rid}, "parent": "gate:regrtest_dev", "family": "F2"}
    ctl._on_oracle("o.2", audit_payload, {"ok": False, "cls": "gate:regrtest_dev", "cost_s": 0.0})
    event = ctl.events[-1]
    assert event["ev"] == "audit" and event["rejection_id"] == rid and event["ns"] == "ag0"
    assert R.census_coverage(ctl.events)["ok"] is True


def test_controller_legacy_protocol_does_not_emit_or_require_census():
    ctl = _controller(protocol="p1b", audit_frac=0.0)
    cand, _ = _candidate()
    ctl._on_oracle("o.1", {"tier": "T2", "kind": "verify", "ns": "ag0", "cand": cand, "ctx": {}, "family": "F2"},
                   {"ok": False, "cls": "gate:regrtest_dev", "cost_s": 0.0})
    assert ctl.jobs == [] and ctl.t2_rejections == {}
    assert not [e for e in ctl.events if e["ev"] == "t2_rejection"]


def test_controller_preserves_agent_and_rejection_provenance_on_retries():
    cand, member = _candidate()
    ctl = _controller()
    ctl.global_seen = {}
    ctl.counter = 0
    ctl.explore_done = 0
    ctl._on_explore("x.1", {}, {"ns": "shared", "agent": "ag2", "proposals": [
        {"hash": cand["hash"], "member": member}], "dups": [], "rejected": [], "turns": 1, "busy_s": 0.0})
    assert ctl.jobs[0][1]["proposal_agent"] == "ag2"

    ctl = _controller()
    payload = {"tier": "T2", "kind": "audit", "ns": "ag0", "cand": cand,
               "ctx": {"session": "", "rerun": 1, "audit": 1, "timeouts": 0, "rejection_id": "rid"},
               "parent": "gate:regrtest_dev", "family": "F2", "proposal_agent": "ag2"}
    ctl._on_infra(payload, "ag0|" + cand["hash"], "T2", {"ok": False, "cls": "infra_error:test"})
    kwargs = ctl.jobs[0][1]
    assert kwargs["rejection_id"] == "rid" and kwargs["proposal_agent"] == "ag2"

    ctl = _controller()
    payload = {"tier": "T1", "kind": "build", "ns": "shared", "cand": cand, "ctx": {"rerun": 0, "timeouts": 0},
               "parent": None, "family": "F2", "proposal_agent": "ag2"}
    ctl._on_oracle("o.1", payload, {"ok": False, "cls": "timeout:T1_build", "cost_s": 0.0})
    assert ctl.jobs[0][1]["proposal_agent"] == "ag2"


def test_runner_stops_when_census_is_incomplete(tmp_path, monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    rid = "ag0:1:" + "a" * 64
    def fake_run(cfg, backend=None):
        cell = Path(cfg.run_dir)
        (cell / "events.jsonl").write_text(json.dumps(rejection(rid)) + "\n")
        (cell / "ledger.jsonl").write_text("")
        return {"arm": cfg.arm, "agents": cfg.agents, "lost_tasks": [], "stop_reason": "wall",
                "in_flight_at_stop": 0, "unstarted_at_stop": 0, "oracle_threads_alive_at_end": 0,
                "accepted": 0, "verified": 0}
    monkeypatch.setattr(run_p1, "run", fake_run)
    rc = run_p1.main(["--arm", "A3", "--agents", "1", "--difficulty", "D2", "--out", str(tmp_path), "--dry",
                      "--run-label", "p1c-test", "--label", "p1-D2-A3-n1-s11"])
    assert rc == 6
    checks = json.loads((tmp_path / "p1-D2-A3-n1-s11" / "cell_checks.json").read_text())
    assert checks["census_ok"] is False
