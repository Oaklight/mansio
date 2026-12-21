#!/usr/bin/env python3
"""Derive summary tables and consistency checks from committed collab results.

Usage: analyze_collab.py --results-dir research/collab/results [--out summary.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workload as wl  # noqa: E402

SUITES = ("core", "models", "fault521", "crash", "stale")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_suites(results_dir: Path) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    suites: dict[str, dict[str, Any]] = {}
    hashes: dict[str, str] = {}
    for suite in SUITES:
        path = results_dir / f"{suite}.json"
        if not path.is_file():
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        suites[suite] = data
        hashes[path.name] = sha256_file(path)
    return suites, hashes


def _attempt_counts(trials: list[dict[str, Any]]) -> dict[str, Any]:
    status_counts: dict[str, int] = {}
    error_counts: dict[str, int] = {}
    for trial in trials:
        for call in trial.get("call_records", []):
            for attempt in call.get("attempts", []):
                if attempt.get("synthetic_fault"):
                    key = "synthetic_521"
                else:
                    key = str(attempt.get("http_status")) if attempt.get("http_status") is not None else "network_error"
                    if attempt.get("error_type"):
                        ekey = str(attempt["error_type"])
                        error_counts[ekey] = error_counts.get(ekey, 0) + 1
                status_counts[key] = status_counts.get(key, 0) + 1
    return {
        "http_status_counts": dict(sorted(status_counts.items())),
        "error_type_counts": dict(sorted(error_counts.items())),
        "http_429_attempts": int(status_counts.get("429", 0)),
        "truncated_response_attempts": int(error_counts.get("TruncatedResponse", 0)),
        "empty_content_attempts": int(error_counts.get("EmptyContent", 0)),
    }


def row_core(suite: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    groups = suite.get("aggregates", {}).get("groups", {})
    for label in sorted(groups):
        if not label.startswith("protocol=") or "|agents=" not in label:
            continue
        parts = dict(piece.split("=", 1) for piece in label.split("|"))
        g = groups[label]
        rows.append(
            {
                "protocol": parts["protocol"],
                "agents": int(parts["agents"]),
                "trials": g["trials"],
                "jobs_total": g["jobs_total"],
                "oracle_success": g["oracle_success_total"],
                "oracle_success_rate": g["oracle_success_rate_pooled"],
                "wall_ms_p50": g["wall_ms_stats"].get("p50"),
                "wall_ms_p95": g["wall_ms_stats"].get("p95"),
                "tokens_total": g["tokens_total"],
                "tokens_per_oracle_success": g["tokens_per_oracle_success_pooled"],
                "logical_calls": g["logical_calls"],
                "retries": g["retries"],
                "observed_http_521": g["observed_http_521"],
                "duplicate_stage_completions": g["duplicate_stage_completions"],
                "stale_completions": g["stale_completions"],
                "protocol_errors": g["protocol_errors"],
                "completion_gini_mean": g["completion_gini_mean"],
                "zero_completion_agent_total": g["zero_completion_agent_total"],
                "attempt_latency_ms_p50": g["attempt_latency_ms_stats"].get("p50"),
                "attempt_latency_ms_p95": g["attempt_latency_ms_stats"].get("p95"),
                "queue_wait_ms_p50": g["queue_wait_ms_stats"].get("p50"),
                "queue_wait_ms_p95": g["queue_wait_ms_stats"].get("p95"),
                "http_429_attempts": g.get("http_429_attempts", 0),
                "truncated_response_attempts": g.get("truncated_response_attempts", 0),
                "http_status_counts": g.get("http_status_counts", {}),
            }
        )
    rows.sort(key=lambda r: (r["protocol"], r["agents"]))
    return rows


def row_models(suite: dict[str, Any]) -> list[dict[str, Any]]:
    trials_by_config: dict[str, list[dict[str, Any]]] = {}
    for trial in suite.get("trials", []):
        trials_by_config.setdefault(trial["model_config_name"], []).append(trial)
    rows = []
    for name in sorted(trials_by_config):
        ts = trials_by_config[name]
        stage_models = ts[0]["stage_models"]
        jobs = sum(t["metrics"]["jobs"] for t in ts)
        success = sum(t["metrics"]["oracle_success"] for t in ts)
        tokens = sum(t["metrics"]["tokens_total"]["total_tokens"] for t in ts)
        walls = [t["metrics"]["wall_ms"] for t in ts]
        lat = [
            float(a["latency_ms"])
            for t in ts
            for c in t.get("call_records", [])
            for a in c.get("attempts", [])
            if not a.get("synthetic_fault") and a.get("latency_ms") is not None
        ]
        retries = sum(t["metrics"]["retries"] for t in ts)
        counts = _attempt_counts(ts)
        rows.append(
            {
                "config": name,
                "type": ts[0].get("model_config_type"),
                "stage_models": stage_models,
                "trials": len(ts),
                "jobs_total": jobs,
                "oracle_success": success,
                "oracle_success_rate": round(success / jobs, 6) if jobs else None,
                "wall_ms_p50": wl.ms_stats([float(w) for w in walls]).get("p50") if walls else None,
                "wall_ms_max": max(walls) if walls else None,
                "tokens_total": tokens,
                "tokens_per_oracle_success": round(tokens / success, 4) if success else None,
                "logical_calls": sum(t["metrics"]["logical_calls"] for t in ts),
                "retries": retries,
                "model_failures": sum(t["metrics"]["model_failures"] for t in ts),
                "attempt_p50_ms": sorted(lat)[len(lat) // 2] if lat else None,
                "attempt_p95_ms": sorted(lat)[max(0, int(0.95 * len(lat)) - 1)] if lat else None,
                "observed_http_521": sum(t["metrics"]["observed_http_521"] for t in ts),
                "http_429_attempts": counts["http_429_attempts"],
                "truncated_response_attempts": counts["truncated_response_attempts"],
                "http_status_counts": counts["http_status_counts"],
            }
        )
    return rows


def row_crash(suite: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    groups = suite.get("aggregates", {}).get("groups", {})
    trials_by_proto: dict[str, list[dict[str, Any]]] = {}
    for trial in suite.get("trials", []):
        trials_by_proto.setdefault(trial["protocol"], []).append(trial)
    for label in sorted(groups):
        if not label.startswith("protocol=") or "|crash=" in label:
            continue
        protocol = label.split("=", 1)[1]
        g = groups[label]
        rows.append(
            {
                "protocol": protocol,
                "trials": g["trials"],
                "jobs_total": g["jobs_total"],
                "completed_jobs": g["completed_jobs_total"],
                "oracle_success": g["oracle_success_total"],
                "crash_observed_trials": g["crash_observed_trials"],
                "stale_completions": g["stale_completions"],
                "duplicate_stage_completions": g["duplicate_stage_completions"],
                "recovery_wall_ms_p50": g["recovery_wall_ms_stats"].get("p50"),
                "recovery_wall_ms_max": g["recovery_wall_ms_stats"].get("max"),
                "tokens_total": g["tokens_total"],
                "protocol_errors": g["protocol_errors"],
                "http_429_attempts": _attempt_counts(trials_by_proto.get(protocol, []))["http_429_attempts"],
                "wasted_calls_before_crash": sum(
                    int(t["metrics"].get("wasted_model_calls_before_crash") or 0)
                    for t in trials_by_proto.get(protocol, [])
                ),
            }
        )
    return rows


def row_fault521(suite: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    groups = suite.get("aggregates", {}).get("groups", {})
    for label in sorted(groups):
        protocol = label.split("=", 1)[1]
        g = groups[label]
        rows.append(
            {
                "protocol": protocol,
                "trials": g["trials"],
                "oracle_success": g["oracle_success_total"],
                "jobs_total": g["jobs_total"],
                "synthetic_521_attempts": g["synthetic_521_attempts"],
                "observed_http_521": g["observed_http_521"],
                "retries": g["retries"],
                "tokens_total": g["tokens_total"],
                "protocol_errors": g["protocol_errors"],
            }
        )
    return rows


def row_stale(suite: dict[str, Any]) -> list[dict[str, Any]]:
    by: dict[str, dict[str, int]] = {}
    for trial in suite.get("trials", []):
        proto = trial["protocol"]
        b = by.setdefault(
            proto,
            {
                "trials": 0,
                "takeover": 0,
                "stale_rejected": 0,
                "side_effect_prevented": 0,
                "second_ok": 0,
                "next_input_correct": 0,
                "naive_accepted": 0,
            },
        )
        b["trials"] += 1
        b["takeover"] += 1 if trial.get("takeover_observed") else 0
        b["stale_rejected"] += 1 if trial.get("stale_completion_rejected") is True else 0
        b["side_effect_prevented"] += 1 if trial.get("stale_side_effect_prevented") is True else 0
        b["second_ok"] += 1 if trial.get("second_complete_ok") else 0
        b["next_input_correct"] += 1 if trial.get("next_stage_input_correct") is True else 0
        b["naive_accepted"] += 1 if trial.get("naive_accepted_stale_completion") is True else 0
    return [{"protocol": p, **values} for p, values in sorted(by.items())]


def dependency_checks(suite: dict[str, Any]) -> dict[str, Any]:
    total = 0
    incomplete = 0
    inconsistent_completed = 0
    for trial in suite.get("trials", []):
        for job in trial.get("jobs_detail", []):
            total += 1
            if not job.get("completed", False):
                incomplete += 1
            elif not job.get("all_dependencies_consistent", False):
                inconsistent_completed += 1
    return {
        "job_replicates_checked": total,
        "incomplete_jobs": incomplete,
        "inconsistent_completed_dependency_chains": inconsistent_completed,
    }


def recompute_oracle(suite: dict[str, Any]) -> dict[str, Any]:
    """Independently rebuild each trial's job chain and compare finals."""
    checked = 0
    mismatches = 0
    details: list[str] = []
    for trial in suite.get("trials", []):
        seed = trial.get("seed")
        if seed is None:
            continue
        jobs = trial.get("jobs_detail", [])
        if not jobs:
            continue
        expected_jobs = {j["job_id"]: j for j in wl.build_jobs(len(jobs), seed)}
        for job in jobs:
            jid = job.get("job_id")
            exp = expected_jobs.get(jid)
            if exp is None:
                mismatches += 1
                details.append(f"{trial.get('trial_id')}:{jid}:missing_expected")
                continue
            checked += 1
            recomputed_ok = (
                job.get("actual_final") is not None
                and wl.parse_int_answer(job.get("actual_final")) == int(exp["expected_final"])
            )
            if bool(job.get("oracle_ok")) != recomputed_ok or job.get("expected_final") != exp["expected_final"]:
                mismatches += 1
                details.append(f"{trial.get('trial_id')}:{jid}:recorded={job.get('oracle_ok')} recomputed={recomputed_ok}")
    return {"oracle_recompute_checked": checked, "oracle_recompute_mismatches": mismatches, "details": details[:20]}


def build_summary(results_dir: Path) -> dict[str, Any]:
    suites, hashes = load_suites(results_dir)
    summary: dict[str, Any] = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "generated_from_sha256": hashes,
        "suites_present": sorted(suites),
        "tables": {},
        "checks": {},
    }
    if "core" in suites:
        summary["tables"]["core"] = row_core(suites["core"])
        summary["checks"]["core"] = {
            **dependency_checks(suites["core"]),
            **recompute_oracle(suites["core"]),
            "trials": len(suites["core"].get("trials", [])),
            "oracle_success_total": sum(t["metrics"]["oracle_success"] for t in suites["core"]["trials"]),
            "jobs_total": sum(t["metrics"]["jobs"] for t in suites["core"]["trials"]),
            "duplicate_stage_completions_total": sum(
                t["metrics"]["duplicate_stage_completions"] for t in suites["core"]["trials"]
            ),
            "stale_completions_total": sum(
                t["metrics"]["stale_completions"] for t in suites["core"]["trials"]
            ),
            "observed_http_521_total": sum(
                t["metrics"]["observed_http_521"] for t in suites["core"]["trials"]
            ),
        }
    if "models" in suites:
        summary["tables"]["models"] = row_models(suites["models"])
        summary["checks"]["models"] = {
            **dependency_checks(suites["models"]),
            **recompute_oracle(suites["models"]),
            "trials": len(suites["models"].get("trials", [])),
            "oracle_success_total": sum(t["metrics"]["oracle_success"] for t in suites["models"]["trials"]),
            "jobs_total": sum(t["metrics"]["jobs"] for t in suites["models"]["trials"]),
            "duplicate_stage_completions_total": sum(
                t["metrics"]["duplicate_stage_completions"] for t in suites["models"]["trials"]
            ),
        }
    if "fault521" in suites:
        summary["tables"]["fault521"] = row_fault521(suites["fault521"])
        summary["checks"]["fault521"] = {
            **recompute_oracle(suites["fault521"]),
            "trials": len(suites["fault521"].get("trials", [])),
            "synthetic_521_attempts_total": sum(
                t["metrics"]["synthetic_521_attempts"] for t in suites["fault521"]["trials"]
            ),
            "oracle_success_total": sum(
                t["metrics"]["oracle_success"] for t in suites["fault521"]["trials"]
            ),
            "jobs_total": sum(t["metrics"]["jobs"] for t in suites["fault521"]["trials"]),
        }
    if "crash" in suites:
        summary["tables"]["crash"] = row_crash(suites["crash"])
        summary["checks"]["crash"] = {
            **recompute_oracle(suites["crash"]),
            "trials": len(suites["crash"].get("trials", [])),
            "crash_observed_trials": sum(
                1 for t in suites["crash"]["trials"] if t["metrics"].get("crash_observed")
            ),
            "oracle_success_total": sum(t["metrics"]["oracle_success"] for t in suites["crash"]["trials"]),
            "jobs_total": sum(t["metrics"]["jobs"] for t in suites["crash"]["trials"]),
            "duplicate_stage_completions_total": sum(
                t["metrics"]["duplicate_stage_completions"] for t in suites["crash"]["trials"]
            ),
        }
    if "stale" in suites:
        summary["tables"]["stale"] = row_stale(suites["stale"])
        summary["checks"]["stale"] = dict(suites["stale"].get("aggregates", {}).get("stale_summary", {}))

    totals = {"logical_calls": 0, "tokens_total": 0, "observed_http_521": 0, "synthetic_521": 0, "cost_status": "unavailable"}
    for suite_name, suite in suites.items():
        all_trials = suite.get("trials", [])
        counts = _attempt_counts(all_trials)
        totals.setdefault("http_status_counts", {})
        for k, v in counts["http_status_counts"].items():
            totals["http_status_counts"][k] = totals["http_status_counts"].get(k, 0) + v
        totals["http_429_attempts"] = totals.get("http_429_attempts", 0) + counts["http_429_attempts"]
        totals["truncated_response_attempts"] = totals.get("truncated_response_attempts", 0) + counts["truncated_response_attempts"]
        totals["empty_content_attempts"] = totals.get("empty_content_attempts", 0) + counts["empty_content_attempts"]
        for trial in all_trials:
            m = trial.get("metrics")
            if not isinstance(m, dict):
                continue
            totals["logical_calls"] += int(m.get("logical_calls", 0))
            totals["tokens_total"] += int(m.get("tokens_total", {}).get("total_tokens", 0))
            totals["observed_http_521"] += int(m.get("observed_http_521", 0))
            totals["synthetic_521"] += int(m.get("synthetic_521_attempts", 0))
    summary["global_totals"] = totals
    return summary


def print_markdown(summary: dict[str, Any]) -> None:
    for name, rows in summary.get("tables", {}).items():
        print(f"\n## {name}\n")
        if not rows:
            print("(no rows)")
            continue
        cols = list(rows[0].keys())
        print("| " + " | ".join(cols) + " |")
        print("|" + "|".join("---" for _ in cols) + "|")
        for row in rows:
            print("| " + " | ".join(str(row.get(c)) for c in cols) + " |")
    print("\n## checks\n")
    print(json.dumps(summary.get("checks", {}), indent=2, sort_keys=True))
    print("\n## global_totals\n")
    print(json.dumps(summary.get("global_totals", {}), indent=2, sort_keys=True))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results-dir", default=str(Path(__file__).resolve().parent / "results"))
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    results_dir = Path(args.results_dir)
    summary = build_summary(results_dir)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        tmp.replace(out)
    print_markdown(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
