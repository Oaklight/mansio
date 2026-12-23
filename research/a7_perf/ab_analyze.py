"""Summarize an ab_driver output directory: python ab_analyze.py DIR [--json out.json]."""

from __future__ import annotations

import argparse
import glob
import json
import statistics
from collections import defaultdict
from pathlib import Path


def load(d: Path) -> dict:
    g: dict = defaultdict(lambda: defaultdict(list))
    for arm_dir in sorted(p for p in d.iterdir() if p.is_dir()):
        for f in glob.glob(str(arm_dir / "*" / "*.json")):
            r = json.load(open(f))
            c = r["cell"]
            g[(c["n"], c["hist_per_agent"])][arm_dir.name].append(r)
    return g


def med(rs: list, fn) -> float:
    vals = [fn(r) for r in rs]
    vals = [v for v in vals if v == v and v is not None]
    return statistics.median(vals) if vals else float("nan")


def row(rs: list) -> dict:
    ok = lambda r: r.get("status") == "ok"  # noqa: E731
    drained = sum(1 for r in rs if r.get("end_reason") == "drained")
    sust = sum(1 for r in rs if r.get("end_reason") == "drained" and r["ready_wait_ms"]["p95"] <= 4000
               and r["counts"]["verified"] == r["counts"]["n_tasks"])
    return {
        "seeds": len(rs),
        "drained": drained,
        "sustained": sust,
        "tps": med(rs, lambda r: r["timing"]["throughput_tps"]),
        "peak5": med(rs, lambda r: r["timing"]["peak5s_tps"]),
        "claim_hit_p99_ms": med(rs, lambda r: r["ops"]["claim_hit"]["p99_ms"]),
        "ready_wait_p95_ms": med(rs, lambda r: r["ready_wait_ms"]["p95"]),
        "cpu_ms_per_task": med(rs, lambda r: r["resources"]["cpu_per_verified_task_ms"]),
        "lock_wait_s": med(rs, lambda r: r["lock"]["total_s"]),
        "errors": sum(sum(r.get("errors", {}).values()) for r in rs),
        "wrong_result": sum(r["counts"]["wrong_result"] for r in rs),
        "dep_violations": sum(r["checks"]["dep_order_violations"] for r in rs),
        "double_ack": sum(r["checks"]["double_accepted_ack"] for r in rs),
        "all_ok_status": all(ok(r) for r in rs),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--json")
    a = ap.parse_args()
    g = load(Path(a.dir))
    out = {}
    cols = ["seeds", "drained", "sustained", "tps", "peak5", "claim_hit_p99_ms", "ready_wait_p95_ms",
            "cpu_ms_per_task", "lock_wait_s", "errors", "wrong_result", "dep_violations", "double_ack"]
    print("| N | H/agent | arm | " + " | ".join(cols) + " |")
    print("|---|---|---|" + "---|" * len(cols))
    for (n, h) in sorted(g):
        for arm, rs in sorted(g[(n, h)].items()):
            r = row(rs)
            out[f"{n}/{h}/{arm}"] = r
            print(f"| {n} | {h} | {arm} | " + " | ".join(
                f"{r[c]:.1f}" if isinstance(r[c], float) else str(r[c]) for c in cols) + " |")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
