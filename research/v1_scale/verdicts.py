"""Apply the PREREGISTRATION.md S1-S5 rules to raw Stage A cells (no re-definition).
usage: verdicts.py --raw DIR [DIR...] --out verdicts.json
"""
import argparse
import glob
import json
import math
import statistics as st
from collections import defaultdict


def load(dirs):
    cells = []
    for d in dirs:
        for f in sorted(glob.glob(d + "/*.json")):
            c = json.load(open(f))
            if c.get("status") == "ok":
                cells.append(c)
    return cells


def key(c):
    x = c["cell"]
    return (x["system"], x["n"], x["hist_per_agent"], x["arrival"], x["shards"], x["fault"], x["poll_s"])


def met(c):
    t, o, r, res, k = c["timing"], c["ops"], c["ready_wait_ms"], c["resources"], c["counts"]
    g = lambda d, kk: d.get(kk, float("nan")) if d else float("nan")
    return {
        "peak5": t["peak5s_tps"],
        "hit_p99": g(o.get("claim_hit"), "p99_ms"),
        "rw_p95": g(r, "p95"),
        "cpu_task": res["cpu_per_verified_task_ms"] if k["verified"] else float("nan"),
        "verified": k["verified"],
        "n_tasks": k["n_tasks"],
        "end": c["end_reason"],
    }


def sustains(c):
    m = met(c)
    return (c["end_reason"] == "drained" and m["verified"] == m["n_tasks"]
            and not math.isnan(m["rw_p95"]) and m["rw_p95"] <= 4000.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    cells = load(a.raw)
    g = defaultdict(dict)
    for c in cells:
        g[key(c)][c["cell"]["seed"]] = c
    V = {}
    # S1
    bad = []
    drained = [c for c in cells if c["end_reason"] == "drained"]
    for c in drained:  # S1 is defined on cells that reach drain
        k = c["counts"]
        ch = c["checks"]
        if k["wrong_result"] or ch["dep_order_violations"] or ch["double_accepted_ack"] or k["missing_rows"]:
            bad.append(c["cell_id"] + "|poll=%s" % c["cell"]["poll_s"])
    nd = [c for c in cells if c["end_reason"] != "drained"]
    V["S1_nondrained"] = {
        "cells": len(nd), "end_reasons": sorted({c["end_reason"] for c in nd}),
        "wrong_result_total": sum(c["counts"]["wrong_result"] for c in nd),
        "dep_violations_total": sum(c["checks"]["dep_order_violations"] for c in nd),
        "double_accepted_total": sum(c["checks"]["double_accepted_ack"] for c in nd),
        "dead_by_system": {sy: sum(c["counts"]["final_status"].get("dead", 0) for c in nd if c["cell"]["system"] == sy)
                           for sy in sorted({c["cell"]["system"] for c in nd})},
        "host_cpu_limited_cells": sum(c["host_cpu"]["host_cpu_limited"] for c in cells)}
    l1 = sorted(c["host_before"]["loadavg"][0] for c in cells)
    V["host_load1_before_cell"] = {"min": l1[0], "p50": l1[len(l1) // 2], "p90": l1[int(.9 * len(l1))], "max": l1[-1],
                                   "cores_allowed": cells[0]["host_cpu"]["allowed_cores"]}
    V["S1"] = {"cells": len(cells), "drained_cells": len(drained), "violating_cells": bad,
               "all_verified_in_drained": all(c["checks"]["all_verified"] for c in drained),
               "dead_tasks_cells": {c["cell_id"]: c["counts"]["final_status"].get("dead", 0)
                                    for c in cells if c["counts"]["final_status"].get("dead", 0)}}
    # S2: ceiling per (block-independent) system,H using main block uniform nofault poll 0.02, plus poll250
    ceil = {}
    for (sys_, n, h, arr, sh, fl, poll), seeds in g.items():
        if arr != "uniform" or fl or sh != 8:
            continue
        ceil.setdefault((sys_, h, poll), {})[n] = all(sustains(c) for c in seeds.values()) and len(seeds) >= 2
    V["S2"] = {}
    for (sys_, h, poll), d in sorted(ceil.items()):
        ok = [n for n, v in d.items() if v]
        V["S2"][f"{sys_}|H={h}N|poll={poll}"] = {"max_sustained_N": max(ok) if ok else None,
                                                  "by_N": dict(sorted(d.items()))}
    # S3 main block paired seeds, H=0
    s3 = {}
    better = {"peak5": 1, "hit_p99": -1, "rw_p95": -1, "cpu_task": -1}
    for n in (8, 32, 128, 256, 1024):
        km = ("mansio", n, 0, "uniform", 8, "", 0.02)
        ki = ("indexed", n, 0, "uniform", 8, "", 0.02)
        if km not in g or ki not in g:
            continue
        seeds = sorted(set(g[km]) & set(g[ki]))
        row = {}
        nworse = 0
        for m, sgn in better.items():
            cmp_ = []
            for s in seeds:
                x, y = met(g[km][s])[m], met(g[ki][s])[m]
                if math.isnan(x) or math.isnan(y) or x == y:
                    cmp_.append(0)
                else:
                    cmp_.append(1 if (x - y) * sgn > 0 else -1)  # +1 mansio better
            verdict = "worse" if all(v < 0 for v in cmp_) else "better" if all(v > 0 for v in cmp_) else "no consistent difference"
            row[m] = {"verdict": verdict, "mansio_med": st.median([met(g[km][s])[m] for s in seeds]),
                      "indexed_med": st.median([met(g[ki][s])[m] for s in seeds]), "per_seed": cmp_}
            nworse += verdict == "worse"
        row["metrics_worse"] = nworse
        s3[n] = row
    V["S3"] = {"by_N_H0": s3,
               "N_with_ge3_worse": [n for n, r in s3.items() if r["metrics_worse"] >= 3],
               "headline_not_competitive": sum(r["metrics_worse"] >= 3 for r in s3.values()) >= 3}
    # S4
    s4 = {}
    for (sys_, n, h, arr, sh, fl, poll), seeds in g.items():
        if not fl:
            continue
        rows = []
        for s, c in sorted(seeds.items()):
            rc = c["recovery"]
            rows.append({"seed": s, "all_verified": c["checks"]["all_verified"],
                         "dead": c["counts"]["final_status"].get("dead", 0),
                         "reclaims": rc["reclaims"], "rec_p95_s": rc["p95"],
                         "stale_rejected": c["checks"]["stale_acks_rejected"],
                         "double_accepted": c["checks"]["double_accepted_ack"],
                         "inflight_at_fault": c["fault_log"][0].get("inflight_claims")})
        s4[f"{sys_}|{fl}"] = rows
    V["S4"] = s4
    # S5
    s5 = []
    for (sys_, n, h, arr, sh, fl, poll), seeds in g.items():
        if sh != 0:
            continue
        k8 = g.get((sys_, n, h, arr, 8, fl, poll))
        if not k8:
            continue
        ss = sorted(set(seeds) & set(k8))
        a1 = st.median([met(seeds[s])["peak5"] for s in ss])
        b1 = st.median([met(k8[s])["peak5"] for s in ss])
        a2 = st.median([met(seeds[s])["rw_p95"] for s in ss])
        b2 = st.median([met(k8[s])["rw_p95"] for s in ss])
        s5.append({"system": sys_, "N": n, "peak5_k0": a1, "peak5_k8": b1, "ratio_tps": a1 / b1,
                   "rw95_k0": a2, "rw95_k8": b2, "ratio_rw": a2 / b2,
                   "within_25pct": abs(a1 / b1 - 1) <= .25 and abs(a2 / b2 - 1) <= .25})
    V["S5"] = s5
    json.dump(V, open(a.out, "w"), indent=1, default=str)
    print(json.dumps(V["S1"], indent=1)[:900])
    print(V["S1_nondrained"])
    print(V["host_load1_before_cell"])
    print(json.dumps(V["S2"], indent=0))
    for n, r in V["S3"]["by_N_H0"].items():
        print(n, {m: r[m]["verdict"] for m in better}, r["metrics_worse"])
    print("S3 headline not_competitive:", V["S3"]["headline_not_competitive"], V["S3"]["N_with_ge3_worse"])
    print(json.dumps(V["S4"], default=str)[:2500])
    for r in s5:
        print(r)


if __name__ == "__main__":
    main()
