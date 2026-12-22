#!/usr/bin/env python3
"""Deterministic analysis for the RQ2 matched baseline experiment."""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research.rq2_matched_baseline.workload import supplement_bursty_arrivals  # noqa: E402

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


def _pct(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((percentile / 100.0) * len(ordered) + 0.999999))
    return round(ordered[min(rank, len(ordered)) - 1], 4)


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


def _merge_intervals(intervals: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if end < start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _median_value(values: Sequence[float | None]) -> float | None:
    present = [float(v) for v in values if v is not None]
    return _median(present)


def derive_ready_work_metrics(trial: dict[str, Any]) -> dict[str, Any]:
    """Separate arrival/no-ready-work gaps from queue starvation.

    Arrival-aware ready time is reconstructed from raw task fields:
    roots in `supplement_bursty` are ready at their deterministic producer
    offset; non-root tasks are ready when all predecessor completions return;
    other profiles have all tasks ready at t=0.
    """
    tasks = {t["id"]: t for t in trial.get("tasks", [])}
    profile = trial["profile"]
    arrivals = (
        supplement_bursty_arrivals(trial["seed"], profile)
        if profile == "supplement_bursty"
        else {}
    )
    ready_by_task: dict[str, float] = {}
    for task_id, task in tasks.items():
        if not task.get("verified"):
            continue
        if task.get("deps"):
            deps = [tasks[d] for d in task["deps"] if d in tasks]
            if len(deps) != len(task["deps"]):
                continue
            if any(d.get("done_rel_ms") is None for d in deps):
                continue
            ready_by_task[task_id] = max(float(d["done_rel_ms"]) for d in deps)
        else:
            ready_by_task[task_id] = float(arrivals.get(task_id, 0.0))
    intervals: dict[str, list[tuple[float, float]]] = defaultdict(list)
    waits: list[float] = []
    waits_by_project: dict[str, list[float]] = defaultdict(list)
    for task_id, ready_at in ready_by_task.items():
        task = tasks[task_id]
        done_rel = task.get("done_rel_ms")
        claimed_rel = task.get("claimed_rel_ms")
        if done_rel is None:
            continue
        intervals[task["project"]].append((ready_at, float(done_rel)))
        if claimed_rel is not None:
            wait_ms = max(0.0, float(claimed_rel) - ready_at)
            waits.append(wait_ms)
            waits_by_project[task["project"]].append(wait_ms)
    ready_work_gap: dict[str, float] = {}
    backlog_episode: dict[str, float] = {}
    conditional_starvation: dict[str, float] = {}
    for project, spans in intervals.items():
        merged = _merge_intervals(spans)
        gaps: list[float] = []
        previous_end: float | None = None
        for start, end in merged:
            if previous_end is not None and start > previous_end:
                gaps.append(start - previous_end)
            previous_end = end if previous_end is None else max(previous_end, end)
        ready_work_gap[project] = round(max(gaps), 4) if gaps else 0.0
        backlog_episode[project] = round(max((end - start for start, end in merged), default=0.0), 4)
        episode_gaps: list[float] = []
        for start, end in merged:
            completions = sorted(
                float(task["done_rel_ms"])
                for task in tasks.values()
                if task.get("project") == project
                and task.get("verified")
                and task.get("done_rel_ms") is not None
                and start <= float(task["done_rel_ms"]) <= end
            )
            if not completions:
                continue
            gaps = [completions[0] - start]
            gaps.extend(b - a for a, b in zip(completions, completions[1:]))
            episode_gaps.append(max(gaps))
        # Agentabi exact definition: first-completion minus component start
        # and consecutive completion differences only; do not append the
        # trailing tail to the component end.
        conditional_starvation[project] = round(max(episode_gaps), 4) if episode_gaps else 0.0
    last_completion = max(
        (
            float(t["done_rel_ms"])
            for t in tasks.values()
            if t.get("verified") and t.get("done_rel_ms") is not None
        ),
        default=0.0,
    )
    verified = sum(1 for t in tasks.values() if t.get("verified"))
    task_readiness = []
    for task_id in sorted(ready_by_task):
        task = tasks[task_id]
        ready_at = ready_by_task[task_id]
        claimed_rel = task.get("claimed_rel_ms")
        task_readiness.append(
            {
                "task_id": task_id,
                "project": task["project"],
                "arrival_offset_ms": float(arrivals.get(task_id, 0.0)),
                "ready_rel_ms": round(ready_at, 4),
                "adjusted_wait_ms": None
                if claimed_rel is None
                else round(max(0.0, float(claimed_rel) - ready_at), 4),
            }
        )
    offered_counts: dict[str, int] = {}
    offered_work: dict[str, float] = {}
    for task in tasks.values():
        offered_counts[task["project"]] = offered_counts.get(task["project"], 0) + 1
        offered_work[task["project"]] = offered_work.get(task["project"], 0.0) + float(
            task.get("work_ms", 0.0)
        )
    return {
        "ready_work_gap_max_ms": max(ready_work_gap.values(), default=0.0),
        "backlog_episode_max_ms": max(backlog_episode.values(), default=0.0),
        "conditional_starvation_max_ms": max(conditional_starvation.values(), default=0.0),
        "ready_work_gap_by_project_ms": ready_work_gap,
        "backlog_episode_by_project_ms": backlog_episode,
        "conditional_starvation_by_project_ms": conditional_starvation,
        "task_readiness": task_readiness,
        "offered_tasks_per_project": offered_counts,
        "offered_work_ms_per_project": offered_work,
        "wait_p50_ms": _pct(waits, 50),
        "wait_p95_ms": _pct(waits, 95),
        "wait_max_ms": round(max(waits), 4) if waits else None,
        "wait_by_project_ms": {
            project: {
                "p50": _pct(values, 50),
                "p95": _pct(values, 95),
                "max": round(max(values), 4),
            }
            for project, values in sorted(waits_by_project.items())
        },
        "completion_window_ms": round(last_completion, 4),
        "active_tasks_per_s": round(verified / (last_completion / 1000.0), 4)
        if last_completion > 0
        else None,
    }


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


def _derived_summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Per-profile/protocol medians for separately labeled derived metrics."""
    out: dict[str, Any] = {}
    for profile in sorted({r["profile"] for r in rows}):
        out[profile] = {}
        for protocol in sorted({r["protocol"] for r in rows}):
            selected = [r for r in rows if r["profile"] == profile and r["protocol"] == protocol]
            if not selected:
                continue
            out[profile][protocol] = {
                "trials": len(selected),
                "medians": {
                    name: _median([r[name] for r in selected if r[name] is not None])
                    for name in (
                        "conditional_starvation_max_ms",
                        "ready_work_gap_max_ms",
                        "backlog_episode_max_ms",
                        "corrected_wait_p95_ms",
                        "active_tasks_per_s",
                    )
                },
                "per_project_conditional_starvation_max_ms": {
                    project: _median(
                        [
                            r["derived"]["conditional_starvation_by_project_ms"].get(project)
                            for r in selected
                            if r["derived"]["conditional_starvation_by_project_ms"].get(project) is not None
                        ]
                    )
                    for project in sorted(
                        {
                            project
                            for r in selected
                            for project in r["derived"]["conditional_starvation_by_project_ms"]
                        }
                    )
                },
            }
    return out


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


def _metadata_audit(raw: dict[str, Any]) -> dict[str, Any]:
    offered_by_profile: dict[str, Any] = {}
    for trial in raw["trials"]:
        profile = trial["profile"]
        if profile in offered_by_profile:
            continue
        offered = derive_ready_work_metrics(trial)
        offered_by_profile[profile] = {
            "offered_tasks_per_project": offered["offered_tasks_per_project"],
            "offered_work_ms_per_project": offered["offered_work_ms_per_project"],
        }
    raw_equal_capacity = raw.get("config", {}).get("equal_capacity", {})
    return {
        "raw_config_tasks_per_project": raw_equal_capacity.get("tasks_per_project"),
        "derived_from_raw_tasks": offered_by_profile,
        "note": (
            "Raw config equal_capacity.tasks_per_project is a stale/incorrect metadata "
            "field for supplement_unbalanced (recorded 48/profile; actual offered "
            "counts are 24/12/12). Analysis uses offered counts derived from raw "
            "task rows; raw is not modified."
        ),
    }


def analyze_host(raw: dict[str, Any], raw_path: Path) -> dict[str, Any]:
    trials = raw["trials"]
    rows = [_trial_row(t) for t in trials]
    for trial, row in zip(trials, rows):
        derived = derive_ready_work_metrics(trial)
        row["derived"] = derived
        row["corrected_wait_p95_ms"] = derived["wait_p95_ms"]
        row["conditional_starvation_max_ms"] = derived["conditional_starvation_max_ms"]
        row["ready_work_gap_max_ms"] = derived["ready_work_gap_max_ms"]
        row["backlog_episode_max_ms"] = derived["backlog_episode_max_ms"]
        row["completion_window_ms"] = derived["completion_window_ms"]
        row["active_tasks_per_s"] = derived["active_tasks_per_s"]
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
        "definition": "Every compliant trial: each project receives the offered per-profile task count, zero_work_agents=0, max per-project starvation gap <= 10 x max stage work (100 ms uniform/120 ms stage_skew/100 ms supplement profiles). Original raw metric includes no-ready-work inter-wave gaps; original verdict retained.",
        "thresholds_ms": STARVATION_THRESHOLD_MS,
        "failures": h2_failures,
        "verdict": "supported" if not h2_failures else "falsified",
    }
    h2_conditional_failures: list[dict[str, Any]] = []
    for r in rows:
        if r["protocol"] not in COMPLIANT:
            continue
        threshold = STARVATION_THRESHOLD_MS.get(r["profile"], 100.0)
        gap = float(r["conditional_starvation_max_ms"])
        if gap > threshold:
            h2_conditional_failures.append(
                {
                    "trial": f"{r['protocol']}/{r['profile']}/{r['seed']}",
                    "conditional_starvation_max_ms": gap,
                    "threshold_ms": threshold,
                }
            )
    h2_conditional = {
        "definition": "Derived (ready-work conditional) starvation: union of per-task [arrival/dependency-ready, verified completion) intervals; maximum completion-free interval while at least one task is ready/unfinished. No-ready-work arrival gaps and no-ready periods are excluded; raw is unchanged. Original H2 verdict retained separately.",
        "failures": h2_conditional_failures,
        "verdict": "supported" if not h2_conditional_failures else "falsified",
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
            "conditional_starvation_max_ms": r["conditional_starvation_max_ms"],
            "ready_work_gap_max_ms": r["ready_work_gap_max_ms"],
            "backlog_episode_max_ms": r["backlog_episode_max_ms"],
            "corrected_wait_p95_ms": r["corrected_wait_p95_ms"],
            "active_tasks_per_s": r["active_tasks_per_s"],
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
    paired_corrected_metrics = (
        "conditional_starvation_max_ms",
        "ready_work_gap_max_ms",
        "backlog_episode_max_ms",
        "corrected_wait_p95_ms",
        "active_tasks_per_s",
    )
    paired_minimal = _paired_deltas(by_key, "minimal_project", paired_metrics)
    paired_fair = _paired_deltas(by_key, "fair_sqlite", paired_metrics)
    paired_corrected = _paired_deltas(by_key, "minimal_project", paired_corrected_metrics)
    h3_min = paired_minimal["metrics"]
    h3_supported = (
        (h3_min["max_project_starvation_gap_ms"]["median_delta"] or 0) < 0
        and (h3_min["wait_p95_ms"]["median_delta"] or 0) < 0
        and (h3_min["tasks_per_s"]["median_delta"] or 0) >= 0
    )
    h3 = {
        "definition": "Mansio improves per-project starvation max and wait p95 without lower throughput vs minimal_project: median paired delta starvation<0, wait_p95<0, throughput>=0 on this host. Original wall-clock tasks_per_s verdict retained.",
        "paired_vs_minimal_project": h3_min,
        "verdict": "supported" if h3_supported else "falsified",
    }
    corrected_min = paired_corrected["metrics"]
    h3_corrected_supported = (
        (corrected_min["conditional_starvation_max_ms"]["median_delta"] or 0) < 0
        and (corrected_min["corrected_wait_p95_ms"]["median_delta"] or 0) < 0
        and (corrected_min["active_tasks_per_s"]["median_delta"] or 0) >= 0
    )
    h3_corrected = {
        "definition": "Supplementary derived H3 sensitivity: median paired delta of conditional starvation (ready-work only) <0, arrival-aware wait p95 <0, active-window throughput >=0 vs minimal_project on this host. Original H3 verdict retained.",
        "paired_vs_minimal_project": corrected_min,
        "verdict": "supported" if h3_corrected_supported else "falsified",
    }
    return {
        "raw_path": str(raw_path),
        "raw_sha256": _sha256_file(raw_path),
        "host": raw["host"],
        "provenance": raw["provenance"],
        "config": raw["config"],
        "metadata_audit": _metadata_audit(raw),
        "seeds": raw["seeds"],
        "profiles": raw["profiles"],
        "membership_graph_by_seed": raw.get("membership_graph_by_seed"),
        "aggregate": _aggregate(trials),
        "derived_ready_work": _derived_summary(rows),
        "hypotheses": {
            "H1": h1,
            "H2": h2,
            "H2_ready_work_conditional": h2_conditional,
            "H3": h3,
            "H3_ready_work_conditional": h3_corrected,
        },
        "paired_vs_minimal_project": paired_minimal,
        "paired_vs_fair_sqlite": paired_fair,
        "paired_ready_work_vs_minimal_project": paired_corrected,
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
    h3_cond_supported = all(
        data["hypotheses"]["H3_ready_work_conditional"]["verdict"] == "supported"
        for data in per_host.values()
    )
    h3_cond_all = {
        "definition": "H3_ready_work_conditional supported only if supported on every analyzed host.",
        "per_host": {
            name: data["hypotheses"]["H3_ready_work_conditional"]["verdict"]
            for name, data in per_host.items()
        },
        "verdict": "supported" if per_host and h3_cond_supported else "falsified",
    }
    summary = {
        "schema_version": 1,
        "preregistration_commit": preregistration_commit,
        "analysis_script_sha256": _sha256_file(Path(__file__)),
        "hosts": per_host,
        "H3_across_hosts": h3_all,
        "H3_ready_work_conditional_across_hosts": h3_cond_all,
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
