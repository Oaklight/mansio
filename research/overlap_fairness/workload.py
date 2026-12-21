"""Deterministic overlapping-project workload and oracle for RQ2/H2.2.

Three projects each contain independent linear dependency chains. Every task
is a 4-stage chain stage; stage s depends on stage s-1 of the same chain. The
workload is fully deterministic from the seed: enqueue order, per-agent
project-membership assignment, project polling order, and expected outputs.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from typing import Any, Sequence

PROJECT_COUNT = 3
AGENT_COUNT = 8
CHAIN_COUNT = 8
STAGE_COUNT = 4


@dataclass(frozen=True, slots=True)
class TaskSpec:
    id: str
    project: str
    deps: tuple[str, ...]
    payload: dict[str, Any]
    expected: str


def expected_result(task_id: str, seed: int, stage: int, a: int, b: int) -> str:
    raw = f"{task_id}:{seed}:{stage}:{a}:{b}".encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def build_workload(
    seed: int,
    *,
    projects: int = PROJECT_COUNT,
    chains: int = CHAIN_COUNT,
    stages: int = STAGE_COUNT,
) -> list[TaskSpec]:
    """Build a seed-deterministic task set with all tasks predeclared.

    Enqueue order is shuffled deterministically over the whole task set. Queue
    implementations must enforce dependencies themselves; insertion order can
    put a successor before its predecessor.
    """
    if projects < 1 or chains < 1 or stages < 1:
        raise ValueError("projects, chains, and stages must be >= 1")
    tasks: list[TaskSpec] = []
    for p in range(projects):
        project = f"p{p}"
        for c in range(chains):
            prev: str | None = None
            for s in range(stages):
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
    random.Random(seed).shuffle(tasks)
    return tasks


def execute_task(payload: dict[str, Any], work_ms: float) -> str:
    """Deterministic simulated agent work: sleep plus tiny CPU loop."""
    if work_ms > 0:
        # Sleep is outside any queue transaction. The CPU loop adds a small
        # deterministic amount of work per task without model calls.
        import time

        time.sleep(work_ms / 1000.0)
    acc = int(payload["a"])
    for i in range(1000):
        acc = (acc + i * (int(payload["stage"]) + 1)) & 0xFFFFFFFF
    _ = acc  # retained for the tiny workload; output is deterministic hash
    return expected_result(
        str(payload["task"]),
        int(payload["seed"]),
        int(payload["stage"]),
        int(payload["a"]),
        int(payload["b"]),
    )


def membership_matrix(
    seed: int, *, agents: int = AGENT_COUNT, projects: int = PROJECT_COUNT
) -> dict[str, list[str]]:
    """Balanced overlapping membership: each agent belongs to 2 projects.

    For 8 agents and 3 projects the pair counts are 3/3/2, yielding project
    member counts 5/6/5 (difference <= 1). Pair-types are shuffled across
    agents and each agent's polling order is reversed deterministically by
    seed, so no fixed agent gets a privileged project order.
    """
    if agents < 1 or projects < 1:
        raise ValueError("agents and projects must be >= 1")
    rng = random.Random(seed ^ 0x5EED5EED)
    if projects == 1:
        base_pairs: list[tuple[int, ...]] = [(0,)] * agents
    else:
        base_pairs = [
            (i % projects, (i + 1) % projects) for i in range(max(agents, projects))
        ][:agents]
    rng.shuffle(base_pairs)
    membership: dict[str, list[str]] = {}
    for i in range(agents):
        pair = base_pairs[i % len(base_pairs)]
        names = [f"p{p}" for p in pair]
        if rng.random() < 0.5:
            names.reverse()
        membership[f"a{i}"] = names
    return membership


def serialize_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def verification_summary(
    tasks: Sequence[TaskSpec],
    results: Sequence[Any],
    assignments: dict[str, Sequence[str]],
) -> dict[str, Any]:
    """Independent correctness/oracle check over scheduler RunResult objects."""
    expected = {t.id: t for t in tasks}
    by_agent: dict[str, list[Any]] = {a: [] for a in assignments}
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
        "per_agent_completions": {a: len(v) for a, v in sorted(by_agent.items())},
    }
