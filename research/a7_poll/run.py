"""Driver: v1_scale runner + hub systems + optional SQL-trace counters, without editing v1_scale."""

from __future__ import annotations

import os
import subprocess
import sys

import research.v1_scale.queues as queues
import research.v1_scale.runner as runner
from research.a7_poll.shard import HUB_SYSTEMS

_orig_make = queues.make_system


def make_system(name, db, lease_ms):
    return _orig_make("mansio" if name in HUB_SYSTEMS else name, db, lease_ms)


def main() -> None:
    queues.make_system = make_system
    orig_matrix = runner.matrix

    def matrix(block):
        if block == "a7":  # matched A/B: baseline vs hub variants, N=256/512/1024, H=0 and 20N
            cells = [
                runner.Cell(s, n, seed, h)
                for n in (256, 512, 1024)
                for s in ("mansio", "mansio_hub", "mansio_hub_thr")
                for h in (0, 20)
                for seed in runner.SEEDS[:2]
            ]
            import random
            random.Random(20261223).shuffle(cells)
            return cells
        return orig_matrix(block)

    runner.matrix = matrix
    runner.make_system = make_system
    real_popen = subprocess.Popen

    def popen(args, *a, **kw):
        if isinstance(args, list) and "research.v1_scale.shard" in args:
            import json
            cfg = json.load(open(args[-1]))
            if cfg["system"] in HUB_SYSTEMS:
                args = [x.replace("research.v1_scale.shard", "research.a7_poll.shard") for x in args]
        return real_popen(args, *a, **kw)

    subprocess.Popen = popen
    sys.argv[0] = "research.a7_poll.run"
    runner.main() if hasattr(runner, "main") else None


if __name__ == "__main__":
    main()
