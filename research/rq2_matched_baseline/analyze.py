#!/usr/bin/env python3
"""Deterministic analysis for the RQ2 matched baseline experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

PROTOCOLS = ("minimal_global", "minimal_project", "fair_sqlite", "mansio")
COMPLIANT = ("minimal_project", "fair_sqlite", "mansio")
STARVATION_THRESHOLD_MS = {
    "uniform": 100.0,
    "stage_skew": 120.0,
    "supplement_unbalanced": 100.0,
    "supplement_bursty": 100.0,
}
BOOTSTRAP_RESAMPLES = 5000
BOOTSTRAP_SEED = 20261221


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 4) if values else None


def _bootstrap_median_ci(values: Sequence[float]) -> list[float] | None:
    if not values:
        return None
    if len(set(values)) == 1:
        return [round(values[0], 4), round(values[0], 4)]
    rng = random.Random(BOOTSTRAP_SEED)
    n = len(values)
    medians = []
    for _ in range(BOOTSTRAP_RESAMPLES):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        medians.append(statistics.median(sample))
    medians.sort()
    lo = medians[int(0.025 * (len(medians) - 1))]
    hi = medians[int(0.975 * (len(medians) - 1))]
    return [round(lo, 4), round(hi, 4)]


def _trial_row(trial: dict[str, Any]) -> dict[str, Any]:
    m = trial["metrics"]
    return {
        "protocol": trial["protocol"],
        "seed": trial["seed"],
        "profile": trial["profile"],
        "tasks_verified": m["tasks_verified"],
        "tasks_total": m["tasks_total"],
        "wall_ms": m["wall_ms"],
        "cpu_ms": m["cpu_ms"],
        "tasks_per_s": m["tasks_per_s"],
        "wait_p50_ms": m["wait_p50_ms"],
        "wait_p95_ms": m["wait_p95_ms"],
        "wait_max_ms": m["wait_max_ms"],
        "starvation_gap_max_ms": m["starvation_gap_max_ms"],
        "starvation_gap_mean_ms": m["starvation_gap_mean_ms"],
        "max_project_starvation_gap_ms": m["max_project_starvation_gap_ms"],
        "jain_completions": m["jain_completions"],
        "gini_completions": m["gini_completions"],
        "zero_work_agents": m["zero_work_agents"],
        "isolation_violations_total": m["isolation_violations_total"],
        "correctness_violations_total": m["correctness_violations_total"],
        "cross_project_claims": m["cross_project_claims"],
        "requested_project_mismatches": m["requested_project_mismatches"],
        "dead_letters": m["dead_letters"],
        "redelivered_tasks": m["redelivered_tasks"],
        "all_tasks_acked": m["all_tasks_acked"],
        "timed_out": m["timed_out"],
        "per_project": m["per_project"],
    }


def _aggregate(trials: Sequence[dict[str, Any]]) -> dict[str, Any]:
    rows = [_trial_row(t) for t in trials]
    by_protocol: dict[str, Any] = {}
    for protocol in PROTOCOLS:
        p_rows = [r for r in rows if r["protocol"] == protocol]
        if not p_rows:
            continue
        metric_names = [
            "tasks_verified",
            "wall_ms",
            "cpu_ms",
            "tasks_per_s",
            "wait_p50_ms",
            "wait_p95_ms",
            "wait_max_ms",
            "starvation_gap_max_ms",
            "starvation_gap_mean_ms",
            "max_project_starvation_gap_ms",
            "jain_completions",
            "gini_completions",
            "isolation_violations_total",
            "correctness_violations_total",
            "cross_project_claims",
            "requested_project_mismatches",
            "dead_letters",
            "redelivered_tasks",
        ]
        medians = {name: _median([r[name] for r in p_rows if r[name] is not None]) for name in metric_names}
        per_project_medians = {}
        for p in sorted({proj for r in p_rows for proj in r["per_project"]}):
            per_project_medians[p] = {
                key: _median(
                    [r["per_project"][p][key] for r in p_rows if r["per_project"][p][key] is not None]
                )
                for key in ("service_completions", "service_share", "service_wait_p95_ms", "service_starvation_gap_ms")
            }
        by_protocol[protocol] = {
            "trials": len(p_rows),
            "medians": medians,
            "per_project_medians": per_project_medians,
            "zero_work_agents_total": sum(r["zero_work_agents"] for r in p_rows),
            "zero_work_agent_trials": sum(1 for r in p_rows if r["zero_work_agents"] > 0),
            "failed_trials": sum(1 for r in p_rows if r["correctness_violations_total"] != 0),
            "isolation_violation_trials": sum(1 for r in p_rows if r["isolation_violations_total"] != 0),
            "all_tasks_acked_trials": sum(1 for r in p_rows if r["all_tasks_acked"]),
            "timed_out_trials": sum(1 for r in p_rows if r["timed_out"]),
        }
    return {
        "trials_total": len(rows),
        "per_protocol": by_protocol,
    }


def _paired_deltas(
    by_key: dict[tuple[str, int], dict[str, dict[str, Any]]],
    baseline: str,
    metrics: Sequence[str],
) -> dict[str, Any]:
    out: dict[str, Any] = {"baseline": baseline, "n_pairs": 0, "metrics": {}}
    deltas: dict[str, list[float]] = {m: [] for m in metrics}
    signs: dict[str, dict[str, int]] = {m: {"mansio_lower": 0, "baseline_lower": 0, "tie": 0} for m in metrics}
    for key in sorted(by_key):
        if "mansio" not in by_key[key] or baseline not in by_key[key]:
            continue
        out["n_pairs"] += 1
        for m in metrics:
            mv = by_key[key]["mansio"].get(m)
            bv = by_key[key][baseline].get(m)
            if mv is None or bv is None:
                continue
            d = round(mv - bv, 4)
            deltas[m].append(d)
            if d < 0:
                signs[m]["mansio_lower"] += 1
            elif d > 0:
                signs[m]["baseline_lower"] += 1
            else:
                signs[m]["tie"] += 1
    for m in metrics:
        out["metrics"][m] = {
            "median_delta": _median(deltas[m]),
            "bootstrap_95ci": _bootstrap_median_ci(deltas[m]),
            "counts": signs[m],
        }
    return out


def analyze_host(raw: dict[str, Any], raw_path: Path) -> dict[str, Any]:
    trials = raw["trials"]
    rows = [_trial_row(t) for t in trials]
    h1_failures: list[str] = []
    for r in rows:
        if r["protocol"] in COMPLIANT:
            if (
                r["tasks_verified"] != r["tasks_total"]
                or r["isolation_violations_total"] != 0
                or r["correctness_violations_total"] != 0
                or not r["all_tasks_acked"]
                or r["timed_out"]
            ):
                h1_failures.append(f"{r['protocol']}/{r['profile']}/{r['seed']}")
    control_trials = [r for r in rows if r["protocol"] == "minimal_global"]
    control_violation_trials = sum(1 for r in control_trials if r["cross_project_claims"] > 0 or r["requested_project_mismatches"] > 0)
    h1 = {
        "definition": "Compliant protocols: all 48 tasks verified exact once, zero isolation and correctness violations, all acked, no timeout; control minimal_global has >=1 membership violation.",
        "compliant_failures": h1_failures,
        "control_trials": len(control_trials),
        "control_membership_violation_trials": control_violation_trials,
        "control_cross_project_claims_total": sum(r["cross_project_claims"] for r in control_trials),
        "control_requested_project_mismatches_total": sum(r["requested_project_mismatches"] for r in control_trials),
        "verdict": "supported" if not h1_failures and control_trials and control_violation_trials == len(control_trials) else "falsified",
    }
    expected_counts: dict[str, dict[str, int]] = {
        "uniform": {"p0": 16, "p1": 16, "p2": 16},
        "stage_skew": {"p0": 16, "p1": 16, "p2": 16},
        "supplement_unbalanced": {"p0": 24, "p1": 12, "p2": 12},
        "supplement_bursty": {"p0": 16, "p1": 16, "p2": 16},
    }
    h2_failures: list[dict[str, Any]] = []
    for t, r in zip(trials, rows):
        if r["protocol"] not in COMPLIANT:
            continue
        expected = expected_counts.get(r["profile"], {"p0": 16, "p1": 16, "p2": 16})
        threshold = STARVATION_THRESHOLD_MS.get(r["profile"], 100.0)
        projects = r["per_project"]
        share_ok = all(
            projects[p]["service_completions"] == expected[p] for p in expected
        )
        gap = r["max_project_starvation_gap_ms"]
        if not share_ok or gap > threshold or r["zero_work_agents"] != 0:
            h2_failures.append(
                {
                    "trial": f"{r['protocol']}/{r['profile']}/{r['seed']}",
                    "share_ok": share_ok,
                    "expected": expected,
                    "observed": {p: projects[p]["service_completions"] for p in expected},
                    "max_project_starvation_gap_ms": gap,
                    "threshold_ms": threshold,
                    "zero_work_agents": r["zero_work_agents"],
                }
            )
    h2 = {
        "definition": "Every compliant trial: each project receives exact equal 16/48 verified service completions, zero_work_agents=0, max per-project starvation gap <= 10 x max stage work (100 ms uniform; 120 ms stage_skew).",
        "thresholds_ms": STARVATION_THRESHOLD_MS,
        "failures": h2_failures,
        "verdict": "supported" if not h2_failures else "falsified",
    }

    by_key: dict[tuple[str, int], dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in rows:
        by_key[(r["profile"], r["seed"])][r["protocol"]] = {
            "max_project_starvation_gap_ms": r["max_project_starvation_gap_ms"],
            "wait_p95_ms": r["wait_p95_ms"],
            "tasks_per_s": r["tasks_per_s"],
            "cpu_ms": r["cpu_ms"],
            "starvation_gap_max_ms": r["starvation_gap_max_ms"],
            "jain_completions": r["jain_completions"],
            "gini_completions": r["gini_completions"],
        }
    paired_metrics = (
        "max_project_starvation_gap_ms",
        "wait_p95_ms",
        "tasks_per_s",
        "cpu_ms",
        "starvation_gap_max_ms",
        "jain_completions",
        "gini_completions",
    )
    paired_minimal = _paired_deltas(by_key, "minimal_project", paired_metrics)
    paired_fair = _paired_deltas(by_key, "fair_sqlite", paired_metrics)
    h3_min = paired_minimal["metrics"]
    h3_supported = (
        (h3_min["max_project_starvation_gap_ms"]["median_delta"] or 0) < 0
        and (h3_min["wait_p95_ms"]["median_delta"] or 0) < 0
        and (h3_min["tasks_per_s"]["median_delta"] or 0) >= 0
    )
    h3 = {
        "definition": "Mansio improves per-project starvation max and wait p95 without lower throughput vs minimal_project: median paired delta starvation<0, wait_p95<0, throughput>=0 on this host.",
        "paired_vs_minimal_project": h3_min,
        "verdict": "supported" if h3_supported else "falsified",
    }
    return {
        "raw_path": str(raw_path),
        "raw_sha256": _sha256_file(raw_path),
        "host": raw["host"],
        "provenance": raw["provenance"],
        "config": raw["config"],
        "seeds": raw["seeds"],
        "profiles": raw["profiles"],
        "membership_graph_by_seed": raw.get("membership_graph_by_seed"),
        "aggregate": _aggregate(trials),
        "hypotheses": {"H1": h1, "H2": h2, "H3": h3},
        "paired_vs_minimal_project": paired_minimal,
        "paired_vs_fair_sqlite": paired_fair,
    }


def analyze(
    *,
    raw: Sequence[Path],
    out: Path,
    preregistration_commit: str | None = None,
) -> dict[str, Any]:
    per_host = {}
    for raw_path in raw:
        payload = json.loads(raw_path.read_text(encoding="utf-8"))
        host_name = payload["host"]["hostname"]
        per_host[host_name] = analyze_host(payload, raw_path)
    h3_supported = all(h["hypotheses"]["H3"]["verdict"] == "supported" for h in per_host.values())
    h3_all = {
        "definition": "H3 supported only if supported on every analyzed host.",
        "per_host": {name: data["hypotheses"]["H3"]["verdict"] for name, data in per_host.items()},
        "verdict": "supported" if per_host and h3_supported else "falsified",
    }
    summary = {
        "schema_version": 1,
        "preregistration_commit": preregistration_commit,
        "analysis_script_sha256": _sha256_file(Path(__file__)),
        "hosts": per_host,
        "H3_across_hosts": h3_all,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", action="append", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--preregistration-commit", default=None)
    args = parser.parse_args(argv)
    summary = analyze(raw=args.raw, out=args.out, preregistration_commit=args.preregistration_commit)
    print(json.dumps({"hosts": list(summary["hosts"]), "H3": summary["H3_across_hosts"]["verdict"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
