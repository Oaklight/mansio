#!/usr/bin/env python3
"""Compare two R4 scaling-ladder result JSON files cell by cell.

Prints a compact table of aggregate metrics and correctness deltas; writes a
machine-readable comparison when ``--out`` is given. This tool does not declare
capacity success: it reports bounded fixed-work observations and differences.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _median(cell: dict, key: str) -> float | None:
    value = (cell.get("aggregate") or {}).get(key) or {}
    result = value.get("median")
    return float(result) if isinstance(result, (int, float)) else None


def _cell_index(payload: dict) -> dict[tuple[int, int], dict]:
    index: dict[tuple[int, int], dict] = {}
    for cell in payload.get("cells", []):
        index[(int(cell["messages"]), int(cell["consumers"]))] = cell
    return index


def _delta(base: float | None, fix: float | None) -> float | None:
    if base is None or fix is None:
        return None
    return round(fix - base, 4)


def _ratio(base: float | None, fix: float | None) -> float | None:
    if base is None or fix is None or base == 0:
        return None
    return round(fix / base, 4)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--fix", required=True)
    parser.add_argument("--out")
    parser.add_argument("--baseline-label", default="baseline")
    parser.add_argument("--fix-label", default="fix")
    args = parser.parse_args()
    baseline = _load(args.baseline)
    fix = _load(args.fix)
    base_cells = _cell_index(baseline)
    fix_cells = _cell_index(fix)
    keys = sorted(set(base_cells) & set(fix_cells))
    rows: list[dict[str, Any]] = []
    for messages, consumers in keys:
        b = base_cells[(messages, consumers)]
        f = fix_cells[(messages, consumers)]
        row = {
            "messages": messages,
            "consumers": consumers,
            "baseline": {
                "status": b.get("status"),
                "all_ok": (b.get("aggregate") or {}).get("all_ok"),
                "gini_acked": _median(b, "gini_acked"),
                "wall_ms": _median(b, "wall_ms"),
                "throughput_msg_s": _median(b, "throughput_msg_s"),
                "queue_p95_ms": _median(b, "queue_p95_ms"),
                "lock_wait_total_ms": _median(b, "lock_wait_total_ms"),
                "duplicates": _median(b, "duplicates"),
                "redelivered": _median(b, "redelivered"),
                "active_workers": _median(b, "active_workers"),
            },
            "fix": {
                "status": f.get("status"),
                "all_ok": (f.get("aggregate") or {}).get("all_ok"),
                "gini_acked": _median(f, "gini_acked"),
                "wall_ms": _median(f, "wall_ms"),
                "throughput_msg_s": _median(f, "throughput_msg_s"),
                "queue_p95_ms": _median(f, "queue_p95_ms"),
                "lock_wait_total_ms": _median(f, "lock_wait_total_ms"),
                "duplicates": _median(f, "duplicates"),
                "redelivered": _median(f, "redelivered"),
                "active_workers": _median(f, "active_workers"),
            },
        }
        row["delta"] = {
            "gini_acked": _delta(
                row["baseline"]["gini_acked"], row["fix"]["gini_acked"]
            ),
            "wall_ms": _delta(row["baseline"]["wall_ms"], row["fix"]["wall_ms"]),
            "throughput_ratio": _ratio(
                row["baseline"]["throughput_msg_s"], row["fix"]["throughput_msg_s"]
            ),
            "queue_p95_ms": _delta(
                row["baseline"]["queue_p95_ms"], row["fix"]["queue_p95_ms"]
            ),
            "lock_wait_total_ms": _delta(
                row["baseline"]["lock_wait_total_ms"],
                row["fix"]["lock_wait_total_ms"],
            ),
            "active_workers": _delta(
                row["baseline"]["active_workers"], row["fix"]["active_workers"]
            ),
        }
        row["correctness_ok"] = bool(
            row["baseline"]["all_ok"]
            and row["fix"]["all_ok"]
            and row["fix"]["duplicates"] == 0
            and row["fix"]["redelivered"] == 0
        )
        rows.append(row)

    comparison = {
        "baseline_label": args.baseline_label,
        "fix_label": args.fix_label,
        "baseline_experiment": baseline.get("experiment"),
        "fix_experiment": fix.get("experiment"),
        "baseline_status": baseline.get("status"),
        "fix_status": fix.get("status"),
        "baseline_source_commits": baseline.get("source_commits"),
        "fix_source_commits": fix.get("source_commits"),
        "common_cells": len(rows),
        "baseline_only_cells": sorted(set(base_cells) - set(fix_cells)),
        "fix_only_cells": sorted(set(fix_cells) - set(base_cells)),
        "all_fix_cells_correct": all(row["correctness_ok"] for row in rows),
        "rows": rows,
        "caveat": (
            "Bounded fixed-work scaling ladder with 1-CPU affinity and repeated "
            "trials; small repeat counts are not a capacity or statistical "
            "significance claim."
        ),
    }
    print(
        f"compare {args.baseline_label} vs {args.fix_label}: "
        f"{len(rows)} common cells, "
        f"fix_correct={comparison['all_fix_cells_correct']}"
    )
    header = (
        "messages consumers | gini b->f | wall_ms b->f | tput msg/s b->f | "
        "p95 b->f | lock b->f | active b->f | ok"
    )
    print(header)
    for row in rows:
        b, f = row["baseline"], row["fix"]
        d = row["delta"]
        print(
            f"{row['messages']:>4} {row['consumers']:>2} | "
            f"{b['gini_acked']}->{f['gini_acked']} ({d['gini_acked']}) | "
            f"{b['wall_ms']}->{f['wall_ms']} | "
            f"{b['throughput_msg_s']}->{f['throughput_msg_s']} "
            f"(x{d['throughput_ratio']}) | "
            f"{b['queue_p95_ms']}->{f['queue_p95_ms']} | "
            f"{b['lock_wait_total_ms']}->{f['lock_wait_total_ms']} | "
            f"{b['active_workers']}->{f['active_workers']} | "
            f"{row['correctness_ok']}"
        )
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(comparison, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        print(f"wrote {out}")
    return 0 if rows else 1


if __name__ == "__main__":
    raise SystemExit(main())
