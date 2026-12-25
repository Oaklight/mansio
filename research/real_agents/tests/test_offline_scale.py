"""Offline end-to-end scale/topology mechanics; never evidence of model quality or live capacity."""

import json
import math

import pytest

from research.real_agents import check as C
from research.real_agents import run as R
from research.v1_scale.stage_d import run_d

MODELS = ("mansio/test-alpha", "mansio/test-beta")


def _run(tmp_path, monkeypatch, agents, *extra):
    original = run_d.subprocess.Popen
    monkeypatch.setattr(run_d.subprocess, "Popen", original)
    price = tmp_path / "prices.json"
    price.write_text(json.dumps({m: {"in_usd_per_mtok": 0, "out_usd_per_mtok": 0,
                                     "source": "TEST-free", "verified": True} for m in MODELS}))
    label = "offline"
    out = tmp_path / "out"
    R.main(["--dry", "--group", "16", "--label", label, "--out", str(out),
            "--price-file", str(price), "--scratch", str(tmp_path), "--agents", str(agents),
            "--limit", "2", "--k", "3", "--wall-cap", "120", "--backoff-s", "0.01",
            "--poll-s", "0.02", "--oracle-limit-s", "8", "--oracle-slots", "4",
            "--est-call-s", "0.01", "--models", ",".join(MODELS), "--dry-config", '{"latency":0.01}', *extra])
    raw = json.loads((out / f"{label}.json").read_text())
    report = json.loads((out / f"{label}.real_agents.postcheck.json").read_text())
    events = []
    for path in out.glob(f"{label}.agent[0-9]*.jsonl"):
        events.extend(json.loads(line) for line in path.read_text().splitlines())
    assert report["passed"], report
    assert raw["end_reason"] == "all_done" and raw["units"]["open"] == 0
    assert raw["units"]["verified"] > 0 and raw["metrics"]["calls"] > 0
    assert 0 < report["productive_identities"] <= report["active_identities"] <= agents
    controller = [json.loads(line) for line in (out / f"{label}.controller.jsonl").read_text().splitlines()]
    events.extend(controller)
    assert C.check(events, 2, tol=0, require_model_calls=False) == []
    starts = [e for e in events if e.get("ev") == "agent_start"]
    assert len({e["agent"] for e in starts}) == agents
    assert len({e["pid"] for e in starts}) == math.ceil(agents / 16)
    return raw, report, events


@pytest.mark.parametrize("agents", [32, 64, 128])
def test_scale_identities_and_shards_with_honest_work_counts(tmp_path, monkeypatch, agents):
    # Four units for K=3: most identities may be idle. Counts are reported, not hidden or called per-agent yield.
    raw, report, _ = _run(tmp_path, monkeypatch, agents, "--topology", "intra")
    print(f"OFFLINE_SCALE agents={agents} active={report['active_identities']} productive={report['productive_identities']}")
    assert raw["agents"] == agents and raw["request_limited"] is True
    assert len(json.loads((tmp_path / "out" / "offline.controller.jsonl").read_text().splitlines()[0])["units"]) == 4
    assert report["evidence_scope"].startswith("harness mechanics only")


def test_inter_productive_work_exceeds_identity_count(tmp_path, monkeypatch):
    raw, report, events = _run(tmp_path, monkeypatch, 8, "--topology", "inter", "--m", "2", "--k", "4")
    run_start = next(e for e in events if e.get("ev") == "run_start")
    assert len(run_start["units"]) == 12 > raw["agents"]
    assert raw["units"]["verified"] > 0 and raw["metrics"]["edges_inter"] == 0
    assert report["productive_identities"] > 1


def test_mixed_release_edges_and_heterogeneous_models(tmp_path, monkeypatch):
    raw, _, events = _run(tmp_path, monkeypatch, 4, "--topology", "hybrid", "--m", "2",
                          "--release-edges", "--pool-mode", "disjoint", "--models", ",".join(MODELS))
    assert raw["metrics"]["edges_inter"] > 0 and raw["metrics"]["isolation_violations"] == 0
    starts = [e for e in events if e.get("ev") == "agent_start"]
    assert {e["model"] for e in starts} == set(MODELS)
    assert {e["model"] for e in events if e.get("ev") == "call"} == set(MODELS)
    claims = [e for e in events if e.get("ev") == "claim"]
    allowed = next(e for e in events if e.get("ev") == "run_start")["allowed"]
    assert all(e["proj"] in allowed[e["agent"]] for e in claims)
