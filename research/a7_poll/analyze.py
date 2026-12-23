"""Aggregate A7-poll cells: medians over seeds per (block, N, H, system). Skips INVALID-* dirs.

``python -m research.a7_poll.analyze research/a7_poll/results > research/a7_poll/results/summary.md``
"""

from __future__ import annotations

import glob
import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

COLS = ["n", "h", "system", "seeds", "drained", "verified", "peak5 tps", "hit p50", "hit p99", "wait p95 s", "cpu ms/task",
        "lock calls", "lock max s", "lock >5ms", "thr/shard", "rss MB", "jain", "viol"]


def med(xs):
    xs = [x for x in xs if x is not None and x == x]
    return st.median(xs) if xs else float("nan")


def load(root: Path):
    for f in sorted(glob.glob(str(root / "*" / "*.json"))):
        if "INVALID" in f:
            continue
        d = json.load(open(f))
        if "counts" not in d:
            continue
        yield Path(f).parent.name, d


def main(root: str) -> None:
    g = defaultdict(list)
    for block, d in load(Path(root)):
        c = d["cell"]
        if c["fault"]:
            key = (block, c["n"], f"fault:{c['fault']}", c["system"])
        else:
            key = (block, c["n"], c["hist_per_agent"], c["system"])
        g[key].append(d)
    print("| block | " + " | ".join(COLS) + " |\n|" + "---|" * (len(COLS) + 1))
    for (block, n, h, s), ds in sorted(g.items(), key=lambda kv: (kv[0][1], str(kv[0][2]), kv[0][3], kv[0][0])):
        drained = sum(d["end_reason"] == "drained" for d in ds)
        ver = [d["counts"]["verified"] / d["counts"]["n_tasks"] for d in ds]
        viol = sum(d["counts"]["wrong_result"] + d["checks"]["dep_order_violations"] + d["checks"]["double_accepted_ack"]
                   + d["counts"]["missing_rows"] for d in ds)
        row = [n, h, s, len(ds), f"{drained}/{len(ds)}", f"{med(ver) * 100:.0f}%",
               f"{med([d['timing']['peak5s_tps'] for d in ds]):.1f}",
               f"{med([d['ops']['claim_hit'].get('p50_ms') for d in ds]):.1f}",
               f"{med([d['ops']['claim_hit'].get('p99_ms') for d in ds]):.0f}",
               f"{med([d['ready_wait_ms']['p95'] / 1000 for d in ds if d['ready_wait_ms'].get('n')]):.2f}",
               f"{med([d['resources']['cpu_per_verified_task_ms'] for d in ds]):.1f}",
               f"{med([d['lock']['calls'] for d in ds]):.0f}",
               f"{max(d['lock']['max_s'] for d in ds):.2f}",
               f"{med([d['lock']['slow_calls_gt_5ms'] for d in ds]):.0f}",
               f"{med([d['concurrency']['threads_per_shard_max'] for d in ds]):.0f}",
               f"{med([d['resources']['sampled_rss_sum_peak_mb'] for d in ds]):.0f}",
               f"{med([d['fairness']['jain_agent_completions'] for d in ds]):.2f}", viol]
        print(f"| {block} | " + " | ".join(map(str, row)) + " |")


if __name__ == "__main__":
    main(sys.argv[1])
