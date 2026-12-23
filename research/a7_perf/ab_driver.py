"""Interleaved matched A/B driver for A7 (lambda10 only; run inside slot.sh).

    python ab_driver.py --arms main=/var/tmp/pding/a7/trees/main-X,wlock=/var/tmp/pding/a7/trees/wlock-Y \
        --ns 256 --hs 0,20 --seeds 20261222,20261223,20261224 --out /var/tmp/pding/a7/raw/<name>

Runs the unmodified ``research.v1_scale.runner cell`` of each arm's own tree (the harness is identical across trees;
check with ``git diff``), one cell at a time, arms interleaved per (N, H, seed) with a deterministic shuffled order.
Resumable: a cell whose JSON exists is skipped, so a restart never repeats finished work.
"""

from __future__ import annotations

import argparse
import os
import random
import socket
import subprocess
import sys
import time
from pathlib import Path

PY = sys.executable


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--arms", required=True, help="name=tree,name=tree")
    ap.add_argument("--ns", required=True)
    ap.add_argument("--hs", default="0")
    ap.add_argument("--seeds", default="20261222,20261223,20261224")
    ap.add_argument("--system", default="mansio")
    ap.add_argument("--poll-s", type=float, default=0.0, help="0 = harness default (20 ms)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--order-seed", type=int, default=20261223)
    a = ap.parse_args()
    if socket.gethostname() != "lambda10" and os.environ.get("MANSIO_ALLOW_LOCAL_SMOKE") != "1":
        raise SystemExit("A7 A/B runs only on lambda10")
    arms = dict(x.split("=", 1) for x in a.arms.split(","))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log = (out / "driver.log").open("a")
    rng = random.Random(a.order_seed)
    groups = [(int(n), int(h), int(s)) for n in a.ns.split(",") for h in a.hs.split(",")
              for s in a.seeds.split(",")]
    rng.shuffle(groups)
    for n, h, seed in groups:
        order = list(arms)
        rng.shuffle(order)
        for arm in order:
            dest = out / arm
            dest.mkdir(exist_ok=True)
            cid = f"{a.system}-n{n}-h{h}-s{seed}"
            marker = dest / f"{cid}.done"
            if marker.exists():
                continue
            cmd = ["taskset", "-c", "0-11", "nice", "-n", "10", PY, "-m", "research.v1_scale.runner", "cell",
                   "--system", a.system, "--n", str(n), "--seed", str(seed), "--hist-per-agent", str(h),
                   "--out", str(dest / cid)]
            env = dict(os.environ, PYTHONPATH="src:.", PYTHONDONTWRITEBYTECODE="1")
            t0 = time.time()
            print(f"{time.strftime('%FT%TZ', time.gmtime())} start {arm} {cid} load={os.getloadavg()[0]:.1f}",
                  file=log, flush=True)
            rc = subprocess.run(cmd, cwd=arms[arm], env=env, check=False).returncode
            print(f"{time.strftime('%FT%TZ', time.gmtime())} end {arm} {cid} rc={rc} wall={time.time()-t0:.0f}s",
                  file=log, flush=True)
            if rc == 0:
                marker.write_text("ok")
    print("AB_DONE", file=log, flush=True)


if __name__ == "__main__":
    main()
