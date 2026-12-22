"""Deterministic Stage-A workload: overlapping projects, DAG with cross-project artifacts.

See PREREGISTRATION.md. Everything is a pure function of (n_agents, seed, params).
"""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import asdict, dataclass, field


@dataclass(frozen=True)
class Params:
    n_agents: int
    seed: int
    arrival: str = "uniform"  # uniform | bursty | skewed
    jobs_per_agent: int = 3
    stages: int = 4
    preload_frac: float = 0.3
    window_s: float = 20.0
    work_mean_s: float = 2.0
    work_sigma: float = 0.5
    work_cap_s: float = 6.0
    history_per_agent: int = 0

    @property
    def history(self) -> int:
        return self.history_per_agent * self.n_agents


@dataclass(frozen=True)
class TaskSpec:
    id: str
    project: str
    job: int
    stage: int
    deps: tuple[str, ...]
    arrival_s: float
    work_s: float


@dataclass
class Workload:
    params: Params
    projects: list[str]
    agents: dict[str, list[str]]
    tasks: list[TaskSpec]
    expected: dict[str, str]
    meta: dict = field(default_factory=dict)

    def spec(self) -> dict[str, TaskSpec]:
        return {t.id: t for t in self.tasks}


def n_projects(n_agents: int) -> int:
    return max(3, n_agents // 4)


def membership(n_agents: int) -> tuple[list[str], dict[str, list[str]]]:
    p = n_projects(n_agents)
    projects = [f"p{i:03d}" for i in range(p)]
    agents: dict[str, list[str]] = {}
    for i in range(n_agents):
        a = i % p
        b = (i + 1 + i // p) % p
        if b == a:
            b = (a + 1) % p
        agents[f"a{i:04d}"] = [projects[a], projects[b]]
    return projects, agents


def output_of(task_id: str, seed: int, stage: int, dep_outputs: list[tuple[str, str]]) -> str:
    deps = "|".join(out for _, out in sorted(dep_outputs))
    return hashlib.sha256(f"{task_id}|{seed}|{stage}|{deps}".encode()).hexdigest()[:16]


def history_ids(n: int) -> list[str]:
    return [f"h{i:08d}" for i in range(n)]


def build(params: Params) -> Workload:
    rng = random.Random(params.seed * 1_000_003 + params.n_agents)
    projects, agents = membership(params.n_agents)
    p = len(projects)
    members: dict[str, set[str]] = {pr: set() for pr in projects}
    for aid, prs in agents.items():
        for pr in prs:
            members[pr].add(aid)
    neighbours = {
        pr: [q for q in projects if q != pr and members[pr] & members[q]] for pr in projects
    }
    n_jobs = params.jobs_per_agent * params.n_agents
    # project assignment
    if params.arrival == "skewed":
        hot = projects[: max(1, p // 10)]
        weights = [0.5 / len(hot) if pr in hot else 0.5 / (p - len(hot)) for pr in projects]
        job_proj = rng.choices(projects, weights=weights, k=n_jobs)
    else:
        job_proj = [projects[i % p] for i in range(n_jobs)]
        rng.shuffle(job_proj)
    # arrival times
    n_pre = int(round(params.preload_frac * n_jobs))
    arr = [0.0] * n_pre
    rest = n_jobs - n_pre
    if params.arrival == "bursty":
        centers = [0.15, 0.5, 0.85]
        for i in range(rest):
            arr.append(round(centers[i % 3] * params.window_s + rng.random(), 6))
    else:
        arr.extend(round(rng.random() * params.window_s, 6) for _ in range(rest))
    order = sorted(range(n_jobs), key=lambda j: (arr[j], j))
    mu = math.log(params.work_mean_s) - params.work_sigma**2 / 2
    tasks: list[TaskSpec] = []
    last_by_project: dict[str, list[int]] = {pr: [] for pr in projects}
    job_final2: dict[int, str] = {}  # job rank -> stage-2 task id
    for rank, j in enumerate(order):
        pr = job_proj[j]
        cross: str | None = None
        cands = [r for q in neighbours[pr] for r in last_by_project[q][-3:]]
        if cands:
            cross = job_final2[rng.choice(sorted(cands))]
        last_by_project[pr].append(rank)
        prev: str | None = None
        for s in range(params.stages):
            tid = f"j{rank:05d}-s{s}"
            deps: list[str] = []
            if prev:
                deps.append(prev)
            if s == params.stages - 1 and cross:
                deps.append(cross)
            work = min(params.work_cap_s, rng.lognormvariate(mu, params.work_sigma))
            tasks.append(TaskSpec(tid, pr, rank, s, tuple(sorted(deps)), arr[j], round(work, 4)))
            if s == 2:
                job_final2[rank] = tid
            prev = tid
    expected: dict[str, str] = {}
    for t in tasks:  # deps always precede in list order
        expected[t.id] = output_of(t.id, params.seed, t.stage, [(d, expected[d]) for d in t.deps])
    deg = sorted(len(v) for v in members.values())
    meta = {
        "n_projects": p,
        "n_tasks": len(tasks),
        "n_jobs": n_jobs,
        "project_degree_min_med_max": [deg[0], deg[len(deg) // 2], deg[-1]],
        "cross_project_deps": sum(1 for t in tasks if len(t.deps) == 2),
        "preloaded_tasks": sum(1 for t in tasks if t.arrival_s == 0.0),
        "params": asdict(params),
    }
    return Workload(params, projects, agents, tasks, expected, meta)
