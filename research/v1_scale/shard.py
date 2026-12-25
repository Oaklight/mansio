"""Worker process: hosts logical agents (one thread each) or the arrival producer.

Run only by runner.py: ``python -m research.v1_scale.shard <config.json>``.
The worker loop mirrors ``mansio_v1.scheduler.BipartiteScheduler.worker`` (rotate over the
agent's projects, claim, work, done, 20 ms idle sleep), without its early-stop heuristics.
"""

from __future__ import annotations

import json
import math
import os
import resource
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

from research.v1_scale.queues import LOCK_STATS, StaleAck, make_system
from research.v1_scale.workload import Params, build, output_of

BIN_RATIO = 1.05
BIN_FLOOR = 1e-6
N_BINS = 480
_DUMP_LOCK = threading.RLock()


class Hist:
    def __init__(self) -> None:
        self.c = [0] * N_BINS
        self.n = 0
        self.sum = 0.0
        self.max = 0.0

    def add(self, x: float) -> None:
        i = (
            0
            if x <= BIN_FLOOR
            else min(N_BINS - 1, int(math.log(x / BIN_FLOOR) / math.log(BIN_RATIO)))
        )
        self.c[i] += 1
        self.n += 1
        self.sum += x
        self.max = max(self.max, x)

    def dump(self) -> dict:
        return {
            "n": self.n,
            "sum": self.sum,
            "max": self.max,
            "bins": {str(i): v for i, v in enumerate(self.c) if v},
        }


class Stats:
    def __init__(self) -> None:
        self.h = {k: Hist() for k in ("claim_hit", "claim_empty", "done", "dep_fetch", "enqueue")}
        self.claims: list[
            list
        ] = []  # [task, agent, attempt, fence, t_claim_return, t_ack_start, t_ack_end, ack]
        self.errors: dict[str, int] = {}
        self.polls = 0
        self.lock = threading.RLock()
        self.claim_log = None  # append-only jsonl, set for shard role

    def err(self, k: str) -> None:
        with self.lock:
            self.errors[k] = self.errors.get(k, 0) + 1


def _wait_until(t: float) -> None:
    while True:
        d = t - time.time()
        if d <= 0:
            return
        time.sleep(min(d, 0.05))


def run_agent(aid, projects, sysq, wl_spec, params, stats, stop, poll_s):
    h = sysq.handle()
    n = len(projects)
    rot = 0
    while not stop.is_set():
        got = None
        for k in range(n):
            proj = projects[(rot + k) % n]
            t0 = time.perf_counter()
            try:
                got = h.claim(aid, proj)
            except Exception as exc:  # noqa: BLE001
                stats.err("claim:" + type(exc).__name__)
                got = None
                continue
            dt = time.perf_counter() - t0
            stats.polls += 1
            if got is None:
                stats.h["claim_empty"].add(dt)
                continue
            stats.h["claim_hit"].add(dt)
            t_claim = time.time()
            if stats.claim_log is not None:  # durable at claim time: survives SIGKILL
                line = json.dumps([got.task_id, aid, got.attempt, got.fence, t_claim]) + "\n"
                with stats.lock:
                    stats.claim_log.write(line)
                    stats.claim_log.flush()
            rot = (rot + k + 1) % n
            break
        if got is None:
            time.sleep(poll_s)
            continue
        spec = wl_spec[got.task_id]
        deps_out = []
        bad = False
        for d in got.requires:
            t0 = time.perf_counter()
            try:
                r = h.result_of(d)
            except Exception as exc:  # noqa: BLE001
                stats.err("fetch:" + type(exc).__name__)
                r = None
            stats.h["dep_fetch"].add(time.perf_counter() - t0)
            if r is None:
                bad = True
            deps_out.append((d, r or ""))
        time.sleep(spec.work_s)
        out = "BAD_DEP" if bad else output_of(got.task_id, params.seed, got.stage, deps_out)
        rec = [got.task_id, aid, got.attempt, got.fence, t_claim, None, None, "none"]
        with stats.lock:
            stats.claims.append(rec)
        for attempt in range(3):
            rec[5] = time.time()
            t0 = time.perf_counter()
            try:
                h.done(aid, got, out)
                rec[7] = "ok"
            except StaleAck:
                rec[7] = "stale"
            except sqlite3.OperationalError as exc:
                stats.err("done:" + type(exc).__name__)
                rec[7] = "error"
                continue
            except Exception as exc:  # noqa: BLE001
                stats.err("done:" + type(exc).__name__)
                rec[7] = "error"
            rec[6] = time.time()
            stats.h["done"].add(time.perf_counter() - t0)
            break


def proc_info() -> dict:
    ru = resource.getrusage(resource.RUSAGE_SELF)
    io = {}
    try:
        for line in open("/proc/self/io"):
            k, v = line.split(":")
            io[k] = int(v)
    except OSError:
        pass
    return {
        "utime": ru.ru_utime,
        "stime": ru.ru_stime,
        "maxrss_kb": ru.ru_maxrss,
        "io": io,
        "threads": threading.active_count(),
    }


def dump(cfg: dict, stats: Stats) -> None:
    # Periodic snapshots and signal handlers can overlap. Serialize the complete
    # replace and use a unique same-directory temporary file for signal reentry.
    with _DUMP_LOCK:
        with stats.lock:
            out = {
                "role": cfg["role"],
                "shard": cfg.get("shard"),
                "pid": os.getpid(),
                "hist": {k: v.dump() for k, v in stats.h.items()},
                "claims": stats.claims,
                "errors": stats.errors,
                "polls": stats.polls,
                "lock": LOCK_STATS.snapshot(),
                "proc": proc_info(),
                "extra": cfg.get("_extra", {}),
            }
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=Path(cfg["out"]).parent,
                prefix=Path(cfg["out"]).name + ".",
                suffix=".tmp",
                delete=False,
            ) as f:
                temporary = f.name
                json.dump(out, f)
            os.replace(temporary, cfg["out"])
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except FileNotFoundError:
                    pass


def main(cfg_path: str) -> None:
    cfg = json.load(open(cfg_path))
    params = Params(**cfg["params"])
    wl = build(params)
    spec = wl.spec()
    sysq = make_system(cfg["system"], Path(cfg["db"]), cfg["lease_ms"])
    stats = Stats()
    if cfg["role"] == "shard":
        assert cfg["out"].endswith(".out.json"), "claim-log path derives from the .out.json name"
        stats.claim_log = open(cfg["out"][: -len(".out.json")] + ".claims.jsonl", "a")
    stop = threading.Event()

    def on_term(*_a):
        stop.set()
        dump(cfg, stats)
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    t0 = cfg["t0"]
    if cfg["role"] == "producer":
        h = sysq.handle()
        pending = [t for t in wl.tasks if t.arrival_s > 0.0]
        pending.sort(key=lambda t: t.arrival_s)
        lag_max = 0.0
        enq_times: dict[str, float] = {}
        for t in pending:
            _wait_until(t0 + t.arrival_s)
            lag_max = max(lag_max, time.time() - (t0 + t.arrival_s))
            s = time.perf_counter()
            try:
                h.add(t)
            except Exception as exc:  # noqa: BLE001
                stats.err("enqueue:" + type(exc).__name__)
                continue
            stats.h["enqueue"].add(time.perf_counter() - s)
            enq_times[t.id] = time.time()
        cfg["_extra"] = {"lag_max_s": lag_max, "enq_return": enq_times}
        dump(cfg, stats)
        return
    agents = cfg["agents"]
    threads = [
        threading.Thread(
            target=run_agent,
            args=(a, wl.agents[a], sysq, spec, params, stats, stop, cfg["poll_s"]),
            daemon=True,
        )
        for a in agents
    ]

    def periodic():
        while not stop.is_set():
            time.sleep(3.0)
            try:
                dump(cfg, stats)
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=periodic, daemon=True).start()
    _wait_until(t0)
    cfg["_extra"] = {"late_start_s": max(0.0, time.time() - t0), "n_agents": len(agents)}
    for th in threads:
        th.start()
    while not stop.is_set():
        time.sleep(0.1)


if __name__ == "__main__":
    main(sys.argv[1])
