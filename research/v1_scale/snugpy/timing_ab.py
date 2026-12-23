"""Interleaved A/B timing of a candidate interpreter against baseline-ref (protocol 4b).

Per pair (order alternates): base run, candidate run, and a second base run (the control, so the baseline-vs-baseline
half-width is measured in the same session). Dimensions: startup_ms (wall of `-c pass`), rss_kib (ru_maxrss of the same
child, via wait4), throughput (dev kernels: calls per second inside one child; held-out kit: kernels.py reps).
Output JSON has raw samples and the ab_stats verdict per dimension. Runs only on the timing cores chosen by the caller
(taskset); this module does not pin or spawn builds."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from research.v1_scale.snugpy.live_backend import ab_stats

DEV_KERNEL = """
import sys, time
def a(n):
    s = 0
    for i in range(n):
        s += (i * i) % 7
    return s
def b(n):
    d = {}
    for i in range(n):
        d[str(i % 997)] = d.get(str(i % 997), 0) + i
    return len(d)
def c(n):
    return len(",".join(str(i) for i in range(n)).split(","))
t = time.perf_counter(); k = 0
while time.perf_counter() - t < 0.4:
    a(20000); b(20000); c(20000); k += 1
print(k / (time.perf_counter() - t))
"""
HELDOUT_DIR = Path(__file__).parent / "heldout"
HELDOUT_KERNELS = ("json", "regex", "sqlite", "zlib", "decimal", "heap", "ast", "csv")


def _child_env() -> dict:
    """Minimal env; LD_LIBRARY_PATH is passed through (identically for both sides) because the lambda10 baseline links the
    toolchain env's shared libs (protocol amendment 1); bytecode writes are off."""
    env = {"PATH": os.environ.get("PATH", ""), "LC_ALL": "C", "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1"}
    if os.environ.get("LD_LIBRARY_PATH"):
        env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
    return env


def _run(py: str, args: list[str]) -> tuple[float, float, str, int]:
    t0 = time.perf_counter()
    p = subprocess.Popen([py, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                         env=_child_env())
    out = p.stdout.read()
    _, status, ru = os.wait4(p.pid, 0)
    return (time.perf_counter() - t0) * 1000.0, float(ru.ru_maxrss), out, os.waitstatus_to_exitcode(status)


def measure_dev(py: str) -> dict:
    ms, rss, _, rc = _run(py, ["-c", "pass"])
    _, _, out, rc2 = _run(py, ["-c", DEV_KERNEL])
    if rc or rc2:
        raise RuntimeError("workload failed")
    return {"startup_ms": ms, "rss_kib": rss, "throughput": float(out.strip())}


def measure_heldout(py: str) -> dict:
    t = 0.0
    for k in HELDOUT_KERNELS:
        t0 = time.perf_counter()
        _, _, out, rc = _run(py, [str(HELDOUT_DIR / "kernels.py"), k, "2"])
        if rc != 0 or " OK " not in out:
            raise RuntimeError(f"held-out kernel {k} failed: {out.strip()[:80]}")
        t += time.perf_counter() - t0
    return {"throughput": len(HELDOUT_KERNELS) * 2 / t}


def run_pairs(cand: str, base: str, pairs: int, workloads: str, measure=None) -> dict:
    measure = measure or (measure_dev if workloads == "dev" else measure_heldout)
    samples: dict[str, dict[str, list[float]]] = {}
    for i in range(pairs):
        order = ("base", "cand", "control") if i % 2 == 0 else ("cand", "base", "control")
        for who in order:
            r = measure(cand if who == "cand" else base)
            for dim, v in r.items():
                samples.setdefault(dim, {"base": [], "cand": [], "control": []})[who].append(v)
    out = {}
    for dim, s in samples.items():
        out[dim] = dict(ab_stats(s["base"], s["cand"], s["control"], higher_better=(dim == "throughput")),
                        samples=s)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cand", required=True)
    ap.add_argument("--base", required=True)
    ap.add_argument("--pairs", type=int, default=10)
    ap.add_argument("--workloads", choices=["dev", "heldout"], default="dev")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = run_pairs(a.cand, a.base, a.pairs, a.workloads)
    tmp = a.out + ".tmp"
    Path(tmp).write_text(json.dumps(res))
    os.replace(tmp, a.out)
    print(json.dumps({k: {x: v[x] for x in ("delta", "hw", "control_hw", "significant")} for k, v in res.items()}))


if __name__ == "__main__":
    sys.exit(main())
