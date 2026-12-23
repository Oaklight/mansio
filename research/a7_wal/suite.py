"""Interleaved A/B driver for the A7 WAL study (lambda10 only).

    python -m research.v1_scale.a7.suite --out DIR --variants base,ac4000 --ns 512 \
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

REPO = Path(__file__).resolve().parents[3]


def plan(variants, ns, hs, seeds, order_seed=20261223):
    cells = [
        (v, n, h, s) for v, n, h, s in itertools.product(variants, ns, hs, seeds)
    ]
    random.Random(order_seed).shuffle(cells)
    return cells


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
    for v, n, h, s in cells:
        d = out / v.replace(",", "+")
        print(f"{time.strftime('%H:%M:%S')} {v} n={n} h={h} seed={s}", flush=True)
        if a.dry_run:
            continue
        d.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, A7_VARIANT=v, A7_WORKROOT="/var/tmp/pding/a7/work-wal", PYTHONPATH=f"{REPO / 'src'}:{REPO}")
        cmd = [
            "taskset", "-c", a.cpus, "nice", "-n", "10", sys.executable, "-m",
            "research.a7_wal.run", "--system", "mansio", "--n", str(n),
            "--seed", str(s), "--hist-per-agent", str(h), "--out", str(d),
        ]
        subprocess.run(cmd, cwd=REPO, env=env, check=False)


if __name__ == "__main__":
    main()
