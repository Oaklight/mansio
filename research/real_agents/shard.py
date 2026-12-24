"""Shard process: runs G logical agent identities as threads inside ONE process, each executing the unchanged Stage D
`agent_d.main(cfg)` (own claim/fence, transcript, workspace, event log). Identities per process = G, so 128 identities need
128/G processes instead of 128. Model calls stay bounded by the cross-process limiter (`--limit`), not by G.
Usage: python -m research.real_agents.shard CFG_PATH [CFG_PATH ...]   (waits for each cfg file to appear)"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path

from research.v1_scale.stage_d import agent_d


def run(paths: list[str], wait_s: float = 60.0) -> int:
    errs: list[str] = []

    def one(p: str) -> None:
        t_end = time.time() + wait_s
        while not Path(p).exists() and time.time() < t_end:
            time.sleep(0.05)
        try:
            agent_d.main(p)
        except BaseException:  # a crashed identity must be visible, not silent
            errs.append(f"{p}: {traceback.format_exc()}")
            traceback.print_exc()

    ths = [threading.Thread(target=one, args=(p,), name=Path(p).stem, daemon=True) for p in paths]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
