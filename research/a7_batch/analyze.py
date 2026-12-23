"""Median-over-seeds table for A7-batch raw cells: ``python -I analyze.py RAW_ROOT variant [variant...]``."""

from __future__ import annotations

import collections
import glob
import json
import statistics as st
import sys


def main(root: str, variants: list[str]) -> None:
    rows: dict[tuple, list[dict]] = collections.defaultdict(list)
    for var in variants:
        for f in sorted(glob.glob(f"{root}/{var}/*.json")):
            d = json.load(open(f))  # noqa: SIM115
            c = d["cell"]
            o, l = d.get("ops", {}), d.get("lock", {})
            ch = o.get("claim_hit") or {}
            ver = d["counts"]["verified"]
            rows[(c["n"], c["hist_per_agent"], var, c["system"])].append(
                dict(
                    end=d.get("end_reason", ""), ver=ver, nt=d["counts"]["n_tasks"],
                    tps=d["timing"].get("throughput_tps", 0), p5=d["timing"].get("peak5s_tps", 0),
                    ch50=ch.get("p50_ms", float("nan")), ch99=ch.get("p99_ms", float("nan")),
                    rw=d["ready_wait_ms"]["p95"], cpu=d["resources"]["cpu_per_verified_task_ms"],
                    lc=l.get("calls", 0), lmax=l.get("max_s", 0), slow=l.get("slow_calls_gt_5ms", 0),
                    err=sum(d.get("errors", {}).values()), hcl=d["host_cpu"]["host_cpu_limited"],
                    load=d["host_before"]["loadavg"][0],
                    bad=d["counts"]["wrong_result"] + d["checks"]["dep_order_violations"]
                    + d["checks"]["double_accepted_ack"] + d["counts"]["missing_rows"] * 0,
                )
            )

    def med(v: list[dict], k: str) -> float:
        return st.median([r[k] for r in v])

    print("| N | H | variant | end (3 seeds) | verified | tps | peak-5s | claim-hit p50/p99 ms | ready-wait p95 ms | "
          "CPU ms/task | lock calls | lock max s | >5 ms | errors | host-cpu-limited | load1 | violations |")
    print("|" + "---|" * 17)
    for k in sorted(rows):
        v = rows[k]
        print(
            f"| {k[0]} | {k[1]} | {k[3] if k[3] != 'mansio' else k[2]} | {','.join(r['end'][:5] for r in v)} | "
            f"{[r['ver'] for r in v]}/{v[0]['nt']} | {med(v, 'tps'):.1f} | {med(v, 'p5'):.1f} | "
            f"{med(v, 'ch50'):.0f}/{med(v, 'ch99'):.0f} | {med(v, 'rw'):.0f} | {med(v, 'cpu'):.0f} | "
            f"{med(v, 'lc'):.0f} | {med(v, 'lmax'):.2f} | {med(v, 'slow'):.0f} | {med(v, 'err'):.0f} | "
            f"{sum(r['hcl'] for r in v)}/3 | {med(v, 'load'):.0f} | {sum(r['bad'] for r in v)} |"
        )


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
