#!/usr/bin/env python3
"""Post-hoc exploratory outlier sensitivity for the arrival/skew live run.

The complete run experienced intermittent provider stalls (model API p95 far
above the normal ~0.5 s). This script reports paired Mansio-baseline medians
after dropping paired cells where either protocol has model API latency p95
above a threshold. It is post-hoc/exploratory, not a predeclared primary
analysis, and raw artifacts remain untouched.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research.overlap_fairness.run_matrix import _pct

METRICS = (
    "jain_completions",
    "gini_completions",
    "wait_p95_ms",
    "wait_p99_ms",
    "starvation_gap_max_ms",
    "starvation_gap_mean_ms",
    "tasks_per_s",
    "cpu_ms",
    "tokens_total",
)


def compute_sensitivity(raw: dict[str, Any], threshold_ms: float) -> dict[str, Any]:
    cells: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}
    for trial in raw.get("trials", []):
        m = dict(trial["metrics"])
        waits = [
            float(t["wait_ms"])
            for t in trial.get("tasks", [])
            if t.get("wait_ms") is not None
        ]
        m["wait_p99_ms"] = _pct(waits, 99)
        key = (
            trial["arrival_mode"],
            trial["service_mode"],
            trial["overlap_ratio_requested"],
            trial["seed"],
        )
        cells.setdefault(key, {})[trial["protocol"]] = m
    kept: list[tuple[dict[str, Any], dict[str, Any]]] = []
    dropped: list[list[Any]] = []
    for key, cell in sorted(cells.items()):
        if "minimal_queue_app" not in cell or "mansio" not in cell:
            continue
        b = cell["minimal_queue_app"]
        m = cell["mansio"]
        if (
            float(b.get("model_api_latency_p95_ms") or 0.0) > threshold_ms
            or float(m.get("model_api_latency_p95_ms") or 0.0) > threshold_ms
        ):
            dropped.append(list(key))
        else:
            kept.append((b, m))
    out_metrics: dict[str, Any] = {}
    for metric in METRICS:
        deltas = [
            m[metric] - b[metric]
            for b, m in kept
            if b.get(metric) is not None and m.get(metric) is not None
        ]
        if metric in ("jain_completions", "tasks_per_s"):
            fm = sum(1 for v in deltas if v > 0)
            fb = sum(1 for v in deltas if v < 0)
        else:
            fm = sum(1 for v in deltas if v < 0)
            fb = sum(1 for v in deltas if v > 0)
        ties = sum(1 for v in deltas if v == 0)
        out_metrics[metric] = {
            "n": len(deltas),
            "median_delta": round(float(statistics.median(deltas)), 4) if deltas else None,
            "min_delta": round(min(deltas), 4) if deltas else None,
            "max_delta": round(max(deltas), 4) if deltas else None,
            "favors_mansio": fm,
            "favors_baseline": fb,
            "ties": ties,
        }
    return {
        "threshold_api_p95_ms": threshold_ms,
        "kept_pairs": len(kept),
        "dropped_pairs": len(dropped),
        "dropped_cell_keys": dropped,
        "metrics": out_metrics,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--buttercup",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/buttercup-arrival_skew.json"),
    )
    parser.add_argument(
        "--monolith",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/monolith-arrival_skew.json"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/outlier_sensitivity.json"),
    )
    parser.add_argument("--thresholds-ms", default="5000,10000,20000")
    args = parser.parse_args(argv)
    thresholds = [float(x) for x in args.thresholds_ms.split(",") if x.strip()]
    payload: dict[str, Any] = {
        "note": "post-hoc exploratory sensitivity; not predeclared primary analysis",
        "thresholds_ms": thresholds,
        "hosts": {},
    }
    for host, path in (("buttercup", args.buttercup), ("monolith", args.monolith)):
        raw = json.loads(path.read_text(encoding="utf-8"))
        payload["hosts"][host] = {
            "raw_file": path.name,
            "sensitivity": {
                f"{t:g}": compute_sensitivity(raw, t) for t in thresholds
            },
        }
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
