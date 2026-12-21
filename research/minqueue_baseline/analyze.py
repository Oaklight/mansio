#!/usr/bin/env python3
"""Aggregate deterministic matrix JSONs into summary.json (no invented data)."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import random
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROTOCOLS = ["A_min_queue", "B_min_dep_project_queue", "mansio_mailbox"]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int((p / 100.0) * len(ordered) + 0.999999)))
    return round(ordered[rank - 1], 3)


def dist(values):
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "min": round(min(values), 3),
        "p50": pct(values, 50),
        "p95": pct(values, 95),
        "max": round(max(values), 3),
        "mean": round(statistics.fmean(values), 3),
    }


def bootstrap_ci(values, *, iters=5000, seed=12345):
    if not values:
        return None
    rng = random.Random(seed)
    n = len(values)
    meds = []
    for _ in range(iters):
        sample = [rng.choice(values) for _ in range(n)]
        meds.append(statistics.median(sample))
    meds.sort()
    lo = meds[int(0.025 * iters)]
    hi = meds[int(0.975 * iters) - 1]
    return {"median": round(statistics.median(values), 3), "ci95_low": round(lo, 3), "ci95_high": round(hi, 3)}


def cliffs_delta(a, b):
    if not a or not b:
        return None
    gt = sum(1 for x in a for y in b if x > y)
    lt = sum(1 for x in a for y in b if x < y)
    return round((gt - lt) / (len(a) * len(b)), 4)


def signed(a):
    return {"positive": sum(1 for x in a if x > 0), "negative": sum(1 for x in a if x < 0), "zero": sum(1 for x in a if x == 0)}


def _docstring_lines(tree: ast.AST) -> set[int]:
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                for ln in range(node.body[0].lineno, (node.body[0].end_lineno or node.body[0].lineno) + 1):
                    lines.add(ln)
    return lines


def complexity_stats() -> dict:
    paths = {
        "baseline_queue": HERE / "baseline_queue.py",
        "protocols_adapter": HERE / "protocols.py",
        "workload": HERE / "workload.py",
        "run_matrix": HERE / "run_matrix.py",
        "mansio_mailbox": ROOT / "src" / "mansio_v1" / "mailbox.py",
    }
    out = {}
    for name, path in paths.items():
        text = path.read_text()
        lines = text.splitlines()
        tree = ast.parse(text)
        doc_lines = _docstring_lines(tree)
        code_lines = [
            ln for i, ln in enumerate(lines, 1)
            if ln.strip() and not ln.strip().startswith("#") and i not in doc_lines
        ]
        top_imports = set()
        all_imports = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                top_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_imports.add(node.module.split(".")[0])
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                all_imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                all_imports.add(node.module.split(".")[0])
        classes = {}
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                classes[node.name] = {
                    "loc": node.end_lineno - node.lineno + 1,
                    "methods": sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in node.body),
                }
        out[name] = {
            "file": str(path.relative_to(ROOT)),
            "sha256": sha256_file(path),
            "total_lines": len(lines),
            "code_lines_excluding_docstrings": len(code_lines),
            "imports_top_level": sorted(top_imports),
            "import_count_top_level": len(top_imports),
            "imports_all": sorted(all_imports),
            "classes": classes,
        }
    out["minimal_queue_a_class"] = out["baseline_queue"]["classes"].get("MinimalQueueA")
    out["minimal_queue_b_class"] = out["baseline_queue"]["classes"].get("MinimalQueueB")
    out["mansio_mailbox_class"] = out["mansio_mailbox"]["classes"].get("Mailbox")
    out["baseline_queue_combined_classes"] = {
        k: v for k, v in out["baseline_queue"]["classes"].items() if k in ("MinimalQueueA", "MinimalQueueB")
    }
    return out


def analyze(dag_path: Path, crash_path: Path | None, stale_path: Path | None) -> dict:
    dag = json.loads(dag_path.read_text())
    trials = dag["trials"]
    by_cfg = {}
    for t in trials:
        key = (t["protocol"], t["workers"], t["projects"])
        by_cfg.setdefault(key, []).append(t)
    table = []
    for (protocol, workers, projects), ts in sorted(by_cfg.items()):
        all_checks = all(all(t["metrics"]["checks"].values()) for t in ts)
        wall = [t["metrics"]["wall_ms"] for t in ts]
        task_p50 = [t["metrics"]["task_latency_ms_stats"].get("p50", 0) for t in ts]
        task_p95 = [t["metrics"]["task_latency_ms_stats"].get("p95", 0) for t in ts]
        cpu = [t["metrics"]["cpu_seconds"] for t in ts]
        io_write = [t["metrics"]["io_delta"].get("write_bytes", 0) for t in ts]
        io_wchar = [t["metrics"]["io_delta"].get("wchar", 0) for t in ts]
        db_bytes = [t["metrics"]["db_bytes_total"] for t in ts]
        gini = [t["metrics"]["fairness"]["completion_gini"] for t in ts]
        active = [t["metrics"].get("workers_active", 0) for t in ts]
        ready = [t["metrics"].get("workers_ready", 0) for t in ts]
        setup_ms = [t["metrics"].get("setup_ms", 0.0) for t in ts]
        verified = [t["metrics"]["tasks_verified"] for t in ts]
        expected = [t["metrics"]["tasks_total"] for t in ts]
        table.append({
            "protocol": protocol, "workers": workers, "projects": projects,
            "trials": len(ts), "all_checks_pass": all_checks,
            "tasks_verified": sum(verified), "tasks_expected": sum(expected),
            "duplicate_effects": sum(t["metrics"]["duplicate_effects"] for t in ts),
            "wrong_results": sum(t["metrics"]["wrong_results"] for t in ts),
            "wall_ms": dist(wall),
            "task_latency_p50_ms": dist(task_p50),
            "task_latency_p95_ms": dist(task_p95),
            "cpu_seconds": dist(cpu),
            "io_write_bytes": dist(io_write),
            "io_wchar_bytes": dist(io_wchar),
            "db_bytes_total": dist(db_bytes),
            "completion_gini": dist(gini),
            "workers_ready": dist(ready),
            "workers_active": dist(active),
            "setup_ms": dist(setup_ms),
        })

    # Matched comparisons per config/seed (avoid pooling across configs).
    comparisons = {}
    for baseline in ("A_min_queue", "B_min_dep_project_queue"):
        paired_wall = []
        paired_lat_p50 = []
        paired_cpu = []
        for (proto, workers, projects), ts in by_cfg.items():
            if proto != baseline:
                continue
            other = by_cfg.get(("mansio_mailbox", workers, projects), [])
            other_by_seed = {t["seed"]: t for t in other}
            for t in ts:
                m = other_by_seed.get(t["seed"])
                if m is None:
                    continue
                paired_wall.append(t["metrics"]["wall_ms"] - m["metrics"]["wall_ms"])
                paired_lat_p50.append(
                    t["metrics"]["task_latency_ms_stats"].get("p50", 0)
                    - m["metrics"]["task_latency_ms_stats"].get("p50", 0)
                )
                paired_cpu.append(t["metrics"]["cpu_seconds"] - m["metrics"]["cpu_seconds"])
        comparisons[f"{baseline}_minus_mansio"] = {
            "n_pairs": len(paired_wall),
            "wall_ms_delta": {
                "median": round(statistics.median(paired_wall), 3) if paired_wall else None,
                "bootstrap": bootstrap_ci(paired_wall),
                "pooled_cliffs_delta": cliffs_delta(
                    [t["metrics"]["wall_ms"] for (p, w, pr), ts in by_cfg.items() if p == baseline for t in ts],
                    [t["metrics"]["wall_ms"] for (p, w, pr), ts in by_cfg.items() if p == "mansio_mailbox" for t in ts],
                ) if paired_wall else None,
                "paired_cliffs_delta": round(
                    (sum(1 for x in paired_wall if x > 0) - sum(1 for x in paired_wall if x < 0))
                    / len(paired_wall), 4
                ) if paired_wall else None,
                "sign": signed(paired_wall),
            },
            "task_latency_p50_ms_delta": {
                "median": round(statistics.median(paired_lat_p50), 3) if paired_lat_p50 else None,
                "sign": signed(paired_lat_p50),
            },
            "cpu_seconds_delta": {
                "median": round(statistics.median(paired_cpu), 6) if paired_cpu else None,
            },
        }

    checks = {
        "dag_trials_total": len(trials),
        "dag_trials_all_checks_pass": sum(1 for t in trials if all(t["metrics"]["checks"].values())),
        "dag_tasks_verified_total": sum(t["metrics"]["tasks_verified"] for t in trials),
        "dag_tasks_expected_total": sum(t["metrics"]["tasks_total"] for t in trials),
        "dag_wrong_results_total": sum(t["metrics"]["wrong_results"] for t in trials),
        "dag_duplicate_effects_total": sum(t["metrics"]["duplicate_effects"] for t in trials),
        "dag_threads_alive_after_join_total": sum(len(t["metrics"]["threads_alive_after_join"]) for t in trials),
    }
    extras = {}
    if crash_path and crash_path.exists():
        c = json.loads(crash_path.read_text())
        ctrials = c["trials"]
        extras["crash"] = {
            "trials": len(ctrials),
            "all_checks_pass": sum(
                1 for t in ctrials if t["metrics"].get("checks") and all(t["metrics"]["checks"].values())
            ),
            "recovery_claim_ms": dist([t["metrics"]["recovery_claim_ms"] for t in ctrials if "recovery_claim_ms" in t["metrics"]]),
            "recovery_done_ms": dist([t["metrics"]["recovery_done_ms"] for t in ctrials if "recovery_done_ms" in t["metrics"]]),
            "recovered_tasks_verified_total": sum(t["metrics"].get("recovered_tasks_verified", 0) for t in ctrials),
            "tasks_expected_total": sum(t["metrics"].get("tasks_total", 0) for t in ctrials),
            "replay_no_duplicate_trials": sum(1 for t in ctrials if t["metrics"].get("checks", {}).get("replay_no_duplicate")),
            "successor_verified_trials": sum(1 for t in ctrials if t["metrics"].get("successor_verified")),
            "by_protocol": {
                p: {
                    "trials": sum(1 for t in ctrials if t["protocol"] == p),
                    "checks_pass": sum(
                        1 for t in ctrials if t["protocol"] == p and t["metrics"].get("checks") and all(t["metrics"]["checks"].values())
                    ),
                }
                for p in PROTOCOLS
            },
        }
    if stale_path and stale_path.exists():
        s = json.loads(stale_path.read_text())
        strials = s["trials"]
        extras["stale"] = {
            "trials": len(strials),
            "all_checks_pass": sum(
                1 for t in strials if t["metrics"].get("checks") and all(t["metrics"]["checks"].values())
            ),
            "duplicate_effects_total": sum(t["metrics"].get("duplicate_effects", 0) for t in strials),
            "by_protocol": {
                p: {
                    "trials": sum(1 for t in strials if t["protocol"] == p),
                    "checks_pass": sum(
                        1 for t in strials if t["protocol"] == p and t["metrics"].get("checks") and all(t["metrics"]["checks"].values())
                    ),
                }
                for p in PROTOCOLS
            },
        }
    return {
        "generated_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_from_sha256": {
            p.name: sha256_file(p) for p in (dag_path, crash_path, stale_path) if p and p.exists()
        },
        "embedded_script_sha256_at_run": dag.get("provenance", {}).get("script_sha256", {}),
        "current_script_sha256": {
            p.name: sha256_file(p)
            for p in sorted(HERE.glob("*.py"))
        },
        "checks": checks,
        "extras": extras,
        "aggregates": table,
        "comparisons": comparisons,
        "complexity": complexity_stats(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(HERE / "results"))
    args = ap.parse_args()
    results = Path(args.results)
    summary = analyze(
        results / "dag.json",
        results / "crash.json" if (results / "crash.json").exists() else None,
        results / "stale.json" if (results / "stale.json").exists() else None,
    )
    out = results / "summary.json"
    out.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
