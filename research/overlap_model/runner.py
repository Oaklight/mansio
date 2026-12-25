#!/usr/bin/env python3
"""Focused deterministic matched controls for the N2 overlap guard.

The workload, seeds, and scheduler are reused from ``rq2_matched_baseline``.
No model or network call is made.  Offline mode is for targeted development;
formal mode additionally requires a lambda10 hostname and an explicitly
coordinated A7 window identifier.  It does not allocate a window itself.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT / "src", ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task  # noqa: E402
from research.overlap_fairness.protocols import make_queue  # noqa: E402
from research.overlap_fairness.run_matrix import (  # noqa: E402
    RecordingQueue,
    _close_inner,
    _gini,
    _jain,
    _pct,
    _sha256_file,
    _source_provenance,
    _utc_now,
)
from research.overlap_model.guard import DurableOverlapQueue  # noqa: E402
from research.rq2_matched_baseline.runner import _summarize_host  # noqa: E402
from research.rq2_matched_baseline.workload import (  # noqa: E402
    PROFILES,
    build_workload,
    execute_task,
    membership_graph_summary,
    membership_matrix,
    verification_summary,
)

DEFAULT_SEEDS = "20261221,20261222,20261223,20261224,20261225"
DEFAULT_PROFILES = "uniform,stage_skew"
ARMS = ("enforced", "static", "process_local", "skewed", "minimal_project", "minimal_global", "disjoint_pool")
DEFAULT_ARMS = "enforced,static,process_local,minimal_project,minimal_global"
DURABLE_ARMS = frozenset({"enforced", "static", "process_local", "skewed", "disjoint_pool"})
CODE_FILES = (
    "research/overlap_model/guard.py",
    "research/overlap_model/runner.py",
    "research/overlap_model/analyze.py",
    "research/overlap_model/probe.py",
    "research/rq2_matched_baseline/workload.py",
    "research/overlap_fairness/protocols.py",
    "research/overlap_fairness/run_matrix.py",
    "src/mansio_v1/scheduler.py",
)


def _assignments(arm: str, seed: int) -> dict[str, list[str]]:
    if arm == "skewed":
        # Same six identities/projects and four members/project, but degree-3,
        # degree-2, and degree-1 agents make the overlap shape non-regular.
        return {
            "a0": ["p0", "p1", "p2"],
            "a1": ["p0", "p1"],
            "a2": ["p0", "p2"],
            "a3": ["p0"],
            "a4": ["p1", "p2"],
            "a5": ["p1", "p2"],
        }
    if arm != "disjoint_pool":
        return membership_matrix(seed)
    # Twelve disjoint logical agents preserve four members per project.  This
    # is an isolation control, not a claim of equal global worker count.
    return {f"a{i}": [f"p{i % 3}"] for i in range(12)}


def _graph(arm: str, assignments: dict[str, list[str]]) -> dict[str, Any]:
    if arm == "skewed":
        projects = {f"p{i}": 0 for i in range(3)}
        for allowed in assignments.values():
            for project in allowed:
                projects[project] += 1
        return {
            "skewed": True,
            "agent_degrees": {a: len(p) for a, p in sorted(assignments.items())},
            "project_degrees": projects,
            "note": "same six agents/projects; equal project capacity with uneven agent degrees",
        }
    if arm != "disjoint_pool":
        return membership_graph_summary(assignments)
    projects = {f"p{i}": 0 for i in range(3)}
    for allowed in assignments.values():
        for project in allowed:
            projects[project] += 1
    return {
        "disjoint": True,
        "agent_degrees": {a: len(p) for a, p in sorted(assignments.items())},
        "project_degrees": projects,
        "note": "12 agents, one project each; four members/project; global worker count differs",
    }


def _make_queue(
    arm: str, path: Path, assignments: dict[str, list[str]], config: dict[str, Any]
) -> Any:
    if arm in DURABLE_ARMS:
        queue = DurableOverlapQueue(
            path,
            lease_ms=config["lease_ms"],
            max_attempts=config["max_attempts"],
            enforce_membership=arm != "static",
            durable_single_flight=arm in {"enforced", "skewed", "disjoint_pool"},
            project_capacity=config["equal_capacity"]["project_member_agents"],
        )
        if arm != "static":
            queue.set_membership(assignments)
        return queue
    return make_queue(
        arm, str(path), lease_ms=config["lease_ms"], max_attempts=config["max_attempts"]
    )


def _gap_ms(times: list[int], start_ns: int, wall_ms: float) -> float:
    ordered = sorted(times)
    if not ordered:
        return round(wall_ms, 4)
    gaps = [max(0, ordered[0] - start_ns)]
    gaps.extend(max(0, b - a) for a, b in zip(ordered, ordered[1:]))
    return round(max(gaps) / 1e6, 4)


def _run_trial(
    *,
    arm: str,
    seed: int,
    profile: str,
    config: dict[str, Any],
    work_root: Path,
    trial_index: int,
) -> dict[str, Any]:
    tasks = build_workload(seed, profile)
    assignments = _assignments(arm, seed)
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
    trial_dir = Path(tempfile.mkdtemp(prefix=f"n2-{arm}-{seed}-", dir=work_root))
    inner: Any = None
    try:
        inner = _make_queue(arm, trial_dir / "queue.db", assignments, config)
        setup_start = time.perf_counter_ns()
        for task in scheduler_tasks:
            inner.add(task)
        setup_ms = (time.perf_counter_ns() - setup_start) / 1e6
        recorder = RecordingQueue(inner, arm, assignments)

        def work(task: Task) -> str:
            return execute_task(task.payload)

        specs = [
            AgentSpec(agent, list(projects), work)
            for agent, projects in sorted(assignments.items())
        ]
        raw_start = time.perf_counter_ns()
        cpu_start = time.process_time_ns()
        results = BipartiteScheduler(recorder, specs).run(
            timeout_s=float(config["timeout_s"]), drain_idle_s=float(config["drain_idle_s"])
        )
        end_ns = time.perf_counter_ns()
        cpu_end = time.process_time_ns()
        start_ns = recorder.timed_start_ns or raw_start
        cpu_ref = recorder.timed_start_cpu_ns or cpu_start
        snap = recorder.snapshot()
    finally:
        if inner is not None:
            _close_inner(inner)
        shutil.rmtree(trial_dir, ignore_errors=True)

    wall_ms = max((end_ns - start_ns) / 1e6, 1e-9)
    verification = verification_summary(tasks, results, assignments)
    claims = [event for event in recorder.events if event["op"] == "claim"]
    dones = [event for event in recorder.events if event["op"] == "done"]
    claim_by_task: dict[str, dict[str, Any]] = {}
    duplicate_claims: list[str] = []
    for event in claims:
        if event["task_id"] in claim_by_task:
            duplicate_claims.append(event["task_id"])
        else:
            claim_by_task[event["task_id"]] = event
    done_by_task: dict[str, dict[str, Any]] = {}
    duplicate_dones: list[str] = []
    for event in dones:
        if event["task_id"] in done_by_task:
            duplicate_dones.append(event["task_id"])
        else:
            done_by_task[event["task_id"]] = event

    task_rows: list[dict[str, Any]] = []
    dependency_violations: list[str] = []
    waits: list[float] = []
    waits_by_project: dict[str, list[float]] = {f"p{i}": [] for i in range(3)}
    done_times_by_project: dict[str, list[int]] = {f"p{i}": [] for i in range(3)}
    result_by_task = {result.task_id: str(result.outcome) for result in results}
    for task in tasks:
        claim = claim_by_task.get(task.id)
        done = done_by_task.get(task.id)
        ready_start_ns: int | None = start_ns
        ready_return_ns: int | None = start_ns
        if task.deps:
            dependency_dones = [done_by_task[d] for d in task.deps if d in done_by_task]
            if len(dependency_dones) != len(task.deps):
                ready_start_ns = None
                ready_return_ns = None
            else:
                ready_start_ns = max(int(event["done_start_ns"]) for event in dependency_dones)
                ready_return_ns = max(int(event["ts_ns"]) for event in dependency_dones)
        wait = None
        dependency_overlap = False
        if (
            claim is not None and ready_start_ns is not None
            and ready_return_ns is not None
        ):
            if int(claim["ts_ns"]) < ready_start_ns:
                dependency_violations.append(task.id)
            elif int(claim["ts_ns"]) < ready_return_ns:
                # The ACK committed before the successor claim, but its recorder
                # event was observed later.  This is not a dependency violation.
                dependency_overlap = True
            wait = max(0.0, (int(claim["ts_ns"]) - ready_return_ns) / 1e6)
            waits.append(wait)
            waits_by_project[task.project].append(wait)
        if done is not None and str(done.get("outcome")) == task.expected:
            done_times_by_project[task.project].append(int(done["ts_ns"]))
        task_rows.append(
            {
                "id": task.id,
                "project": task.project,
                "deps": list(task.deps),
                "agent": None if claim is None else claim["agent"],
                "requested_project": None if claim is None else claim["requested_project"],
                "actual_project": None if claim is None else claim["actual_project"],
                "allowed": None if claim is None else claim["allowed"],
                "claimed_rel_ms": None if claim is None else round((claim["ts_ns"] - start_ns) / 1e6, 4),
                "done_rel_ms": None if done is None else round((done["ts_ns"] - start_ns) / 1e6, 4),
                "wait_ms": None if wait is None else round(wait, 4),
                "dependency_observation_overlap": dependency_overlap,
                "expected": task.expected,
                "outcome": result_by_task.get(task.id),
                "verified": result_by_task.get(task.id) == task.expected,
            }
        )

    cross_project = sum(1 for event in claims if not event["allowed"])
    mismatches = sum(
        1 for event in claims if event["requested_project"] != event["actual_project"]
    )
    isolation_total = (
        cross_project + mismatches + len(dependency_violations)
        + len(duplicate_claims) + len(duplicate_dones)
    )
    correctness_total = (
        len(verification["missing_tasks"]) + len(verification["wrong_results"])
        + len(verification["unknown_completions"]) + len(verification["duplicate_completions"])
        + len(recorder.done_errors) + int(snap.get("dead_letters", 0))
        + int(snap.get("redelivered_tasks", 0))
    )
    completions_by_agent = {agent: 0 for agent in assignments}
    verified_by_agent = {agent: 0 for agent in assignments}
    agent_done_times: dict[str, list[int]] = {agent: [] for agent in assignments}
    task_map = {task.id: task for task in tasks}
    for result in results:
        if result.agent_id in completions_by_agent:
            completions_by_agent[result.agent_id] += 1
            task = task_map.get(result.task_id)
            if task is not None and str(result.outcome) == task.expected:
                verified_by_agent[result.agent_id] += 1
    for event in dones:
        agent = str(event["agent"])
        task = task_map.get(str(event["task_id"]))
        if agent in agent_done_times and task is not None and str(event.get("outcome")) == task.expected:
            agent_done_times[agent].append(int(event["ts_ns"]))
    per_project: dict[str, Any] = {}
    total_verified = max(1, verification["tasks_verified"])
    for project in (f"p{i}" for i in range(3)):
        count = int(verification["verified_by_project"].get(project, 0))
        per_project[project] = {
            "service_completions": count,
            "service_share": round(count / total_verified, 6),
            "service_wait_p95_ms": _pct(waits_by_project[project], 95),
            "service_starvation_gap_ms": _gap_ms(done_times_by_project[project], start_ns, wall_ms),
        }
    counts = [verified_by_agent[a] for a in sorted(verified_by_agent)]
    agent_gaps = {
        agent: _gap_ms(times, start_ns, wall_ms) for agent, times in agent_done_times.items()
    }
    metrics: dict[str, Any] = {
        **verification,
        "wall_ms": round(wall_ms, 4),
        "cpu_ms": round((cpu_end - cpu_ref) / 1e6, 4),
        "setup_ms": round(setup_ms, 4),
        "tasks_per_s": round(verification["tasks_verified"] / (wall_ms / 1000.0), 4),
        "wait_p50_ms": _pct(waits, 50),
        "wait_p95_ms": _pct(waits, 95),
        "wait_max_ms": round(max(waits), 4) if waits else None,
        "cross_project_claims": cross_project,
        "requested_project_mismatches": mismatches,
        "dependency_violations": sorted(dependency_violations),
        "dependency_order_overlaps": [
            row["id"] for row in task_rows if row["dependency_observation_overlap"]
        ],
        "duplicate_claim_events": sorted(duplicate_claims),
        "duplicate_done_events": sorted(duplicate_dones),
        "done_errors": recorder.done_errors,
        "isolation_violations_total": isolation_total,
        "correctness_violations_total": correctness_total,
        "dead_letters": int(snap.get("dead_letters", 0)),
        "redelivered_tasks": int(snap.get("redelivered_tasks", 0)),
        "per_project": per_project,
        "max_project_starvation_gap_ms": max(
            value["service_starvation_gap_ms"] for value in per_project.values()
        ),
        "jain_completions": _jain(counts),
        "gini_completions": _gini(counts),
        "zero_work_agents": sum(1 for count in counts if count == 0),
        "snapshot": snap,
        "all_tasks_acked": snap.get("status_counts", {}).get("acked") == verification["tasks_total"],
        "timed_out": verification["tasks_verified"] < verification["tasks_total"],
    }
    return {
        "trial_index": trial_index,
        "arm": arm,
        "protocol": arm,
        "seed": seed,
        "profile": profile,
        "config": config,
        "membership": assignments,
        "membership_graph": _graph(arm, assignments),
        "metrics": metrics,
        "per_agent": {
            agent: {
                "allowed_projects": assignments[agent],
                "verified": verified_by_agent[agent],
                "starvation_gap_ms": agent_gaps[agent],
            }
            for agent in sorted(assignments)
        },
        "tasks": task_rows,
        "events": recorder.events,
    }


def _sha_map() -> dict[str, str]:
    return {name: _sha256_file(ROOT / name) for name in CODE_FILES if (ROOT / name).is_file()}


def _trial_clean(trial: dict[str, Any]) -> bool:
    metrics = trial["metrics"]
    return (
        metrics.get("tasks_verified") == metrics.get("tasks_total")
        and metrics.get("isolation_violations_total") == 0
        and metrics.get("correctness_violations_total") == 0
        and metrics.get("all_tasks_acked") is True
        and metrics.get("timed_out") is False
    )


def run_matrix(
    *,
    seeds: Sequence[int],
    profiles: Sequence[str],
    arms: Sequence[str],
    lease_ms: int = 5000,
    max_attempts: int = 3,
    timeout_s: float = 30.0,
    drain_idle_s: float = 0.2,
    work_root: Path,
    execution_mode: str = "offline",
    a7_window: str | None = None,
) -> dict[str, Any]:
    work_root.mkdir(parents=True, exist_ok=True)
    if not set(profiles) <= {"uniform", "stage_skew"}:
        raise ValueError("N2 protocol permits only uniform and stage_skew profiles")
    if not set(arms) <= set(ARMS):
        raise ValueError(f"unknown N2 arm: {sorted(set(arms) - set(ARMS))}")
    if execution_mode not in {"offline", "formal"}:
        raise ValueError("execution_mode must be offline or formal")
    if execution_mode == "formal" and not a7_window:
        raise ValueError("formal mode requires a coordinated A7 window identifier")
    if execution_mode == "formal" and "lambda10" not in socket.gethostname().lower():
        raise ValueError("formal mode requires lambda10")
    if execution_mode == "formal":
        core_arms = {"enforced", "static", "process_local", "minimal_project", "minimal_global"}
        core_cell = (
            set(arms) == core_arms and len(arms) == len(core_arms)
            and len(profiles) == 2 and set(profiles) == {"uniform", "stage_skew"}
        )
        skewed_cell = list(arms) == ["skewed"] and list(profiles) == ["uniform"]
        disjoint_cell = list(arms) == ["disjoint_pool"] and list(profiles) == ["uniform"]
        if not (core_cell or skewed_cell or disjoint_cell):
            raise ValueError("formal cell is not one of the frozen core/skewed/disjoint cells")
    config = {
        "projects": 3,
        "agents": 6,
        "chains_per_project": 4,
        "stages": 4,
        "tasks_total": 48,
        "profiles": {name: PROFILES[name] for name in profiles},
        "lease_ms": lease_ms,
        "max_attempts": max_attempts,
        "timeout_s": timeout_s,
        "drain_idle_s": drain_idle_s,
        "equal_capacity": {
            "agent_degree": 2,
            "project_member_agents": 4,
            "tasks_per_project": {name: {"p0": 16, "p1": 16, "p2": 16} for name in profiles},
            "project_total_work_ms": {
                name: {f"p{p}": 160.0 for p in range(3)} for name in profiles
            },
        },
        "arms": {
            "enforced": "durable membership + durable single-flight + scoped dependencies/resources",
            "static": "static assignments; durable membership and single-flight disabled",
            "process_local": "durable membership/dependencies; process-local single-flight control",
            "skewed": "enforced guard with equal project capacity and uneven agent degrees",
            "minimal_project": "existing matched per-project baseline",
            "minimal_global": "intentional unisolated positive control",
            "disjoint_pool": "12 disjoint agents, four per project; isolation control",
        },
    }
    trials: list[dict[str, Any]] = []
    stop_reason: str | None = None
    compliant_formal_arms = {
        "enforced", "process_local", "skewed", "minimal_project", "disjoint_pool"
    }
    for profile in profiles:
        if stop_reason is not None:
            break
        for seed in seeds:
            if stop_reason is not None:
                break
            order = list(arms)
            random.Random(seed ^ 0xA11CE ^ (0 if profile == "uniform" else 0x51E7)).shuffle(order)
            for arm in order:
                trial = _run_trial(
                    arm=arm, seed=seed, profile=profile, config=config,
                    work_root=work_root, trial_index=len(trials),
                )
                trial["protocol_order"] = order
                trials.append(trial)
                if (
                    execution_mode == "formal" and arm in compliant_formal_arms
                    and not _trial_clean(trial)
                ):
                    stop_reason = f"nonclean_compliant_trial:{arm}/{profile}/{seed}"
                    trial["stop_reason"] = stop_reason
                    break
    return {
        "schema_version": 1,
        "kind": "n2_overlap_matched_controls",
        "execution_mode": execution_mode,
        "a7_window": a7_window if execution_mode == "formal" else None,
        "generated_at": _utc_now(),
        "provenance": _source_provenance(),
        "command_argv": list(sys.argv),
        "script_sha256": _sha_map(),
        "host": _summarize_host(work_root),
        "config": config,
        "seeds": list(seeds),
        "profiles": list(profiles),
        "arms": list(arms),
        "stopped_early": stop_reason is not None,
        "stop_reason": stop_reason,
        "trials": trials,
    }


def _csv_int(value: str) -> list[int]:
    return [int(part.strip()) for part in value.split(",") if part.strip()]


def _csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--profiles", default=DEFAULT_PROFILES)
    parser.add_argument("--arms", default=DEFAULT_ARMS)
    parser.add_argument("--lease-ms", type=int, default=5000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=30.0)
    parser.add_argument("--drain-idle-s", type=float, default=0.2)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    parser.add_argument("--formal", action="store_true")
    parser.add_argument("--a7-window", default=None)
    args = parser.parse_args(argv)
    mode = "formal" if args.formal else "offline"
    if mode == "formal":
        if "lambda10" not in socket.gethostname().lower():
            raise SystemExit("formal mode refused: formal runs require lambda10")
        if not args.a7_window:
            raise SystemExit("formal mode refused: coordinated --a7-window is required")
    args.work_root.mkdir(parents=True, exist_ok=True)
    payload = run_matrix(
        seeds=_csv_int(args.seeds), profiles=_csv(args.profiles), arms=_csv(args.arms),
        lease_ms=args.lease_ms, max_attempts=args.max_attempts, timeout_s=args.timeout_s,
        drain_idle_s=args.drain_idle_s, work_root=args.work_root.resolve(),
        execution_mode=mode, a7_window=args.a7_window,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.out.with_suffix(args.out.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, args.out)
    print(f"wrote {args.out} trials={len(payload['trials'])} mode={mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
