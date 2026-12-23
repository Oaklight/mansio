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
        import random

        C, S = runner.Cell, runner.SEEDS
        cells = []
        if block == "a7_main":  # prereg X2/X3: main vs hub, N=128..1024, H=0 and 20N, 3 seeds
            cells = [C(s, n, seed, h) for n in (128, 256, 512, 1024) for s in ("mansio", "mansio_hub", "indexed_pl")
                     for h in ((0,) if n == 128 else (0, 20)) for seed in S]
        elif block == "a7_ablate":  # H=0. hub (1 poller, 8 DB threads/shard) vs db128 (1 poller, 128 DB threads/shard:
            # isolates bounded connections) vs thr (work on threads: isolates async work)
            cells = [C(s, n, seed, 0) for n in (256, 512, 1024)
                     for s in ("mansio_hub", "mansio_hub_db128", "mansio_hub_thr") for seed in S]
        elif block == "a7_wlock":  # run with PYTHONPATH=<wlock tree>/src: thread-per-agent + in-process write admission
            cells = [C("mansio", n, seed, h) for n in (256, 512, 1024) for h in (0, 20) for seed in S]
        elif block == "a7_h20":  # X2 coverage at H=20N: hub vs indexed_pl matched, interleaved (main data: coordinator ab-wlock4)
            cells = [C(s, n, seed, 20) for n in (512, 1024) for s in ("mansio_hub", "indexed_pl") for seed in S]
        elif block == "a7_faults":  # prereg X1 fault block: crash and pause with the hub
            cells = [C("mansio_hub", 128, seed, 0, fault=f) for f in ("crash", "pause") for seed in S]
        if cells:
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
