"""Summarize RQ3 dialogue results and protocol code sizes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from research.rq3_longhorizon.common import class_lines, code_lines

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(q * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _stats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean": None, "p50": None, "p95": None, "min": None, "max": None}
    return {
        "n": len(values),
        "mean": round(sum(values) / len(values), 3),
        "p50": _pct(values, 0.5),
        "p95": _pct(values, 0.95),
        "min": round(min(values), 3),
        "max": round(max(values), 3),
    }


def code_sizes() -> dict[str, Any]:
    l3_files = [
        "mailbox.py",
        "db.py",
        "artifacts.py",
        "envelope.py",
        "runtime.py",
        "worker.py",
    ]
    l3_breakdown = {
        name: code_lines(ROOT / "src" / "mansio_v1" / name) for name in l3_files
    }
    shared_artifacts = l3_breakdown["artifacts.py"]
    baseline_queue_file = ROOT / "research" / "minqueue_baseline" / "baseline_queue.py"
    baseline_queue_lines = class_lines(baseline_queue_file, ("BaseQueue", "MinimalQueueA"))
    baseline_protocol_lines = code_lines(HERE / "baseline_child.py")
    l3_child_lines = code_lines(HERE / "l3_child.py")
    return {
        "l3_files": l3_breakdown,
        "l3_production_stack_lines": sum(l3_breakdown.values()),
        "l3_workflow_specific_lines": (
            l3_breakdown["envelope.py"]
            + l3_breakdown["runtime.py"]
            + l3_breakdown["worker.py"]
        ),
        "shared_artifact_lines": shared_artifacts,
        "baseline_queue_a_lines": baseline_queue_lines,
        "baseline_dialogue_protocol_lines": baseline_protocol_lines,
        "baseline_total_lines": (
            baseline_queue_lines + baseline_protocol_lines + shared_artifacts
        ),
        "l3_dialogue_harness_lines": l3_child_lines,
        "note": (
            "Non-blank, non-comment, docstring-excluded lines. L3 counts production "
            "mailbox/db/artifacts/envelope/runtime/worker modules; baseline counts "
            "BaseQueue+MinimalQueueA, the explicit dialogue application protocol in "
            "baseline_child.py, and shared artifacts.py. l3_child.py is the crash seam "
            "harness for L3 and is reported separately. Excludes tests and runner."
        ),
    }


def summarize(raw: dict[str, Any]) -> dict[str, Any]:
    trials = raw.get("trials", [])
    protocols = sorted({t["protocol"] for t in trials})
    per_protocol: dict[str, Any] = {}
    for protocol in protocols:
        subset = [t for t in trials if t["protocol"] == protocol]
        walls = [float(t["wall_ms"]) for t in subset]
        ok = [t for t in subset if t.get("ok")]
        tokens = [int(t.get("tokens", {}).get("total_tokens", 0)) for t in subset]
        calls = [int(t.get("model_calls", 0)) for t in subset]
        crashes = [int(t.get("crash_events", 0)) for t in subset]
        call_durations = [
            float(c["duration_ms"])
            for t in subset
            for c in t.get("calls", [])
            if c.get("ok")
        ]
        per_protocol[protocol] = {
            "trials": len(subset),
            "ok_trials": len(ok),
            "correctness_rate": round(len(ok) / len(subset), 3) if subset else None,
            "model_calls_total": sum(calls),
            "model_calls_per_trial": _stats([float(c) for c in calls]),
            "tokens_total": sum(tokens),
            "tokens_per_trial": _stats([float(x) for x in tokens]),
            "crash_events_total": sum(crashes),
            "crash_events_per_trial": _stats([float(c) for c in crashes]),
            "within_budget_trials": sum(1 for t in subset if t.get("within_budget")),
            "wall_ms": _stats(walls),
            "call_duration_ms": _stats(call_durations),
            "cost_usd": None,
            "cost_status": "unavailable: gateway exposes no pricing fields",
            "errors": [e for t in subset for e in t.get("errors", [])],
        }
    comparison: dict[str, Any] = {}
    if "mansio_l3" in per_protocol and "queue_plus_app_protocol" in per_protocol:
        l3 = per_protocol["mansio_l3"]
        bl = per_protocol["queue_plus_app_protocol"]
        comparison["queue_minus_l3"] = {
            "correctness_rate_delta": (
                None
                if l3["correctness_rate"] is None or bl["correctness_rate"] is None
                else round(bl["correctness_rate"] - l3["correctness_rate"], 3)
            ),
            "model_calls_total_delta": bl["model_calls_total"] - l3["model_calls_total"],
            "tokens_total_delta": bl["tokens_total"] - l3["tokens_total"],
            "crash_events_total_delta": (
                bl["crash_events_total"] - l3["crash_events_total"]
            ),
            "wall_ms_mean_delta": (
                None
                if l3["wall_ms"]["mean"] is None or bl["wall_ms"]["mean"] is None
                else round(bl["wall_ms"]["mean"] - l3["wall_ms"]["mean"], 3)
            ),
        }
    return {
        "host": raw.get("host"),
        "generated_at": raw.get("generated_at"),
        "git_head": raw.get("git_head"),
        "source_dirty": raw.get("source_dirty"),
        "protocols": per_protocol,
        "comparison": comparison,
        "budgets": raw.get("budgets"),
        "code_sizes": code_sizes(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--results", required=True)
    args = parser.parse_args(argv)
    root = Path(args.results)
    raw_path = root / "run.json"
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    summary = summarize(raw)
    (root / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {root / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
