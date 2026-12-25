"""Bounded offline optimization/comparison plumbing with deterministic fake executors.

This module does not implement recursive self-improvement. It validates that invalid, stale-head, and duplicate
attempts cannot move verified yield, and that baseline/Mansio arms can be compared at equal token or time budgets.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass

from research.self_hosted.ledger import Ledger
from research.self_hosted.oracle import Verdict
from research.self_hosted.protocol import TaskSpec, topo_order


@dataclass(frozen=True)
class OptimizationAttempt:
    head_sha: str
    content_sha256: str
    score: float
    tokens_in: int = 0
    tokens_out: int = 0
    duration_s: float = 0.0
    cost: float = 0.0

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


Executor = Callable[[TaskSpec, int], OptimizationAttempt]
Validator = Callable[[TaskSpec, OptimizationAttempt], Verdict]


def content_hash(attempt: OptimizationAttempt) -> str:
    if len(attempt.content_sha256) != 64 or any(c not in "0123456789abcdef" for c in attempt.content_sha256):
        raise ValueError("content_sha256 must be a lowercase SHA-256 hex digest")
    return attempt.content_sha256


def run_bounded(tasks: list[TaskSpec], executor: Executor, validate: Validator, ledger: Ledger, *,
                arm: str, exact_head_sha: str, max_attempts_per_task: int = 2,
                max_total_attempts: int | None = None, clock: Callable[[], float] = time.monotonic) -> dict:
    """Run a bounded fake/real executor while recording only oracle-valid, exact-head, new-content results."""
    if max_attempts_per_task < 1:
        raise ValueError("max_attempts_per_task must be >= 1")
    if max_total_attempts is not None and max_total_attempts < 1:
        raise ValueError("max_total_attempts must be >= 1")
    budget = max_total_attempts if max_total_attempts is not None else len(tasks) * max_attempts_per_task
    accepted: dict[str, str] = {}
    blocked: list[str] = []
    attempts = 0
    started = clock()
    for task in topo_order(tasks):
        if any(requirement not in accepted for requirement in task.requires):
            blocked.append(task.id)
            ledger.record(arm=arm, task_id=task.id, head_sha=exact_head_sha, valid=False, score=None,
                          cost=0.0, note="upstream_incomplete", content_sha256="", tokens_in=0, tokens_out=0,
                          duration_s=0.0, attempt=-1)
            continue
        for attempt_index in range(max_attempts_per_task):
            if attempts >= budget:
                return _summary(accepted, attempts, started, clock, blocked, stopped="attempt_budget")
            attempt_started = clock()
            try:
                attempt = executor(task, attempt_index)
            except Exception as exc:  # contain fake/real executor crashes; never expose exception text as evidence
                attempts += 1
                ledger.record(arm=arm, task_id=task.id, head_sha="", valid=False, score=None, cost=0.0,
                              note=f"executor:{type(exc).__name__}", content_sha256="", tokens_in=0, tokens_out=0,
                              duration_s=max(0.0, clock() - attempt_started), attempt=attempt_index)
                continue
            attempts += 1
            digest = content_hash(attempt)
            verdict = validate(task, attempt)
            exact = attempt.head_sha == exact_head_sha
            new = digest not in accepted.values()
            valid = verdict.ok and exact
            reason = verdict.reason
            if verdict.ok and not exact:
                reason = "stale_head"
            elif verdict.ok and not new:
                reason = "duplicate_content"
            ledger.record(arm=arm, task_id=task.id, head_sha=attempt.head_sha, valid=valid,
                          score=attempt.score, cost=attempt.cost, note=reason or verdict.tier,
                          content_sha256=digest, new_content=new, tokens_in=attempt.tokens_in,
                          tokens_out=attempt.tokens_out, duration_s=max(0.0, clock() - attempt_started),
                          reported_duration_s=attempt.duration_s, attempt=attempt_index)
            if valid:
                accepted[task.id] = digest  # task completion and unique verified yield are separate
                break
    return _summary(accepted, attempts, started, clock, blocked, stopped="completed")


def _summary(accepted: dict[str, str], attempts: int, started: float, clock: Callable[[], float],
             blocked: list[str], stopped: str) -> dict:
    unique = len(set(accepted.values()))
    return {"accepted": accepted, "completed_tasks": len(accepted), "verified_results": unique,
            "duplicate_results": len(accepted) - unique, "attempts": attempts,
            "blocked": blocked, "wall_s": max(0.0, clock() - started), "stopped": stopped}


def compare_at_equal_budget(rows: list[dict], arms: tuple[str, str], *, budget_tokens: int | None = None,
                            budget_s: float | None = None) -> dict:
    """Compare unique valid content at the same cumulative token or duration budget, including failed attempts."""
    if (budget_tokens is None) == (budget_s is None):
        raise ValueError("exactly one of budget_tokens and budget_s is required")
    if (budget_tokens if budget_tokens is not None else budget_s) <= 0:
        raise ValueError("comparison budget must be positive")
    out = {}
    for arm in arms:
        selected = sorted((r for r in rows if r["arm"] == arm), key=lambda r: r["ts"])
        used = 0.0
        content: set[str] = set()
        reached = False
        for row in selected:
            used += row.get("tokens_in", 0) + row.get("tokens_out", 0) if budget_tokens is not None else row.get("duration_s", 0)
            if row.get("valid") and row.get("content_sha256"):
                content.add(row["content_sha256"])
            limit = budget_tokens if budget_tokens is not None else budget_s
            if used >= limit:
                reached = True
                break
        out[arm] = {"verified_results": len(content), "used": used, "reached_budget": reached}
    return out


def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()
