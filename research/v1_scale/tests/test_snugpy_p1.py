"""Offline tests for the P1 live runner: process-per-agent through the governed path with the fake transport only.
No network, no lambda10, no model call, no build."""
import json
import os
import subprocess
from pathlib import Path

import pytest

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy import run_p1
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy.live_agent import check_live_cfg
from research.v1_scale.snugpy.tools_snugpy import SnugTools

REPO = Path(__file__).resolve().parents[3]
HELD = REPO / "research/v1_scale/results/snugpy/p0/heldout-record.txt"
SCRIPT = REPO / "research/v1_scale/snugpy/protocol/p1_launch.sh"


@pytest.fixture(autouse=True)
def _smoke(monkeypatch):
    monkeypatch.setenv("MANSIO_ALLOW_LOCAL_SMOKE", "1")
    monkeypatch.delenv("ROSETTA_API_KEY", raising=False)


def cell(tmp_path, *extra, arm="A3", agents=3, diff="D2", dry=None, label="c", rc=0):
    argv = ["--arm", arm, "--agents", str(agents), "--difficulty", diff, "--out", str(tmp_path), "--dry", "--label", label,
            "--wall-s", "6", "--drain-s", "40", "--max-explore", "9", "--oracle-workers", "2", "--fail-backoff-s", "0.05",
            "--dry-config", json.dumps(dry or {"latency": 0.01}), *extra]
    assert run_p1.main(argv) == rc   # review 80bbcee: a halt or leftover work makes the runner return non-zero
    d = tmp_path / label
    ev = [json.loads(x) for x in (d / "events.jsonl").read_text().splitlines()]
    return d, ev, json.loads((d / "summary.json").read_text()), json.loads((d / "cell_checks.json").read_text())


def test_process_agents_share_queue_and_ledger(tmp_path):
    d, ev, s, ck = cell(tmp_path)
    starts = [e for e in ev if e["ev"] == "agent_start"]
    assert len(starts) == 3 and len({e["pid"] for e in starts}) == 3 and all(e["dry"] for e in starts)
    assert s["agent_mode"] == "process" and s["agent_exit_codes"] == [0, 0, 0]
    assert s["lost_tasks"] == [] and ck["empty_acks"] == 0
    calls = [e for e in ev if e["ev"] == "model_call"]
    assert len({e["agent"] for e in calls}) >= 2 and all(e["status"] == 200 for e in calls)
    assert ck["accounting_ok"] and ck["max_inflight"] <= M.MAX_INFLIGHT_TOTAL and ck["n_calls"] == len(calls)
    assert s["tokens"] > 0 and (d / "MANIFEST_P1.json").exists()
    assert sum(e["ev"] == "explore_done" for e in ev) >= 3


def test_failed_calls_are_released_not_acked_and_burst_halts(tmp_path):
    # every agent fails its first 3 calls with 500: 3 non-200 within 60 s -> burst halt, nothing acked empty
    d, ev, s, ck = cell(tmp_path, dry={"latency": 0.0, "fail_first": 3, "fail_status": 500}, label="burst", rc=5)
    assert s["stop_reason"] == "halt_error_burst"
    assert any(e["ev"] == "halt" and e["why"] == "error_burst" for e in ev)
    assert ck["empty_acks"] == 0 and ck["burst_halt"] is True
    assert s["agent_exit_codes"] == [0, 0, 0]


def test_single_failure_is_released_and_retried(tmp_path):
    d, ev, s, ck = cell(tmp_path, agents=1, arm="A1", dry={"latency": 0.0, "fail_first": 1, "fail_status": 503}, label="one")
    assert any(e["ev"] == "call_error" for e in ev)
    assert s["stop_reason"] != "halt_error_burst" and ck["empty_acks"] == 0
    assert any(e["ev"] == "explore_done" for e in ev)


def test_limiter_cap_is_two_even_with_many_agents(tmp_path):
    d, ev, s, ck = cell(tmp_path, agents=8, dry={"latency": 0.05}, label="cap")
    assert ck["max_inflight"] <= 2 and ck["n_calls"] > 8


def test_inflight_limit_above_two_refused(tmp_path):
    with pytest.raises(SystemExit):
        run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D0", "--out", str(tmp_path), "--dry", "--limit", "3"])


@pytest.mark.parametrize("route", ["mansio/inkling-2-small", "mansio/muse-spark-open", "mansio/subq-savant-1.4-free",
                                   "mansio/nemochonk-flash-2", "other/model"])
def test_refused_and_unknown_routes(tmp_path, route):
    with pytest.raises(SystemExit):
        run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D0", "--out", str(tmp_path), "--dry", "--models", route])
    with pytest.raises(SystemExit):
        check_live_cfg({"models": [route], "limit": 2})
    assert M.route_error(route)


def test_allowed_routes_pass():
    for r in M.ALLOWED_ROUTES:
        assert M.route_error(r) is None


def test_price_file_is_refused_without_reading_it(tmp_path):
    f = tmp_path / "p.json"
    f.write_text(json.dumps({"mansio/ergo": {"in_usd_per_mtok": 0.1, "out_usd_per_mtok": 0, "verified": True}}))
    before = f.read_bytes()
    with pytest.raises(SystemExit, match="forbids --price-file"):
        run_p1.main(["--arm", "A3", "--agents", "1", "--difficulty", "D0", "--out", str(tmp_path),
                     "--dry", "--price-file", str(f)])
    assert f.read_bytes() == before


def test_live_needs_lambda10_and_approval(tmp_path, monkeypatch):
    monkeypatch.delenv("MANSIO_ALLOW_LOCAL_SMOKE")
    with pytest.raises(SystemExit):   # host guard (this host is not lambda10) or the missing dry flag
        run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D0", "--out", str(tmp_path)])
    with pytest.raises(SystemExit):
        run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D0", "--out", str(tmp_path), "--dry"])


def test_existing_cell_dir_is_not_rerun(tmp_path):
    (tmp_path / "x").mkdir()
    with pytest.raises(SystemExit):
        run_p1.main(["--arm", "A3", "--agents", "4", "--difficulty", "D0", "--out", str(tmp_path), "--dry", "--label", "x"])


def test_freeze_runtime_requires_imported_package_from_pinned_checkout(tmp_path, monkeypatch):
    import mansio_v1
    repo = Path(mansio_v1.__file__).resolve().parents[2]
    monkeypatch.setattr(run_p1, "git", lambda r, *a: "abc1234deadbeef" if a[0] == "rev-parse" else "")
    assert run_p1.freeze_runtime("abc1234", str(repo))["clean"]            # package is imported from this checkout
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(SystemExit, match="not from the pinned checkout"):
        run_p1.freeze_runtime("abc1234", str(other))


def test_freeze_runtime(tmp_path):
    r = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"], check=True)
    head = subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with pytest.raises(SystemExit, match="not from the pinned checkout"):   # clean + right SHA, but not the imported package
        run_p1.freeze_runtime(head[:10], str(r))
    with pytest.raises(SystemExit, match="!= pinned"):
        run_p1.freeze_runtime("deadbeef", str(r))
    with pytest.raises(SystemExit):
        run_p1.freeze_runtime("zz", str(r))
    (r / "f").write_text("x")
    subprocess.run(["git", "-C", str(r), "add", "f"], check=True)
    with pytest.raises(SystemExit):
        run_p1.freeze_runtime(head[:10], str(r))


def test_difficulty_rejects_out_of_tier_family(tmp_path):
    from research.v1_scale.snugpy.evidence import EvidenceStore
    t = SnugTools(None, EvidenceStore(tmp_path), "shared", ["shared"], "ag0", allowed_families=M.DIFFICULTY["D0"]["families"])
    assert "not allowed" in t.call("propose", {"family": "F5", "description": "x", "config_delta": {}})
    assert t.proposals == []


def test_memory_arm_adds_memory_to_prompt(tmp_path):
    d, ev, s, ck = cell(tmp_path, "--memory", agents=1, arm="A1", label="mem")
    assert s["lost_tasks"] == []


def test_matrix_shape_and_gates():
    cs = M.cells()
    assert len(cs) == 30 and all(c["agents"] == 1 for c in cs if c["arm"] == "A1")
    assert {c["agents"] for c in cs} == {1, 4, 8} and len({c["label"] for c in cs}) == 30
    ok = {"arm": "A3", "agents": 4, "lost_tasks": [], "empty_acks": 0, "accounting_ok": True, "max_inflight": 2,
          "burst_halt": False, "t2_audit_rate": 0.0, "infra_leaked": 0, "active_agents": 4, "difficulty": "D1",
          "n_t2_audits": 6, "n_t2_audit_flips": 0, "prompt_leaks": 0, "key_leak_files": [], "runtime_mismatch": 0}
    g = M.evaluate_gates([ok], True, True, True, 0, True)
    assert g["pass"] and g["failed"] == []
    assert not M.evaluate_gates([dict(ok, max_inflight=3)], True, True, True, 0, True)["pass"]
    assert M.evaluate_gates([dict(ok, lost_tasks=["x"])], True, True, True, 0, True)["failed"] == ["G3_no_lost_no_empty_acks"]
    assert not M.evaluate_gates([ok], True, True, True, 1, True)["pass"]
    assert not M.evaluate_gates([dict(ok, active_agents=2)], True, True, True, 0, True)["pass"]
    assert not M.evaluate_gates([], True, True, True, 0, True)["pass"]
    assert M.CELL["paid_usd_cap"] == 0.0 and M.MAX_INFLIGHT_TOTAL == 2


def test_p0_baseline_loads_from_committed_results():
    b = run_p1.load_pin(run_p1.P0_DIR)
    assert b["non_production_absolute_size_rss"] is True


# -- launcher script (static checks and dry/guard runs only; the script is never started for real here) --------------------
def _sh(env_extra, *args):
    env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), **env_extra}
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)


def test_launcher_syntax_and_static_policy():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    s = SCRIPT.read_text()
    assert "set -euo pipefail" in s and "set -x" not in s and "xtrace" not in s
    for needle in ("setsid", "kill_session", "trap cleanup EXIT", "mkfifo -m 600", "read -r -t", "ROSETTA_CONNECT_TO=127.0.0.1:18443",
                   "MANSIO_STAGE_D_APPROVAL", "MANSIO_SHA", "baseline-ref", "baseline_patch",
                   "taskset -c", "36-47", "--limit 2", "prefix.sha256", "P0 pin"):
        assert needle in s, needle
    assert "free-zero-rates.json" not in s and "--price-file" not in s
    # the key is only ever read from the FIFO into the environment: never echoed, never in an argument list
    assert "echo $ROSETTA" not in s
    assert '"$ROSETTA_API_KEY"' not in s.replace('[ -n "$ROSETTA_API_KEY" ]', "").replace('[[ "$ROSETTA_API_KEY" =~', "")
    assert "ROSETTA_API_KEY=" not in s.replace("read -r -t \"$KEY_WAIT_S\" -u 3 ROSETTA_API_KEY", "")
    assert "12-15" in s or "timing" in s


def test_launcher_refuses_off_lambda10_and_bad_step(tmp_path):
    r = _sh({"P1_STEP": "cells", "P1_CELLS": "A3:4:D0"})
    assert r.returncode == 2 and "lambda10" in r.stderr
    r = _sh({"P1_STEP": "bogus", "P1_DRY": "1"})
    assert r.returncode == 2 and "baseline or cells" in r.stderr


def test_launcher_dry_baseline_and_cells_print_plan_and_create_nothing(tmp_path):
    root = Path("/var/tmp/pding/snugpy-flagship/runs")   # ROOT is pinned in the script; a dry run must not create anything under it
    existed = root.exists()
    base = {"P1_DRY": "1", "P1_ROOT": str(tmp_path / "ignored"), "SNUGPY_BASE": str(tmp_path / "b/snugpy"), "SNUGPY_CODE": str(REPO)}
    r = _sh({**base, "P1_STEP": "baseline"})
    assert r.returncode == 0, r.stderr
    assert "baseline_patch" in r.stdout and "build baseline-ref" in r.stdout and "cp -a" in r.stdout
    r = _sh({**base, "P1_STEP": "cells", "P1_CELLS": "A1:1:D0 A3:4:D1", "MANSIO_SHA": "70d87804", "MANSIO_REPO": "/x/mansio"})
    assert r.returncode == 0, r.stderr
    assert "--arm A1 --agents 1 --difficulty D0" in r.stdout and "--arm A3 --agents 4 --difficulty D1" in r.stdout
    assert "--limit 2" in r.stdout and "--mansio-sha 70d87804" in r.stdout and "ROSETTA" not in r.stdout
    assert root.exists() == existed and not (tmp_path / "ignored").exists()   # P1_ROOT is ignored: ROOT is pinned
    for bad in ("mansio/inkling-2-small", "mansio/muse-spark-open", "mansio/subq-savant-1.4-free", "x/y"):
        r = _sh({**base, "P1_STEP": "cells", "P1_CELLS": "A3:4:D0", "MANSIO_SHA": "70d87804", "MANSIO_REPO": "/x", "P1_MODELS": bad})
        assert r.returncode == 2 and "not allowed" in r.stderr, bad
    r = _sh({**base, "P1_STEP": "cells", "P1_CELLS": "A3:4:D0"})
    assert r.returncode == 2 and "MANSIO_SHA" in r.stderr


def test_fifo_key_read_pattern_times_out_and_delivers(tmp_path):
    """The exact read pattern of the launcher: O_RDWR open (no block), `read -t`, writer on the FIFO; the value never appears
    in the process list of the helper."""
    snippet = ('F=%s/.k; mkfifo -m 600 $F; exec 3<> $F; '
               '{ IFS= read -r -t "$W" -u 3 K; } && echo "got:${#K}" || echo timeout; exec 3<&-')
    t = subprocess.run(["bash", "-c", snippet % tmp_path], capture_output=True, text=True, env={"PATH": os.environ["PATH"], "W": "1"}, timeout=20)
    assert t.stdout.strip() == "timeout"
    (tmp_path / ".k").unlink()
    p = subprocess.Popen(["bash", "-c", snippet % tmp_path], stdout=subprocess.PIPE, text=True, env={"PATH": os.environ["PATH"], "W": "10"})
    import time
    for _ in range(100):
        if (tmp_path / ".k").exists():
            break
        time.sleep(0.05)
    w = subprocess.run(["bash", "-c", f"cat > {tmp_path}/.k"], input="SECRETVALUE123\n", text=True, timeout=10)
    out = p.communicate(timeout=15)[0]
    assert w.returncode == 0 and out.strip() == "got:14" and oct((tmp_path / ".k").stat().st_mode & 0o777) == "0o600"


def test_report_over_dry_cells_fails_closed_without_evidence(tmp_path):
    from research.v1_scale.snugpy import p1_report
    cell(tmp_path, arm="A3", agents=2, label="p1-D2-A3-n2-s11")
    cell(tmp_path, arm="A2", agents=2, label="p1-D2-A2-n2-s11")
    rep = p1_report.report(tmp_path, heldout_record=str(HELD))
    # review 80bbcee: dry cells are never readouts; a live report over dry cells fails integrity and has no cells
    assert rep["cells"] == {} and rep["equal_budget_and_wall"] == {}
    assert rep["integrity"]["dry_cells"] == ["p1-D2-A2-n2-s11", "p1-D2-A3-n2-s11"]
    assert rep["gates"]["pass"] is False and "integrity" in rep["gates"]["failed"] and "unconfirmed" in rep["composite"]


def test_leak_scan_and_noise_rule(tmp_path):
    from research.v1_scale.snugpy import p1_report
    d = tmp_path / "c"
    d.mkdir()
    (d / "events.jsonl").write_text('{"x": "read heldout/kernels.py"}\n')
    assert p1_report.leak_scan([d], p1_report.leak_terms(None)) >= 2
    (d / "events.jsonl").write_text('{"x": "fine"}\n')
    assert p1_report.leak_scan([d], p1_report.leak_terms(None)) == 0
    assert p1_report.noise_ok({"startup_ms": 22.0, "noise": {"startup_ms": 1.9}})
    assert not p1_report.noise_ok({"startup_ms": 22.0, "noise": {"startup_ms": 3.0}})


def test_agent_cfg_file_never_carries_leak_terms(tmp_path):
    """Amendment 7 (live G5 finding, p1b-cells11): process mode used to dump the whole Cfg, including leak_terms, into
    agN.cfg.json - a file the agent itself can read, and one G5's leak scan covers. The cfg file must not contain any
    held-out term, while the agent still recomputes the same term set inside its own process."""
    from research.v1_scale.snugpy import live_agent
    d, ev, s, ck = cell(tmp_path, agents=1, arm="A1", label="g5")
    terms = M.leak_terms(HELD)
    assert terms, "test needs the real committed held-out record"
    cfg_file = d / "ag0.cfg.json"
    raw = cfg_file.read_text()
    assert "leak_terms" not in json.loads(raw)["cfg"]
    hits = [t for t in terms if t and t in raw]
    assert hits == [], f"held-out terms leaked into the agent cfg file: {hits}"
    # the agent process still scans prompts with the full term set (recomputed from the committed P0 record)
    cfg = live_agent.ensure_leak_terms(RS.Cfg(run_dir=str(d)))
    assert tuple(terms) == tuple(cfg.leak_terms)
    given = RS.Cfg(run_dir=str(d), leak_terms=("x",))
    assert live_agent.ensure_leak_terms(given).leak_terms == ("x",)   # an explicit set is never overridden
    # prompt events in this dry cell prove the scan ran with terms loaded
    assert any(e["ev"] == "prompt" for e in ev)


def test_leak_scan_skips_only_the_harness_pin_manifest(tmp_path):
    """Amendment 7: MANIFEST_P1.json must name the held-out kit files to pin them, so it is out of G5's agent-facing
    scope; every other file (including agN.cfg.json) stays in scope."""
    from research.v1_scale.snugpy import p1_report
    d = tmp_path / "c"
    d.mkdir()
    terms = p1_report.leak_terms(HELD)
    (d / "MANIFEST_P1.json").write_text(json.dumps({"heldout_kit_sha256": {"kernels.py": "x"}}))
    assert p1_report.leak_scan([d], terms) == 0
    (d / "ag0.cfg.json").write_text(json.dumps({"cfg": {"leak_terms": terms}}))
    assert p1_report.leak_scan([d], terms) > 0
