"""Minimal adapter: run a task graph through MailboxQueue (arm "mansio") or sequentially (arm "baseline").

The executor does the work (an agent, a script, or a test double) and reports a score and cost. The oracle,
not the executor, decides validity; only valid results are acked. Invalid attempts are released for retry
and recorded in the ledger with valid=False, so best-valid curves cannot be moved by unverified claims.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from mansio_v1.scheduler import MailboxQueue, Task
from research.self_hosted.ledger import Ledger
from research.self_hosted.oracle import Verdict
from research.self_hosted.protocol import TaskSpec, topo_order


@dataclass(frozen=True)
class Attempt:
    head_sha: str
    score: float | None
    cost: float


Executor = Callable[[TaskSpec], Attempt]
Validator = Callable[[TaskSpec, Attempt], Verdict]


def run_baseline(tasks: list[TaskSpec], executor: Executor, validate: Validator, ledger: Ledger,
                 *, arm: str = "baseline", max_attempts: int = 2) -> dict[str, bool]:
    """Independent baseline arm: same tasks, same executor/validator/ledger, no Mansio queue."""
    ok: dict[str, bool] = {}
    for t in topo_order(tasks):
        ok[t.id] = False
        if not all(ok.get(r) for r in t.requires):
            continue
        for _ in range(max_attempts):
            a = executor(t)
            v = validate(t, a)
            ledger.record(arm=arm, task_id=t.id, head_sha=a.head_sha, valid=v.ok, score=a.score,
                          cost=a.cost, note=f"{v.tier}:{v.reason}")
            if v.ok:
                ok[t.id] = True
                break
    return ok


def run_mansio(tasks: list[TaskSpec], db_path: Path, executor: Executor, validate: Validator,
               ledger: Ledger, *, arm: str = "mansio", agent_id: str = "worker-1",
               max_attempts: int = 2, project_id: str = "selfhost") -> dict[str, bool]:
    """Mansio arm: tasks go through MailboxQueue with ``requires``; ack only after evidence is valid."""
    q = MailboxQueue(db_path)
    by_id = {t.id: t for t in tasks}
    for t in topo_order(tasks):
        q.add(Task(id=t.id, project_id=project_id, title=t.title, requires=list(t.requires),
                   payload={"base_sha": t.base_sha, "worktree": t.worktree}))
    ok: dict[str, bool] = {t.id: False for t in tasks}
    tries: dict[str, int] = {}
    idle = 0
    while idle < 3:
        task = q.claim(agent_id, project_id)
        if task is None:
            idle += 1
            continue
        idle = 0
        spec = by_id[task.id]
        if not all(ok[r] for r in spec.requires):  # upstream failed: the queue only knows it was acked
            q.done(agent_id, task.id, json.dumps({"skipped": "upstream failed"}), claim=task.claim)
            continue
        tries[spec.id] = tries.get(spec.id, 0) + 1
        a = executor(spec)
        v = validate(spec, a)
        ledger.record(arm=arm, task_id=spec.id, head_sha=a.head_sha, valid=v.ok, score=a.score,
                      cost=a.cost, note=f"{v.tier}:{v.reason}")
        if v.ok:
            q.done(agent_id, task.id, json.dumps({"head": a.head_sha, "score": a.score}), claim=task.claim)
            ok[spec.id] = True
        elif tries[spec.id] < max_attempts:
            q.release(agent_id, task.id, claim=task.claim)
        else:
            q.done(agent_id, task.id, json.dumps({"failed": v.reason}), claim=task.claim)
    return ok
