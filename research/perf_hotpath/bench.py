#!/usr/bin/env python3
"""Hot-path study harness (scenarios S1-S3). See PREREGISTRATION.md.

Run with ``PYTHONPATH=<tree>/src:<this worktree>`` so ``mansio_v1`` comes from
the tree under test. Local SQLite WAL, synchronous=FULL, no network/model calls.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import mansio_v1.mailbox as _mailbox_mod
import mansio_v1.scheduler as _sched_mod
from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task
from research.perf_hotpath.metrics import dist, ready_backlog
from research.perf_hotpath.queues import PROTOCOLS, LockStats, make_queue, seed_history, warm


def _sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def provenance() -> dict[str, Any]:
    la = os.getloadavg()
    return {
        "mansio_v1_file": _mailbox_mod.__file__,
        "mailbox_sha256": _sha(_mailbox_mod.__file__),
        "scheduler_sha256": _sha(_sched_mod.__file__),
        "bench_sha256": _sha(__file__),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "platform": platform.platform(),
        "host": platform.node(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "nice": os.nice(0),
        "loadavg_start": la,
        "argv": sys.argv,
    }


class Recorder:
    """Queue wrapper timing every claim (hit and miss) and done."""

    def __init__(self, inner: Any, n_agents: int) -> None:
        self.inner = inner
        self.n = n_agents
        self.events: list[dict[str, Any]] = []
        self.claim_hit_ms: list[float] = []
        self.claim_miss_ms: list[float] = []
        self.done_ms: list[float] = []
        self._lock = threading.Lock()
        self._ready: set[str] = set()
        self._go = threading.Event()
        self.t0_ns: int | None = None
        self.cpu0_ns: int | None = None
        self.polls = 0

    def _ensure(self, agent: str) -> None:
        with self._lock:
            if agent in self._ready:
                return
        warm(self.inner)
        with self._lock:
            self._ready.add(agent)
            if len(self._ready) == self.n:
                self.cpu0_ns = time.process_time_ns()
                self.t0_ns = time.perf_counter_ns()
                self._go.set()
        self._go.wait()

    def add(self, task: Task) -> str:
        return self.inner.add(task)

    def claim(self, agent: str, project: str | None = None) -> Task | None:
        self._ensure(agent)
        a = time.perf_counter_ns()
        task = self.inner.claim(agent, project)
        b = time.perf_counter_ns()
        with self._lock:
            self.polls += 1
            (self.claim_miss_ms if task is None else self.claim_hit_ms).append((b - a) / 1e6)
            if task is not None:
                self.events.append(
                    {"op": "claim", "task_id": task.id, "agent": agent, "ts_ns": b, "start_ns": a}
                )
        return task

    def done(self, agent: str, task_id: str, outcome: str, **kw: Any) -> None:
        a = time.perf_counter_ns()
        self.inner.done(agent, task_id, outcome, **kw)
        b = time.perf_counter_ns()
        with self._lock:
            self.done_ms.append((b - a) / 1e6)
            self.events.append(
                {"op": "done", "task_id": task_id, "agent": agent, "done_start_ns": a, "ts_ns": b}
            )

    def release(self, *a: Any, **kw: Any) -> None:
        self.inner.release(*a, **kw)


def _workload(seed: int, n_projects: int, chains_per_project: int, depth: int) -> list[Task]:
    tasks: list[Task] = []
    for p in range(n_projects):
        for c in range(chains_per_project):
            prev: str | None = None
            for s in range(depth):
                tid = f"p{p}-c{c}-s{s}"
                tasks.append(
                    Task(id=tid, project_id=f"p{p}", title=tid, payload={"s": s, "project": f"p{p}"},
                         requires=[prev] if prev else [])
                )
                prev = tid
    random.Random(seed ^ 0x5EED).shuffle(tasks)
    return tasks


def run_scheduler_cell(
    protocol: str, seed: int, *, agents: dict[str, list[str]], tasks: list[Task],
    work_ms: float, history: int, work_root: Path, lease_ms: int = 5000,
) -> dict[str, Any]:
    d = Path(tempfile.mkdtemp(prefix=f"hp-{protocol}-{seed}-", dir=work_root))
    db = str(d / "q.db")
    stats = LockStats()
    q = None
    try:
        q = make_queue(protocol, db, lease_ms=lease_ms)
        seed_history(protocol, q, db, history)
        for t in tasks:
            q.add(t)
        rec = Recorder(q, len(agents))
        stats.install()

        def fn(task: Task) -> str:
            if work_ms:
                time.sleep(work_ms / 1000.0)
            return "ok"

        specs = [AgentSpec(a, list(ps), fn) for a, ps in sorted(agents.items())]
        sched = BipartiteScheduler(rec, specs)
        results = sched.run(timeout_s=60.0, drain_idle_s=0.3)
        end_ns = max((e["ts_ns"] for e in rec.events if e["op"] == "done"), default=time.perf_counter_ns())
        cpu_ms = (time.process_time_ns() - (rec.cpu0_ns or 0)) / 1e6
        t0 = rec.t0_ns or end_ns
        window_ms = max((end_ns - t0) / 1e6, 1e-9)
        stats.uninstall()
        deps = {t.id: list(t.requires) for t in tasks}
        proj = {t.id: t.project_id for t in tasks}
        verified = len({r.task_id for r in results if r.outcome == "ok"})
        return {
            "protocol": protocol, "seed": seed, "history": history,
            "n_agents": len(agents), "n_tasks": len(tasks), "verified": verified,
            "window_ms": window_ms,
            "throughput_tps": verified / (window_ms / 1000.0),
            "cpu_ms": cpu_ms, "polls": rec.polls,
            "claim_hit_ms": dist(rec.claim_hit_ms), "claim_miss_ms": dist(rec.claim_miss_ms),
            "done_ms": dist(rec.done_ms),
            "lock": stats.snapshot(),
            "ready_backlog": ready_backlog(deps, proj, agents, rec.events, t0, end_ns),
        }
    finally:
        stats.uninstall()
        if q is not None:
            getattr(q, 'close', lambda: None)()
        shutil.rmtree(d, ignore_errors=True)


def run_s1(protocol: str, seed: int, history: int, work_root: Path, cycles: int = 150) -> dict[str, Any]:
    """Single agent claim/done latency vs acked-history depth; plus idle polls."""
    d = Path(tempfile.mkdtemp(prefix=f"s1-{protocol}-", dir=work_root))
    db = str(d / "q.db")
    stats = LockStats()
    q = None
    try:
        q = make_queue(protocol, db)
        seed_history(protocol, q, db, history)
        for t in _workload(seed, 1, cycles, 1):
            q.add(t)
        warm(q)
        stats.install()
        hit, done, miss = [], [], []
        for _ in range(cycles):
            a = time.perf_counter_ns()
            t = q.claim("a0", "p0")
            b = time.perf_counter_ns()
            assert t is not None
            q.done("a0", t.id, "ok", claim=t.claim)
            c = time.perf_counter_ns()
            hit.append((b - a) / 1e6)
            done.append((c - b) / 1e6)
        for _ in range(100):
            a = time.perf_counter_ns()
            assert q.claim("a0", "pempty") is None
            miss.append((time.perf_counter_ns() - a) / 1e6)
        stats.uninstall()
        return {
            "protocol": protocol, "seed": seed, "history": history,
            "claim_hit_ms": dist(hit), "done_ms": dist(done), "claim_miss_ms": dist(miss),
            "lock": stats.snapshot(),
        }
    finally:
        stats.uninstall()
        if q is not None:
            getattr(q, 'close', lambda: None)()
        shutil.rmtree(d, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--protocols", default=",".join(PROTOCOLS))
    ap.add_argument("--seeds", default="20261221,20261222,20261223")
    ap.add_argument("--scenarios", default="s1,s2,s3")
    ap.add_argument("--s1-history", default="0,1000,10000,50000")
    ap.add_argument("--s2-idle", default="0,8,32")
    ap.add_argument("--s3-agents", default="1,2,4,8,16,32")
    ap.add_argument("--s3-history", default="0,5000")
    ap.add_argument("--work-root", type=Path, default=Path("/var/tmp/pding-hotpath"))
    args = ap.parse_args()
    args.work_root.mkdir(parents=True, exist_ok=True)
    seeds = [int(s) for s in args.seeds.split(",")]
    protocols = args.protocols.split(",")
    scen = set(args.scenarios.split(","))
    out: dict[str, Any] = {"label": args.label, "provenance": provenance(), "s1": [], "s2": [], "s3": []}
    for seed in seeds:
        order = list(protocols)
        random.Random(seed).shuffle(order)
        if "s1" in scen:
            for h in (int(x) for x in args.s1_history.split(",")):
                for p in order:
                    out["s1"].append(run_s1(p, seed, h, args.work_root))
        if "s2" in scen:
            for idle in (int(x) for x in args.s2_idle.split(",")):
                agents = {"w0": ["p0"]}
                for i in range(idle):
                    agents[f"i{i}"] = ["pidle"]
                tasks = _workload(seed, 1, 100, 3)  # 300 tasks, chains of 3, one project
                for p in order:
                    r = run_scheduler_cell(p, seed, agents=agents, tasks=tasks, work_ms=1.0,
                                           history=0, work_root=args.work_root)
                    r["idle_agents"] = idle
                    out["s2"].append(r)
        if "s3" in scen:
            for hist in (int(x) for x in args.s3_history.split(",")):
                for na in (int(x) for x in args.s3_agents.split(",")):
                    agents = {f"a{i}": [f"p{i % 3}", f"p{(i + 1) % 3}"] for i in range(max(na, 3))}
                    tasks = _workload(seed, 3, 16, 4)  # 192 tasks
                    for p in order:
                        out["s3"].append(
                            run_scheduler_cell(p, seed, agents=agents, tasks=tasks, work_ms=2.0,
                                               history=hist, work_root=args.work_root)
                        )
        print(f"seed {seed} done", flush=True)
    out["provenance"]["loadavg_end"] = os.getloadavg()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
