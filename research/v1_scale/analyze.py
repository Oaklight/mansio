"""Aggregate Stage A raw cells into summary.json + markdown tables (preregistered metrics)."""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from pathlib import Path


def med(xs):
    xs = [x for x in xs if x == x and x is not None]
    return statistics.median(xs) if xs else None


def load(dirs):
    cells = []
    for d in dirs:
        for p in sorted(Path(d).glob("*/*.json")) + sorted(Path(d).glob("*.json")):
            r = json.loads(p.read_text())
            r["_sha256"] = hashlib.sha256(p.read_bytes()).hexdigest()
            r["_block"] = p.parent.name
            cells.append(r)
    return [c for c in cells if c.get("status") == "ok"], [
        c for c in cells if c.get("status") != "ok"
    ]


def key(c):
    k = c["cell"]
    return (
        c["_block"],
        k["system"],
        k["n"],
        k["hist_per_agent"],
        k["arrival"],
        k["shards"],
        k["fault"],
        k["poll_s"],
    )


def sustains(c):
    return (
        c["end_reason"] == "drained"
        and c["checks"]["all_verified"]
        and c["ready_wait_ms"]["p95"] <= 4000
    )


def summarize(cells):
    groups = {}
    for c in cells:
        groups.setdefault(key(c), []).append(c)
    rows = []
    for k, cs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        rows.append(
            {
                "block": k[0],
                "system": k[1],
                "n": k[2],
                "hist_per_agent": k[3],
                "arrival": k[4],
                "shards": k[5],
                "fault": k[6],
                "poll_s": k[7],
                "seeds": len(cs),
                "sustained_seeds": sum(sustains(c) for c in cs),
                "host_cpu_limited_seeds": sum(c["host_cpu"]["host_cpu_limited"] for c in cs),
                "end_reasons": sorted({c["end_reason"] for c in cs}),
                "verified_med": med([c["counts"]["verified"] for c in cs]),
                "n_tasks": cs[0]["counts"]["n_tasks"],
                "peak5s_tps_med": med([c["timing"]["peak5s_tps"] for c in cs]),
                "tps_med": med([c["timing"]["throughput_tps"] for c in cs]),
                "claim_hit_p99_ms_med": med([c["ops"]["claim_hit"].get("p99_ms") for c in cs]),
                "claim_empty_p99_ms_med": med([c["ops"]["claim_empty"].get("p99_ms") for c in cs]),
                "ready_wait_p95_ms_med": med([c["ready_wait_ms"]["p95"] for c in cs]),
                "ready_wait_p99_ms_med": med([c["ready_wait_ms"]["p99"] for c in cs]),
                "proj_p95_max_over_median_med": med(
                    [c["fairness"]["proj_p95_max_over_median"] for c in cs]
                ),
                "jain_proj_med": med(
                    [c["fairness"]["jain_proj_completed_over_offered"] for c in cs]
                ),
                "cpu_ms_per_task_med": med(
                    [c["resources"]["cpu_per_verified_task_ms"] for c in cs]
                ),
                "rss_shard_peak_mb_med": med(
                    [c["resources"]["maxrss_shard_peak_kb"] / 1024 for c in cs]
                ),
                "lock_wait_total_s_med": med([c["lock"]["total_s"] for c in cs]),
                "lock_slow_gt5ms_med": med([c["lock"]["slow_calls_gt_5ms"] for c in cs]),
                "io_write_mb_med": med([c["resources"]["io_write_bytes"] / 1e6 for c in cs]),
                "claimed_simultaneous_max_med": med([c["backlog"]["claimed_max"] for c in cs]),
                "ready_backlog_max_med": med([c["backlog"]["ready_max"] for c in cs]),
                "dep_violations": sum(c["checks"]["dep_order_violations"] for c in cs),
                "double_accepted": sum(c["checks"]["double_accepted_ack"] for c in cs),
                "wrong_results": sum(c["counts"]["wrong_result"] for c in cs),
                "dead": sum(c["counts"]["final_status"].get("dead", 0) for c in cs),
                "stale_acks_rejected": sum(c["checks"]["stale_acks_rejected"] for c in cs),
                "recovery_delay_p95_s": med([c["recovery"]["p95"] for c in cs]),
                "errors": sorted({e for c in cs for e in c["errors"]}),
            }
        )
    return rows


def md(rows):
    cols = [
        "block",
        "system",
        "n",
        "hist_per_agent",
        "arrival",
        "shards",
        "fault",
        "poll_s",
        "seeds",
        "sustained_seeds",
        "host_cpu_limited_seeds",
        "verified_med",
        "n_tasks",
        "peak5s_tps_med",
        "claim_hit_p99_ms_med",
        "ready_wait_p95_ms_med",
        "cpu_ms_per_task_med",
        "lock_wait_total_s_med",
        "dep_violations",
        "wrong_results",
        "dead",
    ]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append(
            "| "
            + " | ".join(
                "" if r[c] is None else (f"{r[c]:.4g}" if isinstance(r[c], float) else str(r[c]))
                for c in cols
            )
            + " |"
        )
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    ok, bad = load(a.raw)
    rows = summarize(ok)
    prov = sorted(
        {
            (
                c["provenance"]["git_head"],
                c["provenance"]["host"],
                c["provenance"]["python"],
                c["provenance"]["sqlite"],
                c["provenance"]["dirty"],
            )
            for c in ok
        }
    )
    Path(a.out).write_text(
        json.dumps(
            {
                "provenance_set": prov,
                "n_cells_ok": len(ok),
                "n_cells_failed": len(bad),
                "failed": [b.get("cell_id") for b in bad],
                "rows": rows,
                "raw_sha256": {c["cell_id"]: c["_sha256"] for c in ok},
            },
            indent=1,
        )
    )
    Path(a.out).with_suffix(".md").write_text(md(rows) + "\n")
    print(len(ok), "ok", len(bad), "failed")
