#!/usr/bin/env python3
"""Median-over-reps comparison of two bench.py result files: analyze.py before.json after.json"""
import json, statistics as st, sys
from collections import defaultdict

def load(p):
    g = defaultdict(list)
    for r in json.load(open(p))["results"]:
        c = r["cfg"]
        g[(c["kind"], c["agents"], c["shape"], c["bytes"])].append(r)
    return g

b, a = load(sys.argv[1]), load(sys.argv[2])
m = lambda rs, f: st.median(f(r) for r in rs)
print("| kind | agents | shape | bytes | tput/s before→after | claim p50 ms | claim p99 ms | ack p99 ms | busy retries | RSS MB | invariants ok |")
print("|---|---|---|---|---|---|---|---|---|---|---|")
for k in sorted(b, key=lambda k: (k[0] != "matrix", k)):
    if k not in a: continue
    x, y = b[k], a[k]
    f = lambda g: (lambda s: f"{m(x,g):.1f}→{m(y,g):.1f}")(0)
    ok = all(r["invariants"]["ok"] for r in x + y)
    print(f"| {k[0]} | {k[1]} | {k[2]} | {k[3]} | {f(lambda r:r['throughput_msgs_per_s'])} | "
          f"{f(lambda r:r['ms']['claim']['p50'])} | {f(lambda r:r['ms']['claim']['p99'])} | "
          f"{f(lambda r:r['ms']['ack']['p99'])} | {f(lambda r:r['busy_retries'])} | "
          f"{f(lambda r:r['rss_mb_sum'])} | {ok} |")
