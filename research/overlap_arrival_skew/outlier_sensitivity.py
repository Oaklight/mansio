#!/usr/bin/env python3
"""Post-hoc exploratory outlier sensitivity for the arrival/skew live run.

The complete run experienced intermittent provider stalls (model API p95 far
above the normal ~0.5 s). This script reports paired Mansio-baseline medians
and predeclared factor-interaction contrasts after dropping paired cells where
either protocol has model API latency p95 above a threshold. It is post-hoc/
exploratory, not a predeclared primary analysis; raw artifacts are untouched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from research.model_overlap.analyze import _bootstrap_median_ci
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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _contrast_summary(
    values: list[float], *, metric: str, rng_seed: int, boot_samples: int
) -> dict[str, Any]:
    if not values:
        return {
            "n": 0,
            "median": None,
            "bootstrap_95_ci_median": {"samples": boot_samples, "low": None, "high": None},
            "favors_mansio": 0,
            "favors_baseline": 0,
            "ties": 0,
        }
    if metric in ("jain_completions", "tasks_per_s"):
        fm = sum(1 for v in values if v > 0)
        fb = sum(1 for v in values if v < 0)
    else:
        fm = sum(1 for v in values if v < 0)
        fb = sum(1 for v in values if v > 0)
    ties = sum(1 for v in values if v == 0)
    return {
        "n": len(values),
        "median": round(float(statistics.median(values)), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
        "bootstrap_95_ci_median": _bootstrap_median_ci(
            values, rng_seed=rng_seed, samples=boot_samples
        ),
        "favors_mansio": fm,
        "favors_baseline": fb,
        "ties": ties,
    }


def compute_sensitivity(
    raw: dict[str, Any],
    threshold_ms: float,
    *,
    boot_samples: int = 5000,
    rng_seed: int = 20261221,
) -> dict[str, Any]:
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
    kept: dict[tuple[Any, ...], tuple[dict[str, Any], dict[str, Any]]] = {}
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
            kept[key] = (b, m)
    out_metrics: dict[str, Any] = {}
    for metric in METRICS:
        deltas = [
            m[metric] - b[metric]
            for b, m in kept.values()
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

    cfg = raw.get("config", {})
    arrivals = list(cfg.get("arrival_modes", []))
    services = list(cfg.get("service_modes", []))
    ratios = [float(r) for r in cfg.get("overlap_ratios", [])]
    seeds = [int(s) for s in cfg.get("seeds", [])]
    deltas_by_key = {
        key: {metric: m[metric] - b[metric] for metric in METRICS}
        for key, (b, m) in kept.items()
    }
    interactions: dict[str, Any] = {}

    def add_contrast(
        name: str,
        groups: list[tuple[tuple[Any, ...], tuple[Any, ...]]],
    ) -> None:
        out: dict[str, Any] = {}
        for idx, metric in enumerate(METRICS):
            values: list[float] = []
            for active_key, control_key in groups:
                if active_key in deltas_by_key and control_key in deltas_by_key:
                    av = deltas_by_key[active_key].get(metric)
                    cv = deltas_by_key[control_key].get(metric)
                    if av is not None and cv is not None:
                        values.append(av - cv)
            out[metric] = _contrast_summary(
                values,
                metric=metric,
                rng_seed=rng_seed + 500 + idx + len(name),
                boot_samples=boot_samples,
            )
        interactions[name] = {
            "n_contrast_pairs": len(groups),
            "metrics": out,
        }

    add_contrast(
        "skewed_minus_uniform",
        [
            ((a, "skewed", r, sd), (a, "uniform", r, sd))
            for a in arrivals
            for r in ratios
            for sd in seeds
        ],
    )
    add_contrast(
        "staggered_minus_burst",
        [
            (("staggered", s, r, sd), ("burst", s, r, sd))
            for s in services
            for r in ratios
            for sd in seeds
        ],
    )
    add_contrast(
        "overlap1_minus_025",
        [
            ((a, s, 1.0, sd), (a, s, 0.25, sd))
            for a in arrivals
            for s in services
            for sd in seeds
        ],
    )
    return {
        "threshold_api_p95_ms": threshold_ms,
        "kept_pairs": len(kept),
        "dropped_pairs": len(dropped),
        "dropped_cell_keys": dropped,
        "metrics": out_metrics,
        "interaction_contrasts": interactions,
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
        "script_path": "research/overlap_arrival_skew/outlier_sensitivity.py",
        "script_sha256": _sha256_file(Path(__file__)),
        "thresholds_ms": thresholds,
        "inputs": {},
        "hosts": {},
    }
    for host, path in (("buttercup", args.buttercup), ("monolith", args.monolith)):
        raw = json.loads(path.read_text(encoding="utf-8"))
        payload["inputs"][host] = {
            "raw_file": path.name,
            "raw_sha256": _sha256_file(path),
        }
        payload["hosts"][host] = {
            "raw_file": path.name,
            "raw_sha256": _sha256_file(path),
            "sensitivity": {
                f"{t:g}": compute_sensitivity(raw, t) for t in thresholds
            },
        }
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
