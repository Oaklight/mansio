"""Deterministic balanced-membership overlapping-project workload for RQ2.

Graph: 6 agents x 3 projects, each agent belongs to exactly 2 projects; each
unordered project pair has exactly 2 agents, so every project has exactly 4
member agents (regular bipartite membership graph). Workloads: equal task count
and equal total simulated work per project (48 tasks = 16/project):
- ``uniform``: 4 chains x 4 stages/project, every stage 10 ms work.
- ``stage_skew``: 4 chains x 4 stages/project, stage work 4/12/12/12 ms
  (per-project total 160 ms in both profiles).
No network or model calls are used.
"""

from __future__ import annotations

import hashlib
import json
import random
import time
from dataclasses import dataclass
from typing import Any, Sequence

PROJECTS = 3
AGENTS = 6
CHAINS_PER_PROJECT = 4
STAGES = 4
TASK_COUNT = PROJECTS * CHAINS_PER_PROJECT * STAGES
PROFILES: dict[str, dict[str, Any]] = {
    "uniform": {
        "stage_work_ms": (10.0, 10.0, 10.0, 10.0),
        "chains_per_project": (4, 4, 4),
        "arrival": "eager",
    },
    "stage_skew": {
        "stage_work_ms": (4.0, 12.0, 12.0, 12.0),
        "chains_per_project": (4, 4, 4),
        "arrival": "eager",
    },
    "supplement_unbalanced": {
        "stage_work_ms": (10.0, 10.0, 10.0, 10.0),
        "chains_per_project": (6, 3, 3),
        "arrival": "eager",
    },
    "supplement_bursty": {
        "stage_work_ms": (10.0, 10.0, 10.0, 10.0),
        "chains_per_project": (4, 4, 4),
        "arrival": "staggered",
        "stagger_waves": 3,
        "stagger_wave_ms": 800,
        "stagger_jitter_ms": 20,
    },
}


@dataclass(frozen=True, slots=True)
class TaskSpec:
    id: str
    project: str
    deps: tuple[str, ...]
    payload: dict[str, Any]
    expected: str


def expected_result(task_id: str, seed: int, stage: int, a: int, b: int) -> str:
    raw = f"rq2:{task_id}:{seed}:{stage}:{a}:{b}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def build_workload(seed: int, profile: str = "uniform") -> list[TaskSpec]:
    if profile not in PROFILES:
        raise ValueError(f"unknown profile {profile!r}")
    stage_work = PROFILES[profile]["stage_work_ms"]
    chains_per_project = PROFILES[profile].get("chains_per_project", (CHAINS_PER_PROJECT,) * PROJECTS)
    tasks: list[TaskSpec] = []
    for p in range(PROJECTS):
        project = f"p{p}"
        chains = int(chains_per_project[p])
        for c in range(chains):
            prev: str | None = None
            for s in range(STAGES):
                task_id = f"{project}-c{c}-s{s}"
                deps = (prev,) if prev is not None else ()
                a = (seed + p * 17 + c * 5 + s * 3) % 97
                b = (seed // 7 + p * 11 + c * 13 + s * 19) % 89
                payload = {
                    "task": task_id,
                    "project": project,
                    "chain": c,
                    "stage": s,
                    "seed": seed,
                    "profile": profile,
                    "work_ms": float(stage_work[s]),
                    "a": a,
                    "b": b,
                }
                tasks.append(
                    TaskSpec(
                        id=task_id,
                        project=project,
                        deps=deps,
                        payload=payload,
                        expected=expected_result(task_id, seed, s, a, b),
                    )
                )
                prev = task_id
    random.Random(seed ^ (0 if profile == "uniform" else 0x51E7)).shuffle(tasks)
    return tasks


def execute_task(payload: dict[str, Any]) -> str:
    work_ms = float(payload.get("work_ms", 0.0))
    if work_ms > 0:
        time.sleep(work_ms / 1000.0)
    acc = int(payload["a"])
    stage = int(payload["stage"])
    for i in range(1000):
        acc = (acc + i * (stage + 1)) & 0xFFFFFFFF
    _ = acc
    return expected_result(
        str(payload["task"]),
        int(payload["seed"]),
        stage,
        int(payload["a"]),
        int(payload["b"]),
    )


def membership_matrix(seed: int) -> dict[str, list[str]]:
    """Regular seed-shuffled bipartite graph: 6 agents, degree 2, project degree 4."""
    pair_edges = [(0, 1), (0, 1), (1, 2), (1, 2), (2, 0), (2, 0)]
    rng = random.Random(seed ^ 0xB41A4CED)
    rng.shuffle(pair_edges)
    membership: dict[str, list[str]] = {}
    for i, (u, v) in enumerate(pair_edges):
        names = [f"p{u}", f"p{v}"]
        if rng.random() < 0.5:
            names.reverse()
        membership[f"a{i}"] = names
    return membership


def membership_graph_summary(membership: dict[str, list[str]]) -> dict[str, Any]:
    agent_degrees = {a: len(p) for a, p in sorted(membership.items())}
    project_degrees = {
        f"p{p}": sum(1 for projects in membership.values() if f"p{p}" in projects)
        for p in range(PROJECTS)
    }
    pair_counts: dict[str, int] = {}
    for projects in membership.values():
        key = ",".join(sorted(projects))
        pair_counts[key] = pair_counts.get(key, 0) + 1
    return {
        "agent_degrees": agent_degrees,
        "project_degrees": project_degrees,
        "pair_counts": dict(sorted(pair_counts.items())),
        "regular": (
            set(agent_degrees.values()) == {2}
            and set(project_degrees.values()) == {4}
            and set(pair_counts.values()) == {2}
        ),
    }


def supplement_bursty_arrivals(seed: int, profile: str) -> dict[str, int]:
    """Deterministic root arrival offsets for the bursty supplement (roots only)."""
    if profile != "supplement_bursty":
        return {}
    cfg = PROFILES[profile]
    waves = int(cfg.get("stagger_waves", 3))
    wave_ms = int(cfg.get("stagger_wave_ms", 800))
    jitter_ms = int(cfg.get("stagger_jitter_ms", 20))
    tasks = build_workload(seed, profile)
    roots: list[str] = [t.id for t in tasks if not t.deps]
    chains: list[tuple[str, int]] = []
    for tid in roots:
        chain = int(tid.split("-c")[1].split("-")[0])
        chains.append((tid, chain))
    rng = random.Random(seed ^ 0xB0B15E45)
    rng.shuffle(chains)
    offsets: dict[str, int] = {}
    for idx, (tid, _) in enumerate(chains):
        wave = idx % waves
        base = wave * wave_ms
        jitter = rng.randint(-jitter_ms, jitter_ms) if jitter_ms else 0
        offsets[tid] = max(0, base + jitter)
    for task in tasks:
        if task.id not in offsets:
            offsets[task.id] = 0
    return offsets


def serialize_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def verification_summary(
    tasks: Sequence[TaskSpec],
    results: Sequence[Any],
    assignments: dict[str, Sequence[str]],
) -> dict[str, Any]:
    expected = {t.id: t for t in tasks}
    by_agent: dict[str, list[Any]] = {a: [] for a in assignments}
    by_project: dict[str, int] = {f"p{p}": 0 for p in range(PROJECTS)}
    cross_project = 0
    wrong: list[str] = []
    unknown: list[str] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for r in results:
        if r.agent_id not in by_agent:
            unknown.append(r.task_id)
            continue
        by_agent[r.agent_id].append(r)
        task = expected.get(r.task_id)
        if task is None:
            unknown.append(r.task_id)
            continue
        if r.task_id in seen:
            duplicates.append(r.task_id)
        seen.add(r.task_id)
        if r.project_id not in assignments[r.agent_id]:
            cross_project += 1
        if str(r.outcome) != task.expected:
            wrong.append(r.task_id)
        else:
            if r.project_id in by_project:
                by_project[r.project_id] += 1
    all_ids = {t.id for t in tasks}
    missing = sorted(all_ids - seen)
    return {
        "tasks_total": len(tasks),
        "tasks_completed": len(results),
        "tasks_verified": len(results) - len(wrong) - len(unknown),
        "missing_tasks": missing,
        "wrong_results": wrong,
        "unknown_completions": unknown,
        "duplicate_completions": duplicates,
        "cross_project_completions": cross_project,
        "verified_by_project": by_project,
        "per_agent_completions": {a: len(v) for a, v in sorted(by_agent.items())},
    }
