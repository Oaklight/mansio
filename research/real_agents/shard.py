"""Shard process: runs G logical agent identities as threads inside ONE process, each executing the unchanged Stage D
`agent_d.main(cfg)` (own claim/fence, transcript, workspace, event log). Identities per process = G, so 128 identities need
128/G processes instead of 128. Model calls stay bounded by the cross-process limiter (`--limit`), not by G.
Usage: python -m research.real_agents.shard CFG_PATH [CFG_PATH ...]   (waits for each cfg file to appear)"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import threading
import time
import traceback
from pathlib import Path

from research.v1_scale.stage_c.client import BudgetExceeded
from research.v1_scale.stage_d import agent_d

_CALL_BUDGET = "MANSIO_REAL_AGENTS_CALL_BUDGET"
_CALL_CAP = "MANSIO_REAL_AGENTS_CALL_CAP"


def install_call_budget() -> None:
    """Reserve each model call under a cross-process lock before governed_chat can do network I/O."""
    path = os.environ.get(_CALL_BUDGET)
    cap_raw = os.environ.get(_CALL_CAP)
    if not path or not cap_raw:
        return
    cap = int(cap_raw)
    if cap < 1:
        raise ValueError("real_agents call cap must be positive")
    budget = Path(path)
    budget.parent.mkdir(parents=True, exist_ok=True)
    original = agent_d.governed_chat

    def bounded(*args, **kwargs):
        with (budget.parent / (budget.name + ".lock")).open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                calls = json.loads(budget.read_text()).get("calls", 0) if budget.exists() else 0
                if calls >= cap:
                    raise BudgetExceeded(f"scientific model-call cap {cap} would be exceeded")
                tmp = budget.with_name(f".{budget.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps({"calls": calls + 1, "cap": cap}) + "\n")
                os.replace(tmp, budget)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        return original(*args, **kwargs)

    agent_d.governed_chat = bounded


def run(paths: list[str], wait_s: float = 60.0) -> int:
    install_call_budget()
    errs: list[str] = []

    def one(p: str) -> None:
        t_end = time.time() + wait_s
        cfg = None
        while cfg is None and time.time() < t_end:  # run_d writes the cfg non-atomically: wait for a parseable file
            try:
                cfg = json.loads(Path(p).read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
        try:
            if cfg is None:
                raise RuntimeError(f"cfg never became readable: {p}")
            agent_d.main(p)
        except BaseException:  # a crashed identity must be visible, not silent
            tb = traceback.format_exc()
            errs.append(f"{p}: {tb}")
            traceback.print_exc()
            record = {"ev": "identity_error", "agent": cfg.get("agent") if isinstance(cfg, dict) else None,
                      "t": time.time(), "error": tb[-1500:], "config": p}
            try:
                log = cfg["log"] if isinstance(cfg, dict) else p + ".error"
                if not isinstance(log, str):
                    raise TypeError("cfg log must be a path string")
                with open(log, "a") as f:
                    f.write(json.dumps(record) + "\n")
            except (OSError, KeyError, TypeError):
                traceback.print_exc()
            finally:
                error_dir = os.environ.get("MANSIO_REAL_AGENTS_ERROR_DIR")
                prefix = os.environ.get("MANSIO_REAL_AGENTS_ERROR_PREFIX")
                if error_dir and prefix:
                    identity = Path(p).name.removeprefix("agent").removesuffix(".cfg.json")
                    sidecar = Path(error_dir) / f"{prefix}.agent{identity}.error.jsonl"
                    try:
                        with sidecar.open("a") as f:
                            f.write(json.dumps(record) + "\n")
                    except OSError:
                        traceback.print_exc()

    ths = [threading.Thread(target=one, args=(p,), name=Path(p).stem, daemon=True) for p in paths]
    for t in ths:
        t.start()
    for t in ths:
        t.join()
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
