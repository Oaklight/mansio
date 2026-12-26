"""P1 cell runner (SnugPy, free models). One cell = one (arm, agents, difficulty, seed) run in its own directory.

  dry   : fake model through the real governed path (Governor ledger, limiter, burst halt), SimBackend oracle, no network;
          allowed on any host with MANSIO_ALLOW_LOCAL_SMOKE=1.
  live  : lambda10 only, MANSIO_STAGE_D_APPROVAL=1, key in the environment (never on a command line), LiveBackend oracle,
          pinned Mansio runtime SHA, P0 baseline + patch pin, persistent baseline-ref interpreter.
A cell is never re-run into an existing directory. The manifest (written before the run) holds the frozen inputs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from research.v1_scale.snugpy import p1_matrix as M
from research.v1_scale.snugpy.oracle_backend import SimBackend, load_p0_baseline
from research.v1_scale.snugpy.p1_matrix import leak_terms
from research.v1_scale.snugpy.run_snugpy import AGENT_LEASE_MS, Cfg, run

HERE = Path(__file__).parent
P0_DIR = HERE.parent / "results" / "snugpy" / "p0"
# committed P0 files that determine the baseline metrics, noise floor and acceptance values (review 80bbcee)
P0_PIN_FILES = ("baseline-patch.json", "metrics.json", "noise-s0.json", "noise-s1.json", "heldout-record.txt",
                "heldout-baseline.json")
NORMAL_STOP = ("wall", "max_explore", "token_budget", "call_budget", "oracle_budget")


def cell_exit_code(summary: dict, key_hits: list) -> int:
    """Non-zero stops the P1 matrix: a key leak, an abnormal stop reason (final_cap, halt_*), or oracle work left behind
    (in-flight/unstarted tasks or a live oracle thread) mean the launcher must not start the next cell (review 80bbcee)."""
    if key_hits:
        return 4
    if (summary.get("stop_reason") not in NORMAL_STOP or summary.get("in_flight_at_stop")
            or summary.get("unstarted_at_stop") or summary.get("pending_oracle_at_stop")
            or summary.get("oracle_threads_alive_at_end")):
        return 5
    return 0


def sha_file(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=60, check=True).stdout.strip()


def mansio_runtime(repo: str | None = None) -> str:
    """Checkout that provides the imported `mansio_v1` package."""
    if repo:
        return repo
    import mansio_v1
    return str(Path(mansio_v1.__file__).resolve().parents[2])


def freeze_runtime(pinned_sha: str, repo: str | None = None) -> dict:
    """The Mansio runtime used by every agent/oracle/controller process must be exactly `pinned_sha` with a clean tree.
    Returns the record for the manifest; raises SystemExit otherwise."""
    if len(pinned_sha) < 7 or not all(c in "0123456789abcdef" for c in pinned_sha.lower()):
        raise SystemExit("--mansio-sha must be a hex commit id (>= 7 chars)")
    explicit = bool(repo)
    repo = mansio_runtime(repo)
    head, dirty = git(repo, "rev-parse", "HEAD"), git(repo, "status", "--porcelain")   # untracked files count: they can shadow modules
    if not head.startswith(pinned_sha.lower()):
        raise SystemExit(f"Mansio runtime HEAD {head[:12]} != pinned {pinned_sha}")
    if dirty:
        raise SystemExit("Mansio runtime checkout has uncommitted or untracked files; refusing")
    if explicit:   # the package that is actually imported must come from the pinned checkout, not from another src/ on the path
        import mansio_v1
        if not Path(mansio_v1.__file__).resolve().is_relative_to(Path(repo).resolve()):
            raise SystemExit(f"imported mansio_v1 ({mansio_v1.__file__}) is not from the pinned checkout {repo}")
    return {"repo": repo, "head": head, "clean": True}


def load_pin(p0_dir: Path) -> dict:
    return json.loads((p0_dir / "baseline-patch.json").read_text())


def cell_cfg(a, run_dir: Path, baseline: dict, live: dict, run_label: str) -> Cfg:
    d = M.DIFFICULTY[a.difficulty]
    wall = a.wall_s if a.wall_s else M.CELL["wall_s"][a.agents]
    return Cfg(run_dir=str(run_dir), arm=a.arm, topology="intra", agents=a.agents, projects=1, wall_s=float(wall),
               max_explore=a.max_explore or M.CELL["max_explore"][a.agents], token_budget=a.token_budget or M.CELL["token_budget"],
               oracle_workers=a.oracle_workers, finalize_k=d["finalize_k"], max_turns=M.CELL["max_turns"], seed=a.seed,
               drain_s=float(a.drain_s if a.drain_s is not None else M.CELL["drain_s"]), base_dir=a.base_dir or None,
               baseline=baseline, agent_mode="process", live=live, baseline_py=a.baseline_py, difficulty=a.difficulty,
               memory=a.memory, fail_backoff_s=a.fail_backoff_s, phase_timeout_s=6 * 3600.0,
               audit_frac=1.0, protocol_label="p1d", run_label=run_label,
               max_model_calls=a.max_model_calls or M.max_model_calls(a.agents))


def cell_checks(run_dir: Path, summary: dict, live: dict) -> dict:
    """Per-cell facts for the gates; computed from events.jsonl, the ledger and summary.json only."""
    ev = [json.loads(x) for x in (run_dir / "events.jsonl").read_text().splitlines() if x.strip().startswith("{")]
    calls = [e for e in ev if e["ev"] == "model_call"]   # governed-path events (the loop's own `call` events carry tokens)
    ledger_rows = [json.loads(x) for x in Path(live["ledger"]).read_text().splitlines() if x.strip()]
    settles = [r for r in ledger_rows if r["k"] == "settle"]
    inflight = 0
    pts = sorted([(c["t0"], 1) for c in calls] + [(c["t1"], -1) for c in calls])
    cur = 0
    for _, d in pts:
        cur += d
        inflight = max(inflight, cur)
    jobs = [e for e in ev if e["ev"] == "job"]
    t2v = [e for e in jobs if e["tier"] == "T2" and e["kind"] != "audit"]
    flips = [e for e in ev if e["ev"] == "audit" and e.get("tier") == "T2" and e.get("rerun_ok")]
    proposing = {e["agent"] for e in ev if e["ev"] == "explore_done" and e.get("proposals", 0) > 0}
    prompts = [e for e in ev if e["ev"] == "prompt"]
    rts = [json.loads(f.read_text()) for f in sorted(run_dir.glob("runtime.*.json"))]
    pin_head = live.get("mansio_head")
    rt_bad = [r for r in rts if not r.get("ok") or (pin_head and (r.get("head") != pin_head or r.get("repo") != live.get("mansio_repo")))]
    aud_infra = [e for e in ev if e["ev"] == "audit" and e.get("tier") == "T2" and e.get("rerun_ok") is None]
    n_aud = len([e for e in ev if e["ev"] == "audit" and e.get("tier") == "T2" and e.get("rerun_ok") is not None])
    n_jobs = len(jobs)
    n_infra_fail = sum(1 for e in ev if e["ev"] == "infra_failure")
    census = M.census_coverage(ev, M.PROTOCOL_LABEL)
    if any(call.get("usd_basis") != "unpriced_scientific" for call in calls):
        raise ValueError("p1d model-call metadata is missing/wrong unpriced basis")
    return {"arm": summary["arm"], "agents": summary["agents"], "lost_tasks": summary["lost_tasks"],
            "protocol_label": M.PROTOCOL_LABEL, "unpriced": True, "usd_basis": "unpriced_scientific",
            "max_model_calls": live["max_model_calls"], "census_ok": census["ok"], "census_errors": census["errors"],
            "n_t2_rejections": census["rejections"], "n_census_completed": census["completed"],
            "n_census_infra": census["infra"], "n_t2_audits": n_aud, "n_t2_audit_flips": len(flips), "n_audit_infra": len(aud_infra),
            "prompt_events": len(prompts), "prompt_leaks": sum(1 for e in prompts if e.get("leak_hits")),
            "runtime_reports": len(rts), "runtime_mismatch": len(rt_bad) + max(0, summary["agents"] - len(rts)) if live.get("mansio_head") else 0,
            "infra_failed_rate": round(n_infra_fail / n_jobs, 4) if n_jobs else 0.0,
            "empty_acks": sum(e["ev"] == "empty_ack" for e in ev), "accounting_ok": len(settles) == len(calls),
            "max_inflight": inflight, "burst_halt": any(e["ev"] == "halt" and e.get("why") == "error_burst" for e in ev),
            "t2_audit_rate": (len(flips) / n_aud) if n_aud else 0.0,
            "infra_leaked": sum(1 for e in ev if e["ev"] == "evidence" and str(e.get("cls") or "").startswith("infra_error")),
            "active_agents": len(proposing), "n_calls": len(calls), "n_t2_verify": len(t2v)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True, choices=M.ARMS)
    ap.add_argument("--agents", type=int, required=True)
    ap.add_argument("--difficulty", required=True, choices=sorted(M.DIFFICULTY))
    ap.add_argument("--seed", type=int, default=M.SEEDS[0])
    ap.add_argument("--out", required=True, help="parent directory; the cell writes <out>/<label>/")
    ap.add_argument("--label", default="")
    ap.add_argument("--run-label", default="", help="Amendment-9 top-level run id; required for live and must start p1d-")
    ap.add_argument("--models", default=M.PRIMARY_MODEL, help="comma-separated exact route ids (round-robin per agent)")
    ap.add_argument("--price-file", default="")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--dry-config", default="{}")
    ap.add_argument("--mansio-sha", default="")
    ap.add_argument("--mansio-repo", default="")
    ap.add_argument("--p0-dir", default=str(P0_DIR))
    ap.add_argument("--base-dir", default="")
    ap.add_argument("--shm-root", default="/dev/shm/snugpy-flagship/p1")
    ap.add_argument("--baseline-py", default="")
    ap.add_argument("--baseline-sha256", default="", help="sha256 of the baseline-ref interpreter written at baseline-build time")
    ap.add_argument("--wall-s", type=float, default=0)
    ap.add_argument("--drain-s", type=float, default=None)
    ap.add_argument("--max-explore", type=int, default=0)
    ap.add_argument("--token-budget", type=int, default=0)
    ap.add_argument("--max-model-calls", type=int, default=0, help="Cross-process scientific call cap; defaults to matrix max_requests")
    ap.add_argument("--oracle-workers", type=int, default=M.CELL["oracle_workers"])
    ap.add_argument("--limit", type=int, default=M.CELL["limit"])
    ap.add_argument("--fail-backoff-s", type=float, default=5.0)
    ap.add_argument("--memory", action="store_true")
    a = ap.parse_args(argv)
    if a.max_model_calls < 0:
        raise SystemExit("--max-model-calls must be positive or zero for the matrix default")

    models = [m for m in a.models.split(",") if m]
    for m in models:
        why = M.route_error(m)
        if why:
            raise SystemExit(why)
    if a.limit > M.MAX_INFLIGHT_TOTAL:
        raise SystemExit(f"--limit {a.limit} > {M.MAX_INFLIGHT_TOTAL} (coordinator condition)")
    if a.arm == "A1" and a.agents != 1:
        raise SystemExit("A1 is the single-agent arm (agents must be 1)")
    live_mode = not a.dry
    if live_mode:
        from research.v1_scale.hostguard import require_lambda10
        require_lambda10("SnugPy P1")
        if os.environ.get("MANSIO_STAGE_D_APPROVAL") != "1":
            raise SystemExit("live P1 needs MANSIO_STAGE_D_APPROVAL=1")
        if not (os.environ.get("ROSETTA_API_KEY") or os.environ.get("MANSIO_ROSETTA_API_KEY")):
            raise SystemExit("no API key in the environment")
        if not (a.mansio_sha and a.base_dir and a.baseline_py):
            raise SystemExit("live P1 needs --mansio-sha --base-dir --baseline-py; no price file is used")
        if not Path(a.baseline_py).exists():
            raise SystemExit(f"baseline-ref interpreter missing: {a.baseline_py}")
        if not a.mansio_repo:
            raise SystemExit("live P1 needs --mansio-repo (the pinned Mansio checkout; the controller verifies its own import)")
        if not a.baseline_sha256 or sha_file(Path(a.baseline_py)) != a.baseline_sha256:
            raise SystemExit("baseline-ref interpreter sha256 differs from the pin written at baseline-build time (refusing)")
    elif os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") != "1":
        raise SystemExit("--dry needs MANSIO_ALLOW_LOCAL_SMOKE=1 (no network, fake model)")

    if a.price_file:
        raise SystemExit("Amendment 9 unpriced scientific mode forbids --price-file; no rate file is read or required")
    if live_mode and not a.run_label:
        raise SystemExit("live Amendment 9 requires an explicit new --run-label matching p1d-[A-Za-z0-9_.-]+")
    run_label = a.run_label or "p1d-dry"
    if not re.fullmatch(r"p1d-[A-Za-z0-9_.-]+", run_label):
        raise SystemExit("Amendment 9 requires a new top-level run label matching p1d-[A-Za-z0-9_.-]+")
    if live_mode and Path(a.out).name != run_label:
        raise SystemExit("live --out directory name must equal --run-label")
    label = a.label or f"p1-{a.difficulty}-{a.arm}-n{a.agents}-s{a.seed}"
    run_dir = Path(a.out) / label
    if run_dir.exists():
        raise SystemExit(f"{run_dir} exists; a cell is never re-run into an existing directory")
    p0 = Path(a.p0_dir)
    baseline = load_p0_baseline(str(p0))
    rt = freeze_runtime(a.mansio_sha, a.mansio_repo or None) if (live_mode or a.mansio_sha) else {"head": "dry", "clean": None}
    run_dir.mkdir(parents=True)
    # Amendment 9: no rate file is read, created, or required in any p1d mode.
    d = M.DIFFICULTY[a.difficulty]
    live = {"models": models, "limit": a.limit, "ledger": str(run_dir / "ledger.jsonl"),
            "unpriced": True, "usd_basis": "unpriced_scientific", "cap_usd": 0.0,
            "max_in_tokens": 6_000_000, "max_out_tokens": 2_000_000, "max_tokens": 1024, "timeout_s": 120.0,
            "agent_lease_ms": AGENT_LEASE_MS, "max_model_calls": a.max_model_calls or M.max_model_calls(a.agents),
            "dry": json.loads(a.dry_config) if a.dry else None}
    if rt.get("repo") and rt["head"] != "dry":   # every agent verifies against this pin (live_agent.verify_runtime)
        live["mansio_repo"], live["mansio_head"] = str(Path(rt["repo"]).resolve()), rt["head"]
    cfg = cell_cfg(a, run_dir, baseline, live, run_label)
    cfg.leak_terms = tuple(leak_terms(P0_DIR / "heldout-record.txt"))
    manifest = {"label": label, "arm": a.arm, "agents": a.agents, "difficulty": a.difficulty, "seed": a.seed, "models": models,
                "dry": a.dry, "mansio_runtime": rt, "baseline": baseline, "difficulty_def": d,
                "p0_pin": load_pin(p0), "p1_matrix_sha256": sha_file(HERE / "p1_matrix.py"), "baseline_interpreter_sha256": a.baseline_sha256 or None,
                "limit": a.limit, "cell": M.CELL, "unpriced": True, "usd_basis": "unpriced_scientific",
                "max_model_calls": cfg.max_model_calls,
                # pre-registered inputs pinned before the first agent run (review 03298f02): the T2 module list, the
                # held-out kit sources and the committed P0 held-out record
                "regrtest_dev_sha256": sha_file(HERE / "protocol" / "regrtest_dev.txt"),
                "heldout_kit_sha256": {p.name: sha_file(p) for p in sorted((HERE / "heldout").glob("*.py"))},
                "heldout_record_sha256": sha_file(P0_DIR / "heldout-record.txt"),
                "p0_files_sha256": {n: sha_file(p0 / n) for n in P0_PIN_FILES},
                "adapter_sources": {p.name: sha_file(p) for p in sorted(HERE.glob("*.py"))},
                "protocol_label": "p1d", "run_label": run_label,
                "audit_sampling": "census_eligible_noninfra_t2_rejections_v1",
                "started": time.strftime("%FT%TZ", time.gmtime()), "weights_30_25_35_10": "unconfirmed; Pareto primary"}
    (run_dir / "MANIFEST_P1.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    backend = None
    if live_mode:
        from research.v1_scale.snugpy.live_backend import LiveBackend
        backend = LiveBackend(base_dir=a.base_dir, shm_root=a.shm_root, out_root=str(run_dir / "oracle-out"), expected_patch=load_pin(p0),
                              regrtest_list=str(HERE / "protocol" / "regrtest_dev.txt"), allow_exec=True)
    else:
        backend = SimBackend(seed=cfg.seed, scale=float(os.environ.get("P1_DRY_SCALE", "0")), baseline=baseline)
    summary = run(cfg, backend=backend)
    checks = cell_checks(run_dir, summary, live)
    checks["difficulty"] = a.difficulty
    # the key exists only in this process' environment: no output file of the cell may contain it (names only are reported)
    from research.v1_scale.snugpy.secretscan import scan_dir
    key_hits = scan_dir(run_dir)
    checks["key_leak_files"] = key_hits
    if key_hits:
        (run_dir / "SECRET_LEAK.txt").write_text("API key value found in: " + ", ".join(key_hits) + "\n")
    (run_dir / "cell_checks.json").write_text(json.dumps(checks, indent=1, sort_keys=True))
    print(json.dumps({"label": label, "stop_reason": summary["stop_reason"], "accepted": summary["accepted"],
                      "verified": summary["verified"], "lost": summary["lost_tasks"], "checks": checks}, default=str))
    rc = cell_exit_code(summary, key_hits)
    if not checks["census_ok"] and rc == 0:
        return 6  # Amendment 8/9: incomplete census stops the launcher before another cell
    return rc


if __name__ == "__main__":
    sys.exit(main())
