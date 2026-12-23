import json
import os
import subprocess
import sys

import pytest

from research.v1_scale.stage_c.ledger import BudgetExceeded, Governor, load_prices
from research.v1_scale.stage_c.run_arm_c import reap
from research.v1_scale.stage_c.run_c0 import ROUTES


ENV = dict(os.environ, PYTHONPATH=os.path.abspath("src") + ":" + os.path.abspath("."))


def pricefile(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({m: {"in_usd_per_mtok": 1.0, "out_usd_per_mtok": 5.0, "source": "TEST", "verified": True}
                             for m in ROUTES.values()}))
    return str(p)


def run(tmp_path, arm, *extra, check=True):
    cmd = [sys.executable, "-m", "research.v1_scale.stage_c.run_arm_c", "--arm", arm, "--out", str(tmp_path / "o"),
           "--price-file", pricefile(tmp_path), "--dry", *extra]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=ENV)
    if check:
        assert p.returncode == 0, p.stderr[-800:]
    return p, (tmp_path / "o" / f"{arm}.json")


def test_failed_calls_never_ack_empty_and_task_is_retried(tmp_path):
    p, f = run(tmp_path, "P4", "--dry-fail", "j1-s1:2", "--wall-cap", "90")
    r = json.loads(f.read_text())
    assert r["empty_acks"] == 0
    assert r["releases"] >= 1  # the failed task was given back, not acked empty
    assert r["verified"] == r["tasks"] == 12 and r["end_reason"] == "all_done"
    assert r["children_left_running"] == 0 and r["non200"] >= 2


def test_h4x_kill_and_cross_model_handoff(tmp_path):
    p, f = run(tmp_path, "H4x", "--lease-ms", "3000", "--dry-latency", "0.6", "--wall-cap", "90")
    r = json.loads(f.read_text())
    assert r["faults"], "no agent was killed"
    assert r["handoffs"], "orphaned task was not re-claimed"
    assert r["verified"] == 12 and r["empty_acks"] == 0 and r["children_left_running"] == 0


def test_reap_kills_term_ignoring_children():
    procs = {"a": subprocess.Popen(["sleep", "100"]),
             "b": subprocess.Popen(["bash", "-c", "trap '' TERM; sleep 100"])}
    import time

    time.sleep(0.3)
    killed = reap(procs)
    assert all(p.poll() is not None for p in procs.values())
    assert killed >= 1


def test_token_caps_are_price_independent(tmp_path):
    pr = load_prices(pricefile(tmp_path), [ROUTES["luna"]])
    g = Governor(str(tmp_path / "l.jsonl"), 100.0, pr, max_in_tokens=1000, max_out_tokens=1500)
    g.reserve(ROUTES["luna"], "x" * 300, 1000)
    with pytest.raises(BudgetExceeded):
        g.reserve(ROUTES["luna"], "x" * 300, 1000)  # out would be 2000 > 1500


def test_live_mode_is_guarded(tmp_path):
    cmd = [sys.executable, "-m", "research.v1_scale.stage_c.run_arm_c", "--arm", "S", "--out", str(tmp_path / "o"),
           "--price-file", pricefile(tmp_path)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env=ENV)
    assert p.returncode != 0 and ("lambda10" in p.stderr or "approval" in p.stderr)


def test_shared_ledger_accumulates_across_arms_and_charges_killed_reservations(tmp_path):
    """Two 'arms' share one ledger: an unsettled reservation (killed worker) keeps counting for the next arm."""
    m = ROUTES["luna"]
    pr = load_prices(pricefile(tmp_path), [m])
    path = str(tmp_path / "shared.jsonl")
    g1 = Governor(path, 1.0, pr, max_in_tokens=25000, max_out_tokens=56000)
    g1.reserve(m, "x" * 300, 4096)  # never settled: the worker was killed
    g2 = Governor(path, 1.0, pr, max_in_tokens=25000, max_out_tokens=56000)  # next arm, same ledger
    assert g2.summary()["tokens_out_reasoning_committed"] == 4096
    assert g2.spent() > 0


def test_4096_reservation_is_compatible_with_global_token_caps(tmp_path):
    """Worst case 4 concurrent reservations of 4096 must still fit when settled use is at the expected C0b total."""
    m = ROUTES["luna"]
    pr = load_prices(pricefile(tmp_path), [m])
    g = Governor(str(tmp_path / "l.jsonl"), 100.0, pr, max_in_tokens=25000, max_out_tokens=56000)
    for _ in range(31):  # ~31k settled output+reasoning (expected C0b total from the C0 profile)
        rid, usd = g.reserve(m, "x" * 600, 4096)
        g.settle(rid, m, 200, 300, 1000, 0, 0, 10.0, reserved_usd=usd)
    held = [g.reserve(m, "x" * 600, 4096) for _ in range(4)]  # 4 agents in flight at the very end
    assert len(held) == 4
    with pytest.raises(BudgetExceeded):  # a fifth would break the cap: caps still bind
        for _ in range(8):
            g.reserve(m, "x" * 600, 4096)


def test_anomalous_200_is_recorded_and_agents_fail_closed(tmp_path):
    p, f = run(tmp_path, "P4", "--dry-empty200", "1000", "--wall-cap", "60")
    r = json.loads(f.read_text())
    assert r["end_reason"] == "agents_exited" and r["empty_acks"] == 0 and r["acked"] == 0
    assert r["calls"] <= 4 * 3  # each agent stops after 3 anomalies instead of paying until the cap
    assert r["ledger"]["reservation_kept_calls"] == r["calls"]
    assert r["ledger"]["reservation_kept_out_tokens"] == r["calls"] * 4096  # reported apart from metered tokens
    ev = [json.loads(line) for fp in (tmp_path / "o" / "P4").glob("agent*.jsonl") for line in fp.read_text().splitlines()]
    shapes = [e["anomaly"] for e in ev if e["ev"] == "call"]
    assert shapes and all(s and s["error_code"] == "empty" and s["body_parsed"] for s in shapes)
    assert any(e["ev"] == "anomaly_halt" for e in ev)


def test_intermittent_anomalies_do_not_halt_and_never_trigger_repairs(tmp_path):
    p, f = run(tmp_path, "P4", "--dry-empty200", "2", "--wall-cap", "90")
    r = json.loads(f.read_text())
    assert r["end_reason"] == "all_done" and r["verified"] == 12 and r["empty_acks"] == 0
    assert r["repair_calls"] == 0  # anomalous 200s were released, not repaired
    assert r["releases"] >= 2
