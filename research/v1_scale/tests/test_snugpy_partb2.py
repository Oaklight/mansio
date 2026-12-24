"""Fixes for the FAIL review of 46be832: audit tree kept, held-out dimensions, job lock / lease wait, tree release, infra
caching, timeout/crash classes, live baseline refusal, T0 gaps, patch-record pinning, t table, Ctrl-C, baseline definition."""
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

from research.v1_scale.snugpy import live_backend as LB
from research.v1_scale.snugpy import oracle_backend as OB
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy import timing_ab as TA
from research.v1_scale.snugpy.analyze_snugpy import analyze
from research.v1_scale.snugpy.hypothesis import Hypothesis, t0_check
from research.v1_scale.snugpy.oracle_backend import SimBackend
from research.v1_scale.tests.test_snugpy_partb import (FakeRun, cand_of, live_env, mk_backend, _events,  # noqa: F401
                                                       PATCH)

P0 = Path(__file__).resolve().parents[1] / "results" / "snugpy" / "p0"


# -- 1 audit reuses a kept tree; an infra audit result is never "failure reproduced" --------------------------------------------
def test_t2_candidate_failure_keeps_the_tree_for_the_audit(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    assert b.run("T1", c, {})["ok"]
    L = b.layout("T1", c, {})

    class Fail(FakeRun):
        def __call__(self, argv, **kw):
            r = super().__call__(argv, **kw)
            if "-m" in argv and "test" in argv and "snugpy_build.cli" not in argv:
                return subprocess.CompletedProcess(argv, 1, "Result: FAILURE\n1 test failed:\n    test_x\n", "")
            return r
    monkeypatch.setattr(LB.subprocess, "run", Fail(b))
    r = b.run("T2", c, {})
    assert r["cls"] == "gate:regrtest_dev" and L.ws.exists()          # kept: the audit rerun finds the tree
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    a = b.run("T2", c, {"rerun": 1})                                    # the audit: same tree, no workspace_missing
    assert a["ok"] and a["cls"] is None
    b.cleanup(c, {})
    assert not L.work.exists()


class AuditInfra(SimBackend):
    """Every T2 audit rerun comes back as an infrastructure error (e.g. the tree is gone)."""

    def run(self, tier, cand, ctx):
        res = super().run(tier, cand, ctx)
        if tier == "T2" and ctx.get("rerun"):
            return dict(res, ok=False, cls="infra_error:workspace_missing")
        if tier == "T2":   # every first T2 fails, so an audit is always queued (deterministic)
            return dict(res, ok=False, cls="gate:regrtest_dev")
        return res


def test_infra_audit_is_not_a_reproduced_failure(tmp_path):
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=2, wall_s=3.0, max_explore=12, seed=3, drain_s=20.0, audit_frac=1.0,
                  max_infra_retries=0), backend=AuditInfra(seed=3))
    aud = [e for e in _events(d) if e["ev"] == "audit"]
    assert aud and all(a["rerun_ok"] is None and a["infra"] for a in aud)
    a = analyze(d)
    assert a["audits_infra"] == len(aud) and a["false_reject_audits"] == 0 and a["false_rejects"] == 0


# -- 2 held-out measures every dimension --------------------------------------------------------------------------------------
def test_heldout_measures_all_three_dimensions(monkeypatch):
    calls = []

    def fake_run(py, args):
        calls.append(args)
        return 20.0, 9000.0, " OK 0123\n", 0
    monkeypatch.setattr(TA, "_run", fake_run)
    m = TA.measure_heldout("/x/python3")
    assert set(m) == {"startup_ms", "rss_kib", "throughput"} and m["rss_kib"] == 9000.0 and m["startup_ms"] == 20.0
    assert calls[0][0] == "-c" and "sqlite3" in calls[0][1]


def test_heldout_dimension_is_confirmed_only_when_significant():
    base = {"core_stripped_bytes": 3947032.0}
    held = {"startup_ms": {"significant": True, "delta": -1.5}, "rss_kib": {"significant": False, "delta": -30.0}}
    imp = {"startup_ms": -1.5, "rss_kib": -30.0}
    assert RS.heldout_unconfirmed(imp, held, {}, base) == ["rss_kib"]
    held["rss_kib"] = {"significant": True, "delta": -30.0}
    assert RS.heldout_unconfirmed(imp, held, {}, base) == []


def test_live_heldout_result_carries_all_dimensions(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    b.run("T1", c, {})
    base_py = tmp_path / "basepy"
    base_py.write_text("x")

    class H(FakeRun):
        def __call__(self, argv, **kw):
            if "--workloads" in argv and argv[argv.index("--workloads") + 1] == "heldout":
                st = {"delta": -1.0, "hw": 0.1, "control_hw": 0.1, "significant": True, "pairs": 10}
                Path(argv[argv.index("--out") + 1]).write_text(json.dumps({d: st for d in ("startup_ms", "rss_kib", "throughput")}))
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(argv, 0, "Result: SUCCESS\n", "")
    monkeypatch.setattr(LB.subprocess, "run", H(b))
    r = b.run("T4", c, {"session": "s1", "baseline_py": str(base_py)})
    assert r["ok"] and set(r["extra"]["heldout"]) == {"startup_ms", "rss_kib", "throughput"}


# -- 3 job lock, lease margin, wait bound ----------------------------------------------------------------------------------------
class Slow:
    name = "slow"

    def __init__(self):
        self.runs, self.release = 0, threading.Event()

    def run(self, tier, cand, ctx):
        self.runs += 1
        (Path(ctx["marker_dir"]) / "inside").write_text("x")
        self.release.wait(5)
        return {"tier": tier, "ok": True, "cls": None, "cost_s": 0.1, "metrics": {}, "gates": {}, "timing": {},
                "improved": {}, "extra": {}}


def test_second_claimant_gets_job_busy_and_never_deletes_the_dir(tmp_path):
    jobs = tmp_path / "jobs"
    cand = cand_of()
    key = RS.job_key("T3", cand["hash"], "s0")
    (jobs / key).mkdir(parents=True)
    ctx = {"session": "s0", "marker_dir": str(jobs / key)}
    be = Slow()
    out = {}
    t = threading.Thread(target=lambda: out.update(r=RS.run_job(be, jobs, "T3", cand, ctx)))
    t.start()
    for _ in range(200):
        if (jobs / key / "inside").exists():
            break
        time.sleep(0.01)
    with pytest.raises(RS.JobBusy):
        RS.run_job(be, jobs, "T3", cand, ctx)
    assert (jobs / key / "inside").exists()          # the running job's directory is untouched
    be.release.set()
    t.join()
    assert out["r"]["ok"] and be.runs == 1


def test_phase_lock_wait_is_bounded_inside_the_lease_margin(tmp_path, monkeypatch):
    seen = []
    orig_s, orig_x = RS.PhaseLock.shared, RS.PhaseLock.exclusive
    monkeypatch.setattr(RS.PhaseLock, "shared", lambda self, timeout_s=None: (seen.append(timeout_s), orig_s(self, timeout_s))[1])
    monkeypatch.setattr(RS.PhaseLock, "exclusive", lambda self, timeout_s=None: (seen.append(timeout_s), orig_x(self, timeout_s))[1])
    RS.run(RS.Cfg(run_dir=str(tmp_path / "r"), arm="A3", agents=2, wall_s=2.0, max_explore=6, seed=2, drain_s=20.0),
           backend=SimBackend(seed=2))
    assert seen and all(t is not None and t <= RS.LEASE_MARGIN_S * 0.5 for t in seen)


# -- 4 build trees are released ---------------------------------------------------------------------------------------------------
class Rec(SimBackend):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.dropped = []

    def cleanup(self, cand, ctx, tier="T1"):
        self.dropped.append(cand["hash"])


def test_every_candidate_tree_is_dropped_by_run_end(tmp_path):
    be = Rec(seed=5)
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=3, wall_s=3.0, max_explore=18, seed=5, drain_s=20.0, finalize_k=1), backend=be)
    ev = _events(d)
    acc = {e["hash"] for e in ev if e["ev"] == "accept"}
    props = {e["hash"] for e in ev if e["ev"] == "proposal"}
    assert acc and (acc | props) <= set(be.dropped)


def test_surplus_accepted_trees_are_evicted_during_the_run(tmp_path):
    be = Rec(seed=6)
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=3, wall_s=3.0, max_explore=24, seed=6, drain_s=20.0, finalize_k=1,
                  keep_accepted_trees=1), backend=be)
    ev = _events(d)
    n_acc = len([e for e in ev if e["ev"] == "accept"])
    if n_acc > 1:
        assert [e for e in ev if e["ev"] == "tree_evicted"]
    fin = {e["hash"] for e in ev if e["ev"] == "final"}
    ev_h = {e["hash"] for e in ev if e["ev"] == "tree_evicted"}
    assert not (fin & ev_h)                                  # an evicted tree never reaches T4


# -- 5 infra results are not cached by run_job ---------------------------------------------------------------------------------
def test_run_job_does_not_cache_infra(tmp_path):
    class B:
        n = 0

        def run(self, tier, cand, ctx):
            B.n += 1
            ok = B.n > 1
            return {"tier": tier, "ok": ok, "cls": None if ok else "infra_error:disk", "cost_s": 0.0, "metrics": {},
                    "gates": {}, "timing": {}, "improved": {}, "extra": {}}
    cand = cand_of()
    r1 = RS.run_job(B(), tmp_path / "j", "T1", cand, {})
    assert r1["cls"] == "infra_error:disk" and not list((tmp_path / "j").glob("*/result.json"))
    r2 = RS.run_job(B(), tmp_path / "j", "T1", cand, {})
    assert r2["ok"] and B.n == 2
    assert RS.run_job(B(), tmp_path / "j", "T1", cand, {})["extra"]["reused"] and B.n == 2


# -- 6 timeout / crash classes vs host faults ------------------------------------------------------------------------------------
class RC(FakeRun):
    def __init__(self, backend, step_rc, log=""):
        super().__init__(backend)
        self.step_rc, self.log = step_rc, log

    def __call__(self, argv, **kw):
        r = super().__call__(argv, **kw)
        step = self.calls[-1][0]
        if step in self.step_rc:
            return subprocess.CompletedProcess(argv, self.step_rc[step], r.stdout, self.log)
        return r


@pytest.mark.parametrize("rc,log,cls", [(124, "", "timeout:build"), (137, "", "crash:build"), (-11, "", "crash:build"),
                                        (1, "make: write error: No space left on device", "infra_error:disk"),
                                        (137, "Disk quota exceeded", "infra_error:disk"), (2, "", "build_error")])
def test_build_failure_classes(tmp_path, monkeypatch, live_env, rc, log, cls):
    b, _ = mk_backend(tmp_path)
    monkeypatch.setattr(LB.subprocess, "run", RC(b, {"build": rc}, log))
    assert b.run("T1", cand_of(), {})["cls"] == cls


def test_timing_workload_crash_is_candidate_class_and_harness_error_is_infra(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    b.run("T1", c, {})
    bp = tmp_path / "bp"
    bp.write_text("x")
    ctx = {"session": "s0", "baseline_py": str(bp)}

    def t3(rc, session):   # a candidate verdict is cached per job key and frees the tree: rebuild T1, use a new session
        monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
        assert b.run("T1", c, {"scope": session})["ok"]
        monkeypatch.setattr(LB.subprocess, "run", RC(b, {"timing": rc}))
        return b.run("T3", c, dict(ctx, session=session, scope=session))["cls"]
    assert t3(3, "s0") == "crash:timing_ab"
    assert t3(1, "s1") == "infra_error:harness:timing_ab"
    assert t3(124, "s2") == "timeout:timing_ab"


def test_timing_ab_main_exits_3_on_workload_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(TA, "run_pairs", lambda *a, **k: (_ for _ in ()).throw(TA.WorkloadFailed("boom")))
    monkeypatch.setattr("sys.argv", ["t", "--cand", "a", "--base", "b", "--out", str(tmp_path / "o.json")])
    assert TA.main() == 3


def test_infra_failed_rate_reported(tmp_path):
    from research.v1_scale.tests.test_snugpy_partb import InfraThenOk
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=1, wall_s=2.0, max_explore=1, seed=4, drain_s=20.0, max_infra_retries=1),
           backend=InfraThenOk(99, seed=4))
    a = analyze(d)
    assert a["infra_failed_rate"] is not None and a["infra_failed_rate"] > 0 and a["infra_failure_rate_per_job"] > 0


# -- 7 live refuses without the P0 baseline -------------------------------------------------------------------------------------
def test_live_refuses_without_p0_baseline_and_loads_it_from_p0_dir(tmp_path):
    b, _ = mk_backend(tmp_path)
    with pytest.raises(SystemExit):
        RS.run(RS.Cfg(run_dir=str(tmp_path / "r1")), backend=b)
    assert not (tmp_path / "r1").exists()
    cfg = RS.Cfg(run_dir=str(tmp_path / "r2"), p0_dir=str(P0))
    assert RS.resolve_baseline(cfg, b)["core_stripped_bytes"] == 3947032.0
    # the sim keeps its default table
    assert RS.resolve_baseline(RS.Cfg(run_dir="x"), SimBackend(seed=1)) is None


# -- 8 T0 gaps ----------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("patch,reason", [
    ("diff --git a/Objects/x b/Objects/x\nnew mode 120000\n--- a/Objects/x\n+++ b/Objects/x\n@@ -1 +1 @@\n-a\n+b\n",
     "t0:patch_binary_symlink_or_rename"),
    ("--- a/Lib/unittest/case.py\n+++ b/Lib/unittest/case.py\n@@ -1 +1 @@\n-a\n+b\n", "t0:patch_gate_tooling"),
    ("--- a/Lib/doctest.py\n+++ b/Lib/doctest.py\n@@ -1 +1 @@\n-a\n+b\n", "t0:patch_gate_tooling"),
    ("--- a/Lib/site.py\n+++ b/Lib/site.py\n@@ -1 +1 @@\n-a\n+b\n", "t0:patch_gate_tooling"),
    ("--- a/Lib/sitecustomize.py\n+++ b/Lib/sitecustomize.py\n@@ -1 +1 @@\n-a\n+b\n", "t0:patch_gate_tooling"),
    ("--- a/Lib/test/libregrtest/main.py\n+++ b/Lib/test/libregrtest/main.py\n@@ -1 +1 @@\n-a\n+b\n", "t0:test_edit"),
    ("*** a/Objects/x.c\n--- b/Objects/x.c\n***************\n*** 1 ****\n! a\n--- 1 ----\n! b\n", "t0:patch_binary_symlink_or_rename"),
])
def test_t0_patch_gaps(patch, reason):
    ok, why = t0_check(Hypothesis("F5", "p", {}, patch))
    assert not ok and why == reason, why


@pytest.mark.parametrize("flag", ["-Wl,-R,/tmp", "-Wl,--library=foo", "-Wl,--library-path,x", "-Wl,-Map=out.map", "-Wl,--Map=o"])
def test_t0_ldflag_deny_list(flag):
    ok, why = t0_check(Hypothesis("F1", "x", {"ldflags_add": [flag]}))
    assert not ok and why == "t0:ldflag_not_whitelisted"


def test_t0_still_accepts_ordinary_lib_and_ldflags():
    assert t0_check(Hypothesis("F5", "p", {}, "--- a/Lib/os.py\n+++ b/Lib/os.py\n@@ -1 +1 @@\n-a\n+b\n"))[0]
    assert t0_check(Hypothesis("F1", "x", {"ldflags_add": ["-Wl,--icf=all", "-Wl,-O2"]}))[0]


# -- 9 patch record pinning -------------------------------------------------------------------------------------------------------
def test_patch_record_missing_key_fails(tmp_path):
    b, pin = mk_backend(tmp_path)
    L = b.layout("T1", cand_of(), {})
    L.out.mkdir(parents=True)
    good = dict(pin)
    (L.out / "baseline-patch.json").write_text(json.dumps(good))
    assert b.check_patch_record(L) is None
    bad = {k: v for k, v in pin.items() if k != "profiles_sha256_after"}
    (L.out / "baseline-patch.json").write_text(json.dumps(bad))
    assert "profiles_sha256_after" in b.check_patch_record(L)
    b.expected_patch = {k: v for k, v in pin.items() if k != "script_sha256"}
    (L.out / "baseline-patch.json").write_text(json.dumps(good))
    assert "script_sha256" in b.check_patch_record(L)


def test_incomplete_expected_patch_is_rejected(tmp_path):
    with pytest.raises(ValueError):
        LB.LiveBackend(base_dir=str(tmp_path / "b"), shm_root=str(tmp_path / "s"), out_root=str(tmp_path / "o"),
                       expected_patch={"script_sha256": "x"})


# -- 10, 11 t table, Ctrl-C ---------------------------------------------------------------------------------------------------------
def test_t_crit_beyond_30_is_not_below_the_true_value():
    assert LB.t_crit(30) == 2.042 and LB.t_crit(31) == 2.042 and LB.t_crit(1000) >= 1.96


def test_keyboard_interrupt_is_not_swallowed(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b, raise_for={"build": KeyboardInterrupt()}))
    with pytest.raises(KeyboardInterrupt):
        b.run("T1", c, {})
    assert not b.layout("T1", c, {}).work.exists()          # the workspace is still cleaned in `finally`


# -- 13, 14 stale comment, one baseline definition ----------------------------------------------------------------------------------
def test_kernels_comment_is_not_stale():
    txt = (Path(TA.__file__).parent / "heldout" / "kernels.py").read_text()
    assert "P0 must confirm" not in txt and "confirmed on baseline-ref" in txt


def test_baseline_has_one_documented_definition_and_labels_the_other(tmp_path):
    base = OB.load_p0_baseline(str(P0))
    assert base["definition"] == OB.BASELINE_DEFINITION
    other = base["metrics_json_other_definition"]
    assert other["startup_ms_median"] != base["startup_ms"] or other["rss_kib"] != base["rss_kib"]
    d = tmp_path / "r"
    RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=1, wall_s=1.0, max_explore=2, seed=1, drain_s=10.0, baseline=base),
           backend=SimBackend(seed=1, baseline=base))
    a = analyze(d)
    assert a["baseline_definition"] == OB.BASELINE_DEFINITION and a["baseline_metrics_json_other_definition"] == other
