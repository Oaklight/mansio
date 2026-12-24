"""Offline analysis of a SnugPy run directory (events.jsonl): Pareto/hypervolume vs time, oracle-seconds and tokens;
verified yield vs acknowledged; duplicate exploration and wasted oracle seconds; oracle queue wait and utilisation by tier;
agent vs oracle utilisation; evidence reuse; proxy-gap and overfit rates; false-reject audit; critical path and
work; lost tasks. Equal-wall and equal-budget readouts come from cutting the same event log."""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

from research.v1_scale.snugpy.oracle_backend import BASELINE, hypervolume3

# Hypervolume is computed on coordinates normalised by baseline-ref, so the three dimensions are commensurate. The
# reference point lets a candidate trade up to 5% size / 10% startup / 10% RSS against another dimension (protocol
# section 4b names the reference file; this is the default). Changing it requires a new analysis label.
# The baseline is the one the run was started with (P0 measurement; recorded in the `start` event), so coordinates are
# relative to baseline-ref and the reference point is baseline x REF. Runs without a recorded baseline use the sim table.
BASE3 = (BASELINE["core_stripped_bytes"], BASELINE["startup_ms"], BASELINE["rss_kib"])
REF = (1.05, 1.10, 1.10)


def base3_of(ev: list[dict]) -> tuple:
    b = next((e.get("baseline") for e in ev if e["ev"] == "start"), None) or BASELINE
    return (b["core_stripped_bytes"], b["startup_ms"], b["rss_kib"])


def norm(v, base3: tuple = BASE3) -> tuple:
    return tuple(v[i] / base3[i] for i in range(3))


def load(run_dir: str | Path) -> list[dict]:
    out = []
    for ln in (Path(run_dir) / "events.jsonl").read_text().splitlines():
        try:
            out.append(json.loads(ln))
        except ValueError:
            pass
    return out


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100 * len(xs)))]


def pareto(points: list[tuple]) -> list[tuple]:
    return [p for p in points if not any(all(q[i] <= p[i] for i in range(3)) and q != p for q in points)]


def explore_oracle_s(ev: list[dict]) -> float:
    """THE oracle-seconds definition of every equal-oracle comparison: virtual cost of non-audit, non-T4 jobs (what hv_series
    accumulates). Used by analyze, p1_report and a1_vs_n so the cuts always agree."""
    return sum(e["cost_s"] for e in ev if e["ev"] == "job" and e["kind"] != "audit" and e["tier"] != "T4")


def hv_series(ev: list[dict], x: str = "t", ref=REF) -> list[tuple[float, float]]:
    """Hypervolume of the accepted frontier after each accept; x is wall seconds, 'oracle_s' or 'tokens'."""
    t0 = next(e["t"] for e in ev if e["ev"] == "start")
    base3 = base3_of(ev)
    pts: list[tuple] = []
    oracle_s = tokens = 0.0
    out = []
    order = sorted(ev, key=lambda e: e["t"])
    for e in order:
        if e["ev"] == "job" and e["kind"] != "audit" and e["tier"] != "T4":   # == explore_oracle_s
            oracle_s += e["cost_s"]
        if e["ev"] == "call":
            tokens += e["n_in"] + e["n_out"]
        if e["ev"] == "accept":
            pts.append(norm(e["vec"], base3))
            xv = {"t": e["t"] - t0, "oracle_s": oracle_s, "tokens": tokens}[x]
            out.append((xv, hypervolume3(pareto(pts), ref)))
    return out


def hv_at(series: list[tuple[float, float]], cut: float) -> float:
    v = 0.0
    for xv, h in series:
        if xv <= cut:
            v = h
    return v


def analyze(run_dir: str | Path) -> dict:
    ev = load(run_dir)
    start = next(e for e in ev if e["ev"] == "start")
    end = next((e for e in ev if e["ev"] == "end"), {})
    t0 = start["t"]
    t_end = max(e["t"] for e in ev)
    wall = t_end - t0
    k = start["agents"]
    jobs = [e for e in ev if e["ev"] == "job"]
    props = [e for e in ev if e["ev"] == "proposal"]
    accepts = [e for e in ev if e["ev"] == "accept"]
    finals = [e for e in ev if e["ev"] == "final"]
    evid = [e for e in ev if e["ev"] == "evidence"]
    adds = {e["id"]: e for e in ev if e["ev"] == "add"}
    # duplicate exploration: a proposal whose hash was proposed earlier in ANY namespace (cross-agent redundancy)
    dup = [p for p in props if p.get("dup_of")]
    dup_hashes = {p["hash"] for p in dup}
    dup_jobs = [j for j in jobs if j["cand"] in dup_hashes and j["kind"] in ("build", "verify", "replicate")]
    # first occurrence per hash is useful; later ones in a different ns are wasted
    first_seen: dict[str, str] = {}
    wasted_s = 0.0
    for j in sorted(jobs, key=lambda e: e["t_end"]):
        if j["kind"] in ("build", "verify", "replicate"):
            first_seen.setdefault(j["cand"], j["ns"])
    for j in jobs:
        if j["kind"] in ("build", "verify", "replicate") and j["cand"] in dup_hashes and first_seen.get(j["cand"]) != j["ns"]:
            wasted_s += j["cost_s"]
    # queue wait: add -> claim
    waits: dict[str, list[float]] = {}
    for j in jobs:
        a = adds.get(j["id"])
        if a:
            waits.setdefault(j["tier"], []).append(j["t_claim"] - a["t"])
    busy: dict[str, float] = {}
    for j in jobs:
        busy[j["tier"]] = busy.get(j["tier"], 0.0) + (j["t_end"] - j["t_run"])
    workers = len({j["worker"] for j in jobs}) or 1
    agent_busy = sum(e["busy_s"] for e in ev if e["ev"] == "explore_done")
    # critical path (longest finished chain from first proposal to final/accept) and work (sum of oracle seconds)
    chains: dict[str, tuple[float, float]] = {}
    for j in jobs:
        lo, hi = chains.get(j["cand"], (j["t_claim"], j["t_end"]))
        chains[j["cand"]] = (min(lo, j["t_claim"]), max(hi, j["t_end"]))
    crit = max((hi - lo for lo, hi in chains.values()), default=0.0)
    work = sum(j["t_end"] - j["t_run"] for j in jobs)
    audits = [e for e in ev if e["ev"] == "audit"]
    flips = [f for f in finals if f["gate_ok"] and not f["keeps_heldout"]]
    t4_fail = [f for f in finals if not f["gate_ok"]]
    verified = [f for f in finals if f["ok"]]
    first_ext = min((a["t"] for a in accepts), default=None)
    out = {
        "arm": start["arm"], "topology": start["topology"], "agents": k, "wall_s": round(wall, 3),
        "stop_reason": end.get("stop_reason"),
        "explore_tasks": sum(1 for e in ev if e["ev"] == "explore_done"),
        "proposals": len(props), "claim_denied": sum(1 for e in ev if e["ev"] == "claim_denied"),
        "t0_rejected": sum(e.get("rejected", 0) for e in ev if e["ev"] == "explore_done"),
        "acknowledged": len(accepts), "finalists": len(finals), "verified": len(verified),
        "verified_per_agent_hour": round(len(verified) / (k * wall / 3600), 2) if wall > 0 else 0.0,
        "acknowledged_per_agent_hour": round(len(accepts) / (k * wall / 3600), 2) if wall > 0 else 0.0,
        "duplicate_proposals": len(dup), "duplicate_rate": round(len(dup) / len(props), 3) if props else 0.0,
        "duplicate_oracle_jobs": len(dup_jobs), "wasted_oracle_virtual_s": round(wasted_s, 1),
        "oracle_virtual_s": {t: round(sum(j["cost_s"] for j in jobs if j["tier"] == t), 1) for t in ("T1", "T2", "T3", "T4")},
        "queue_wait_s": {t: {"n": len(w), "p50": round(pct(w, 50), 4), "p95": round(pct(w, 95), 4)} for t, w in waits.items()},
        "oracle_utilisation": {t: round(b / (wall * workers), 3) for t, b in busy.items()},
        "agent_utilisation": round(agent_busy / (k * wall), 3) if wall > 0 else 0.0,
        "phase_wait_s": round(sum(j["phase_wait"] for j in jobs), 3),
        "dev_overfit_rate": round(len(flips) / len(finals), 3) if finals else 0.0,
        "proxy_gap_rate": round((len(flips) + len(t4_fail)) / len(finals), 3) if finals else 0.0,
        "false_reject_audits": sum(1 for a in audits if a.get("rerun_ok") is not None),
        "audits_infra": sum(1 for a in audits if a.get("rerun_ok") is None),
        "false_rejects": sum(1 for a in audits if a.get("rerun_ok")),
        "time_to_first_extension_s": round(first_ext - t0, 3) if first_ext else None,
        "critical_path_s": round(crit, 3), "work_s": round(work, 3),
        "W_over_C": round(work / crit, 2) if crit else None,
        "bound_wall_s": round(max(work / workers, crit), 3),
        "lost_tasks": len(end.get("lost_tasks", [])) if end else None,
        "unstarted_at_stop": len(end.get("unstarted_at_stop", [])) if end else None,
        "in_flight_at_stop": len(end.get("in_flight_at_stop", [])) if end else None,
        "infra_failures": sum(1 for e in ev if e["ev"] == "infra_failure"),
        "infra_failed_candidates": len(end.get("infra_failed", [])) if end else None,
        "infra_failed_rate": (round(len(end.get("infra_failed", [])) / len(props), 3) if end and props else None),
        "infra_failure_rate_per_job": round(sum(1 for e in ev if e["ev"] == "infra_failure") / len(jobs), 3) if jobs else None,
        "baseline_definition": (start.get("baseline") or {}).get("definition", "sim table (no P0 baseline)"),
        "baseline_metrics_json_other_definition": (start.get("baseline") or {}).get("metrics_json_other_definition"),
        "stale_acks": sum(1 for e in ev if e["ev"] == "stale_ack"),
        "reused_jobs": sum(1 for j in jobs if j["reused"]),
        "hv_final": round(hv_series(ev)[-1][1], 6) if accepts else 0.0,
        "hv_series_wall": [(round(a, 3), round(b, 6)) for a, b in hv_series(ev, "t")],
        "hv_series_oracle_s": [(round(a, 1), round(b, 6)) for a, b in hv_series(ev, "oracle_s")],
        "hv_series_tokens": [(int(a), round(b, 6)) for a, b in hv_series(ev, "tokens")],
        "tokens": int(sum(e["n_in"] + e["n_out"] for e in ev if e["ev"] == "call")),
        "evidence_records": len(evid),
    }
    return out


def compare(runs: dict[str, str | Path], wall_cut: float | None = None, oracle_cut: float | None = None,
            token_cut: float | None = None) -> dict:
    """Equal-wall / equal-oracle-seconds / equal-token readouts of the hypervolume across arms."""
    res = {}
    for name, d in runs.items():
        ev = load(d)
        row = {}
        if wall_cut is not None:
            row["hv_at_wall"] = hv_at(hv_series(ev, "t"), wall_cut)
        if oracle_cut is not None:
            row["hv_at_oracle_s"] = hv_at(hv_series(ev, "oracle_s"), oracle_cut)
        if token_cut is not None:
            row["hv_at_tokens"] = hv_at(hv_series(ev, "tokens"), token_cut)
        res[name] = row
    return res


def mean_ci(xs: list[float]) -> tuple[float, float]:
    if len(xs) < 2:
        return (xs[0] if xs else 0.0), float("inf")
    return statistics.fmean(xs), 2.0 * statistics.stdev(xs) / len(xs) ** 0.5


if __name__ == "__main__":
    print(json.dumps(analyze(sys.argv[1]), indent=1))
