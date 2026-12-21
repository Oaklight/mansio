"""Identical deterministic task DAG and oracle for all protocol baselines."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Task:
    id: str
    project: str
    deps: tuple[str, ...]
    payload: str
    expected: str


def _hash(task_id: str, seed: int) -> str:
    return hashlib.sha256(f"{task_id}:{seed}".encode()).hexdigest()[:16]


def build_dag(*, projects: int, chains: int = 3, stages: int = 3, seed: int = 20261220) -> list[Task]:
    """Build ``projects`` independent chains; stage s depends on stage s-1.

    Tasks are returned in dependency order (project, chain, stage).
    """
    tasks: list[Task] = []
    for p in range(projects):
        for c in range(chains):
            prev: str | None = None
            for s in range(stages):
                task_id = f"p{p}-c{c}-s{s}"
                deps: tuple[str, ...] = (prev,) if prev is not None else ()
                payload = json.dumps({"task": task_id, "seed": seed, "depth": s}, sort_keys=True)
                tasks.append(
                    Task(
                        id=task_id,
                        project=f"p{p}",
                        deps=deps,
                        payload=payload,
                        expected=_hash(task_id, seed),
                    )
                )
                prev = task_id
    return tasks


def execute(payload: str, *, work_ms: float) -> str:
    """Deterministic 'agent work': fixed simulated latency + tiny CPU loop."""
    data = json.loads(payload)
    acc = 0
    for i in range(2000):
        acc = (acc + i * (data["depth"] + 1)) & 0xFFFFFFFF
    if work_ms > 0:
        time.sleep(work_ms / 1000.0)
    return _hash(data["task"], data["seed"])


def expected_for(task: Task) -> str:
    return task.expected


def verify(task: Task, result: str) -> bool:
    return result == task.expected


def worker_assignments(workers: int, projects: int) -> list[list[str]]:
    """Balanced deterministic worker -> allowed-project sets (one project each).

    For 8 workers / 3 projects: p0=[w0,w1,w2], p1=[w3,w4,w5], p2=[w6,w7].
    For 1 project every worker is allowed that project. For more workers than
    projects, assignment wraps round-robin to balance load.
    """
    if workers < 1 or projects < 1:
        raise ValueError("workers and projects must be >= 1")
    if workers < projects:
        raise ValueError(
            f"workers ({workers}) must be >= projects ({projects}) so every project has a worker"
        )
    names = [f"p{p}" for p in range(projects)]
    groups: list[list[str]] = [[] for _ in range(projects)]
    for w in range(workers):
        p = (w * projects) // workers
        groups[p].append(f"w{w}")
    by_worker: list[list[str]] = []
    for p, ws in enumerate(groups):
        for w in ws:
            idx = int(w[1:])
            while len(by_worker) <= idx:
                by_worker.append([])
            by_worker[idx] = [names[p]]
    return by_worker
