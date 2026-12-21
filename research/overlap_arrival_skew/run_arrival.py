#!/usr/bin/env python3
"""Bounded real-model RQ2 discriminating experiment: nonuniform arrival,
skewed service times, and overlap competition.

Compares ``minimal_queue_app`` (#606 independent MinimalQueueB + app protocol)
with ``mansio`` (real MailboxQueue over public L1) under identical task graph,
prompts, arrivals, deterministic service holds, model/rate/time/CPU controls.
A custom single-flight round-robin worker loop is used by both protocols so
staggered arrivals do not trigger early idle-drain termination.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from research.collab.model_client import FairRateLimiter, GatewayClient, ModelCaller
from research.model_overlap.run_overlap_model import (
    ModelTrialState,
    _build_limiter,
    _gateway_info,
    _gateway_preflight,
    _host_info,
    _task_seed,
    _trim_attempt,
    _utc_now,
    resolve_api_key,
)
from research.model_overlap.workload import (
    TaskSpec,
    build_prompt,
    build_workload,
    membership_for_overlap,
    parse_exact_integer,
)
from research.overlap_arrival_skew.conditions import (
    AGENTS,
    CHAINS,
    DEFAULT_ARRIVAL_MODES,
    DEFAULT_OVERLAP_RATIOS,
    DEFAULT_PROTOCOLS,
    DEFAULT_SEEDS,
    DEFAULT_SERVICE_MODES,
    HOLD_BUCKETS_MS,
    HOLD_BUCKETS_PCT,
    PROJECTS,
    STAGES,
    TASKS,
    WAVE_BASE_MS,
    WAVE_JITTER_MS,
    service_hold_ms,
    task_arrival_offsets,
)
from research.overlap_fairness.protocols import make_queue
from research.overlap_fairness.run_matrix import (
    RecordingQueue,
    _gini,
    _jain,
    _pct,
    _snapshot_inner,
)

from mansio_v1.scheduler import Task

CODE_DEPENDENCIES = (
    "research/overlap_arrival_skew/run_arrival.py",
    "research/overlap_arrival_skew/conditions.py",
    "research/overlap_arrival_skew/analyze_arrival.py",
    "research/model_overlap/run_overlap_model.py",
    "research/model_overlap/workload.py",
    "research/overlap_fairness/protocols.py",
    "research/overlap_fairness/run_matrix.py",
    "research/overlap_fairness/fair_sqlite.py",
    "research/overlap_fairness/workload.py",
    "research/minqueue_baseline/baseline_queue.py",
    "research/collab/model_client.py",
    "src/mansio_v1/scheduler.py",
    "src/mansio_v1/mailbox.py",
)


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
    except (subprocess.SubprocessError, OSError):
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


@dataclass(frozen=True, slots=True)
class TrialResult:
    project_id: str
    task_id: str
    agent_id: str
    outcome: str
    wall_ms: int
    ts: float


def _balanced_protocol_order(protocols: Sequence[str], cell_index: int) -> list[str]:
    order = list(protocols)
    if not order:
        return order
    shift = cell_index % len(order)
    return order[shift:] + order[:shift]


def _planned_bounds(
    *,
    arrival_modes: Sequence[str],
    service_modes: Sequence[str],
    ratios: Sequence[float],
    seeds: Sequence[int],
    protocols: Sequence[str],
    call_multiplier: int = 2,
    tokens_per_task: int = 200,
) -> dict[str, int]:
    paired_cells = len(arrival_modes) * len(service_modes) * len(ratios) * len(seeds)
    trials = paired_cells * len(protocols)
    total_tasks = trials * TASKS
    return {
        "paired_cells": paired_cells,
        "planned_trials": trials,
        "planned_tasks": total_tasks,
        "worst_case_attempts": total_tasks * call_multiplier,
        "worst_case_tokens": total_tasks * tokens_per_task,
    }


def _run_trial(
    *,
    protocol: str,
    seed: int,
    overlap_ratio: float,
    arrival_mode: str,
    service_mode: str,
    config: dict[str, Any],
    work_root: Path,
    trial_index: int,
    generate: Callable[[str, int], dict[str, Any]],
) -> dict[str, Any]:
    tasks = build_workload(seed, projects=PROJECTS, chains=CHAINS, stages=STAGES)
    assignments, actual_overlap = membership_for_overlap(
        seed, agents=AGENTS, projects=PROJECTS, overlap_ratio=overlap_ratio
    )
    arrivals = task_arrival_offsets(seed, tasks, arrival_mode=arrival_mode)
    holds = {task.id: service_hold_ms(seed, task.id, service_mode) for task in tasks}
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
    arrival_batches: dict[int, list[Task]] = defaultdict(list)
    for task in order:
        arrival_batches[arrivals[task.id]].append(task)
    initial_batch = arrival_batches.pop(0, [])

    trial_dir = Path(tempfile.mkdtemp(prefix=f"arrival-skew-{protocol}-{seed}-", dir=work_root))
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
        for task in initial_batch:
            inner.add(task)
        setup_ms = (time.perf_counter_ns() - setup_start_ns) / 1e6
        recorder = RecordingQueue(inner, backend, assignments)
        added_rel_ms: dict[str, float] = {task.id: 0.0 for task in initial_batch}
        added_lock = threading.Lock()

        def work_for(agent_id: str) -> Callable[[Task], str]:
            def work(task: Task) -> str:
                spec = task_map[task.id]
                payload = spec.payload
                hold_ms = holds[task.id]
                service_start_ns = time.perf_counter_ns()
                call_record: dict[str, Any] = {
                    "task_id": task.id,
                    "agent": agent_id,
                    "project": spec.project,
                    "chain": spec.chain,
                    "stage": spec.stage,
                    "arrival_ms": arrivals[task.id],
                    "service_hold_ms": hold_ms,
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
                    "service_wall_ms": 0.0,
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
                                "service_wall_ms": round(
                                    (time.perf_counter_ns() - service_start_ns) / 1e6, 4
                                ),
                            }
                        )
                        state.set_record(task.id, call_record)
                        state.set_result(task.id, outcome)
                        return outcome
                if hold_ms > 0:
                    time.sleep(hold_ms / 1000.0)
                call_start_ns = time.perf_counter_ns()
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
                            "service_wall_ms": round(
                                (time.perf_counter_ns() - service_start_ns) / 1e6, 4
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
                            "service_wall_ms": round(
                                (time.perf_counter_ns() - service_start_ns) / 1e6, 4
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
                        "service_wall_ms": round(
                            (time.perf_counter_ns() - service_start_ns) / 1e6, 4
                        ),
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

        stop = threading.Event()
        results: list[TrialResult] = []
        results_lock = threading.Lock()
        deadline = time.monotonic() + float(config["timeout_s"])
        raw_start_ns = time.perf_counter_ns()
        cpu_start_ns = time.process_time_ns()

        def worker(agent_id: str, projects: Sequence[str]) -> None:
            rotation = 0
            fn = work_for(agent_id)
            while not stop.is_set() and time.monotonic() < deadline:
                claimed = False
                for k in range(len(projects)):
                    proj = projects[(rotation + k) % len(projects)]
                    task = recorder.claim(agent_id, proj)
                    if task:
                        claimed = True
                        rotation = (rotation + k + 1) % len(projects)
                        start = time.monotonic()
                        try:
                            outcome = fn(task)
                        except Exception as exc:  # noqa: BLE001
                            outcome = f"error:{exc}"
                        wall_ms = int((time.monotonic() - start) * 1000)
                        recorder.done(agent_id, task.id, outcome, claim=task.claim)
                        with results_lock:
                            results.append(
                                TrialResult(
                                    task.project_id,
                                    task.id,
                                    agent_id,
                                    outcome,
                                    wall_ms,
                                    time.time(),
                                )
                            )
                            if len(results) >= len(tasks):
                                stop.set()
                        break
                if not stop.is_set() and not claimed:
                    time.sleep(0.01)

        def producer() -> None:
            while recorder.timed_start_ns is None and time.monotonic() < deadline and not stop.is_set():
                time.sleep(0.001)
            if recorder.timed_start_ns is None:
                return
            start_ns = recorder.timed_start_ns
            for offset in sorted(arrival_batches):
                target_ns = start_ns + int(offset * 1_000_000)
                while time.perf_counter_ns() < target_ns and not stop.is_set():
                    time.sleep(0.001)
                if stop.is_set():
                    return
                for task in arrival_batches[offset]:
                    recorder.add(task)
                    with added_lock:
                        added_rel_ms[task.id] = round(
                            (time.perf_counter_ns() - start_ns) / 1e6, 4
                        )

        workers = [
            threading.Thread(
                target=worker, args=(agent_id, list(projects)), daemon=True
            )
            for agent_id, projects in sorted(assignments.items())
        ]
        producer_thread = threading.Thread(target=producer, daemon=True)
        producer_thread.start()
        for th in workers:
            th.start()
        while time.monotonic() < deadline and not stop.is_set():
            time.sleep(0.01)
        stop.set()
        producer_thread.join(timeout=2)
        for th in workers:
            th.join(timeout=2)
        if not results:
            # Ensure timed-start markers exist if no claim happened.
            start_ns = recorder.timed_start_ns or raw_start_ns
            cpu_start_ref = recorder.timed_start_cpu_ns or cpu_start_ns
        else:
            start_ns = recorder.timed_start_ns or raw_start_ns
            cpu_start_ref = recorder.timed_start_cpu_ns or cpu_start_ns
        end_ns = time.perf_counter_ns()
        cpu_end_ns = time.process_time_ns()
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
    results_by_id: dict[str, TrialResult] = {}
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
    chains_verified = sum(
        1
        for group in chain_groups.values()
        if all(task.id in set(verified_tasks) for task in group)
    )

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
        added_ns = start_ns + round(added_rel_ms.get(task.id, 0.0) * 1_000_000)
        ready_effective_ns = max(ready_return_ns, added_ns) if ready_return_ns is not None else None
        wait_ms: float | None = None
        overlap = False
        if claim is not None and ready_start_ns is not None and ready_return_ns is not None:
            if claim["ts_ns"] < max(ready_start_ns, added_ns):
                if task.deps:
                    dependency_violations.append(task.id)
            elif task.deps and claim["ts_ns"] < ready_return_ns:
                overlap = True
                dependency_overlaps.append(task.id)
            if ready_effective_ns is not None:
                wait_ms = max(0.0, (claim["ts_ns"] - ready_effective_ns) / 1e6)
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
                "arrival_ms": arrivals[task.id],
                "added_rel_ms": round(added_rel_ms.get(task.id, 0.0), 4),
                "service_hold_ms": holds[task.id],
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
    model_failures = sum(1 for r in records if not r["skipped"] and not r["call_ok"])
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
    admission_waits = [float(r["admission_wait_ms"]) for r in records if not r["skipped"]]
    call_walls = [float(r["call_wall_ms"]) for r in records if not r["skipped"]]
    service_walls = [float(r["service_wall_ms"]) for r in records if not r["skipped"]]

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
            gaps.extend(max(0, b - a) for a, b in itertools.pairwise(ordered))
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
    holds_list = list(holds.values())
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
        "arrival_span_ms": max(arrivals.values()) - min(arrivals.values()),
        "arrival_waves": sorted(set(arrivals.values())),
        "service_hold_total_ms": sum(holds_list),
        "service_hold_mean_ms": round(sum(holds_list) / len(holds_list), 4),
        "service_hold_max_ms": max(holds_list) if holds_list else 0,
        "service_hold_nonzero_tasks": sum(1 for h in holds_list if h > 0),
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
        "model_service_wall_p50_ms": _pct(service_walls, 50),
        "model_service_wall_p95_ms": _pct(service_walls, 95),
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
        "arrival_mode": arrival_mode,
        "service_mode": service_mode,
        "overlap_ratio_requested": overlap_ratio,
        "overlap_ratio_actual": actual_overlap,
        "membership": assignments,
        "config": config,
        "metrics": metrics,
        "per_agent": per_agent,
        "tasks": task_rows,
        "events": event_export,
    }


def run_experiment(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    api_key = resolve_api_key(args)
    bounds = _planned_bounds(
        arrival_modes=args.arrival_modes,
        service_modes=args.service_modes,
        ratios=args.overlap_ratios,
        seeds=args.seeds,
        protocols=args.protocols,
    )
    if bounds["worst_case_attempts"] > args.global_max_calls:
        raise SystemExit(
            f"ERROR: planned worst-case attempts {bounds['worst_case_attempts']} > "
            f"global_max_calls {args.global_max_calls}"
        )
    if bounds["worst_case_tokens"] > args.global_max_tokens:
        raise SystemExit(
            f"ERROR: planned worst-case tokens {bounds['worst_case_tokens']} > "
            f"global_max_tokens {args.global_max_tokens}"
        )
    client = GatewayClient(
        api_base=args.api_base,
        tunnel=args.tunnel,
        api_key=api_key,
        default_timeout_s=args.call_timeout_s,
    )
    config = {
        "seeds": args.seeds,
        "arrival_modes": args.arrival_modes,
        "service_modes": args.service_modes,
        "overlap_ratios": args.overlap_ratios,
        "protocols": args.protocols,
        "agents": AGENTS,
        "projects": PROJECTS,
        "chains": CHAINS,
        "stages": STAGES,
        "tasks": TASKS,
        "hold_buckets_ms": list(HOLD_BUCKETS_MS),
        "hold_buckets_pct": list(HOLD_BUCKETS_PCT),
        "wave_base_ms": list(WAVE_BASE_MS),
        "wave_jitter_ms": WAVE_JITTER_MS,
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "reasoning_effort": args.reasoning_effort,
        "lease_ms": args.lease_ms,
        "max_attempts": args.max_attempts,
        "timeout_s": args.timeout_s,
        "call_timeout_s": args.call_timeout_s,
        "max_model_attempts": args.max_model_attempts,
        "retry_backoff_s": args.retry_backoff_s,
        "max_retry_after_s": args.max_retry_after_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
        "trial_call_multiplier": args.trial_call_multiplier,
        "trial_tokens_per_task": args.trial_tokens_per_task,
        "suite_budget_s": args.suite_budget_s,
        "global_max_calls": args.global_max_calls,
        "global_max_tokens": args.global_max_tokens,
        "planned_bounds": bounds,
    }
    limiter: FairRateLimiter = _build_limiter(config)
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
    if (
        not gateway["health"].get("ok")
        or not gateway["models"].get("ok")
        or not preflight.get("ok")
    ):
        base_payload["blocked"] = True
        base_payload["blocked_reason"] = "gateway health/models/preflight failed"
        return base_payload, 2

    trial_calls = TASKS * args.trial_call_multiplier
    trial_tokens = TASKS * args.trial_tokens_per_task
    trial_config = {
        "agents": AGENTS,
        "projects": PROJECTS,
        "chains": CHAINS,
        "stages": STAGES,
        "tasks": TASKS,
        "lease_ms": args.lease_ms,
        "max_attempts": args.max_attempts,
        "timeout_s": args.timeout_s,
        "trial_max_calls": trial_calls,
        "trial_max_tokens": trial_tokens,
        "model": args.model,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "reasoning_effort": args.reasoning_effort,
        "max_model_attempts": args.max_model_attempts,
        "call_timeout_s": args.call_timeout_s,
        "global_concurrency": args.global_concurrency,
        "per_model_concurrency": args.per_model_concurrency,
        "min_start_interval_s": args.min_start_interval_s,
        "max_rpm": args.max_rpm,
        "max_tpm": args.max_tpm,
    }
    trials: list[dict[str, Any]] = []
    trial_index = 0
    suite_started = time.monotonic()
    cumulative_calls = 0
    cumulative_tokens = 0
    stopped_reason: str | None = None
    cell_index = 0
    for arrival_mode in args.arrival_modes:
        for service_mode in args.service_modes:
            for ratio in args.overlap_ratios:
                for seed in args.seeds:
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
                            max_total_calls=trial_calls,
                            max_total_tokens=trial_tokens,
                            total_budget_s=float(args.timeout_s),
                            max_retry_after_s=args.max_retry_after_s,
                        )

                        def generate(
                            prompt: str,
                            call_seed: int,
                            _caller: ModelCaller = caller,
                        ) -> dict[str, Any]:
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
                            arrival_mode=arrival_mode,
                            service_mode=service_mode,
                            config=trial_config,
                            work_root=args.work_root,
                            trial_index=trial_index,
                            generate=generate,
                        )
                        trial["protocol_order"] = order
                        trial["trial_budget"] = {
                            "calls_limit": trial_calls,
                            "tokens_limit": trial_tokens,
                        }
                        trials.append(trial)
                        cumulative_calls += caller.attempt_count
                        cumulative_tokens += caller.total_tokens
                        trial_index += 1
                    if stopped_reason:
                        break
                if stopped_reason:
                    break
            if stopped_reason:
                break
        if stopped_reason:
            break
    base_payload["trials"] = trials
    base_payload["global_totals"] = {
        "trials_completed": len(trials),
        "expected_trials": bounds["planned_trials"],
        "model_attempts": cumulative_calls,
        "tokens_total": cumulative_tokens,
        "stopped_reason": stopped_reason,
        "suite_elapsed_s": round(time.monotonic() - suite_started, 3),
    }
    return base_payload, 0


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
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("research/overlap_arrival_skew/results/arrival_skew.json"),
    )
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--arrival-modes", default=DEFAULT_ARRIVAL_MODES)
    parser.add_argument("--service-modes", default=DEFAULT_SERVICE_MODES)
    parser.add_argument("--overlap-ratios", default=DEFAULT_OVERLAP_RATIOS)
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS)
    parser.add_argument("--lease-ms", type=int, default=120000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=120.0)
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
    parser.add_argument("--trial-call-multiplier", type=int, default=2)
    parser.add_argument("--trial-tokens-per-task", type=int, default=200)
    parser.add_argument("--suite-budget-s", type=float, default=1800.0)
    parser.add_argument("--global-max-calls", type=int, default=2400)
    parser.add_argument("--global-max-tokens", type=int, default=240000)
    args = parser.parse_args(argv)
    args.seeds = [int(s.strip()) for s in args.seeds.split(",") if s.strip()]
    args.arrival_modes = [m.strip() for m in args.arrival_modes.split(",") if m.strip()]
    args.service_modes = [m.strip() for m in args.service_modes.split(",") if m.strip()]
    args.overlap_ratios = [
        float(s.strip()) for s in args.overlap_ratios.split(",") if s.strip()
    ]
    args.protocols = [p.strip() for p in args.protocols.split(",") if p.strip()]
    if any(m not in ("burst", "staggered") for m in args.arrival_modes):
        raise SystemExit("ERROR: unknown arrival mode")
    if any(m not in ("uniform", "skewed") for m in args.service_modes):
        raise SystemExit("ERROR: unknown service mode")
    for protocol in args.protocols:
        if protocol not in ("minimal_queue_app", "mansio"):
            raise SystemExit(f"ERROR: unknown protocol {protocol!r}")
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
            f"attempts={payload['global_totals']['model_attempts']} "
            f"tokens={payload['global_totals']['tokens_total']}"
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
