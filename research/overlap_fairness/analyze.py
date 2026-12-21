#!/usr/bin/env python3
"""Summarize RQ2/H2.2 overlap-fairness raw trials without pseudoreplication.

The seed-level trial is the inferential unit. Task-level waits are summarized
per trial (p50/p95) and then across seeds; they are never treated as n=480
independent samples. Paired deltas compare each baseline with Mansio on the
same seed; bootstrap intervals resample seed-level paired deltas (n=5).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

METRICS = (
    "tasks_verified",
    "wall_ms",
    "tasks_per_s",
    "cpu_ms",
    "jain_completions",
    "gini_completions",
    "zero_work_agents",
    "min_completions",
    "max_completions",
    "wait_p50_ms",
    "wait_p95_ms",
    "wait_max_ms",
    "starvation_gap_max_ms",
    "starvation_gap_mean_ms",
    "poll_calls_total",
)
DIRECTION = {
    "tasks_verified": "higher",
    "tasks_per_s": "higher",
    "jain_completions": "higher",
    "min_completions": "higher",
    "wall_ms": "lower",
    "cpu_ms": "lower",
    "gini_completions": "lower",
    "zero_work_agents": "lower",
    "wait_p50_ms": "lower",
    "wait_p95_ms": "lower",
    "wait_max_ms": "lower",
    "starvation_gap_max_ms": "lower",
    "starvation_gap_mean_ms": "lower",
    "poll_calls_total": "lower",
}
TOTAL_KEYS = (
    "tasks_total",
    "tasks_completed",
    "tasks_verified",
    "cross_project_completions",
    "cross_project_claims",
    "requested_project_mismatches",
)
LIST_KEYS = (
    "missing_tasks",
    "wrong_results",
    "unknown_completions",
    "duplicate_completions",
)
METRIC_LIST_KEYS = (
    "dependency_violations",
    "dependency_order_overlaps",
    "duplicate_claim_events",
    "duplicate_done_events",
    "done_errors",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _median(values: Sequence[float]) -> float:
    return float(statistics.median(values))


def _stats(values: Sequence[float]) -> dict[str, Any]:
    nums = [float(v) for v in values if v is not None]
    if not nums:
        return {"n": 0, "mean": None, "median": None, "min": None, "max": None}
    return {
        "n": len(nums),
        "mean": round(statistics.fmean(nums), 4),
        "median": round(_median(nums), 4),
        "min": round(min(nums), 4),
        "max": round(max(nums), 4),
    }


def _bootstrap_median_ci(
    values: Sequence[float], *, rng_seed: int, samples: int
) -> dict[str, Any]:
    n = len(values)
    if n == 0:
        return {"samples": samples, "low": None, "high": None}
    if n == 1:
        return {"samples": samples, "low": round(values[0], 4), "high": round(values[0], 4)}
    rng = random.Random(rng_seed)
    medians = []
    for _ in range(samples):
        draw = [values[rng.randrange(n)] for _ in range(n)]
        medians.append(_median(draw))
    medians.sort()
    lo = medians[max(0, int(0.025 * len(medians)) - 1)]
    hi = medians[min(len(medians) - 1, int(0.975 * len(medians)))]
    return {"samples": samples, "low": round(lo, 4), "high": round(hi, 4)}


def analyze(
    raw: dict[str, Any], *, raw_sha256: str, boot_samples: int, rng_seed: int
) -> dict[str, Any]:
    trials = raw["trials"]
    by_protocol: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_protocol_seed: dict[tuple[str, int], dict[str, Any]] = {}
    for trial in trials:
        protocol = str(trial["protocol"])
        seed = int(trial["seed"])
        by_protocol[protocol].append(trial)
        by_protocol_seed[(protocol, seed)] = trial
    protocols = list(raw.get("protocols", sorted(by_protocol)))

    per_protocol: dict[str, Any] = {}
    for protocol in protocols:
        rows = by_protocol.get(protocol, [])
        if not rows:
            continue
        totals = {
            key: int(sum(int(r["metrics"].get(key, 0) or 0) for r in rows))
            for key in TOTAL_KEYS
        }
        for key in LIST_KEYS + METRIC_LIST_KEYS:
            totals[key] = int(sum(len(r["metrics"].get(key, []) or []) for r in rows))
        snapshot_dead = int(
            sum(int(r["metrics"].get("snapshot", {}).get("dead_letters", 0) or 0) for r in rows)
        )
        snapshot_redelivered = int(
            sum(
                int(r["metrics"].get("snapshot", {}).get("redelivered_tasks", 0) or 0)
                for r in rows
            )
        )
        per_protocol[protocol] = {
            "trials": len(rows),
            "totals": totals,
            "snapshot_dead_letters_total": snapshot_dead,
            "snapshot_redelivered_tasks_total": snapshot_redelivered,
            "trials_all_verified": sum(
                1
                for r in rows
                if int(r["metrics"].get("tasks_verified", 0))
                == int(r["metrics"].get("tasks_total", -1))
            ),
            "trials_all_tasks_acked": sum(
                1 for r in rows if bool(r["metrics"].get("all_tasks_acked", False))
            ),
            "trials_with_zero_work_agents": sum(
                1 for r in rows if int(r["metrics"].get("zero_work_agents", 0) or 0) > 0
            ),
            "metrics": {
                key: _stats([r["metrics"].get(key) for r in rows]) for key in METRICS
            },
            "pseudoreplication_note": (
                "n is seed-level trials; per-trial wait p95 is computed within each "
                "trial, then summarized across seeds; tasks are not independent samples"
            ),
        }

    paired: dict[str, Any] = {}
    mansio = "mansio"
    for baseline in protocols:
        if baseline == mansio:
            continue
        shared = sorted(
            seed
            for (protocol, seed) in by_protocol_seed
            if protocol == baseline and (mansio, seed) in by_protocol_seed
        )
        if not shared:
            continue
        entry: dict[str, Any] = {
            "baseline": baseline,
            "paired_seeds": shared,
            "delta_definition": "mansio - baseline",
            "unit": "seed-level trial pair",
            "bootstrap": "resample paired seed deltas with replacement; median CI",
            "metrics": {},
        }
        for key in METRICS:
            if key not in DIRECTION:
                continue
            deltas = []
            favors = 0
            against = 0
            ties = 0
            for seed in shared:
                m = by_protocol_seed[(mansio, seed)]["metrics"].get(key)
                b = by_protocol_seed[(baseline, seed)]["metrics"].get(key)
                if m is None or b is None:
                    continue
                delta = float(m) - float(b)
                deltas.append(delta)
                if delta == 0:
                    ties += 1
                elif (DIRECTION[key] == "higher" and delta > 0) or (
                    DIRECTION[key] == "lower" and delta < 0
                ):
                    favors += 1
                else:
                    against += 1
            if not deltas:
                continue
            entry["metrics"][key] = {
                "direction": DIRECTION[key],
                "n_pairs": len(deltas),
                "median_delta": round(_median(deltas), 4),
                "mean_delta": round(statistics.fmean(deltas), 4),
                "min_delta": round(min(deltas), 4),
                "max_delta": round(max(deltas), 4),
                "bootstrap_95_ci_median": _bootstrap_median_ci(
                    deltas, rng_seed=rng_seed, samples=boot_samples
                ),
                "favors_mansio": favors,
                "favors_baseline": against,
                "ties": ties,
            }
        paired[baseline] = entry

    per_seed = []
    for protocol in protocols:
        for seed in sorted(int(s) for s in raw.get("seeds", [])):
            trial = by_protocol_seed.get((protocol, seed))
            if trial is None:
                continue
            metrics = trial["metrics"]
            per_seed.append(
                {
                    "protocol": protocol,
                    "seed": seed,
                    "tasks_verified": metrics.get("tasks_verified"),
                    "tasks_total": metrics.get("tasks_total"),
                    "wall_ms": metrics.get("wall_ms"),
                    "tasks_per_s": metrics.get("tasks_per_s"),
                    "jain_completions": metrics.get("jain_completions"),
                    "gini_completions": metrics.get("gini_completions"),
                    "zero_work_agents": metrics.get("zero_work_agents"),
                    "wait_p95_ms": metrics.get("wait_p95_ms"),
                    "starvation_gap_max_ms": metrics.get("starvation_gap_max_ms"),
                    "cross_project_claims": metrics.get("cross_project_claims"),
                    "requested_project_mismatches": metrics.get(
                        "requested_project_mismatches"
                    ),
                    "dependency_violations": len(metrics.get("dependency_violations", [])),
                }
            )
    per_seed.sort(key=lambda r: (r["seed"], protocols.index(r["protocol"])))

    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "raw_artifact_sha256": raw_sha256,
        "provenance": raw.get("provenance", {}),
        "host": raw.get("host", {}),
        "config": raw.get("config", {}),
        "seeds": raw.get("seeds", []),
        "protocols": protocols,
        "inference_caveats": [
            "Seed-level trials (n=5 by default) are the inferential unit; not task-level pseudoreplication.",
            "Paired deltas are mansio - baseline at matched seed; protocol execution order is randomized per seed but host noise remains.",
            "Bootstrap median intervals with n=5 are coarse and descriptive, not confirmatory significance tests.",
            "Jain index and Gini are computed over 8-agent verified completion counts; zero-work agent count is separate.",
            "starvation_gap is the longest gap without a verified completion per agent from trial start through successive completions; zero-work agents get the whole wall duration.",
            "Task wait is claim_ts - ready_ts (roots ready at trial start; dependents ready after all dependency ACKs), p50/p95 computed within trial.",
            "minimal_global intentionally ignores project isolation; its cross-project claims are expected and make it a non-compliant comparator, not a deployable Mansio substitute.",
            "No model/token or multi-host evidence; local SQLite WAL deterministic workload only.",
        ],
        "per_protocol": per_protocol,
        "paired_vs_mansio": paired,
        "per_seed": per_seed,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--in", dest="input", type=Path, default=Path("research/overlap_fairness/results/fairness.json")
    )
    parser.add_argument(
        "--out", type=Path, default=Path("research/overlap_fairness/results/summary.json")
    )
    parser.add_argument("--boot", type=int, default=5000)
    parser.add_argument("--rng-seed", type=int, default=20261221)
    args = parser.parse_args(argv)
    with open(args.input, "r", encoding="utf-8") as handle:
        raw = json.load(handle)
    summary = analyze(
        raw,
        raw_sha256=_sha256_file(args.input),
        boot_samples=args.boot,
        rng_seed=args.rng_seed,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(summary, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
    tmp.replace(args.out)
    print(f"wrote {args.out} raw_sha256={summary['raw_artifact_sha256']}")
    print(
        f"{'protocol':16} {'verified':>10} {'jain_med':>9} {'gini_med':>9} "
        f"{'wait95_med':>11} {'starve_med':>11} {'tasks/s_med':>11} {'xproj':>6}"
    )
    for protocol, data in summary["per_protocol"].items():
        m = data["metrics"]
        print(
            f"{protocol:16} {data['totals']['tasks_verified']:>10} "
            f"{str(m['jain_completions']['median']):>9} "
            f"{str(m['gini_completions']['median']):>9} "
            f"{str(m['wait_p95_ms']['median']):>11} "
            f"{str(m['starvation_gap_max_ms']['median']):>11} "
            f"{str(m['tasks_per_s']['median']):>11} "
            f"{data['totals']['cross_project_completions']:>6}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
