#!/usr/bin/env python3
"""Bounded real-model RQ2 overlap competition.

Runs the same 8-agent x 3-project model-backed dependency workload through two
matched protocols under the real ``BipartiteScheduler``:
  * ``minimal_queue_app``: reviewed #606 MinimalQueueB minimal single-table
    queue + application-level scheduler dependency/project protocol.
  * ``mansio``: real MailboxQueue over the public L1 Mailbox API.
Varying overlap ratios control the fraction of multi-project agents. Every
model call goes through the bounded rate limiter/retry client in
``research/collab/model_client.py``. The oracle is exact integer arithmetic;
no semantic retries occur after an incorrect/invalid model answer.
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
from typing import Any, Callable, Sequence

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task  # noqa: E402
from research.collab.model_client import (  # noqa: E402
    FairRateLimiter,
    GatewayClient,
    ModelCaller,
)
from research.overlap_fairness.protocols import make_queue  # noqa: E402
from research.overlap_fairness.run_matrix import (  # noqa: E402
    RecordingQueue,
    _filesystem_type,
    _gini,
    _jain,
    _nice_value,
    _pct,
    _snapshot_inner,
)
from research.model_overlap.workload import (  # noqa: E402
    TaskSpec,
    build_prompt,
    build_workload,
    membership_for_overlap,
    parse_exact_integer,
)

DEFAULT_SEEDS = "20261221,20261222,20261223"
DEFAULT_RATIOS = "0.25,0.5,1.0"
DEFAULT_PROTOCOLS = "minimal_queue_app,mansio"
CODE_DEPENDENCIES = (
    "research/model_overlap/run_overlap_model.py",
    "research/model_overlap/workload.py",
    "research/model_overlap/analyze.py",
    "research/overlap_fairness/protocols.py",
    "research/overlap_fairness/run_matrix.py",
    "research/overlap_fairness/fair_sqlite.py",
    "research/overlap_fairness/workload.py",
    "research/minqueue_baseline/baseline_queue.py",
    "research/collab/model_client.py",
    "src/mansio_v1/scheduler.py",
    "src/mansio_v1/mailbox.py",
)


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
        return subprocess.check_output(
            ["git", "-C", str(root), *args],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return ""


def _source_provenance() -> dict[str, Any]:
    return {
        "source_commit": _git(ROOT, "rev-parse", "HEAD") or "unknown",
        "source_dirty": bool(_git(ROOT, "status", "--porcelain")),
    }


def _script_hashes() -> dict[str, str]:
    return {
        rel: _sha256_file(ROOT / rel)
        for rel in CODE_DEPENDENCIES
        if (ROOT / rel).is_file()
    }


def _host_info(work_root: Path) -> dict[str, Any]:
    uname = platform.uname()
    affinity = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None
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
        "cpu_affinity": affinity,
    }


def _gateway_info(client: GatewayClient, model: str) -> dict[str, Any]:
    health = client.health()
    models = client.list_models()
    ids: list[str] = []
    if models.get("ok") and isinstance(models.get("parsed"), dict):
        for item in models["parsed"].get("data", []):
            if isinstance(item, dict) and item.get("id"):
                ids.append(str(item["id"]))
    return {
        "api_host": client.host,
        "api_key_recorded": False,
        "health": {
            "ok": health.get("ok"),
            "http_status": health.get("http_status"),
            "body": health.get("parsed") if isinstance(health.get("parsed"), dict) else health.get("raw_head"),
            "latency_ms": health.get("latency_ms"),
            "error_type": health.get("error_type"),
            "error": health.get("error"),
        },
        "models": {
            "ok": models.get("ok"),
            "http_status": models.get("http_status"),
            "count": len(ids),
            "requested_model": model,
            "requested_present": model in ids,
            "missing_requested": [] if model in ids else [model],
        },
        "captured_at": _utc_now(),
    }


def _gateway_preflight(
    client: GatewayClient, limiter: FairRateLimiter, *, model: str, max_tokens: int
) -> dict[str, Any]:
    caller = ModelCaller(
        client=client,
        limiter=limiter,
        max_attempts=1,
        retry_backoff_s=0.0,
        max_total_calls=1,
        max_total_tokens=max(1000, max_tokens * 4),
        total_budget_s=30.0,
        max_retry_after_s=10.0,
    )
    result = caller.generate(
        model=model,
        prompt="Reply with the single digit 0.",
        seed=0,
        max_tokens=max_tokens,
        temperature=0.0,
        reasoning_effort="low",
        timeout_s=30.0,
    )
    return {
        "ok": bool(result.get("ok")),
        "content": result.get("content"),
        "finish_reason": result.get("finish_reason"),
        "response_model": result.get("response_model"),
        "usage": result.get("usage"),
        "retries": result.get("retries"),
        "error": result.get("error"),
        "attempts": result.get("attempts"),
    }


def _task_seed(seed: int, task_id: str) -> int:
    raw = hashlib.sha256(f"{seed}:{task_id}".encode()).hexdigest()[:8]
    return int(raw, 16) % 2_147_483_647


class ModelTrialState:
    """Thread-safe per-task model outputs and call records."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.results: dict[str, str] = {}
        self.records: dict[str, dict[str, Any]] = {}

    def set_result(self, task_id: str, outcome: str) -> None:
        with self._lock:
            self.results[task_id] = outcome

    def get_result(self, task_id: str) -> str | None:
        with self._lock:
            return self.results.get(task_id)

    def set_record(self, task_id: str, record: dict[str, Any]) -> None:
        with self._lock:
            self.records[task_id] = record

    def all_records(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.records[k] for k in sorted(self.records)]


def _trim_attempt(attempt: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "attempt",
        "ok",
        "http_status",
        "error_type",
        "error",
        "latency_ms",
        "queue_wait_ms",
        "interval_wait_ms",
        "concurrency_wait_ms",
        "finish_reason",
        "response_model",
        "retry_sleep_s",
        "usage",
    )
    return {k: attempt.get(k) for k in keys if k in attempt}


def _run_trial(
    *,
    protocol: str,
    seed: int,
    overlap_ratio: float,
    config: dict[str, Any],
    work_root: Path,
    trial_index: int,
    generate: Callable[[str, int], dict[str, Any]],
) -> dict[str, Any]:
    tasks = build_workload(
        seed,
        projects=config["projects"],
        chains=config["chains"],
        stages=config["stages"],
    )
    assignments, actual_overlap = membership_for_overlap(
        seed,
        agents=config["agents"],
        projects=config["projects"],
        overlap_ratio=overlap_ratio,
    )
    task_map = {t.id: t for t in tasks}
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
    order = list(scheduler_tasks)
    random.Random(seed ^ 0x5EED1234).shuffle(order)

    trial_dir = Path(tempfile.mkdtemp(prefix=f"model-overlap-{protocol}-{seed}-", dir=work_root))
    db_path = trial_dir / "queue.db"
    inner: Any = None
    state = ModelTrialState()
    try:
        backend = "mansio" if protocol == "mansio" else "minimal_project"
        inner = make_queue(
            backend,
            str(db_path),
            lease_ms=config["lease_ms"],
            max_attempts=config["max_attempts"],
        )
        setup_start_ns = time.perf_counter_ns()
        for task in order:
            inner.add(task)
        setup_ms = (time.perf_counter_ns() - setup_start_ns) / 1e6
        recorder = RecordingQueue(inner, backend, assignments)

        def work_for(agent_id: str) -> Callable[[Task], str]:
            def work(task: Task) -> str:
                spec = task_map[task.id]
                payload = spec.payload
                call_start_ns = time.perf_counter_ns()
                call_record: dict[str, Any] = {
                    "task_id": task.id,
                    "agent": agent_id,
                    "project": spec.project,
                    "chain": spec.chain,
                    "stage": spec.stage,
                    "skipped": False,
                    "skip_reason": None,
                    "call_ok": False,
                    "invalid_content": False,
                    "parse_ok": False,
                    "outcome": None,
                    "content": None,
                    "attempts": [],
                    "attempts_count": 0,
                    "retries": 0,
                    "http_statuses": [],
                    "usage": {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "reasoning_tokens": 0,
                        "total_tokens": 0,
                    },
                    "api_latency_ms": 0.0,
                    "admission_wait_ms": 0.0,
                    "call_wall_ms": 0.0,
                    "prompt": None,
                    "error": None,
                }
                prev_value: int | None = None
                if spec.stage > 0:
                    prev_text = state.get_result(str(payload["prev_task"]))
                    prev_value = parse_exact_integer(prev_text)
                    if prev_value is None:
                        outcome = "ERROR:missing_parent"
                        call_record.update(
                            {
                                "skipped": True,
                                "skip_reason": "missing_parent",
                                "outcome": outcome,
                                "error": "missing or invalid predecessor answer",
                                "call_wall_ms": round(
                                    (time.perf_counter_ns() - call_start_ns) / 1e6, 4
                                ),
                            }
                        )
                        state.set_record(task.id, call_record)
                        state.set_result(task.id, outcome)
                        return outcome
                try:
                    prompt = build_prompt(payload, prev_value)
                except Exception as exc:  # noqa: BLE001
                    outcome = "ERROR:prompt"
                    call_record.update(
                        {
                            "skipped": True,
                            "skip_reason": "prompt_error",
                            "outcome": outcome,
                            "error": type(exc).__name__,
                            "call_wall_ms": round(
                                (time.perf_counter_ns() - call_start_ns) / 1e6, 4
                            ),
                        }
                    )
                    state.set_record(task.id, call_record)
                    state.set_result(task.id, outcome)
                    return outcome
                call_record["prompt"] = prompt
                try:
                    response = generate(prompt, _task_seed(seed, task.id))
                except Exception as exc:  # noqa: BLE001
                    outcome = "ERROR:model_exception"
                    call_record.update(
                        {
                            "call_ok": False,
                            "outcome": outcome,
                            "error": f"{type(exc).__name__}: {str(exc)[:120]}",
                            "call_wall_ms": round(
                                (time.perf_counter_ns() - call_start_ns) / 1e6, 4
                            ),
                        }
                    )
                    state.set_record(task.id, call_record)
                    state.set_result(task.id, outcome)
                    return outcome
                call_wall_ms = (time.perf_counter_ns() - call_start_ns) / 1e6
                attempts_raw = response.get("attempts") or []
                attempts = [_trim_attempt(a) for a in attempts_raw if isinstance(a, dict)]
                usage = response.get("usage") or {}
                clean_usage = {
                    "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
                    "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
                    "reasoning_tokens": int(usage.get("reasoning_tokens", 0) or 0),
                    "total_tokens": int(usage.get("total_tokens", 0) or 0),
                }
                call_record.update(
                    {
                        "call_ok": bool(response.get("ok")),
                        "content": response.get("content"),
                        "attempts": attempts,
                        "attempts_count": len(attempts),
                        "retries": int(response.get("retries", 0) or 0),
                        "http_statuses": [a.get("http_status") for a in attempts],
                        "usage": clean_usage,
                        "api_latency_ms": round(
                            sum(float(a.get("latency_ms") or 0.0) for a in attempts), 4
                        ),
                        "admission_wait_ms": round(
                            sum(
                                float(a.get("queue_wait_ms") or 0.0)
                                for a in attempts
                            ),
                            4,
                        ),
                        "call_wall_ms": round(call_wall_ms, 4),
                        "finish_reason": response.get("finish_reason"),
                        "response_model": response.get("response_model"),
                        "error": response.get("error"),
                    }
                )
                if not response.get("ok"):
                    outcome = "ERROR:model_call_failed"
                    call_record["outcome"] = outcome
                else:
                    parsed = parse_exact_integer(response.get("content"))
                    if parsed is None:
                        outcome = "ERROR:invalid_content"
                        call_record.update(
                            {
                                "invalid_content": True,
                                "outcome": outcome,
                            }
                        )
                    else:
                        outcome = str(parsed)
                        call_record.update(
                            {
                                "parse_ok": True,
                                "outcome": outcome,
                            }
                        )
                state.set_record(task.id, call_record)
                state.set_result(task.id, outcome)
                return outcome

            return work

        specs = [
            AgentSpec(agent_id, list(proj), work_for(agent_id))
            for agent_id, proj in sorted(assignments.items())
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
        worker_startup_ms = max(0.0, (start_ns - raw_start_ns) / 1e6)
        snap = _snapshot_inner(inner, backend)
    finally:
        if inner is not None:
            close = getattr(inner, "close", None)
            if callable(close):
                close()
        shutil.rmtree(trial_dir, ignore_errors=True)

    wall_ms = max((end_ns - start_ns) / 1e6, 1e-9)
    results_by_id: dict[str, Any] = {}
    duplicate_completions: list[str] = []
    for result in results:
        if result.task_id in results_by_id:
            duplicate_completions.append(result.task_id)
        else:
            results_by_id[result.task_id] = result
    wrong_results: list[str] = []
    verified_tasks: list[str] = []
    for task in tasks:
        result = results_by_id.get(task.id)
        if result is not None and str(result.outcome) == str(task.expected):
            verified_tasks.append(task.id)
        elif result is not None:
            wrong_results.append(task.id)
    missing_tasks = sorted(t.id for t in tasks if t.id not in results_by_id)
    unknown_completions = sorted(
        t.task_id for t in results if t.task_id not in task_map
    )
    chain_groups: dict[tuple[str, int], list[TaskSpec]] = defaultdict(list)
    for task in tasks:
        chain_groups[(task.project, task.chain)].append(task)
    chains_total = len(chain_groups)
    chains_verified = 0
    for group in chain_groups.values():
        if all(task.id in set(verified_tasks) for task in group):
            chains_verified += 1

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
    dependency_violations: list[str] = []
    dependency_overlaps: list[str] = []
    wait_ms_values: list[float] = []
    task_rows: list[dict[str, Any]] = []
    state_records = {rec["task_id"]: rec for rec in state.all_records()}
    for task in tasks:
        claim = claim_by_task.get(task.id)
        done = done_by_task.get(task.id)
        result = results_by_id.get(task.id)
        ready_start_ns: int | None = start_ns
        ready_return_ns: int | None = start_ns
        if task.deps:
            dep_done = [done_by_task[d] for d in task.deps if d in done_by_task]
            if len(dep_done) == len(task.deps):
                ready_start_ns = max(int(d["done_start_ns"]) for d in dep_done)
                ready_return_ns = max(int(d["ts_ns"]) for d in dep_done)
            else:
                ready_start_ns = None
                ready_return_ns = None
        wait_ms: float | None = None
        overlap = False
        if claim is not None and ready_start_ns is not None and ready_return_ns is not None:
            if claim["ts_ns"] < ready_start_ns:
                dependency_violations.append(task.id)
            elif claim["ts_ns"] < ready_return_ns:
                overlap = True
                dependency_overlaps.append(task.id)
            wait_ms = max(0.0, (claim["ts_ns"] - ready_return_ns) / 1e6)
            wait_ms_values.append(wait_ms)
        call = state_records.get(task.id)
        task_rows.append(
            {
                "id": task.id,
                "project": task.project,
                "chain": task.chain,
                "stage": task.stage,
                "deps": list(task.deps),
                "agent": None if claim is None else claim["agent"],
                "requested_project": None if claim is None else claim["requested_project"],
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
                "expected": str(task.expected),
                "outcome": None if result is None else str(result.outcome),
                "verified": result is not None and str(result.outcome) == str(task.expected),
                "model": call,
            }
        )

    records = state.all_records()
    model_calls = sum(1 for r in records if not r["skipped"])
    model_attempts = sum(int(r["attempts_count"]) for r in records)
    model_retries = sum(int(r["retries"]) for r in records)
    model_failures = sum(
        1 for r in records if not r["skipped"] and not r["call_ok"]
    )
    invalid_content_tasks = sum(1 for r in records if r["invalid_content"])
    missing_parent_tasks = sum(
        1 for r in records if r["skipped"] and r["skip_reason"] == "missing_parent"
    )
    prompt_tokens = sum(int(r["usage"]["prompt_tokens"]) for r in records)
    completion_tokens = sum(int(r["usage"]["completion_tokens"]) for r in records)
    reasoning_tokens = sum(int(r["usage"]["reasoning_tokens"]) for r in records)
    total_tokens = sum(int(r["usage"]["total_tokens"]) for r in records)
    status_counts: dict[str, int] = defaultdict(int)
    error_type_counts: dict[str, int] = defaultdict(int)
    for rec in records:
        for attempt in rec["attempts"]:
            status = attempt.get("http_status")
            status_counts[str(status) if status is not None else "none"] += 1
            et = attempt.get("error_type")
            if et:
                error_type_counts[str(et)] += 1
    api_latencies = [
        float(r["api_latency_ms"]) for r in records if not r["skipped"] and r["attempts_count"]
    ]
    admission_waits = [
        float(r["admission_wait_ms"]) for r in records if not r["skipped"]
    ]
    call_walls = [
        float(r["call_wall_ms"]) for r in records if not r["skipped"]
    ]

    verified_by_agent: dict[str, int] = {a: 0 for a in assignments}
    completions_by_agent: dict[str, int] = {a: 0 for a in assignments}
    agent_done_times: dict[str, list[int]] = {a: [] for a in assignments}
    for result in results:
        if result.agent_id in completions_by_agent:
            completions_by_agent[result.agent_id] += 1
    for ev in dones:
        agent = str(ev["agent"])
        task = task_map.get(str(ev["task_id"]))
        if (
            agent in agent_done_times
            and task is not None
            and str(ev.get("outcome")) == str(task.expected)
        ):
            verified_by_agent[agent] += 1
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
    tokens_by_agent: dict[str, int] = {a: 0 for a in assignments}
    model_calls_by_agent: dict[str, int] = {a: 0 for a in assignments}
    for rec in records:
        agent = rec["agent"]
        if agent in tokens_by_agent:
            tokens_by_agent[agent] += int(rec["usage"]["total_tokens"])
            if not rec["skipped"]:
                model_calls_by_agent[agent] += 1
    per_agent = {
        agent: {
            "allowed_projects": assignments[agent],
            "completions": completions_by_agent[agent],
            "verified": verified_by_agent[agent],
            "model_calls": model_calls_by_agent[agent],
            "tokens_total": tokens_by_agent[agent],
            "starvation_gap_ms": starvation_gaps_ms[agent],
            "poll_calls": int(recorder.poll_attempts.get(agent, 0)),
        }
        for agent in sorted(assignments)
    }
    metrics = {
        "tasks_total": len(tasks),
        "tasks_completed": len(results),
        "tasks_verified": len(verified_tasks),
        "oracle_pass_rate": round(len(verified_tasks) / len(tasks), 6) if tasks else None,
        "chains_total": chains_total,
        "chains_verified": chains_verified,
        "wrong_results": wrong_results,
        "missing_tasks": missing_tasks,
        "unknown_completions": unknown_completions,
        "duplicate_completions": duplicate_completions,
        "duplicate_claim_events": sorted(duplicate_claim_events),
        "duplicate_done_events": sorted(duplicate_done_events),
        "cross_project_claims": cross_project_claims,
        "requested_project_mismatches": requested_project_mismatches,
        "dependency_violations": sorted(dependency_violations),
        "dependency_order_overlaps": sorted(dependency_overlaps),
        "done_errors": list(recorder.done_errors),
        "wall_ms": round(wall_ms, 4),
        "setup_ms": round(setup_ms, 4),
        "worker_startup_ms": round(worker_startup_ms, 4),
        "cpu_ms": round(cpu_ms, 4),
        "tasks_per_s": round(len(verified_tasks) / (wall_ms / 1000.0), 4),
        "jain_completions": _jain(completion_counts),
        "gini_completions": _gini(completion_counts),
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
        "model_calls": model_calls,
        "model_attempts": model_attempts,
        "model_retries": model_retries,
        "model_failures": model_failures,
        "invalid_content_tasks": invalid_content_tasks,
        "missing_parent_tasks": missing_parent_tasks,
        "model_http_status_counts": dict(sorted(status_counts.items())),
        "model_error_type_counts": dict(sorted(error_type_counts.items())),
        "model_api_latency_count": len(api_latencies),
        "model_api_latency_p50_ms": _pct(api_latencies, 50),
        "model_api_latency_p95_ms": _pct(api_latencies, 95),
        "model_call_wall_p50_ms": _pct(call_walls, 50),
        "model_call_wall_p95_ms": _pct(call_walls, 95),
        "model_admission_wait_p95_ms": _pct(admission_waits, 95),
        "tokens_prompt": prompt_tokens,
        "tokens_completion": completion_tokens,
        "tokens_reasoning": reasoning_tokens,
        "tokens_total": total_tokens,
        "tokens_per_verified": round(total_tokens / len(verified_tasks), 4)
        if verified_tasks
        else None,
        "calls_per_verified": round(model_calls / len(verified_tasks), 4)
        if verified_tasks
        else None,
        "cost_usd": None,
        "cost_note": "Rosetta exposes no pricing field; tokens are the cost proxy.",
        "snapshot": snap,
        "all_tasks_acked": snap.get("status_counts", {}).get("acked") == len(tasks),
        "timed_out": len(verified_tasks) < len(tasks),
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
        "overlap_ratio_requested": overlap_ratio,
        "overlap_ratio_actual": actual_overlap,
        "membership": assignments,
        "config": config,
        "metrics": metrics,
        "per_agent": per_agent,
        "tasks": task_rows,
        "events": event_export,
    }


def resolve_api_key(args: argparse.Namespace) -> str:
    raw = ""
    if getattr(args, "api_key_file", ""):
        raw = Path(args.api_key_file).read_text(encoding="utf-8").strip()
    elif getattr(args, "api_key_env", ""):
        raw = os.environ.get(args.api_key_env, "").strip()
    if not raw:
        raise SystemExit("ERROR: API key not provided (env or --api-key-file)")
    return raw


def _build_limiter(config: dict[str, Any]) -> FairRateLimiter:
    return FairRateLimiter(
        global_concurrency=config["global_concurrency"],
        per_model_concurrency=config["per_model_concurrency"],
        min_start_interval_s=config["min_start_interval_s"],
        max_requests_per_minute=config["max_rpm"],
        max_tokens_per_minute=config["max_tpm"],
    )


def run_experiment(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    api_key = resolve_api_key(args)
    client = GatewayClient(
        api_base=args.api_base,
        tunnel=args.tunnel,
        api_key=api_key,
        default_timeout_s=args.call_timeout_s,
    )
    config = {
        "seeds": args.seeds,
        "overlap_ratios": args.overlap_ratios,
        "protocols": args.protocols,
        "agents": args.agents,
        "projects": args.projects,
        "chains": args.chains,
        "stages": args.stages,
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "reasoning_effort": args.reasoning_effort,
        "lease_ms": args.lease_ms,
        "max_attempts": args.max_attempts,
        "timeout_s": args.timeout_s,
        "drain_idle_s": args.drain_idle_s,
        "call_timeout_s": args.call_timeout_s,
        "max_model_attempts": args.max_model_attempts,
        "retry_backoff_s": args.retry_backoff_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
        "trial_max_calls": args.trial_max_calls,
        "trial_max_tokens": args.trial_max_tokens,
        "suite_budget_s": args.suite_budget_s,
        "global_max_calls": args.global_max_calls,
        "global_max_tokens": args.global_max_tokens,
    }
    limiter = _build_limiter(config)
    gateway = _gateway_info(client, args.model)
    preflight = _gateway_preflight(
        client, limiter, model=args.model, max_tokens=args.max_tokens
    )
    base_payload: dict[str, Any] = {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "provenance": _source_provenance(),
        "command_argv": list(sys.argv),
        "script_sha256": _script_hashes(),
        "host": _host_info(args.work_root),
        "gateway": gateway,
        "preflight": preflight,
        "config": config,
        "trials": [],
        "blocked": False,
    }
    if not gateway["health"].get("ok") or not gateway["models"].get("ok") or not preflight.get("ok"):
        base_payload["blocked"] = True
        base_payload["blocked_reason"] = "gateway health/models/preflight failed"
        return base_payload, 2

    max_cells = len(args.seeds) * len(args.overlap_ratios) * len(args.protocols)
    if max_cells * args.trial_max_calls > args.global_max_calls:
        raise SystemExit(
            "ERROR: configured trial_max_calls * cells exceeds global_max_calls bound"
        )
    if max_cells * args.trial_max_tokens > args.global_max_tokens:
        raise SystemExit(
            "ERROR: configured trial_max_tokens * cells exceeds global_max_tokens bound"
        )
    trials: list[dict[str, Any]] = []
    trial_index = 0
    suite_started = time.monotonic()
    cumulative_calls = 0
    cumulative_tokens = 0
    stopped_reason: str | None = None
    cell_index = 0
    for seed in args.seeds:
        for ratio in args.overlap_ratios:
            order = _balanced_protocol_order(args.protocols, cell_index)
            cell_index += 1
            for protocol in order:
                if time.monotonic() - suite_started > args.suite_budget_s:
                    stopped_reason = "suite_budget_s exceeded"
                    break
                if cumulative_calls >= args.global_max_calls:
                    stopped_reason = "global_max_calls exceeded"
                    break
                if cumulative_tokens >= args.global_max_tokens:
                    stopped_reason = "global_max_tokens exceeded"
                    break
                caller = ModelCaller(
                    client=client,
                    limiter=limiter,
                    max_attempts=args.max_model_attempts,
                    retry_backoff_s=args.retry_backoff_s,
                    max_total_calls=args.trial_max_calls,
                    max_total_tokens=args.trial_max_tokens,
                    total_budget_s=float(args.timeout_s),
                    max_retry_after_s=args.max_retry_after_s,
                )

                def generate(prompt: str, call_seed: int, _caller: ModelCaller = caller) -> dict[str, Any]:
                    return _caller.generate(
                        model=args.model,
                        prompt=prompt,
                        seed=call_seed,
                        max_tokens=args.max_tokens,
                        temperature=args.temperature,
                        reasoning_effort=args.reasoning_effort,
                        timeout_s=args.call_timeout_s,
                    )

                trial = _run_trial(
                    protocol=protocol,
                    seed=seed,
                    overlap_ratio=ratio,
                    config=config,
                    work_root=args.work_root,
                    trial_index=trial_index,
                    generate=generate,
                )
                trial["protocol_order"] = order
                trials.append(trial)
                cumulative_calls += caller.attempt_count
                cumulative_tokens += caller.total_tokens
                trial_index += 1
            if stopped_reason:
                break
        if stopped_reason:
            break
    base_payload["trials"] = trials
    base_payload["global_totals"] = {
        "trials_completed": len(trials),
        "expected_trials": max_cells,
        "model_attempts": cumulative_calls,
        "tokens_total": cumulative_tokens,
        "stopped_reason": stopped_reason,
        "suite_elapsed_s": round(time.monotonic() - suite_started, 3),
    }
    return base_payload, 0


def _balanced_protocol_order(protocols: Sequence[str], cell_index: int) -> list[str]:
    """Rotate protocol execution order across cells so order is balanced."""
    order = list(protocols)
    if not order:
        return order
    shift = cell_index % len(order)
    return order[shift:] + order[:shift]


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("research/model_overlap/results/model_overlap.json"))
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--overlap-ratios", default=DEFAULT_RATIOS)
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS)
    parser.add_argument("--agents", type=int, default=8)
    parser.add_argument("--projects", type=int, default=3)
    parser.add_argument("--chains", type=int, default=4)
    parser.add_argument("--stages", type=int, default=2)
    parser.add_argument("--lease-ms", type=int, default=120000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=90.0)
    parser.add_argument("--drain-idle-s", type=float, default=0.2)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
    parser.add_argument("--tunnel", default="")
    parser.add_argument("--api-key-env", default="ROSETTA_API_KEY")
    parser.add_argument("--api-key-file", default="")
    parser.add_argument("--model", default="inkling-2-small")
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=512)
    parser.add_argument("--reasoning-effort", default="low")
    parser.add_argument("--call-timeout-s", type=float, default=30.0)
    parser.add_argument("--max-model-attempts", type=int, default=2)
    parser.add_argument("--retry-backoff-s", type=float, default=0.5)
    parser.add_argument("--max-retry-after-s", type=float, default=15.0)
    parser.add_argument("--global-concurrency", type=int, default=4)
    parser.add_argument("--per-model-concurrency", type=int, default=2)
    parser.add_argument("--min-start-interval-s", type=float, default=0.2)
    parser.add_argument("--max-rpm", type=int, default=240)
    parser.add_argument("--max-tpm", type=int, default=40000)
    parser.add_argument("--trial-max-calls", type=int, default=32)
    parser.add_argument("--trial-max-tokens", type=int, default=6000)
    parser.add_argument("--suite-budget-s", type=float, default=900.0)
    parser.add_argument("--global-max-calls", type=int, default=600)
    parser.add_argument("--global-max-tokens", type=int, default=120000)
    args = parser.parse_args(argv)
    args.seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    args.overlap_ratios = [float(s.strip()) for s in args.overlap_ratios.split(",") if s.strip()]
    args.protocols = [p.strip() for p in args.protocols.split(",") if p.strip()]
    for protocol in args.protocols:
        if protocol not in ("minimal_queue_app", "mansio"):
            raise SystemExit(f"ERROR: unknown protocol {protocol!r}")
    if args.projects * args.chains < args.agents:
        raise SystemExit(
            "ERROR: projects * chains must be >= agents so every agent has an "
            "initially claimable chain root (fairness workload is otherwise structurally forced)"
        )
    args.work_root.mkdir(parents=True, exist_ok=True)
    payload, rc = run_experiment(args)
    _write_json(args.out, payload)
    if payload.get("blocked"):
        print(f"BLOCKED: {payload.get('blocked_reason')} (wrote {args.out})")
    else:
        print(
            f"wrote {args.out} trials={len(payload['trials'])} "
            f"source={payload['provenance']['source_commit']} "
            f"dirty={payload['provenance']['source_dirty']} "
            f"calls={payload['global_totals']['model_attempts']} "
            f"tokens={payload['global_totals']['tokens_total']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
