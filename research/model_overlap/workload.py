"""Deterministic dependent workload, overlap membership, and exact oracle for
the model-backed RQ2 overlap experiment.

Each project contains independent 2-stage arithmetic chains. Stage 0 asks for
``(x * a + b) mod m``; stage 1 takes the *actual* stage-0 integer output and
asks for ``(prev * c + d) mod m``. The oracle independently computes exact
integer answers; model output must parse as a bare integer (no semantic
retries) and match the oracle exactly.
"""

from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from typing import Any, Sequence


@dataclass(frozen=True, slots=True)
class TaskSpec:
    id: str
    project: str
    chain: int
    stage: int
    deps: tuple[str, ...]
    payload: dict[str, Any]
    expected: int


def _tasks_for_chain(
    *, project: str, chain: int, seed: int, stages: int, rng: random.Random
) -> list[TaskSpec]:
    modulus = 101
    x = rng.randint(2, 60)
    expected = x
    specs: list[TaskSpec] = []
    prev_id: str | None = None
    for stage in range(stages):
        task_id = f"{project}-c{chain}-s{stage}"
        mul = rng.randint(2, modulus - 2)
        add = rng.randint(1, modulus - 2)
        if stage == 0:
            expected = (x * mul + add) % modulus
            base = x
        else:
            expected = (expected * mul + add) % modulus
            base = None
        payload: dict[str, Any] = {
            "task": task_id,
            "project": project,
            "chain": chain,
            "stage": stage,
            "seed": seed,
            "mul": mul,
            "add": add,
            "mod": modulus,
            "prev_task": prev_id,
        }
        if stage == 0:
            payload["base"] = base
        specs.append(
            TaskSpec(
                id=task_id,
                project=project,
                chain=chain,
                stage=stage,
                deps=(prev_id,) if prev_id else (),
                payload=payload,
                expected=expected,
            )
        )
        prev_id = task_id
    return specs


def build_workload(
    seed: int,
    *,
    projects: int = 3,
    chains: int = 2,
    stages: int = 2,
) -> list[TaskSpec]:
    if projects < 1 or chains < 1 or stages < 1:
        raise ValueError("projects, chains, stages must be >= 1")
    rng = random.Random(seed ^ 0x0F10A7)
    tasks: list[TaskSpec] = []
    for p in range(projects):
        project = f"p{p}"
        for chain in range(chains):
            tasks.extend(
                _tasks_for_chain(
                    project=project,
                    chain=chain,
                    seed=seed,
                    stages=stages,
                    rng=rng,
                )
            )
    order = list(tasks)
    random.Random(seed ^ 0xC0FFEE).shuffle(order)
    return order


def parse_exact_integer(content: Any) -> int | None:
    if not isinstance(content, str):
        return None
    match = re.fullmatch(r"\s*(-?\d+)\s*", content)
    if match is None:
        return None
    return int(match.group(1))


def build_prompt(payload: dict[str, Any], prev_value: int | None) -> str:
    if int(payload["stage"]) == 0:
        base = int(payload["base"])
    else:
        if prev_value is None:
            raise ValueError("stage > 0 requires a valid integer previous value")
        base = int(prev_value)
    return (
        f"Compute ({base} * {int(payload['mul'])} + {int(payload['add'])}) "
        f"mod {int(payload['mod'])}. Reply with only the integer result."
    )


def membership_for_overlap(
    seed: int,
    *,
    agents: int = 8,
    projects: int = 3,
    overlap_ratio: float,
) -> tuple[dict[str, list[str]], float]:
    """Balanced membership with a controlled fraction of multi-project agents.

    ``overlap_ratio`` in [0, 1]; multi-project count is ``round(agents *
    overlap_ratio)``, capped at ``agents``. Multi-project agents get a cyclic
    project pair; single-project agents are assigned to the least-loaded
    project so project coverage remains balanced. Agent/project order is
    shuffled deterministically from the seed.
    """
    if agents < 1 or projects < 1:
        raise ValueError("agents and projects must be >= 1")
    if not 0.0 <= overlap_ratio <= 1.0:
        raise ValueError("overlap_ratio must be in [0, 1]")
    rng = random.Random(seed ^ 0x0AE1A9)
    agent_ids = [f"a{i}" for i in range(agents)]
    rng.shuffle(agent_ids)
    multi_count = min(agents, int(round(agents * overlap_ratio)))
    if projects == 1:
        multi_count = 0
    result: dict[str, list[str]] = {}
    loads = {f"p{p}": 0 for p in range(projects)}
    for index, agent_id in enumerate(agent_ids):
        if index < multi_count:
            p0 = index % projects
            p1 = (index + 1) % projects
            projects_for_agent = [f"p{p0}"]
            if p1 != p0:
                projects_for_agent.append(f"p{p1}")
        else:
            # Minimum load, deterministic tie-break by rotated project order.
            start = rng.randrange(projects)
            best = min(
                range(projects),
                key=lambda p: (
                    loads[f"p{p}"],
                    (p - start) % projects,
                ),
            )
            projects_for_agent = [f"p{best}"]
        if rng.random() < 0.5:
            projects_for_agent.reverse()
        for project in projects_for_agent:
            loads[project] += 1
        result[agent_id] = projects_for_agent
    ordered = {agent_id: result[agent_id] for agent_id in sorted(result)}
    actual_ratio = round(multi_count / agents, 6)
    return ordered, actual_ratio


def verify_workload_specs(tasks: Sequence[TaskSpec]) -> dict[str, Any]:
    by_id = {t.id: t for t in tasks}
    chains: dict[tuple[str, int], list[TaskSpec]] = {}
    for task in tasks:
        chains.setdefault((task.project, task.chain), []).append(task)
    verified_chains = 0
    for chain_tasks in chains.values():
        if len({t.stage for t in chain_tasks}) == len(chain_tasks):
            verified_chains += 1
    missing_deps = [
        (t.id, dep) for t in tasks for dep in t.deps if dep not in by_id
    ]
    return {
        "tasks_total": len(tasks),
        "chains_total": len(chains),
        "independent_chains": verified_chains,
        "missing_deps": missing_deps,
    }


def expected_map(tasks: Sequence[TaskSpec]) -> dict[str, str]:
    return {task.id: str(task.expected) for task in tasks}


def serialize_payload(payload: dict[str, Any]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))
