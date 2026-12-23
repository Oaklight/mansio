"""Task-graph spec for the self-hosted Mansio engineering workload (minimal, declarative)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class TaskSpec:
    id: str
    title: str
    requires: tuple[str, ...] = ()
    worktree: str = ""  # one isolated worktree per task; never the frozen runtime tree
    base_sha: str = ""  # commit the task starts from
    allowed_paths: tuple[str, ...] = ()  # edits outside these paths invalidate the result
    acceptance: dict[str, Any] = field(default_factory=dict)  # e.g. {"prereg": "...", "ci": true}


def load_graph(path_or_obj: str | Path | list[dict[str, Any]]) -> list[TaskSpec]:
    raw = path_or_obj if isinstance(path_or_obj, list) else json.loads(Path(path_or_obj).read_text())
    tasks = [
        TaskSpec(
            id=t["id"],
            title=t.get("title", t["id"]),
            requires=tuple(t.get("requires", ())),
            worktree=t.get("worktree", ""),
            base_sha=t.get("base_sha", ""),
            allowed_paths=tuple(t.get("allowed_paths", ())),
            acceptance=dict(t.get("acceptance", {})),
        )
        for t in raw
    ]
    validate(tasks)
    return tasks


def validate(tasks: list[TaskSpec]) -> None:
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate task ids")
    known = set(ids)
    for t in tasks:
        missing = set(t.requires) - known
        if missing:
            raise ValueError(f"{t.id} requires unknown tasks {sorted(missing)}")
    topo_order(tasks)  # raises on a cycle


def topo_order(tasks: list[TaskSpec]) -> list[TaskSpec]:
    by_id = {t.id: t for t in tasks}
    done: set[str] = set()
    out: list[TaskSpec] = []
    remaining = list(tasks)
    while remaining:
        ready = [t for t in remaining if set(t.requires) <= done]
        if not ready:
            raise ValueError("dependency cycle among " + ", ".join(sorted(t.id for t in remaining)))
        for t in ready:
            out.append(by_id[t.id])
            done.add(t.id)
        remaining = [t for t in remaining if t.id not in done]
    return out
