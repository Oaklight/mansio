#!/usr/bin/env python3
"""RQ2/H2.2 controlled overlapping-project fairness experiment.

Runs identical 8-agent/3-project dependent workloads through matched queue
backends under the real ``BipartiteScheduler``: minimal global queue (no
project isolation), minimal project queue, independent fair SQLite polling, and
Mansio MailboxQueue. Each trial records correctness/isolation events, per-task
waiting times, per-agent completion gaps (starvation proxy), fairness indices,
throughput, CPU, and queue snapshots. Pure local SQLite; no model/network use.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mansio_v1.mailbox import Mailbox  # noqa: E402
from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task  # noqa: E402
from research.overlap_fairness.protocols import PROTOCOLS, make_queue  # noqa: E402
from research.overlap_fairness.workload import (  # noqa: E402
    build_workload,
    execute_task,
    membership_matrix,
    verification_summary,
)

DEFAULT_SEEDS = "20261221,20261222,20261223,20261224,20261225"
DEFAULT_PROTOCOLS = ",".join(PROTOCOLS)
CODE_FILES = ("run_matrix.py", "protocols.py", "fair_sqlite.py", "workload.py", "analyze.py")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(root: Path, *args: str) -> str:
    try:
        out = subprocess.check_output(
            ["git", "-C", str(root), *args],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return out.strip()
    except Exception:
        return ""


def _source_provenance() -> dict[str, Any]:
    head = _git(ROOT, "rev-parse", "HEAD")
    status = _git(ROOT, "status", "--porcelain")
    return {"source_commit": head or "unknown", "source_dirty": bool(status)}


def _filesystem_type(path: Path) -> str:
    try:
        out = subprocess.check_output(
            ["stat", "-f", "-c", "%T", str(path)],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def _pct(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((percentile / 100.0) * len(ordered) + 0.999999))
    return round(ordered[min(rank, len(ordered)) - 1], 4)


def _gini(values: Sequence[float]) -> float | None:
    if not values:
        return None
    total = float(sum(values))
    if total <= 0:
        return None
    n = len(values)
    ordered = sorted(float(v) for v in values)
    cumulative = 0.0
    weighted = 0.0
    for i, value in enumerate(ordered, start=1):
        cumulative += value
        weighted += i * value
    return round((2.0 * weighted) / (n * total) - (n + 1.0) / n, 6)


def _jain(values: Sequence[float]) -> float | None:
    if not values:
        return None
    total = float(sum(values))
    squares = float(sum(v * v for v in values))
    if squares <= 0:
        return None
    return round((total * total) / (len(values) * squares), 6)


class RecordingQueue:
    """Thread-safe claim/done timestamp and polling recorder around a queue.

    Worker-local queue initialization is completed before the timed region via a
    start barrier: each worker warms its thread-local connection/object and
    waits until every worker is ready. Claim/ACK timestamps are taken on return
    from the storage operation (post-commit observation), not before it.
    """

    def __init__(
        self, inner: Any, protocol: str, allowed: dict[str, list[str]]
    ) -> None:
        self.inner = inner
        self.protocol = protocol
        self.allowed = allowed
        self._lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        self.poll_attempts: dict[str, int] = defaultdict(int)
        self.done_errors: list[dict[str, Any]] = []
        self.duplicate_claims: list[str] = []
        self._inflight: dict[str, str] = {}
        self._ready_agents: set[str] = set()
        self._ready_lock = threading.Lock()
        self._all_ready = threading.Event()
        self.timed_start_ns: int | None = None
        self.timed_start_cpu_ns: int | None = None

    def add(self, task: Task) -> str:
        return self.inner.add(task)

    def _warm_worker(self) -> None:
        warmup = getattr(self.inner, "warmup", None)
        if callable(warmup):
            warmup()
        elif self.protocol == "mansio":
            # MailboxQueue has no public warmup; initialize its thread-local
            # Mailbox connection/schema validation before the timed region.
            self.inner._mbox()

    def _ensure_ready(self, agent_id: str) -> None:
        with self._ready_lock:
            already = agent_id in self._ready_agents
        if already:
            return
        self._warm_worker()
        with self._ready_lock:
            self._ready_agents.add(agent_id)
            if len(self._ready_agents) == len(self.allowed):
                self.timed_start_cpu_ns = time.process_time_ns()
                self.timed_start_ns = time.perf_counter_ns()
                self._all_ready.set()
        self._all_ready.wait()

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        self._ensure_ready(agent_id)
        with self._lock:
            self.poll_attempts[agent_id] += 1
        claim_start_ns = time.perf_counter_ns()
        task = self.inner.claim(agent_id, project_id)
        claim_return_ns = time.perf_counter_ns()
        if task is None:
            return None
        with self._lock:
            if task.id in self._inflight:
                self.duplicate_claims.append(task.id)
            self._inflight[task.id] = agent_id
            self.events.append(
                {
                    "op": "claim",
                    "task_id": task.id,
                    "agent": agent_id,
                    "requested_project": project_id,
                    "actual_project": task.project_id,
                    "allowed": task.project_id in self.allowed.get(agent_id, []),
                    "claim_start_ns": claim_start_ns,
                    "ts_ns": claim_return_ns,
                }
            )
        return task

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        done_start_ns = time.perf_counter_ns()
        try:
            self.inner.done(agent_id, task_id, outcome, fence=fence, claim=claim)
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self.done_errors.append(
                    {"agent": agent_id, "task_id": task_id, "error": type(exc).__name__}
                )
            raise
        done_return_ns = time.perf_counter_ns()
        with self._lock:
            self.events.append(
                {
                    "op": "done",
                    "task_id": task_id,
                    "agent": agent_id,
                    "outcome": outcome,
                    "done_start_ns": done_start_ns,
                    "ts_ns": done_return_ns,
                }
            )
            self._inflight.pop(task_id, None)

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Any = None,
    ) -> None:
        self.inner.release(agent_id, task_id, fence=fence, claim=claim)

    def snapshot(self) -> dict[str, Any]:
        return _snapshot_inner(self.inner, self.protocol)


def _snapshot_inner(inner: Any, protocol: str) -> dict[str, Any]:
    if protocol == "mansio":
        statuses: dict[str, int] = {}
        attempts: dict[str, int] = {}
        mbox = Mailbox(str(inner.db_path))
        try:
            for msg in mbox.list_messages():
                statuses[msg.status] = statuses.get(msg.status, 0) + 1
                key = str(int(msg.attempt))
                attempts[key] = attempts.get(key, 0) + 1
        finally:
            mbox.close()
        return {
            "table": "mailbox_messages",
            "rows": sum(statuses.values()),
            "status_counts": dict(sorted(statuses.items())),
            "attempt_counts": dict(sorted(attempts.items())),
            "max_attempt": max((int(k) for k in attempts), default=0),
            "dead_letters": statuses.get("dead", 0),
            "redelivered_tasks": sum(v for k, v in attempts.items() if int(k) > 1),
        }
    return inner.snapshot()


def _close_inner(inner: Any) -> None:
    close = getattr(inner, "close", None)
    if callable(close):
        close()


def _run_trial(
    *,
    protocol: str,
    seed: int,
    config: dict[str, Any],
    work_root: Path,
    trial_index: int,
) -> dict[str, Any]:
    tasks = build_workload(
        seed,
        projects=config["projects"],
        chains=config["chains"],
        stages=config["stages"],
    )
    assignments = membership_matrix(
        seed, agents=config["agents"], projects=config["projects"]
    )
    task_map = {task.id: task for task in tasks}
    scheduler_tasks = [
        Task(
            id=t.id,
            project_id=t.project,
            title=t.id,
            payload=t.payload,
            requires=list(t.deps),
        )
        for t in tasks
    ]
    trial_dir = Path(tempfile.mkdtemp(prefix=f"overlap-{protocol}-{seed}-", dir=work_root))
    db_path = trial_dir / "queue.db"
    inner: Any = None
    try:
        inner = make_queue(
            protocol,
            str(db_path),
            lease_ms=config["lease_ms"],
            max_attempts=config["max_attempts"],
        )
        setup_start_ns = time.perf_counter_ns()
        for task in scheduler_tasks:
            inner.add(task)
        setup_ms = (time.perf_counter_ns() - setup_start_ns) / 1e6
        recorder = RecordingQueue(inner, protocol, assignments)

        work_ms = float(config["work_ms"])

        def work(task: Task) -> str:
            return execute_task(task.payload, work_ms)

        specs = [
            AgentSpec(agent_id, list(projects), work)
            for agent_id, projects in sorted(assignments.items())
        ]
        scheduler = BipartiteScheduler(recorder, specs)
        raw_start_ns = time.perf_counter_ns()
        cpu_start_ns = time.process_time_ns()
        results = scheduler.run(
            timeout_s=float(config["timeout_s"]),
            drain_idle_s=float(config["drain_idle_s"]),
        )
        end_ns = time.perf_counter_ns()
        cpu_end_ns = time.process_time_ns()
        start_ns = recorder.timed_start_ns or raw_start_ns
        cpu_start_ref = recorder.timed_start_cpu_ns or cpu_start_ns
        cpu_ms = (cpu_end_ns - cpu_start_ref) / 1e6
        worker_startup_ms = (start_ns - raw_start_ns) / 1e6
        snap = recorder.snapshot()
    finally:
        if inner is not None:
            _close_inner(inner)
        shutil.rmtree(trial_dir, ignore_errors=True)

    wall_ms = max((end_ns - start_ns) / 1e6, 1e-9)
    worker_startup_ms = max(0.0, worker_startup_ms)
    verification = verification_summary(tasks, results, assignments)

    claims = [e for e in recorder.events if e["op"] == "claim"]
    dones = [e for e in recorder.events if e["op"] == "done"]
    claim_by_task: dict[str, dict[str, Any]] = {}
    duplicate_claim_events: list[str] = []
    for ev in claims:
        if ev["task_id"] in claim_by_task:
            duplicate_claim_events.append(ev["task_id"])
        else:
            claim_by_task[ev["task_id"]] = ev
    done_by_task: dict[str, dict[str, Any]] = {}
    duplicate_done_events: list[str] = []
    for ev in dones:
        if ev["task_id"] in done_by_task:
            duplicate_done_events.append(ev["task_id"])
        else:
            done_by_task[ev["task_id"]] = ev

    cross_project_claims = sum(1 for ev in claims if not ev["allowed"])
    requested_project_mismatches = sum(
        1 for ev in claims if ev["requested_project"] != ev["actual_project"]
    )
    result_by_task: dict[str, str] = {}
    for result in results:
        result_by_task.setdefault(result.task_id, str(result.outcome))
    dependency_violations: list[str] = []
    dependency_overlaps: list[str] = []
    wait_ms_values: list[float] = []
    task_rows: list[dict[str, Any]] = []
    for task in tasks:
        claim = claim_by_task.get(task.id)
        done = done_by_task.get(task.id)
        ready_start_ns: int | None = start_ns
        ready_return_ns: int | None = start_ns
        if task.deps:
            dep_done = [
                done_by_task[d] for d in task.deps if d in done_by_task
            ]
            if len(dep_done) == len(task.deps):
                ready_start_ns = max(int(d["done_start_ns"]) for d in dep_done)
                ready_return_ns = max(int(d["ts_ns"]) for d in dep_done)
            else:
                ready_start_ns = None
                ready_return_ns = None
        wait_ms: float | None = None
        overlap = False
        if claim is not None and ready_return_ns is not None and ready_start_ns is not None:
            if claim["ts_ns"] < ready_start_ns:
                dependency_violations.append(task.id)
            elif claim["ts_ns"] < ready_return_ns:
                # Observed return timestamps overlap within the A(CK) interval;
                # only definite pre-ACK-start completion is a violation.
                overlap = True
                dependency_overlaps.append(task.id)
            wait_ms = max(0.0, (claim["ts_ns"] - ready_return_ns) / 1e6)
            wait_ms_values.append(wait_ms)
        task_rows.append(
            {
                "id": task.id,
                "project": task.project,
                "deps": list(task.deps),
                "agent": None if claim is None else claim["agent"],
                "planned_project": None if claim is None else claim["requested_project"],
                "claim_start_rel_ms": None
                if claim is None
                else round((claim["claim_start_ns"] - start_ns) / 1e6, 4),
                "claimed_rel_ms": None
                if claim is None
                else round((claim["ts_ns"] - start_ns) / 1e6, 4),
                "done_start_rel_ms": None
                if done is None
                else round((done["done_start_ns"] - start_ns) / 1e6, 4),
                "done_rel_ms": None
                if done is None
                else round((done["ts_ns"] - start_ns) / 1e6, 4),
                "wait_ms": None if wait_ms is None else round(wait_ms, 4),
                "dependency_observation_overlap": overlap,
                "expected": task.expected,
                "outcome": result_by_task.get(task.id),
                "verified": result_by_task.get(task.id) == task.expected,
            }
        )

    completions_by_agent: dict[str, int] = {a: 0 for a in assignments}
    verified_by_agent: dict[str, int] = {a: 0 for a in assignments}
    agent_done_times: dict[str, list[int]] = {a: [] for a in assignments}
    for result in results:
        if result.agent_id in completions_by_agent:
            completions_by_agent[result.agent_id] += 1
            task = task_map.get(result.task_id)
            if task is not None and str(result.outcome) == task.expected:
                verified_by_agent[result.agent_id] += 1
    for ev in dones:
        agent = str(ev["agent"])
        task = task_map.get(str(ev["task_id"]))
        if agent in agent_done_times and task is not None:
            # Conservative: count only completions whose result was verified.
            if str(ev.get("outcome")) == task.expected:
                agent_done_times[agent].append(int(ev["ts_ns"]))

    completion_counts = [verified_by_agent[a] for a in sorted(verified_by_agent)]
    starvation_gaps_ms: dict[str, float] = {}
    for agent, times in sorted(agent_done_times.items()):
        ordered = sorted(times)
        if not ordered:
            gap_ms = wall_ms
        else:
            gaps = [max(0, ordered[0] - start_ns)]
            gaps.extend(max(0, b - a) for a, b in zip(ordered, ordered[1:]))
            gap_ms = max(gaps) / 1e6
        starvation_gaps_ms[agent] = round(gap_ms, 4)

    poll_counts = {a: int(recorder.poll_attempts.get(a, 0)) for a in sorted(assignments)}
    per_agent = {
        agent: {
            "allowed_projects": assignments[agent],
            "completions": completions_by_agent[agent],
            "verified": verified_by_agent[agent],
            "starvation_gap_ms": starvation_gaps_ms[agent],
            "poll_calls": poll_counts[agent],
            "mean_wait_ms": round(
                sum(t["wait_ms"] for t in task_rows if t["agent"] == agent and t["wait_ms"] is not None)
                / max(
                    1,
                    sum(
                        1
                        for t in task_rows
                        if t["agent"] == agent and t["wait_ms"] is not None
                    ),
                ),
                4,
            ),
        }
        for agent in sorted(assignments)
    }

    metrics: dict[str, Any] = {
        **verification,
        "trials_total": 1,
        "wall_ms": round(wall_ms, 4),
        "setup_ms": round(setup_ms, 4),
        "worker_startup_ms": round(worker_startup_ms, 4),
        "cpu_ms": round(cpu_ms, 4),
        "tasks_per_s": round(verification["tasks_verified"] / (wall_ms / 1000.0), 4),
        "cross_project_claims": cross_project_claims,
        "requested_project_mismatches": requested_project_mismatches,
        "dependency_violations": sorted(dependency_violations),
        "dependency_order_overlaps": sorted(dependency_overlaps),
        "duplicate_claim_events": sorted(duplicate_claim_events),
        "duplicate_done_events": sorted(duplicate_done_events),
        "done_errors": recorder.done_errors,
        "poll_calls_total": sum(poll_counts.values()),
        "gini_completions": _gini(completion_counts),
        "jain_completions": _jain(completion_counts),
        "zero_work_agents": sum(1 for v in completion_counts if v == 0),
        "min_completions": min(completion_counts) if completion_counts else None,
        "max_completions": max(completion_counts) if completion_counts else None,
        "wait_count": len(wait_ms_values),
        "wait_p50_ms": _pct(wait_ms_values, 50),
        "wait_p95_ms": _pct(wait_ms_values, 95),
        "wait_max_ms": round(max(wait_ms_values), 4) if wait_ms_values else None,
        "starvation_gap_max_ms": round(max(starvation_gaps_ms.values()), 4)
        if starvation_gaps_ms
        else None,
        "starvation_gap_mean_ms": round(
            sum(starvation_gaps_ms.values()) / len(starvation_gaps_ms), 4
        )
        if starvation_gaps_ms
        else None,
        "snapshot": snap,
        "all_tasks_acked": snap.get("status_counts", {}).get("acked")
        == verification["tasks_total"],
        "timed_out": verification["tasks_verified"] < verification["tasks_total"],
    }
    event_export = []
    for ev in recorder.events:
        if ev["op"] == "claim":
            event_export.append(
                {
                    "op": "claim",
                    "task": ev["task_id"],
                    "agent": ev["agent"],
                    "requested_project": ev["requested_project"],
                    "actual_project": ev["actual_project"],
                    "allowed": ev["allowed"],
                    "start_rel_ms": round(
                        (ev["claim_start_ns"] - start_ns) / 1e6, 4
                    ),
                    "rel_ms": round((ev["ts_ns"] - start_ns) / 1e6, 4),
                }
            )
        else:
            event_export.append(
                {
                    "op": "done",
                    "task": ev["task_id"],
                    "agent": ev["agent"],
                    "outcome": ev.get("outcome"),
                    "start_rel_ms": round(
                        (ev["done_start_ns"] - start_ns) / 1e6, 4
                    ),
                    "rel_ms": round((ev["ts_ns"] - start_ns) / 1e6, 4),
                }
            )

    return {
        "trial_index": trial_index,
        "protocol": protocol,
        "seed": seed,
        "config": config,
        "boundary": {
            "work_root": str(work_root),
            "db_filename": db_path.name,
            "db_bytes": None,
            "scheduler": "mansio_v1.scheduler.BipartiteScheduler",
            "work_ms": config["work_ms"],
        },
        "metrics": metrics,
        "per_agent": per_agent,
        "tasks": task_rows,
        "events": event_export,
    }


def _summarize_host(work_root: Path) -> dict[str, Any]:
    uname = platform.uname()
    return {
        "hostname": socket.gethostname(),
        "system": uname.system,
        "release": uname.release,
        "version": uname.version,
        "machine": uname.machine,
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "work_root": str(work_root),
        "work_root_fs": _filesystem_type(work_root),
        "process_nice": _nice_value(),
        "cpu_affinity": sorted(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else None,
    }


def _nice_value() -> int:
    try:
        return os.nice(0)
    except OSError:
        return 0


def run_matrix(
    *,
    seeds: Sequence[int],
    protocols: Sequence[str],
    projects: int,
    agents: int,
    chains: int,
    stages: int,
    work_ms: float,
    lease_ms: int,
    max_attempts: int,
    timeout_s: float,
    drain_idle_s: float,
    work_root: Path,
) -> dict[str, Any]:
    config = {
        "projects": projects,
        "agents": agents,
        "chains": chains,
        "stages": stages,
        "work_ms": work_ms,
        "lease_ms": lease_ms,
        "max_attempts": max_attempts,
        "timeout_s": timeout_s,
        "drain_idle_s": drain_idle_s,
        "poll_idle_ms": 20.0,
    }
    trials: list[dict[str, Any]] = []
    trial_index = 0
    for seed in seeds:
        order = list(protocols)
        random.Random(seed ^ 0xA11CE).shuffle(order)
        for protocol in order:
            trial = _run_trial(
                protocol=protocol,
                seed=seed,
                config=config,
                work_root=work_root,
                trial_index=trial_index,
            )
            trial["protocol_order"] = order
            trials.append(trial)
            trial_index += 1
    origin = ROOT / "research" / "overlap_fairness"
    scripts = {name: _sha256_file(origin / name) for name in CODE_FILES if (origin / name).is_file()}
    provenance = _source_provenance()
    return {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "provenance": provenance,
        "command_argv": list(sys.argv),
        "script_sha256": scripts,
        "host": _summarize_host(work_root),
        "config": config,
        "seeds": list(seeds),
        "protocols": list(protocols),
        "trials": trials,
    }


def _parse_int_csv(value: str) -> list[int]:
    return [int(part.strip()) for part in value.split(",") if part.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("research/overlap_fairness/results/fairness.json"))
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS)
    parser.add_argument("--projects", type=int, default=3)
    parser.add_argument("--agents", type=int, default=8)
    parser.add_argument("--chains", type=int, default=8)
    parser.add_argument("--stages", type=int, default=4)
    parser.add_argument("--work-ms", type=float, default=10.0)
    parser.add_argument("--lease-ms", type=int, default=5000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=20.0)
    parser.add_argument("--drain-idle-s", type=float, default=0.2)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    args = parser.parse_args(argv)
    args.work_root.mkdir(parents=True, exist_ok=True)
    payload = run_matrix(
        seeds=_parse_int_csv(args.seeds),
        protocols=[p.strip() for p in args.protocols.split(",") if p.strip()],
        projects=args.projects,
        agents=args.agents,
        chains=args.chains,
        stages=args.stages,
        work_ms=args.work_ms,
        lease_ms=args.lease_ms,
        max_attempts=args.max_attempts,
        timeout_s=args.timeout_s,
        drain_idle_s=args.drain_idle_s,
        work_root=args.work_root.resolve(),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, args.out)
    print(
        f"wrote {args.out} trials={len(payload['trials'])} "
        f"source_commit={payload['provenance']['source_commit']} "
        f"source_dirty={payload['provenance']['source_dirty']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
