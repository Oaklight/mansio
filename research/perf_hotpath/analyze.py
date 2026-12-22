#!/usr/bin/env python3
"""Analysis for the hot-path study (rules in PREREGISTRATION.md).

    analyze.py --bench HOST:LABEL:PATH ... --rq2 HOST:LABEL:PATH ... --out DIR

LABEL is the source tree of the run (``orig`` = 3bd4c64 src, ``opt`` = PR src).
"""

from __future__ import annotations

import argparse
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

from research.perf_hotpath.metrics import pct, ready_backlog


def med(xs: list[float]) -> float | None:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def boot_ci(xs: list[float], seed: int = 20261221, n: int = 5000) -> list[float] | None:
    if not xs:
        return None
    rng = random.Random(seed)
    meds = sorted(statistics.median(rng.choices(xs, k=len(xs))) for _ in range(n))
    return [meds[int(0.025 * n)], meds[int(0.975 * n) - 1]]


def system(protocol: str, label: str) -> str:
    return f"mansio@{label}" if protocol == "mansio" else protocol


def fmt(x: Any, nd: int = 2) -> str:
    return "–" if x is None else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


# --------------------------------------------------------------------- bench
def analyze_bench(runs: list[tuple[str, str, dict]]) -> tuple[dict, list[str]]:
    out: dict[str, Any] = {}
    md: list[str] = []
    for scen in ("s1", "s2", "s3"):
        groups: dict[tuple, list[dict]] = defaultdict(list)
        for host, label, d in runs:
            for r in d.get(scen, []):
                key = (host, system(r["protocol"], label), r.get("history"), r.get("idle_agents"),
                       r.get("n_agents") if scen == "s3" else None)
                groups[key].append(r)
        table = []
        for key, rs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            host, sysname, hist, idle, na = key
            row = {
                "host": host, "system": sysname, "history": hist, "idle_agents": idle,
                "agents": na, "seeds": len(rs),
                "claim_hit_p50": med([r["claim_hit_ms"]["p50"] for r in rs]),
                "claim_hit_p95": med([r["claim_hit_ms"]["p95"] for r in rs]),
                "claim_hit_p99": med([r["claim_hit_ms"]["p99"] for r in rs]),
                "claim_miss_p50": med([r["claim_miss_ms"]["p50"] for r in rs]),
                "claim_miss_p99": med([r["claim_miss_ms"]["p99"] for r in rs]),
                "lock_retry_sleeps": med([r["lock"]["lock_retry_sleeps"] for r in rs]),
                "lock_wait_ms": med([r["lock"]["lock_wait_ms"] for r in rs]),
            }
            if scen != "s1":
                row.update({
                    "throughput_tps": med([r["throughput_tps"] for r in rs]),
                    "verified_min": min(r["verified"] for r in rs),
                    "n_tasks": rs[0]["n_tasks"],
                    "cpu_ms": med([r["cpu_ms"] for r in rs]),
                    "ready_wait_p95": med([r["ready_backlog"]["ready_wait_ms"]["p95"] for r in rs]),
                    "ready_wait_p99": med([r["ready_backlog"]["ready_wait_ms"]["p99"] for r in rs]),
                    "max_project_ready_wait": med([r["ready_backlog"]["max_project_ready_wait_ms"] for r in rs]),
                    "idle_with_ready_fraction": med([r["ready_backlog"]["idle_with_ready_fraction"] for r in rs]),
                })
            table.append(row)
        out[scen] = table
        md.append(f"\n### {scen.upper()}\n")
        cols = ["host", "system", "history", "idle_agents", "agents", "claim_hit_p50", "claim_hit_p95",
                "claim_hit_p99", "claim_miss_p50", "claim_miss_p99", "lock_retry_sleeps", "lock_wait_ms"]
        if scen != "s1":
            cols += ["throughput_tps", "verified_min", "cpu_ms", "ready_wait_p95", "idle_with_ready_fraction"]
        md.append("| " + " | ".join(cols) + " |")
        md.append("|" + "---|" * len(cols))
        for row in table:
            md.append("| " + " | ".join(fmt(row.get(c), 3 if "fraction" in c else 2) for c in cols) + " |")
    # P2 / P3 and knee
    verdicts: dict[str, Any] = {}
    for host in sorted({k[0] for k in groups} | {h for h, _, _ in runs}):
        v: dict[str, Any] = {}
        for sysname in sorted({r["system"] for r in out.get("s1", []) if r["host"] == host}):
            rows = {r["history"]: r for r in out["s1"] if r["host"] == host and r["system"] == sysname}
            if 0 in rows and 50000 in rows and rows[0]["claim_hit_p50"]:
                v.setdefault("P2_ratio_hit_p50_H50000_over_H0", {})[sysname] = (
                    rows[50000]["claim_hit_p50"] / rows[0]["claim_hit_p50"])
        s2 = {(r["system"], r["idle_agents"]): r for r in out.get("s2", []) if r["host"] == host}
        for sysname in sorted({k[0] for k in s2}):
            if (sysname, 0) in s2 and (sysname, 32) in s2:
                a, b = s2[(sysname, 0)], s2[(sysname, 32)]
                v.setdefault("P3_throughput_I32_over_I0", {})[sysname] = (
                    b["throughput_tps"] / a["throughput_tps"] if a["throughput_tps"] else None)
                v.setdefault("P3_lock_retry_sleeps_I32", {})[sysname] = b["lock_retry_sleeps"]
        knees: dict[str, Any] = {}
        for sysname in sorted({r["system"] for r in out.get("s3", []) if r["host"] == host}):
            for hist in sorted({r["history"] for r in out["s3"]}):
                pts = {r["agents"]: r["throughput_tps"] for r in out["s3"]
                       if r["host"] == host and r["system"] == sysname and r["history"] == hist}
                knee = None
                for a in sorted(pts):
                    if 2 * a in pts and pts[a] and pts[2 * a] < 1.10 * pts[a]:
                        knee = a
                        break
                knees[f"{sysname}|H={hist}"] = {"knee_A": knee, "throughput_by_A": dict(sorted(pts.items()))}
        v["S3_knee"] = knees
        verdicts[host] = v
    out["verdicts"] = verdicts
    return out, md


# ----------------------------------------------------------------------- rq2
def trial_extra(t: dict) -> dict[str, float | None]:
    deps = {x["id"]: x["deps"] for x in t["tasks"]}
    proj = {x["id"]: x["project"] for x in t["tasks"]}
    ev = []
    hit = []
    for e in t["events"]:
        if e["op"] == "claim":
            ev.append({"op": "claim", "task_id": e["task"], "agent": e["agent"], "ts_ns": int(e["rel_ms"] * 1e6)})
            hit.append(e["rel_ms"] - e["start_rel_ms"])
        else:
            ev.append({"op": "done", "task_id": e["task"], "agent": e["agent"],
                       "done_start_ns": int(e["start_rel_ms"] * 1e6), "ts_ns": int(e["rel_ms"] * 1e6)})
    end = max((e["ts_ns"] for e in ev if e["op"] == "done"), default=0)
    rb = ready_backlog(deps, proj, t["membership"], ev, 0, end)
    return {
        "ready_wait_p95_ms": rb["ready_wait_ms"]["p95"],
        "idle_with_ready_fraction": rb["idle_with_ready_fraction"],
        "claim_hit_p50_ms": pct(hit, 0.5), "claim_hit_p95_ms": pct(hit, 0.95), "claim_hit_p99_ms": pct(hit, 0.99),
    }


METRICS = {
    "max_project_starvation_gap_ms": "max_project_starvation_gap_ms",
    "wait_p95_ms": "wait_p95_ms",
    "tasks_per_s": "tasks_per_s",
    "cpu_ms": "cpu_ms",
}
PAIRS = [
    ("mansio@opt", "minimal_project_tuned", "PRIMARY"),
    ("mansio@opt", "minimal_project", "secondary"),
    ("mansio@opt", "fair_sqlite_tuned", "secondary"),
    ("mansio@opt", "fair_sqlite", "secondary"),
    ("mansio@opt", "mansio@orig", "secondary"),
    ("mansio@orig", "minimal_project", "orig-code H3 re-replication"),
]


def analyze_rq2(runs: list[tuple[str, str, dict]]) -> tuple[dict, list[str]]:
    cells: dict[tuple, dict[str, dict]] = defaultdict(dict)  # (host,profile,seed) -> system -> values
    for host, label, d in runs:
        for t in d["trials"]:
            m = t["metrics"]
            vals = {k: m.get(v) for k, v in METRICS.items()}
            vals.update(trial_extra(t))
            vals["verified"] = m["tasks_verified"]
            vals["viol"] = m["isolation_violations_total"] + m["correctness_violations_total"]
            vals["tasks_total"] = m["tasks_total"]
            name = system(t["protocol"], label)
            # originals run in both trees: keep the run adjacent to the mansio under test
            key = (host, t["profile"], t["seed"])
            if t["protocol"] != "mansio" and not t["protocol"].endswith("_tuned"):
                name = f"{t['protocol']}[{label}]"
            cells[key][name] = vals
    out: dict[str, Any] = {"medians": {}, "paired": {}, "h3prime": {}}
    md: list[str] = []
    hosts = sorted({k[0] for k in cells})
    allm = list(METRICS) + ["ready_wait_p95_ms", "idle_with_ready_fraction",
                            "claim_hit_p50_ms", "claim_hit_p95_ms", "claim_hit_p99_ms"]
    for host in hosts:
        systems = sorted({s for k, v in cells.items() if k[0] == host for s in v})
        md.append(f"\n#### RQ2 replication medians — {host}\n")
        md.append("| system | n | verified | viol | " + " | ".join(allm) + " |")
        md.append("|" + "---|" * (4 + len(allm)))
        for s in systems:
            vs = [v[s] for k, v in cells.items() if k[0] == host and s in v]
            out["medians"][f"{host}|{s}"] = {m: med([x[m] for x in vs]) for m in allm}
            md.append(f"| {s} | {len(vs)} | {min(x['verified'] for x in vs)}/{vs[0]['tasks_total']} | "
                      f"{sum(x['viol'] for x in vs)} | " +
                      " | ".join(fmt(out["medians"][f"{host}|{s}"][m]) for m in allm) + " |")
        for a, b, role in PAIRS:
            deltas: dict[str, list[float]] = defaultdict(list)
            for k, v in cells.items():
                if k[0] != host:
                    continue
                # pair a with b from the same run label when b is label-suffixed
                bn = next((s for s in v if s == b or s.startswith(b + "[opt]")), None) \
                    if a == "mansio@opt" else next((s for s in v if s == b or s.startswith(b + "[orig]")), None)
                if a in v and bn:
                    for m in allm:
                        if v[a][m] is not None and v[bn][m] is not None:
                            deltas[m].append(v[a][m] - v[bn][m])
            if not deltas:
                continue
            rec = {m: {"median": med(xs), "ci95": boot_ci(xs), "n": len(xs)} for m, xs in deltas.items()}
            out["paired"][f"{host}|{a} - {b}"] = {"role": role, **rec}
        md.append(f"\n#### Paired median deltas (A − B), 95% bootstrap CI — {host}\n")
        md.append("| A − B | role | " + " | ".join(allm) + " |")
        md.append("|" + "---|" * (2 + len(allm)))
        for key, rec in out["paired"].items():
            if not key.startswith(host + "|"):
                continue
            md.append(f"| {key.split('|', 1)[1]} | {rec['role']} | " + " | ".join(
                f"{fmt(rec[m]['median'])} [{fmt(rec[m]['ci95'][0])}, {fmt(rec[m]['ci95'][1])}]" if m in rec else "–"
                for m in allm) + " |")
    # H3' decision (primary pair, every host)
    ok_hosts = {}
    for host in hosts:
        rec = out["paired"].get(f"{host}|mansio@opt - minimal_project_tuned")
        if not rec:
            continue
        ok_hosts[host] = (rec["max_project_starvation_gap_ms"]["median"] < 0
                          and rec["wait_p95_ms"]["median"] < 0
                          and rec["tasks_per_s"]["median"] >= 0)
    out["h3prime"] = {"per_host_conditions_met": ok_hosts,
                      "verdict": "supported" if ok_hosts and all(ok_hosts.values()) else "not supported"}
    md.append(f"\n**H3′ (preregistered decision rule, primary pair `mansio@opt − minimal_project_tuned`): "
              f"{out['h3prime']['verdict']}** — per-host conditions met: {ok_hosts}\n")
    return out, md


def _parse(spec: str) -> tuple[str, str, dict]:
    host, label, path = spec.split(":", 2)
    return host, label, json.loads(Path(path).read_text())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", nargs="*", default=[])
    ap.add_argument("--rq2", nargs="*", default=[])
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {}
    md: list[str] = ["# Hot-path study — generated summary\n"]
    if a.bench:
        s, m = analyze_bench([_parse(x) for x in a.bench])
        summary["bench"] = s
        md += ["## Bench (S1–S3), medians over seeds"] + m
    if a.rq2:
        s, m = analyze_rq2([_parse(x) for x in a.rq2])
        summary["rq2"] = s
        md += ["\n## H3′ replication (RQ2 matched workload)"] + m
    (a.out / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    (a.out / "SUMMARY.md").write_text("\n".join(md) + "\n")
    print(f"wrote {a.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
