#!/usr/bin/env python3
"""Derive per-arm metrics from the committed multi-model result JSON files."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

FILES = [
    "multimodel-worker-only.json",
    "multimodel-team4.json",
    "multimodel-ablation.json",
    "multimodel-scale.json",
]


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((p / 100.0) * len(ordered) + 0.999999))
    return round(ordered[min(rank, len(ordered)) - 1], 3)


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "min": None, "p50": None, "p95": None, "max": None, "mean": None}
    return {
        "count": len(values),
        "min": round(min(values), 3),
        "p50": _pct(values, 50),
        "p95": _pct(values, 95),
        "max": round(max(values), 3),
        "mean": round(sum(values) / len(values), 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--results-dir", default=str(Path(__file__).resolve().parent / "results")
    )
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    res_dir = Path(args.results_dir)
    out = Path(args.out) if args.out else res_dir / "multimodel-summary.json"
    summary: dict = {
        "experiment": "multimodel_coordination_summary",
        "generator": {
            "file": "summarize_results.py",
            "sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        },
        "files": {},
        "arms": {},
        "grand_totals": {},
    }
    script_hashes = set()
    grand = {
        "arms": 0,
        "calls": 0,
        "successful_calls": 0,
        "failed_calls": 0,
        "retries": 0,
        "timeouts": 0,
        "empty_responses": 0,
        "truncated_responses": 0,
        "total_tokens": 0,
        "tasks": 0,
        "completed_tasks": 0,
        "verified_tasks": 0,
        "direct_probe_calls": 0,
        "direct_probe_failed_calls": 0,
        "direct_probe_total_tokens": 0,
    }
    matrix_calls_total = 0
    for name in FILES:
        path = res_dir / name
        data = json.loads(path.read_text(encoding="utf-8"))
        script_hashes.add(data["script_sha256"])
        calls_by_arm: dict[str, int] = {}
        for call in data["calls"]:
            calls_by_arm[call["arm"]] = calls_by_arm.get(call["arm"], 0) + 1
        if int(data["totals"].get("calls", 0)) != sum(calls_by_arm.values()):
            raise SystemExit(
                f"{name}: totals.calls={data['totals'].get('calls')} != matrix calls={sum(calls_by_arm.values())}"
            )
        for arm in data["arms"]:
            expected = calls_by_arm.get(arm["arm"], 0)
            if int(arm["aggregate"].get("calls", 0)) != expected:
                raise SystemExit(
                    f"{name} arm {arm['arm']}: aggregate.calls={arm['aggregate'].get('calls')} != recorded calls={expected}"
                )
        matrix_calls_total += sum(calls_by_arm.values())
        key = name.removeprefix("multimodel-").removesuffix(".json")
        summary["files"][key] = {
            "path": name,
            "script_sha256": data["script_sha256"],
            "repo_commit": data.get("repo_commit"),
            "suite": data.get("suite"),
            "config": data.get("config"),
            "models_api": data.get("models_api"),
            "direct_probe_accounting": data.get("direct_probe_accounting"),
            "gateway_health": data.get("gateway_health"),
            "system": data.get("system"),
            "filesystems": data.get("filesystems"),
            "totals": data.get("totals"),
            "pricing": data.get("pricing"),
        }
        for field in grand:
            if field == "arms":
                grand[field] += len(data["arms"])
            elif field in ("tasks", "completed_tasks", "verified_tasks"):
                grand[field] += sum(a["aggregate"][field] for a in data["arms"])
            elif field == "direct_probe_calls":
                grand[field] += int(data.get("direct_probe_accounting", {}).get("calls", 0) or 0)
            elif field == "direct_probe_failed_calls":
                grand[field] += int(data.get("direct_probe_accounting", {}).get("failed_calls", 0) or 0)
            elif field == "direct_probe_total_tokens":
                grand[field] += int(data.get("direct_probe_accounting", {}).get("total_tokens", 0) or 0)
            else:
                grand[field] += int(data["totals"].get(field, 0) or 0)
        for arm in data["arms"]:
            arm_name = arm["arm"]
            agg = arm["aggregate"]
            arm_calls = [c for c in data["calls"] if c["arm"] == arm_name]
            attempt_lat = [
                c["attempts"][-1]["latency_ms"] for c in arm_calls if c["success"]
            ]
            queue_wait = [float(c.get("queue_wait_ms", 0.0)) for c in arm_calls]
            interval_wait = [float(c.get("interval_wait_ms", 0.0)) for c in arm_calls]
            concurrency_wait = [
                float(c.get("concurrency_wait_ms", 0.0)) for c in arm_calls
            ]
            summary["arms"][arm_name] = {
                "file": key,
                "roles": arm["role_models"],
                "single_model": arm["single_model"],
                "heterogeneous": arm["heterogeneous"],
                "tasks": agg["tasks"],
                "completed_tasks": agg["completed_tasks"],
                "verified_tasks": agg["verified_tasks"],
                "completion_rate": agg["completion_rate"],
                "verified_yield": agg["verified_yield"],
                "worker_verified_yield": agg["worker_verified_yield"],
                "calls": agg["calls"],
                "call_failures": agg["call_failures"],
                "retries": agg["retries"],
                "timeouts": agg["timeouts"],
                "empty_responses": agg["empty_responses"],
                "truncated_responses": agg["truncated_responses"],
                "failed_stage_counts": agg.get("failed_stage_counts", {}),
                "advisory_failure_counts": agg.get("advisory_failure_counts", {}),
                "prompt_tokens": agg["prompt_tokens"],
                "completion_tokens": agg["completion_tokens"],
                "reasoning_tokens": agg["reasoning_tokens"],
                "tokens_total": agg["total_tokens"],
                "tokens_per_verified": agg["tokens_per_verified_result"],
                "usd_cost": agg["usd_cost"],
                "usd_cost_per_verified": agg["usd_cost_per_verified_result"],
                "attempt_latency_ms": _stats(attempt_lat),
                "call_latency_ms": agg["latency_ms"],
                "task_wall_ms": agg["task_wall_ms"],
                "queue_wait_ms": _stats(queue_wait),
                "interval_wait_ms": _stats(interval_wait),
                "concurrency_wait_ms": _stats(concurrency_wait),
                "arm_wall_ms": agg["arm_wall_ms"],
                "throughput_tasks_per_s": agg["throughput_tasks_per_s"],
                "coordination": agg["coordination"],
                "by_role": agg["by_role"],
                "scale_cell": arm.get("scale_cell"),
                "activity": arm.get("activity"),
            }
    if len(script_hashes) != 1:
        raise SystemExit(f"mismatched script_sha256 across result files: {script_hashes}")
    summary["script_sha256"] = next(iter(script_hashes))
    if grand["calls"] != matrix_calls_total:
        raise SystemExit(
            f"grand_totals.calls={grand['calls']} != recomputed matrix calls={matrix_calls_total}"
        )
    summary["grand_totals"] = grand
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"WROTE {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
