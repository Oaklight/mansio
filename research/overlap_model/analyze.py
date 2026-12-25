#!/usr/bin/env python3
"""Analysis for the frozen N2 matched-control and guard-probe artifacts.

Missing formal probes produce ``not_run`` verdicts.  Existing fairness/H3
negative results are referenced and preserved, never recomputed or hidden.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

ARMS = ("enforced", "static", "process_local", "skewed", "minimal_project", "minimal_global", "disjoint_pool")
MEMBERSHIP_ARMS = ("enforced", "process_local", "skewed", "disjoint_pool")
CLEAN_ARMS = ("enforced", "process_local", "skewed", "minimal_project", "disjoint_pool")
METRICS = (
    "tasks_verified", "wall_ms", "cpu_ms", "tasks_per_s", "wait_p50_ms", "wait_p95_ms",
    "max_project_starvation_gap_ms", "jain_completions", "gini_completions",
    "isolation_violations_total", "correctness_violations_total", "cross_project_claims",
    "requested_project_mismatches", "dead_letters", "redelivered_tasks",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _median(values: Sequence[Any]) -> float | int | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    value = statistics.median(present)
    return round(float(value), 4) if isinstance(value, float) else value


def _row(trial: dict[str, Any]) -> dict[str, Any]:
    metrics = trial["metrics"]
    return {
        "arm": trial.get("arm", trial.get("protocol")),
        "seed": trial["seed"],
        "profile": trial["profile"],
        **{name: metrics.get(name) for name in METRICS},
        "all_tasks_acked": metrics.get("all_tasks_acked", False),
        "timed_out": metrics.get("timed_out", True),
        "per_project": metrics.get("per_project", {}),
    }


def _clean(row: dict[str, Any]) -> bool:
    return (
        row["tasks_verified"] == row.get("tasks_total", 48)
        and row["isolation_violations_total"] == 0
        and row["correctness_violations_total"] == 0
        and row["all_tasks_acked"]
        and not row["timed_out"]
    )


def _aggregate(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for arm in ARMS:
        selected = [row for row in rows if row["arm"] == arm]
        if not selected:
            continue
        result[arm] = {
            "trials": len(selected),
            "medians": {name: _median([row[name] for row in selected]) for name in METRICS},
            "clean_trials": sum(_clean(row) for row in selected),
            "isolation_violation_trials": sum(row["isolation_violations_total"] != 0 for row in selected),
            "timed_out_trials": sum(bool(row["timed_out"]) for row in selected),
        }
    return result


def _paired(rows: Sequence[dict[str, Any]], baseline: str = "minimal_project") -> dict[str, Any]:
    by_cell: dict[tuple[str, int], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        by_cell[(row["profile"], row["seed"])][row["arm"]] = row
    metrics = ("wait_p95_ms", "max_project_starvation_gap_ms", "tasks_per_s", "cpu_ms", "wall_ms")
    deltas: dict[str, list[float]] = {name: [] for name in metrics}
    pairs = 0
    for cell in sorted(by_cell):
        arms = by_cell[cell]
        if "enforced" not in arms or baseline not in arms:
            continue
        pairs += 1
        for name in metrics:
            left = arms["enforced"].get(name)
            right = arms[baseline].get(name)
            if left is not None and right is not None:
                deltas[name].append(round(float(left) - float(right), 4))
    return {
        "baseline": baseline,
        "n_pairs": pairs,
        "metrics": {
            name: {
                "median_delta": _median(values),
                "all_paired_deltas": values,
            }
            for name, values in deltas.items()
        },
    }


def _probe_verdicts(probes: dict[str, Any] | None, rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if not probes:
        return {
            "H_N2.1": {"verdict": "not_run", "reason": "membership probe artifact is required"},
            "H_N2.2": {"verdict": "not_run", "reason": "cross-process single-flight probes are required"},
            "H_N2.3": {"verdict": "not_run", "reason": "dependency/release-edge probe artifact is required"},
        }
    membership = probes.get("membership", {})
    local = probes.get("single_flight_process_local", {})
    durable = probes.get("single_flight_durable", {})
    dependency = probes.get("dependency", {})
    clean_liveness = all(_clean(row) for row in rows if row["arm"] in {"enforced", "skewed", "disjoint_pool"})
    h1 = {
        "verdict": "supported" if membership.get("passed") and not membership.get("nonmember_claim") else "falsified",
        "nonmember_claim": membership.get("nonmember_claim"),
        "durable_across_reopen": membership.get("durable_across_reopen"),
    }
    h2 = {
        "verdict": (
            "supported"
            if durable.get("concurrent_claims") == 0
            and local.get("concurrent_claims", 0) > 0
            and clean_liveness
            else "falsified"
        ),
        "durable_concurrent_claims": durable.get("concurrent_claims"),
        "process_local_concurrent_claims": local.get("concurrent_claims"),
        "compliant_liveness": clean_liveness,
    }
    h3 = {
        "verdict": "supported" if dependency.get("passed") else "falsified",
        "checks": dependency,
    }
    return {"H_N2.1": h1, "H_N2.2": h2, "H_N2.3": h3}


def analyze_host(
    raw: dict[str, Any], raw_path: Path, probes: dict[str, Any] | None = None
) -> dict[str, Any]:
    rows = [_row(trial) for trial in raw.get("trials", [])]
    # Preserve the total alongside the other metrics for the exact-once oracle.
    for row, trial in zip(rows, raw.get("trials", [])):
        row["tasks_total"] = trial["metrics"].get("tasks_total", 48)
    hypotheses = _probe_verdicts(probes, rows)
    clean_failures = [
        f"{row['arm']}/{row['profile']}/{row['seed']}"
        for row in rows if row["arm"] in CLEAN_ARMS and not _clean(row)
    ]
    control = [row for row in rows if row["arm"] == "minimal_global"]
    control_violations = [row for row in control if row["isolation_violations_total"] > 0]
    paired = _paired(rows)
    deltas = paired["metrics"]
    stable_advantage = bool(
        paired["n_pairs"]
        and deltas["wait_p95_ms"]["all_paired_deltas"]
        and all(value < 0 for value in deltas["wait_p95_ms"]["all_paired_deltas"])
        and all(value < 0 for value in deltas["max_project_starvation_gap_ms"]["all_paired_deltas"])
        and all(value > 0 for value in deltas["tasks_per_s"]["all_paired_deltas"])
    )
    if not rows:
        h4 = {"verdict": "not_run", "reason": "no matched trials"}
    else:
        h4 = {
            "verdict": (
                "supported"
                if not clean_failures and control and len(control_violations) == len(control)
                and not stable_advantage
                else "falsified"
            ),
            "clean_failures": clean_failures,
            "positive_control_violation_trials": len(control_violations),
            "positive_control_trials": len(control),
            "stable_fairness_advantage_observed": stable_advantage,
            "decision_rule": (
                "Compliant arms must be exact-once, isolated, acked, and non-timed-out; "
                "minimal_global must violate isolation; a stable enforced advantage requires "
                "wait_p95<0, starvation<0, and throughput>0 in every paired cell."
            ),
        }
    hypotheses["H_N2.4"] = h4
    formal = raw.get("execution_mode") == "formal" and bool(raw.get("a7_window"))
    if not formal:
        hypotheses = {
            key: {
                "verdict": "not_run",
                "reason": "offline development artifact; formal lambda10/A7 evidence is required",
                "offline_observation": value,
            }
            for key, value in hypotheses.items()
        }
    return {
        "raw_path": str(raw_path),
        "raw_paths": raw.get("_raw_paths", [str(raw_path)]),
        "raw_sha256": (
            {path: _sha256_file(Path(path)) for path in raw.get("_raw_paths", [str(raw_path)])}
            if raw.get("_raw_paths") else _sha256_file(raw_path)
        ),
        "host": raw.get("host", {}),
        "provenance": raw.get("provenance", {}),
        "execution_mode": raw.get("execution_mode"),
        "a7_window": raw.get("a7_window"),
        "seeds": raw.get("seeds", []),
        "profiles": raw.get("profiles", []),
        "arms": raw.get("arms", []),
        "aggregate": _aggregate(rows),
        "paired_enforced_vs_minimal_project": paired,
        "hypotheses": hypotheses,
        "historical_results_preserved": {
            "H3": "falsified",
            "source": "research/rq2_matched_baseline/README.md",
            "audit": "docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md",
            "note": "Existing negative fairness/CPU/tail results are not rewritten by N2 analysis.",
        },
    }


def _across_hosts(per_host: dict[str, Any], key: str) -> dict[str, Any]:
    verdicts = {
        host: data["hypotheses"].get(key, {}).get("verdict", "not_run")
        for host, data in per_host.items()
    }
    if not verdicts or "not_run" in verdicts.values():
        verdict = "not_run"
    else:
        verdict = "supported" if all(v == "supported" for v in verdicts.values()) else "falsified"
    return {"per_host": verdicts, "verdict": verdict}


def analyze(
    *, raw: Sequence[Path], out: Path, probes: Sequence[Path] = (),
    preregistration_commit: str | None = None, checksums: bool = False,
) -> dict[str, Any]:
    probe_payloads = [json.loads(path.read_text(encoding="utf-8")) for path in probes]
    grouped: dict[str, list[tuple[Path, dict[str, Any]]]] = defaultdict(list)
    for raw_path in raw:
        payload = json.loads(raw_path.read_text(encoding="utf-8"))
        host_name = str(payload.get("host", {}).get("hostname", raw_path.stem))
        grouped[host_name].append((raw_path, payload))
    for host_name, entries in grouped.items():
        windows = {
            (item.get("execution_mode"), item.get("a7_window")) for _, item in entries
        }
        if len(windows) != 1:
            raise ValueError(f"raw files for {host_name} mix execution modes or A7 windows")
    per_host: dict[str, Any] = {}
    for host_name, entries in grouped.items():
        first_path, first = entries[0]
        payload = dict(first)
        payload["trials"] = [trial for _, item in entries for trial in item.get("trials", [])]
        payload["_raw_paths"] = [str(path) for path, _ in entries]
        payload["seeds"] = sorted({seed for _, item in entries for seed in item.get("seeds", [])})
        payload["profiles"] = sorted({p for _, item in entries for p in item.get("profiles", [])})
        payload["arms"] = sorted({a for _, item in entries for a in item.get("arms", [])})
        selected = None
        for probe_path, probe in zip(probes, probe_payloads):
            probe_host = str(probe.get("host", {}).get("hostname", ""))
            same_formal_window = (
                payload.get("execution_mode") == "formal"
                and probe.get("execution_mode") == "formal"
                and payload.get("a7_window") == probe.get("a7_window")
            )
            if same_formal_window and (
                probe_host == host_name or (len(raw) == 1 and len(probes) == 1)
            ):
                selected = probe
                break
        per_host[host_name] = analyze_host(payload, first_path, selected)
    summary = {
        "schema_version": 1,
        "kind": "n2_overlap_analysis",
        "preregistration_commit": preregistration_commit,
        "analysis_script_sha256": _sha256_file(Path(__file__)),
        "hosts": per_host,
        "across_hosts": {
            key: _across_hosts(per_host, key)
            for key in ("H_N2.1", "H_N2.2", "H_N2.3", "H_N2.4")
        },
        "historical_results_preserved": {
            "H3": "falsified",
            "source": "research/rq2_matched_baseline/README.md",
        },
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if checksums:
        lines = [f"{_sha256_file(path)}  {path.name}" for path in [*raw, *probes]]
        lines.append(f"{_sha256_file(out)}  {out.name}")
        (out.parent / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", action="append", type=Path, required=True)
    parser.add_argument("--probe", action="append", type=Path, default=[])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--preregistration-commit", default=None)
    parser.add_argument("--checksums", action="store_true")
    args = parser.parse_args(argv)
    summary = analyze(
        raw=args.raw, probes=args.probe, out=args.out,
        preregistration_commit=args.preregistration_commit, checksums=args.checksums,
    )
    print(json.dumps({"hosts": list(summary["hosts"]), "verdicts": summary["across_hosts"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
