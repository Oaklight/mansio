#!/usr/bin/env python3
"""Summarize Phase B cell JSON files: median over repeats, worst status wins."""

import json
import statistics
import sys
from collections import defaultdict

ORDER = {"FAILED": 0, "PARTIAL": 1, "OK": 2}
groups = defaultdict(list)


def f(xs):
    return "FAILED" if not xs else f"{statistics.median(xs):.1f}"


for path in sys.argv[1:]:
    with open(path) as fh:
        cells = json.load(fh)["cells"]
    for c in cells:
        groups[(c["tokens"], c["concurrency"], c["mode"])].append(c)
print(
    "| tokens | conc | mode | repeats | status | ok/req (sum) | err+timeout+incomplete | rps_ok median [min-max] | p50 ms median | p95 ms median | srv CPU % |"
)
print("|---:|---:|---|---:|---|---|---|---|---|---|---:|")
for (n, conc, mode), cs in sorted(groups.items()):
    status = min((c["status"] for c in cs), key=ORDER.get)
    ok = sum(c["ok"] for c in cs)
    req = sum(c["requested"] for c in cs)
    bad = sum(c["http_error"] + c["timeout"] + c["other_error"] + c["incomplete"] for c in cs)
    r = [c["rps_ok"] for c in cs if "rps_ok" in c]
    p50 = [c["lat_ms"]["p50"] for c in cs if "lat_ms" in c]
    p95 = [c["lat_ms"]["p95"] for c in cs if "lat_ms" in c]
    rr = "FAILED" if not r else f"{statistics.median(r):.1f} [{min(r):.1f}-{max(r):.1f}]"
    print(
        f"| {n} | {conc} | {mode} | {len(cs)} | {status} | {ok}/{req} | {bad} | {rr} | {f(p50)} | {f(p95)} | {statistics.median(c['server_cpu_pct'] for c in cs):.0f} |"
    )
