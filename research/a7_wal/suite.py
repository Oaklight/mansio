"""Interleaved A/B driver for the A7 WAL study (lambda10 only).

    python -m research.a7_wal.suite --out DIR --variants base,ac4000 --ns 512 \
        --hs 20 --seeds 1 [--dry-run]

Cells of all variants are shuffled with a fixed seed so drift hits every variant alike.
Each cell is one `runner cell` subprocess pinned with taskset/nice like A6.
"""

from __future__ import annotations

import argparse
import itertools
import os
import random
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]  # research/a7_wal/suite.py -> repo root


def plan(variants, ns, hs, seeds, order_seed=20261223):
    cells = [
        (v, n, h, s) for v, n, h, s in itertools.product(variants, ns, hs, seeds)
    ]
    random.Random(order_seed).shuffle(cells)
    return cells


def out_glob(n, h, s):
    return f"mansio-n{n}-h{h}-*-s{s}*.json"


def cell_cmd(py, cpus, n, s, h, d):
    return [
        "taskset", "-c", cpus, "nice", "-n", "10", py, "-m", "research.a7_wal.run",
        "--system", "mansio", "--n", str(n), "--seed", str(s), "--hist-per-agent", str(h),
        "--out", str(d),
    ]


def cell_env(variant):
    return dict(
        os.environ, A7_VARIANT=variant, A7_WORKROOT="/var/tmp/pding/a7/work-wal",
        PYTHONPATH=f"{REPO / 'src'}:{REPO}",
    )


def preflight(py) -> None:
    """Fail before any cell if the tree cannot import the harness (cwd/PYTHONPATH check)."""
    r = subprocess.run(
        [py, "-c", "import research.a7_wal.run, mansio_v1"], cwd=REPO, env=cell_env("base"),
        capture_output=True, text=True,
    )
    if r.returncode:
        raise SystemExit(f"preflight failed (repo={REPO}): {r.stderr.strip()[-300:]}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--variants", required=True)
    ap.add_argument("--ns", default="512")
    ap.add_argument("--hs", default="20")
    ap.add_argument("--seeds", type=int, default=1)
    ap.add_argument("--cpus", default="0-11")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    from research.v1_scale.hostguard import require_lambda10

    if not a.dry_run:
        require_lambda10("a7.suite")
    seeds = [20261201 + i for i in range(a.seeds)]
    cells = plan(
        a.variants.split(";"),
        [int(x) for x in a.ns.split(",")],
        [int(x) for x in a.hs.split(",")],
        seeds,
    )
    out = Path(a.out)
    failures: list = []
    if not a.dry_run:
        preflight(sys.executable)
    for v, n, h, s in cells:
        d = out / v.replace(",", "+")
        print(f"{time.strftime('%H:%M:%S')} {v} n={n} h={h} seed={s}", flush=True)
        if a.dry_run:
            continue
        d.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(cell_cmd(sys.executable, a.cpus, n, s, h, d), cwd=REPO, env=cell_env(v))
        got = sorted(d.glob(out_glob(n, h, s)))
        if r.returncode or not got:
            failures.append((v, n, h, s, r.returncode))
            print(f"  CELL FAILED rc={r.returncode} outputs={len(got)}", flush=True)
    if failures:
        print("FAILED CELLS:", failures, flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
