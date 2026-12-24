"""Part B review fixes (items 1-16): live workspace lookup, crash-resume, lease table, job scope, patch order, T0 whitelist,
tool-surface robustness, baseline loading, frontier/lost-task semantics, infra evidence, held-out confirmation, phase lock,
t-table, A4 note, baseline patch pinning, held-out EXPECTED."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from research.v1_scale.snugpy import baseline_patch as BP
from research.v1_scale.snugpy import live_backend as LB
from research.v1_scale.snugpy import run_snugpy as RS
from research.v1_scale.snugpy import tiers
from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.hypothesis import Hypothesis, hypothesis_hash, t0_check
from research.v1_scale.snugpy.oracle_backend import (BASELINE, SimBackend, lease_ms_for, load_p0_baseline,
                                                     make_candidate)
from research.v1_scale.snugpy.phaselock import PhaseLock
from research.v1_scale.snugpy.tools_snugpy import SnugTools, read_allowed

P0 = Path(__file__).resolve().parents[1] / "results" / "snugpy" / "p0"
SAMPLE = '''[profiles."static-lean"]
description = "x"
configure = ["--disable-shared"]
cflags = "-Oz -fno-ident"
cxxflags = "-Oz"
ldflags = "-no-pie -Wl,--gc-sections"
external_libs = "system"

[profiles.other]
cflags = "-O2"
'''
PATCH = "--- a/Objects/x.c\n+++ b/Objects/x.c\n@@ -1 +1 @@\n-a\n+b\n"


def mk_base(tmp_path):
    base = tmp_path / "base"
    (base / "configs").mkdir(parents=True)
    (base / "configs" / "profiles.toml").write_text(SAMPLE)
    (base / "snugpy_build").mkdir()
    (base / "snugpy_build" / "x.py").write_text("")
    (base / "sources").mkdir()
    return base


def mk_backend(tmp_path, **kw):
    base = mk_base(tmp_path)
    ref = tmp_path / "ref"            # the pin: baseline patch applied to a copy of the same base
    (ref / "configs").mkdir(parents=True)
    (ref / "configs" / "profiles.toml").write_text(SAMPLE)
    pin = BP.apply(ref)
    return LB.LiveBackend(base_dir=str(base), shm_root=str(tmp_path / "shm"), out_root=str(tmp_path / "out"),
                          allow_exec=True, expected_patch=pin, code_dir="/code", toolchain="/tc",
                          harness_py="/h/py", **kw), pin


def cand_of(delta=None, patch=""):
    m = {"family": "F1", "description": "d", "config_delta": delta or {"cflags_add": ["-fno-plt"]}, "patch": patch}
    m["hash"] = hypothesis_hash(m)
    return make_candidate([m])


@pytest.fixture
def live_env(monkeypatch):
    monkeypatch.setenv("MANSIO_STAGE_D_APPROVAL", "1")
    import research.v1_scale.hostguard as hg
    monkeypatch.setattr(hg, "require_lambda10", lambda *a, **k: None)


class FakeRun:
    """subprocess.run stand-in: creates the files the real steps would, records calls, optional per-step behaviour."""

    def __init__(self, backend, rc=None, raise_for=None):
        self.b, self.rc, self.raise_for, self.calls = backend, rc or {}, raise_for or {}, []

    def __call__(self, argv, cwd=None, env=None, capture_output=None, text=None, timeout=None):
        name = next((a for a in argv if a in ("build", "measure", "test", "snugpy_build.cli")), "?")
        step = "build" if "build" in argv and "snugpy_build.cli" in argv else (
            "measure" if "measure" in argv else ("timing" if "timing_ab" in " ".join(argv) else
                                                 ("regrtest" if "-m" in argv and "test" in argv and "snugpy_build.cli" not in argv
                                                  else "other")))
        self.calls.append((step, cwd, dict(env or {}), list(argv)))
        if step in self.raise_for:
            raise self.raise_for[step]
        if step == "build" and self.rc.get("build", 0) == 0:
            py = Path(cwd) / "out" / "v3.14.9" / LB.TARGET / LB.PROFILE / "bin" / "python3"
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("#!/bin/sh\n")
        if step == "measure" and self.rc.get("measure", 0) == 0:
            d = Path(cwd) / "results" / "v3.14.9" / LB.TARGET / LB.PROFILE
            d.mkdir(parents=True, exist_ok=True)
            (d / "metrics.json").write_text(json.dumps({"core_stripped_bytes": 3900000, "startup_ms_median": 21.0, "rss_kib": 7800}))
        if step == "timing":
            out = argv[argv.index("--out") + 1]
            Path(out).write_text(json.dumps({"startup_ms": {"delta": -1.0, "hw": 0.1, "control_hw": 0.1, "significant": True,
                                                            "pairs": 10}}))
        return subprocess.CompletedProcess(argv, self.rc.get(step, 0), "Result: SUCCESS\n" if step == "regrtest" else "", "")


# -- 1 workspace/prefix lookup for T2-T4 ----------------------------------------------------------------------------------
def test_t2_t4_use_the_t1_workspace_and_prefix(tmp_path):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    ctx = {"baseline_py": "/b/py", "session": "s0"}
    ws = {t: b.layout(t, c, ctx).ws for t in ("T1", "T2", "T3", "T4")}
    assert len(set(ws.values())) == 1
    p1 = b.plan("T1", c, ctx)
    for t in ("T2", "T3", "T4"):
        for st in b.plan(t, c, ctx):
            assert st["cwd"] == str(ws["T1"])
    t2 = b.plan("T2", c, ctx)[1]
    assert "PYTHONPATH" not in t2["env"] and t2["env"]["LD_LIBRARY_PATH"] == "/tc/lib"
    assert any(str(ws["T1"] / "out") in a for a in t2["argv"])
    for t in ("T3", "T4"):
        assert b.plan(t, c, ctx)[-1]["env"]["PYTHONPATH"] == "/code"   # the timing harness imports the code dir, not the ws
    assert p1[1]["env"]["SNUGPY_CONDA_PREFIX"] == "/tc"


def test_scope_changes_workspace_and_job_key(tmp_path):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    a1, a2 = b.layout("T1", c, {"scope": "a2:ag0"}), b.layout("T1", c, {"scope": "a2:ag1"})
    assert a1.work != a2.work and a1.out != a2.out and b.layout("T1", c, {}).work != a1.work
    assert LB.job_key("T1", "h", scope="x") != LB.job_key("T1", "h", scope="y") != LB.job_key("T1", "h")
    assert RS.job_key("T1", "h") == LB.job_key("T1", "h")


# -- 2 crash-resume idempotence, typed infra errors, cleanup ------------------------------------------------------------------
def test_full_t1_t2_flow_reuse_and_cleanup(tmp_path, monkeypatch, live_env):
    b, pin = mk_backend(tmp_path)
    c = cand_of()
    fr = FakeRun(b)
    monkeypatch.setattr(LB.subprocess, "run", fr)
    r1 = b.run("T1", c, {})
    assert r1["ok"] and r1["metrics"]["core_stripped_bytes"] == 3900000
    assert r1["extra"]["baseline_patch"]["script_sha256"] == pin["script_sha256"]
    L = b.layout("T1", c, {})
    assert L.ws.exists() and L.result_json.exists()                       # kept for T2
    n = len(fr.calls)
    r1b = b.run("T1", c, {})                                              # re-claim after a lost ack: reused, no rebuild
    assert r1b["extra"]["reused"] and len(fr.calls) == n
    assert "-fno-plt" in (L.ws / "configs" / "profiles.toml").read_text()
    assert 'external_libs = "conda"' in (L.ws / "configs" / "profiles.toml").read_text()
    r2 = b.run("T2", c, {})
    assert r2["ok"] and r2["gates"]["regrtest_dev"] and L.ws.exists()
    assert not list(L.out.glob("*.tmp"))
    # T3 without a baseline interpreter is an infra error, not a candidate verdict
    r3 = b.run("T3", c, {"session": "s0"})
    assert r3["cls"] == "infra_error:baseline_py_missing"
    base_py = tmp_path / "basepy"
    base_py.write_text("x")
    r3 = b.run("T3", c, {"session": "s0", "baseline_py": str(base_py)})
    assert r3["ok"], r3
    assert r3["timing"]["startup_ms"]["significant"]


def test_torn_result_is_rerun_and_infra_is_not_cached(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    fr = FakeRun(b, raise_for={"build": OSError(28, "No space left on device")})
    monkeypatch.setattr(LB.subprocess, "run", fr)
    r = b.run("T1", c, {})
    L = b.layout("T1", c, {})
    assert r["cls"] == "infra_error:harness:OSError" and not L.result_json.exists() and not L.work.exists()   # cleaned in finally
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    L.out.mkdir(parents=True, exist_ok=True)
    L.result_json.write_text('{"ok": tr')                                   # torn file from a crash
    r = b.run("T1", c, {})
    assert r["ok"] and json.loads(L.result_json.read_text())["ok"]


def test_candidate_failure_is_cached_and_cleaned_and_timeout_rc_is_candidate_class(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b, rc={"build": 1}))
    r = b.run("T1", c, {})
    L = b.layout("T1", c, {})
    assert r["cls"] == "build_error" and L.result_json.exists() and not L.work.exists()
    c2 = cand_of({"cflags_add": ["-fno-common"]})
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b, rc={"build": 124}))
    assert b.run("T1", c2, {})["cls"] == "timeout:build"   # rc 124: the step hung past its cap (candidate-attributable, shared)
    c3 = cand_of({"cflags_add": ["-fno-math-errno"]})
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b, rc={"measure": 2}))
    assert b.run("T1", c3, {})["cls"] == "measure_failed"
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    assert b.run("T2", cand_of({"cflags_add": ["-mno-outline-atomics"]}), {})["cls"] == "infra_error:workspace_missing"


def test_stale_partial_tree_is_replaced_on_t1_retry(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    L = b.layout("T1", c, {})
    (L.ws / "out").mkdir(parents=True)
    (L.ws / "junk").write_text("stale")
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    assert b.run("T1", c, {})["ok"] and not (L.ws / "junk").exists()


# -- 3 lease >= sum of step caps, one table ------------------------------------------------------------------------------------
def test_lease_covers_every_step_cap_from_one_table(tmp_path):
    b, _ = mk_backend(tmp_path)
    c = cand_of()
    ctx = {"baseline_py": "/b/py", "session": "s0"}
    for t in ("T1", "T2", "T3", "T4"):
        steps = [s for s in b.plan(t, c, ctx) if s.get("kind") != "py"]
        copy = [tiers.STEP_CAPS[t]["copy"]] if t == "T1" else []
        total = sum(s["cap"] for s in steps) + sum(copy) + tiers.STEP_GRACE_S * len(tiers.STEP_CAPS[t])
        assert {s["name"]: s["cap"] for s in steps} == {k: v for k, v in tiers.STEP_CAPS[t].items() if k != "copy"}
        assert lease_ms_for(t) >= (total + tiers.LEASE_MARGIN_S) * 1000


# -- 5 patch order is canonical (sha256), independent of the hash seed -----------------------------------------------------------
def test_patch_files_named_by_sha_and_hash_seed_independent(tmp_path):
    p2 = PATCH.replace("Objects/x.c", "Objects/y.c")
    code = ("import sys,json;from research.v1_scale.snugpy.live_backend import patch_digest;"
            "print(json.dumps(sorted(patch_digest(p)[:16] for p in sys.argv[1:])))")
    outs = {subprocess.run([sys.executable, "-c", code, PATCH, p2], capture_output=True, text=True, env={
        **os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(Path(__file__).resolve().parents[3])}).stdout for seed in ("1", "2")}
    assert len(outs) == 1 and outs.pop().strip()
    b, _ = mk_backend(tmp_path)
    ms = [dict(family="F5", description="x", config_delta={}, patch=p, hash=hypothesis_hash({"patch": p})) for p in (PATCH, p2)]
    for order in (ms, ms[::-1]):
        c = make_candidate(order)
        L = b.prepare(c, {"rerun": 0})
        names = sorted(f.name for f in (L.ws / "patches" / "3.14").glob("*.patch"))
        assert names == sorted(f"cand-{LB.patch_digest(p)[:16]}.patch" for p in (PATCH, p2))
        b.cleanup(c, {})


# -- 6 T0 whitelist --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("fam,delta,patch,ok", [
    ("F1", {"cflags_add": ["-fno-plt -O2", "-DFOO=1", "-mno-outline-atomics"]}, "", True),
    ("F1", {"cflags_add": ["-fplugin=/tmp/x.so"]}, "", False),
    ("F1", {"cflags_add": ["-Wl,-rpath,/x"]}, "", False),
    ("F1", {"cflags_add": ["$(id)"]}, "", False),
    ("F1", {"cflags_add": ["@/etc/passwd"]}, "", False),
    ("F1", {"cflags_add": ["-I/tmp/evil"]}, "", False),
    ("F1", {"ldflags_add": ["-Wl,--gc-sections", "-fuse-ld=lld", "-Wl,-O2"]}, "", True),
    ("F1", {"ldflags_add": ["-Wl,-rpath,/tmp"]}, "", False),
    ("F1", {"ldflags_add": ["-L/tmp"]}, "", False),
    ("F1", {"ldflags_add": ["-Wl,--dynamic-linker=/tmp/ld.so"]}, "", False),
    ("F2", {"configure_add": ["--with-lto", "--enable-optimizations"]}, "", True),
    ("F2", {"configure_add": ["--with-openssl=/tmp/x"]}, "", False),
    ("F2", {"configure_add": ["--enable-optimizations;rm"]}, "", False),
    ("F2", {"configure_add": ["CC=/tmp/evil"]}, "", False),
    ("F5", {}, PATCH, True),
    ("F5", {}, PATCH.replace("Objects", "../x"), False),
    ("F5", {}, PATCH.replace("Objects", "Tools"), False),
    ("F5", {}, PATCH.replace("a/Objects", "/abs/Objects"), False),
    ("F5", {}, PATCH + "GIT binary patch\n", False),
    ("F5", {}, "diff --git a/Objects/x.c b/Objects/x.c\nrename from Objects/x.c\nrename to Objects/z.c\n--- a/Objects/x.c\n+++ b/Objects/x.c\n", False),
    ("F5", {}, "not a diff at all", False),
])
def test_t0_whitelist(fam, delta, patch, ok):
    assert t0_check(Hypothesis(fam, "d", delta, patch))[0] is ok


def test_sim_universe_still_passes_t0():
    u = SimBackend(seed=7).universe()
    assert all(t0_check(Hypothesis.from_json(x))[0] for x in u)


# -- 7 tool surface -----------------------------------------------------------------------------------------------------------------
def test_tools_never_raise_and_deny_by_component(tmp_path):
    base = tmp_path / "b"
    (base / "configs").mkdir(parents=True)
    (base / "configs" / "a.toml").write_text("x")
    (base / "configs" / "dir").mkdir()
    t = SnugTools(base, EvidenceStore(tmp_path / "s"), "ns", ["ns"], "ag")
    for name, args in [("read_file", {"path": "configs/dir"}), ("read_file", {"path": 5}), ("list", {"path": "configs/a.toml"}),
                       ("nope", {}), ("write_patch", {"name": None, "diff": 1}), ("propose", {"family": 3}),
                       ("read_evidence", {"family": object()}), ("read_file", {})]:
        assert isinstance(t.call(name, args), str)
    assert t.call("read_file", {"path": "configs/a.toml"}) == "x"
    assert read_allowed("sources/cpython-3.14.9/Modules/_pickle.c")
    assert read_allowed("docs/protocol_notes.md")                    # substring "protocol" no longer blocks a file name
    assert read_allowed("docs/results_overview.md")
    assert not read_allowed("docs/protocol/x.md") and not read_allowed("configs/heldout_kit/x") and not read_allowed("docs/.git/x")
    assert not read_allowed("configs/.envrc") and not read_allowed("docs/Results/x") and not read_allowed("scripts/run_state/y")


# -- 8/15 baseline from P0, hypervolume vs baseline --------------------------------------------------------------------------------
def test_baseline_loaded_from_p0_measurement():
    b = load_p0_baseline(str(P0))
    m = json.loads((P0 / "metrics.json").read_text())
    assert b["core_stripped_bytes"] == m["core_stripped_bytes"] == 3947032
    assert 15000 < b["rss_kib"] < 18000 and 20 < b["startup_ms"] < 26 and 40 < b["throughput"] < 55
    assert set(b["noise"]) == {"startup_ms", "rss_kib", "throughput"} and b["noise"]["startup_ms"] > 1
    assert b["startup_ms"] != BASELINE["startup_ms"]


def test_run_records_baseline_and_analysis_uses_it(tmp_path):
    from research.v1_scale.snugpy.analyze_snugpy import analyze, base3_of, load
    bl = load_p0_baseline(str(P0))
    s = RS.run(RS.Cfg(run_dir=str(tmp_path / "r"), arm="A3", agents=2, wall_s=2.0, max_explore=6, seed=2, drain_s=20.0,
                      baseline=bl))
    ev = load(tmp_path / "r")
    assert base3_of(ev) == (bl["core_stripped_bytes"], bl["startup_ms"], bl["rss_kib"])
    assert s["baseline"]["core_stripped_bytes"] == 3947032
    a = analyze(tmp_path / "r")
    assert a["hv_final"] >= 0.0 and "unstarted_at_stop" in a


def test_frontier_dominance_includes_throughput():
    t1 = {"metrics": {"core_stripped_bytes": 100.0}}
    slow = {"timing": {"throughput": {"delta": 0.0, "significant": False}}}
    fast = {"timing": {"throughput": {"delta": 3.0, "significant": True}}}
    base = dict(BASELINE)
    a = RS.vec4(t1, slow, base)
    bigger = {"metrics": {"core_stripped_bytes": 120.0}}
    b = RS.vec4(bigger, fast, base)       # larger binary but faster: must not be dominated by `a`
    assert not RS.dominates(a, b) and not RS.dominates(b, a)
    assert RS.dominates(RS.vec4(t1, fast, base), a)


# -- 10 lost task semantics ---------------------------------------------------------------------------------------------------------
def test_classify_unfinished(tmp_path):
    from mansio_v1.scheduler import MailboxQueue, Task
    db = tmp_path / "q.db"
    q = MailboxQueue(db, lease_ms=60000)
    for tid in ("a", "b", "c"):
        q.add(Task(tid, "r", tid, payload={}, requires=[]))
    got = q.claim("w", "r")                   # one task is in flight
    cfg = RS.Cfg(run_dir=str(tmp_path))
    ctl = RS.Controller(cfg, tmp_path, db, EvidenceStore(tmp_path / "st"), lambda **k: None, {}, {})
    ctl.tasks = {t: {"kind": "oracle"} for t in ("a", "b", "c", "ghost")}
    out = ctl.classify_unfinished()
    assert out["in_flight_at_stop"] == [got.id] and sorted(out["unstarted_at_stop"]) == sorted({"a", "b", "c"} - {got.id})
    assert out["lost"] == ["ghost"]           # not in the queue at all: truly lost
    ctl.seen.add("ghost")
    assert ctl.classify_unfinished()["lost"] == []


# -- 11 infra failures are not evidence; held-out confirms every improved dimension ----------------------------------------------------
class InfraThenOk(SimBackend):
    def __init__(self, fail_first, **kw):
        super().__init__(**kw)
        self.fail_first, self.n = fail_first, {}

    def run(self, tier, cand, ctx):
        if tier == "T1":
            k = (cand["hash"], ctx.get("rerun", 0))
            self.n[cand["hash"]] = self.n.get(cand["hash"], 0) + 1
            if self.n[cand["hash"]] <= self.fail_first:
                return {"tier": tier, "ok": False, "cls": "infra_error:timeout", "cost_s": 1.0, "metrics": {}, "gates": {},
                        "timing": {}, "improved": {}, "extra": {}}
        return super().run(tier, cand, ctx)


def _events(d):
    return [json.loads(x) for x in (Path(d) / "events.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("fail_first,expect_failed", [(1, 0), (99, 1)])
def test_infra_failure_is_retried_and_never_negative_evidence(tmp_path, fail_first, expect_failed):
    be = InfraThenOk(fail_first, seed=4)
    d = tmp_path / "r"
    s = RS.run(RS.Cfg(run_dir=str(d), arm="A3", agents=1, wall_s=2.0, max_explore=1, seed=4, drain_s=20.0, max_infra_retries=2),
               backend=be)
    ev = _events(d)
    infra = [e for e in ev if e["ev"] == "infra_failure"]
    assert infra
    infra_h = {e["hash"] for e in infra}
    recs = [r for f in (d / "store" / "evidence").glob("*.jsonl") for r in map(json.loads, f.read_text().splitlines())]
    assert not [r for r in recs if r["hash"] in infra_h and r["verdict"] == "negative" and "infra" in str(r.get("cls"))]
    if expect_failed:
        assert len(s["infra_failed"]) >= 1 and not [r for r in recs if r["hash"] in infra_h]
    else:
        assert s["infra_failed"] == []


def test_heldout_unconfirmed_checks_every_improved_dimension():
    bl = dict(BASELINE)
    imp = {"core_stripped_bytes": -10.0, "startup_ms": -1.0, "throughput": 2.0}
    ok = {"startup_ms": {"significant": True, "delta": -0.8}, "throughput": {"significant": True, "delta": 1.5}}
    assert RS.heldout_unconfirmed(imp, ok, {"core_stripped_bytes": bl["core_stripped_bytes"] - 10}, bl) == []
    flip = dict(ok, startup_ms={"significant": True, "delta": 0.9})
    assert RS.heldout_unconfirmed(imp, flip, {}, bl) == ["startup_ms"]
    assert set(RS.heldout_unconfirmed(imp, {}, {}, bl)) == {"startup_ms", "throughput"}
    assert RS.heldout_unconfirmed(imp, ok, {"core_stripped_bytes": bl["core_stripped_bytes"]}, bl) == ["core_stripped_bytes"]


# -- 12 phase lock, t-table, A4 note ---------------------------------------------------------------------------------------------------
def test_phaselock_ignores_stale_flag_and_times_out(tmp_path):
    pl = PhaseLock(tmp_path / "p", poll_s=0.01, stale_s=3600)
    pl.pending.write_text("999999999 %f\n" % time.time())            # owner pid does not exist
    t0 = time.time()
    pl.shared(timeout_s=2).release()
    assert time.time() - t0 < 1.0 and not pl.pending.exists()
    pl.pending.write_text("%d %f\n" % (os.getpid(), time.time() - 7200))   # live pid but too old
    pl.shared(timeout_s=2).release()
    assert not pl.pending.exists()
    pl.pending.write_text("garbage")
    pl.shared(timeout_s=2).release()
    ex = pl.exclusive()
    with pytest.raises(TimeoutError):
        pl2 = PhaseLock(tmp_path / "p", poll_s=0.01)
        pl2.exclusive(timeout_s=0.2)
    ex.release()
    assert not pl.pending.exists()
    pl.shared(timeout_s=1).release()


def test_phaselock_shared_times_out_behind_a_live_pending_flag(tmp_path):
    pl = PhaseLock(tmp_path / "p", poll_s=0.01)
    pl.pending.write_text("%d %f\n" % (os.getpid(), time.time()))
    with pytest.raises(TimeoutError):
        pl.shared(timeout_s=0.2)


def test_t_table_covers_11_to_14_pairs():
    assert [LB.t_crit(n - 1) for n in (5, 10, 11, 12, 13, 14, 15, 20)] == [2.776, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.093]
    base = [100.0 + (i % 3) for i in range(12)]
    cand = [b - 5 + (0.5 if i % 2 else -0.5) for i, b in enumerate(base)]
    s = LB.ab_stats(base, cand, base)
    import statistics
    d = [c - b for b, c in zip(base, cand)]
    assert abs(s["hw"] - 2.201 * statistics.stdev(d) / 12 ** 0.5) < 1e-9


def test_a4_prompt_hides_outcomes_but_notes_claims(tmp_path):
    store = EvidenceStore(tmp_path)
    store.append("shared", {"hash": "a" * 16, "family": "F1", "verdict": "negative", "tier": "T2", "cls": "x", "value": 0})
    store.claim("shared", "a" * 16, "ag0")
    t = SnugTools(None, store, "shared", ["shared"], "ag1", allow_negatives=False)
    cfg = RS.Cfg(run_dir=str(tmp_path), arm="A4")
    prompt = RS.build_prompt("x.1", "shared", t, [], 1, cfg, "A4")
    assert "NEG" not in prompt and "a" * 16 in prompt and "outcomes are not shared" in prompt
    t3 = SnugTools(None, store, "shared", ["shared"], "ag1", allow_negatives=True)
    p3 = RS.build_prompt("x.1", "shared", t3, [], 1, cfg, "A3")
    assert "NEG" in p3 and "outcomes are not shared" not in p3


# -- 14 baseline patch pinning ------------------------------------------------------------------------------------------------------------
def test_patch_mismatch_invalidates_the_result(tmp_path, monkeypatch, live_env):
    b, pin = mk_backend(tmp_path)
    b.expected_patch = dict(pin, profiles_sha256_after="0" * 64)
    monkeypatch.setattr(LB.subprocess, "run", FakeRun(b))
    r = b.run("T1", cand_of(), {})
    assert not r["ok"] and r["cls"] == "infra_error:baseline_patch_mismatch"
    assert not b.layout("T1", cand_of(), {}).result_json.exists()


def test_run_refuses_without_a_pinned_patch(tmp_path, monkeypatch, live_env):
    b, _ = mk_backend(tmp_path)
    b.expected_patch = None
    with pytest.raises(LB.GuardError):
        b.run("T1", cand_of(), {})


def test_patch_record_matches_the_p0_record():
    rec = json.loads((P0 / "baseline-patch.json").read_text())
    assert rec["non_production_absolute_size_rss"] is True
    assert rec["script_sha256"] == BP.sha256(Path(BP.__file__))   # the script on disk is the one P0 ran


# -- 16 held-out EXPECTED equals the P0 3.14.9 baseline record --------------------------------------------------------------------------------
def test_heldout_expected_equals_p0_record():
    from research.v1_scale.snugpy.heldout import kernels
    rec = json.loads((P0 / "heldout-baseline.json").read_text())
    assert rec["ok"] and rec["differ"] == {} and rec["baseline_ref"] == kernels.EXPECTED


# -- 13 Stage D oracle isolation ----------------------------------------------------------------------------------------------------------------
def test_stage_d_oracle_refuses_live_without_netns(monkeypatch):
    from research.v1_scale.stage_d import oracle as O
    monkeypatch.setattr(O, "NET_ISOLATED", False)
    with pytest.raises(O.IsolationError):
        O.run_sandbox({}, [], [], 1.0, require_isolation=True)
    with pytest.raises(O.IsolationError):
        O.Oracle(None, None, require_isolation=True)
    O.Oracle(None, None)    # dry/offline use is unaffected
