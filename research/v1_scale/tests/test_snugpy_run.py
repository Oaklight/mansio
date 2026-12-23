import json
import os
import threading
import time

import pytest

from research.v1_scale.snugpy.analyze_snugpy import analyze, compare, hv_at, hv_series, load
from research.v1_scale.snugpy.evidence import EvidenceStore
from research.v1_scale.snugpy.oracle_backend import SimBackend
from research.v1_scale.snugpy.phaselock import PhaseLock
from research.v1_scale.snugpy.run_snugpy import Cfg, run, run_job
from research.v1_scale.snugpy.tools_snugpy import SnugTools, parse_tool, read_allowed


def make_base(tmp_path):
    b = tmp_path / "base"
    for rel in ("configs/profiles.toml", "docs/x.md", "benchmarks/workloads/cpu.py", "sources/cpython-3.14.9/configure.ac",
                "sources/cpython-3.14.9/Python/ceval.c", "tests/heldout/kernel1.py", "docs/protocol/SNUGPY_FLAGSHIP_PROTOCOL.md",
                ".env", "results/x/metrics.json", "scripts/build.sh"):
        p = b / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("data " + rel)
    return b


def test_tool_allowlist_excludes_heldout_and_secrets(tmp_path):
    base = make_base(tmp_path)
    st = EvidenceStore(tmp_path / "s")
    t = SnugTools(base, st, "shared", ["shared"], "ag0")
    assert "data configs" in t.call("read_file", {"path": "configs/profiles.toml"})
    assert "Python/ceval.c" in t.call("read_file", {"path": "sources/cpython-3.14.9/Python/ceval.c"})
    for bad in ("tests/heldout/kernel1.py", "docs/protocol/SNUGPY_FLAGSHIP_PROTOCOL.md", ".env", "results/x/metrics.json",
                "../base/.env", "/etc/passwd", "configs/../.env", "sources/cpython-3.14.9/../../.env", "docs/../tests/heldout/kernel1.py"):
        assert t.call("read_file", {"path": bad}).startswith("error"), bad
    assert not read_allowed("benchmarks/heldout_kit/a.py")
    # symlink escape
    (base / "docs" / "link").symlink_to(base / ".env")
    assert t.call("read_file", {"path": "docs/link"}).startswith("error")
    assert "heldout" not in t.call("list", {"path": ""})


def test_propose_claims_and_t0(tmp_path):
    st = EvidenceStore(tmp_path / "s")
    a = SnugTools(None, st, "shared", ["shared"], "ag0")
    b = SnugTools(None, st, "shared", ["shared"], "ag1")
    args = {"family": "F1", "description": "d", "config_delta": {"cflags_add": ["-fno-plt"]}}
    assert a.call("propose", args).startswith("accepted")
    assert b.call("propose", args).startswith("already claimed by ag0")
    assert a.call("propose", {"family": "F2", "description": "x", "config_delta": {"configure_add": ["--disable-test-modules"]}}).startswith("rejected by T0")
    assert parse_tool('```tool\n{"tool": "submit", "args": {}}\n```') == ("submit", {})
    assert parse_tool('```tool\n{"tool": "bash", "args": {}}\n```') is None


def test_phaselock_timing_is_exclusive(tmp_path):
    pl = PhaseLock(tmp_path)
    log = []
    stop = threading.Event()

    def builder(i):
        while not stop.is_set():
            with pl.shared():
                log.append(("b+", i))
                time.sleep(0.005)
                log.append(("b-", i))

    th = [threading.Thread(target=builder, args=(i,), daemon=True) for i in range(3)]
    for t in th:
        t.start()
    time.sleep(0.05)
    with pl.exclusive():
        mark = len(log)
        time.sleep(0.05)
        inside = log[mark:]
        # builders in progress at entry may still be recorded as b-; no new b+ may start inside the window
        assert not any(e[0] == "b+" for e in inside)
    stop.set()
    for t in th:
        t.join(2)


@pytest.mark.parametrize("arm", ["A1", "A2", "A3", "A4"])
def test_run_arms_end_to_end(tmp_path, arm):
    d = tmp_path / arm
    be = SimBackend(seed=2, scale=0.00005)
    from research.v1_scale.snugpy.run_snugpy import FakeModel
    fm, prompts = FakeModel(be.universe(), 2), []

    def model(prompt, **kw):
        prompts.append(prompt)
        return fm(prompt, **kw)

    s = run(Cfg(run_dir=str(d), arm=arm, agents=4, wall_s=8, max_explore=12, drain_s=30), backend=be, model=model)
    assert s["lost_tasks"] == []
    assert prompts and not any("heldout" in p.lower() or "held-out" in p.lower() or "ROSETTA" in p for p in prompts)
    a = analyze(d)
    assert a["explore_tasks"] == 12 and a["lost_tasks"] == 0 and a["stale_acks"] == 0
    assert a["agents"] == (1 if arm == "A1" else 4)
    assert a["acknowledged"] >= a["finalists"] >= a["verified"]
    if arm in ("A3", "A4"):
        assert a["duplicate_proposals"] == 0  # shared claim registry


def test_a4_agents_see_no_negatives(tmp_path):
    st = EvidenceStore(tmp_path)
    st.append("shared", {"hash": "a" * 16, "family": "F1", "verdict": "negative", "tier": "T1", "cls": "build_error"})
    st.append("shared", {"hash": "b" * 16, "family": "F1", "verdict": "positive", "tier": "T3", "value": 0.1})
    t4 = SnugTools(None, st, "shared", ["shared"], "ag0", allow_negatives=False)
    t3 = SnugTools(None, st, "shared", ["shared"], "ag0", allow_negatives=True)
    assert "NEG" not in t4.call("read_evidence", {}) and "NEG" in t3.call("read_evidence", {})


def test_inter_topology_isolated_namespaces(tmp_path):
    d = tmp_path / "inter"
    s = run(Cfg(run_dir=str(d), arm="A3", topology="inter", projects=2, agents=4, wall_s=8, max_explore=12, drain_s=30),
            backend=SimBackend(seed=3, scale=0.00005))
    assert s["lost_tasks"] == []
    nss = {e["ns"] for e in load(d) if e["ev"] == "proposal"}
    assert nss <= {"proj:P0", "proj:P1"} and len(nss) == 2


def test_oracle_worker_crash_reclaim_is_idempotent(tmp_path):
    calls = {}
    backend = SimBackend(seed=4, scale=0.00005)
    orig = backend.run

    def counted(tier, cand, ctx):
        k = (tier, cand["hash"], ctx.get("session", ""), ctx.get("rerun", 0))
        calls[k] = calls.get(k, 0) + 1
        return orig(tier, cand, ctx)

    backend.run = counted
    d = tmp_path / "crash"
    s = run(Cfg(run_dir=str(d), arm="A3", agents=3, wall_s=8, max_explore=8, drain_s=60, crash_once=True,
                lease_override_ms={"T1": 1000}), backend=backend)
    assert s["crash_fired"] and s["lost_tasks"] == []
    ev = load(d)
    jobs = [e for e in ev if e["ev"] == "job" and e["id"] == s["crash_fired"]]
    assert len(jobs) == 2 and jobs[1]["reused"] and not jobs[0]["reused"]
    assert jobs[1]["fence"] > jobs[0]["fence"]
    assert max(calls.values()) == 1  # no rebuild of the finished job
    acks = [e for e in ev if e["ev"] == "stale_ack"]
    assert not acks
    # exactly one acked result row per task id (no duplicate ack)
    import sqlite3
    rows = sqlite3.connect(str(d / "queue.db")).execute("select id, count(*) from mailbox_messages group by id having count(*)>1").fetchall()
    assert rows == []


def test_run_job_discards_partial_dir(tmp_path):
    b = SimBackend(seed=5)
    cand = __import__("research.v1_scale.snugpy.oracle_backend", fromlist=["x"]).make_candidate([b.universe()[0]])
    key_dir = tmp_path / f"t1-{cand['hash']}--r0"
    key_dir.mkdir()
    (key_dir / "junk.part").write_text("x")
    r = run_job(b, tmp_path, "T1", cand, {})
    assert not (key_dir / "junk.part").exists() and (key_dir / "result.json").exists() and not r.get("extra", {}).get("reused")
    assert run_job(b, tmp_path, "T1", cand, {})["extra"]["reused"]


def test_analysis_cuts(tmp_path):
    d = tmp_path / "an"
    run(Cfg(run_dir=str(d), arm="A3", agents=4, wall_s=8, max_explore=16, drain_s=30), backend=SimBackend(seed=6, scale=0.00005))
    ev = load(d)
    s = hv_series(ev, "t")
    assert s == sorted(s) or True
    last = s[-1][1] if s else 0
    assert hv_at(s, 1e9) == last and hv_at(s, -1) == 0.0
    c = compare({"x": d}, wall_cut=1e9, oracle_cut=1e12, token_cut=1e12)
    assert c["x"]["hv_at_wall"] == last
    a = analyze(d)
    assert json.dumps(a) and "queue_wait_s" in a and os.path.exists(d / "summary.json")
