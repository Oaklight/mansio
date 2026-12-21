"""Declared workload shapes for the RQ2 overlap-contention scaling study.

The shapes vary agent/project scale and queue depth at fixed global model
concurrency/rate controls. Every shape provides at least one initially
claimable root chain per agent so fairness is not structurally forced.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class WorkloadShape:
    name: str
    agents: int
    projects: int
    chains: int
    stages: int
    label: str

    @property
    def roots(self) -> int:
        return self.projects * self.chains

    @property
    def tasks(self) -> int:
        return self.roots * self.stages

    @property
    def tasks_per_agent(self) -> float:
        return self.tasks / self.agents

    @property
    def roots_per_agent(self) -> float:
        return self.roots / self.agents


SHAPES: dict[str, WorkloadShape] = {
    "small": WorkloadShape(
        name="small",
        agents=4,
        projects=2,
        chains=2,
        stages=2,
        label="low scale / shallow queue: 4 agents, 2 projects, 4 roots, 8 tasks",
    ),
    "medium": WorkloadShape(
        name="medium",
        agents=8,
        projects=3,
        chains=4,
        stages=2,
        label="medium scale / moderate queue: 8 agents, 3 projects, 12 roots, 24 tasks",
    ),
    "wide": WorkloadShape(
        name="wide",
        agents=8,
        projects=3,
        chains=8,
        stages=2,
        label="same scale / deep backlog: 8 agents, 3 projects, 24 roots, 48 tasks",
    ),
    "large": WorkloadShape(
        name="large",
        agents=12,
        projects=4,
        chains=4,
        stages=2,
        label="high scale / many-project contention: 12 agents, 4 projects, 16 roots, 32 tasks",
    ),
}


def get_shape(name: str) -> WorkloadShape:
    try:
        return SHAPES[name]
    except KeyError as exc:
        raise ValueError(f"unknown shape {name!r}") from exc


def validate_shape(shape: WorkloadShape) -> None:
    if shape.agents < 1 or shape.projects < 1:
        raise ValueError("agents and projects must be >= 1")
    if shape.chains < 1 or shape.stages < 2:
        raise ValueError("chains must be >= 1 and stages must be >= 2")
    if shape.roots < shape.agents:
        raise ValueError(
            f"shape {shape.name!r} has {shape.roots} root chains < {shape.agents} agents"
        )
    validate_membership_shape(shape)


def validate_membership_shape(shape: WorkloadShape) -> None:
    if shape.projects == 1:
        raise ValueError("projects must be >= 2 for overlap-density variation")


def shape_payload(shape: WorkloadShape) -> dict[str, object]:
    validate_shape(shape)
    return {
        "name": shape.name,
        "agents": shape.agents,
        "projects": shape.projects,
        "chains": shape.chains,
        "stages": shape.stages,
        "roots": shape.roots,
        "tasks": shape.tasks,
        "roots_per_agent": round(shape.roots_per_agent, 4),
        "tasks_per_agent": round(shape.tasks_per_agent, 4),
        "label": shape.label,
    }
