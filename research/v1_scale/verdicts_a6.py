"""A6 post-optimization verdicts O1-O5 (rules in PREREGISTRATION.md amendment A6) + completeness/checksums
+ C0-overlap sensitivity. usage: verdicts_a6.py --a6 RAW_A6_DIR --out FILE [--overlap a6_overlap.json] [--allow-partial]
RAW_A6_DIR has opt/{po_main,po_poll250,po_faults} and ctrl/{po_main,po_faults}."""

import argparse
import glob
import hashlib
import json
import math
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from research.v1_scale.runner import matrix  # noqa: E402
from research.v1_scale.verdicts import met, sustains  # noqa: E402

BETTER = {"peak5": 1, "hit_p99": -1, "rw_p95": -1, "cpu_task": -1}


def expected_ids():
    exp = {}
    for blk in ("po_main", "po_poll250", "po_faults"):
        for c in matrix(blk):
            exp[("opt", blk, c.id, c.poll_s)] = c
    for blk, pref in (("po_main", ("mansio-n128-", "mansio-n256-")), ("po_faults", ("mansio-",))):
        for c in matrix(blk):
            if c.system == "mansio" and any(c.id.startswith(p) for p in pref):
                exp[("ctrl", blk, c.id, c.poll_s)] = c
    return exp


def load(root):
    cells = {}
    for f in sorted(glob.glob(f"{root}/*/*/*.json")):
        tree, blk = f.split("/")[-3:-1]
        c = json.load(open(f))
        cells[(tree, blk, c["cell_id"], c["cell"]["poll_s"])] = (c, f)
    return cells


def cmp_sets(g, kA, kB, seeds):
    row, worse = {}, 0
    for m, sgn in BETTER.items():
        v = []
        for s in seeds:
            x, y = met(g[kA][s])[m], met(g[kB][s])[m]
            v.append(0 if math.isnan(x) or math.isnan(y) or x == y else (1 if (x - y) * sgn > 0 else -1))
        verdict = "worse" if v and all(t < 0 for t in v) else "better" if v and all(t > 0 for t in v) else "no consistent difference"
        row[m] = {"verdict": verdict, "A_med": st.median([met(g[kA][s])[m] for s in seeds]) if seeds else None,
                  "B_med": st.median([met(g[kB][s])[m] for s in seeds]) if seeds else None, "per_seed": v}
        worse += verdict == "worse"
    row["metrics_worse"] = worse
    return row


def analyses(cells, exclude):
    """cells: dict key->cell. Returns O1-O5 using only cells not in `exclude` (set of (tree, cell_id, poll))."""
    g = defaultdict(dict)  # (tree, system, n, h, arrival, shards, fault, poll) -> seed -> cell
    for (tree, blk, cid, poll), (c, _f) in cells.items():
        if (tree, cid, poll) in exclude:
            continue
        x = c["cell"]
        g[(tree, x["system"], x["n"], x["hist_per_agent"], x["arrival"], x["shards"], x["fault"], poll)][x["seed"]] = c
    V = {}
    drained = [c for (c, _f) in cells.values() if c["end_reason"] == "drained"]
    bad = [c["cell_id"] for c in drained if c["counts"]["wrong_result"] or c["checks"]["dep_order_violations"]
           or c["checks"]["double_accepted_ack"] or c["counts"]["missing_rows"] or not c["checks"]["all_verified"]]
    V["O1"] = {"cells": len(cells), "drained": len(drained), "violations": bad,
               "nondrained_wrong_results": sum(c["counts"]["wrong_result"] for (c, _f) in cells.values() if c["end_reason"] != "drained"),
               "supported": not bad}
    ceil = {}
    for (tree, sy, n, h, arr, sh, fl, poll), seeds in g.items():
        if tree != "opt" or arr != "uniform" or fl or sy not in ("mansio", "indexed_pl"):
            continue
        ceil.setdefault((sy, poll), {}).setdefault(h, {})[n] = len(seeds) >= 2 and all(sustains(c) for c in seeds.values())
    V["O2"] = {}
    for (sy, poll), hs in sorted(ceil.items()):
        mx = {h: max([n for n, ok in d.items() if ok], default=None) for h, d in hs.items()}
        V["O2"][f"{sy}|poll={poll}"] = {"ceiling_by_H": mx, "by_N": {h: dict(sorted(d.items())) for h, d in hs.items()},
                                        "history_independent": (mx.get(20) is not None and mx.get(0) is not None and mx[20] >= mx[0]) if sy == "mansio" else None}
    O3 = {}
    for poll in (0.02, 0.25):
        for h in (0, 20):
            rows = {}
            for n in (128, 256, 1024):
                kA, kB = ("opt", "mansio", n, h, "uniform", 8, "", poll), ("opt", "indexed_pl", n, h, "uniform", 8, "", poll)
                if kA in g and kB in g:
                    rows[n] = cmp_sets(g, kA, kB, sorted(set(g[kA]) & set(g[kB])))
            if rows:
                O3[f"H={h}N|poll={poll}"] = {"by_N": rows, "N_with_ge3_worse": [n for n, r in rows.items() if r["metrics_worse"] >= 3],
                                             "headline_not_competitive": sum(r["metrics_worse"] >= 3 for r in rows.values()) >= 2}
    V["O3"] = O3
    O4 = {}
    for n in (128, 256):
        for h in (0, 20):
            kA, kB = ("opt", "mansio", n, h, "uniform", 8, "", 0.02), ("ctrl", "mansio", n, h, "uniform", 8, "", 0.02)
            if kA in g and kB in g:
                O4[f"N={n}|H={h}N"] = cmp_sets(g, kA, kB, sorted(set(g[kA]) & set(g[kB])))  # A=optimized, B=original src
    V["O4"] = O4
    O5 = {}
    for (tree, sy, n, h, arr, sh, fl, poll), seeds in sorted(g.items()):
        if not fl:
            continue
        rows = []
        for s, c in sorted(seeds.items()):
            rc = c["recovery"]
            rows.append({"seed": s, "all_verified": c["checks"]["all_verified"], "dead": c["counts"]["final_status"].get("dead", 0),
                         "reclaims": rc["reclaims"], "inflight": c["fault_log"][0].get("inflight_claims"), "rec_p95_s": rc["p95"],
                         "stale_rejected": c["checks"]["stale_acks_rejected"], "double_accepted": c["checks"]["double_accepted_ack"]})
        ok = all(r["all_verified"] and not r["dead"] and not r["double_accepted"] and r["reclaims"] > 0
                 and r["rec_p95_s"] == r["rec_p95_s"] and r["rec_p95_s"] <= 5.0 for r in rows)
        O5[f"{tree}|{sy}|{fl}"] = {"seeds": rows, "supported": ok}
    V["O5"] = O5
    cpu = {}
    for (tree, sy, n, h, arr, sh, fl, poll), seeds in g.items():
        if fl or arr != "uniform":
            continue
        cs = list(seeds.values())
        cpu[f"{tree}|{sy}|n{n}|H{h}|poll{poll}"] = {
            "host_cpu_limited_seeds": sum(c["host_cpu"]["host_cpu_limited"] for c in cs),
            "shard_cpu_cores_p50_med": st.median([c["host_cpu"]["shard_cpu_cores_p50"] for c in cs]),
            "shard_cpu_cores_max_max": max(c["host_cpu"]["shard_cpu_cores_max"] for c in cs),
            "load1_before_med": st.median([c["host_before"]["loadavg"][0] for c in cs]),
            "end_reasons": sorted({c["end_reason"] for c in cs})}
    V["host_cpu"] = cpu
    return V


def verdict_view(V):
    """Compact comparable view of the verdict-bearing fields (for sensitivity diffs)."""
    return {"O1": V["O1"]["supported"],
            "O2": {k: v["ceiling_by_H"] for k, v in V["O2"].items()},
            "O3": {k: {"worse_N": v["N_with_ge3_worse"], "headline": v["headline_not_competitive"]} for k, v in V["O3"].items()},
            "O4": {k: {m: r[m]["verdict"] for m in BETTER} for k, r in V["O4"].items()},
            "O5": {k: v["supported"] for k, v in V["O5"].items()}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a6", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--overlap", default="")
    ap.add_argument("--allow-partial", action="store_true")
    a = ap.parse_args()
    cells = load(a.a6)
    exp = expected_ids()
    missing = sorted(set(exp) - set(cells))
    extra = sorted(set(cells) - set(exp))
    notok = sorted(k for k, (c, _f) in cells.items() if c.get("status") != "ok")
    prov = defaultdict(set)
    for (tree, *_r), (c, _f) in cells.items():
        p = c.get("provenance", {})
        prov[tree].add((p.get("git_head", "")[:7], p.get("src_tree", "")[:7], p.get("host"), p.get("dirty")))
    sums = {str(Path(f).relative_to(a.a6)): hashlib.sha256(Path(f).read_bytes()).hexdigest() for (_c, f) in cells.values()}
    comp = {"expected": len(exp), "present": len(cells), "missing": [list(map(str, k)) for k in missing],
            "unexpected": [list(map(str, k)) for k in extra], "not_ok": [list(map(str, k)) for k in notok],
            "complete": not missing and not extra and not notok and len(cells) == 96,
            "provenance_per_tree": {t: sorted(map(list, v)) for t, v in prov.items()}}
    if not comp["complete"] and not a.allow_partial:
        print(json.dumps(comp, indent=1)[:2000])
        sys.exit("A6 incomplete (use --allow-partial only for dry-runs of this script)")
    V = {"completeness": comp, "raw_sha256": sums, "ALL": analyses(cells, set())}
    if a.overlap:
        ov = json.load(open(a.overlap))
        excl = {("opt" if c["tree"].startswith("opt") else "ctrl", c["cell"], 0.02) for c in ov["overlapped_a6_cells"]}
        V["EXCL_C0_OVERLAP"] = analyses(cells, excl)
        V["excluded_cells"] = sorted(map(list, excl))
        full, ex = verdict_view(V["ALL"]), verdict_view(V["EXCL_C0_OVERLAP"])
        V["c0_overlap_sensitivity"] = {"verdict_fields_that_change": {k: {"with": full[k], "without": ex[k]}
                                                                       for k in full if full[k] != ex[k]}}
    json.dump(V, open(a.out, "w"), indent=1, default=str)
    print("completeness:", {k: comp[k] for k in ("expected", "present", "complete")})
    print("O1", V["ALL"]["O1"]["supported"], "| O2", {k: v["ceiling_by_H"] for k, v in V["ALL"]["O2"].items()})
    print("O3 headline", {k: v["headline_not_competitive"] for k, v in V["ALL"]["O3"].items()})
    print("O5", {k: v["supported"] for k, v in V["ALL"]["O5"].items()})
    if "c0_overlap_sensitivity" in V:
        print("changes if C0-overlap cells excluded:", V["c0_overlap_sensitivity"]["verdict_fields_that_change"] or "none")


if __name__ == "__main__":
    main()
