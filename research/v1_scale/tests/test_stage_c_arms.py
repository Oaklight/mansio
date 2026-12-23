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
