"""Driver: v1_scale runner plus A7-batch blocks and group-commit systems (v1_scale unedited).

Blocks (preregistered by the coordinator: N in 256/512/1024, H in 0/20N, 3 seeds):
  a7b_base    system ``mansio``       (run on BOTH the baseline tree and the candidate tree)
  a7b_gc      systems mansio_gc0, mansio_gc2 (candidate tree only)
  a7b_faults  crash/pause at N=128 for mansio and mansio_gc0 (X1 gate)
"""

from __future__ import annotations

import json
import random
import subprocess

import research.v1_scale.queues as queues
import research.v1_scale.runner as runner
from research.a7_batch.systems import GC_SYSTEMS, make_system


def main() -> None:
    queues.make_system = make_system
    runner.make_system = make_system
    orig_matrix = runner.matrix

    def matrix(block):
        C, S = runner.Cell, runner.SEEDS
        cells = []
        if block == "a7b_base":
            cells = [C("mansio", n, s, h) for n in (256, 512, 1024) for h in (0, 20) for s in S]
        elif block == "a7b_gc":
            cells = [
                C(sy, n, s, h) for n in (256, 512, 1024) for sy in GC_SYSTEMS for h in (0, 20) for s in S
            ]
        elif block == "a7b_faults":
            cells = [C(sy, 128, s, 0, fault=f) for f in ("crash", "pause") for sy in ("mansio", "mansio_gc0") for s in S]
        if cells:
            random.Random(20261223).shuffle(cells)
            return cells
        return orig_matrix(block)

    runner.matrix = matrix
    real_popen = subprocess.Popen

    def popen(args, *a, **kw):
        if isinstance(args, list) and "research.v1_scale.shard" in args:
            cfg = json.load(open(args[-1]))
            if cfg["system"] in GC_SYSTEMS:
                args = [x.replace("research.v1_scale.shard", "research.a7_batch.shard") for x in args]
        return real_popen(args, *a, **kw)

    subprocess.Popen = popen
    runner.main()


if __name__ == "__main__":
    main()
