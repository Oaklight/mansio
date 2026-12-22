#!/usr/bin/env python3
"""Bounded deterministic RQ2 matched-baseline fairness experiment.

Regular membership graph (6 agents x 3 projects, agent degree 2, project
degree 4), equal per-project task count/work, matched BipartiteScheduler and
protocol implementations from research/overlap_fairness. No model/network
calls; local SQLite WAL only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mansio_v1.scheduler import AgentSpec, BipartiteScheduler, Task  # noqa: E402
from research.overlap_fairness.protocols import PROTOCOLS, make_queue  # noqa: E402
from research.overlap_fairness.run_matrix import (  # noqa: E402
    RecordingQueue,
    _close_inner,
    _filesystem_type,
    _gini,
    _jain,
    _nice_value,
    _pct,
    _sha256_file,
    _source_provenance,
    _utc_now,
)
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
DEFAULT_PROTOCOLS = ",".join(PROTOCOLS)
CODE_FILES = (
    "research/rq2_matched_baseline/workload.py",
    "research/rq2_matched_baseline/runner.py",
    "research/rq2_matched_baseline/analyze.py",
    "research/overlap_fairness/protocols.py",
    "research/overlap_fairness/fair_sqlite.py",
    "research/overlap_fairness/run_matrix.py",
    "research/minqueue_baseline/baseline_queue.py",
    "src/mansio_v1/scheduler.py",
    "src/mansio_v1/mailbox.py",
)


def _sha_map() -> dict[str, str]:
    return {name: _sha256_file(ROOT / name) for name in CODE_FILES if (ROOT / name).is_file()}


def _run_trial(
    *,
    protocol: str,
    seed: int,
    profile: str,
    config: dict[str, Any],
    work_root: Path,
    trial_index: int,
) -> dict[str, Any]:
    tasks = build_workload(seed, profile)
    assignments = membership_matrix(seed)
    graph = membership_graph_summary(assignments)
    task_map = {task.id: task for task in tasks}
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
    trial_dir = Path(tempfile.mkdtemp(prefix=f"rq2-{protocol}-{seed}-", dir=work_root))
    db_path = trial_dir / "queue.db"
    inner: Any = None
    try:
        inner = make_queue(
            protocol,
            str(db_path),
            lease_ms=config["lease_ms"],
            max_attempts=config["max_attempts"],
        )
        from collections import defaultdict as _defaultdict
        from research.rq2_matched_baseline.workload import supplement_bursty_arrivals

        arrival_offsets = supplement_bursty_arrivals(seed, profile)
        setup_start_ns = time.perf_counter_ns()
        producer = None
        producer_stop = None
        if arrival_offsets and any(v > 0 for v in arrival_offsets.values()):
            batches: dict[int, list] = _defaultdict(list)
            for task in scheduler_tasks:
                batches[int(arrival_offsets.get(task.id, 0))].append(task)
            initial = batches.pop(0, [])
            for task in initial:
                inner.add(task)
            setup_ms = (time.perf_counter_ns() - setup_start_ns) / 1e6
            recorder = RecordingQueue(inner, protocol, assignments)
            import threading as _threading

            producer_stop = _threading.Event()

            def _producer() -> None:
                recorder._all_ready.wait()
                base = None
                while base is None:
                    if producer_stop.is_set():
                        return
                    base = recorder.timed_start_ns
                    if base is None:
                        _threading.Event().wait(0.002)
                for offset_ms in sorted(batches):
                    target_ns = base + int(offset_ms * 1_000_000)
                    while time.perf_counter_ns() < target_ns:
                        if producer_stop.is_set():
                            return
                        time.sleep(0.002)
                    for task in batches[offset_ms]:
                        if producer_stop.is_set():
                            return
                        try:
                            recorder.add(task)
                        except Exception:
                            pass

            producer = _threading.Thread(target=_producer, daemon=True)
            producer.start()
        else:
            for task in scheduler_tasks:
                inner.add(task)
            setup_ms = (time.perf_counter_ns() - setup_start_ns) / 1e6
            recorder = RecordingQueue(inner, protocol, assignments)

        def work(task: Task) -> str:
            return execute_task(task.payload)

        specs = [
            AgentSpec(agent_id, list(projects), work)
            for agent_id, projects in sorted(assignments.items())
        ]
        scheduler = BipartiteScheduler(recorder, specs)
        raw_start_ns = time.perf_counter_ns()
        cpu_start_ns = time.process_time_ns()
        results = scheduler.run(
            timeout_s=float(config["timeout_s"]),
            drain_idle_s=float(
                config.get("drain_idle_s_by_profile", {}).get(profile, config["drain_idle_s"])
            ),
        )
        end_ns = time.perf_counter_ns()
        cpu_end_ns = time.process_time_ns()
        start_ns = recorder.timed_start_ns or raw_start_ns
        cpu_start_ref = recorder.timed_start_cpu_ns or cpu_start_ns
        cpu_ms = (cpu_end_ns - cpu_start_ref) / 1e6
        worker_startup_ms = (start_ns - raw_start_ns) / 1e6
        snap = recorder.snapshot()
    finally:
        if "producer_stop" in locals() and producer_stop is not None:
            producer_stop.set()
        if "producer" in locals() and producer is not None:
            try:
                producer.join(timeout=1.0)
            except Exception:
                pass
        if inner is not None:
            _close_inner(inner)
        shutil.rmtree(trial_dir, ignore_errors=True)

    wall_ms = max((end_ns - start_ns) / 1e6, 1e-9)
    worker_startup_ms = max(0.0, worker_startup_ms)
    verification = verification_summary(tasks, results, assignments)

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
    result_by_task: dict[str, str] = {}
    for result in results:
        result_by_task.setdefault(result.task_id, str(result.outcome))
    dependency_violations: list[str] = []
    dependency_overlaps: list[str] = []
    wait_ms_values: list[float] = []
    wait_by_project: dict[str, list[float]] = {f"p{p}": [] for p in range(3)}
    done_ns_by_project: dict[str, list[int]] = {f"p{p}": [] for p in range(3)}
    task_rows: list[dict[str, Any]] = []
    for task in tasks:
        claim = claim_by_task.get(task.id)
        done = done_by_task.get(task.id)
        offset_ms = (
            float(arrival_offsets.get(task.id, 0.0))
            if profile == "supplement_bursty"
            else 0.0
        )
        ready_start_ns: int | None = start_ns + int(offset_ms * 1_000_000)
        ready_return_ns: int | None = start_ns + int(offset_ms * 1_000_000)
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
        if claim is not None and ready_return_ns is not None and ready_start_ns is not None:
            if claim["ts_ns"] < ready_start_ns:
                dependency_violations.append(task.id)
            elif claim["ts_ns"] < ready_return_ns:
                overlap = True
                dependency_overlaps.append(task.id)
            wait_ms = max(0.0, (claim["ts_ns"] - ready_return_ns) / 1e6)
            wait_ms_values.append(wait_ms)
            wait_by_project.setdefault(task.project, []).append(wait_ms)
        if done is not None and str(done.get("outcome")) == task.expected:
            done_ns_by_project.setdefault(task.project, []).append(int(done["ts_ns"]))
        task_rows.append(
            {
                "id": task.id,
                "project": task.project,
                "deps": list(task.deps),
                "work_ms": task.payload["work_ms"],
                "agent": None if claim is None else claim["agent"],
                "requested_project": None if claim is None else claim["requested_project"],
                "actual_project": None if claim is None else claim["actual_project"],
                "allowed": None if claim is None else claim["allowed"],
                "claim_start_rel_ms": None
                if claim is None
                else round((claim["claim_start_ns"] - start_ns) / 1e6, 4),
                "claimed_rel_ms": None
                if claim is None
                else round((claim["ts_ns"] - start_ns) / 1e6, 4),
                "done_rel_ms": None
                if done is None
                else round((done["ts_ns"] - start_ns) / 1e6, 4),
                "wait_ms": None if wait_ms is None else round(wait_ms, 4),
                "dependency_observation_overlap": overlap,
                "expected": task.expected,
                "outcome": result_by_task.get(task.id),
                "verified": result_by_task.get(task.id) == task.expected,
            }
        )

    completions_by_agent: dict[str, int] = {a: 0 for a in assignments}
    verified_by_agent: dict[str, int] = {a: 0 for a in assignments}
    agent_done_times: dict[str, list[int]] = {a: [] for a in assignments}
    for result in results:
        if result.agent_id in completions_by_agent:
            completions_by_agent[result.agent_id] += 1
            task = task_map.get(result.task_id)
            if task is not None and str(result.outcome) == task.expected:
                verified_by_agent[result.agent_id] += 1
    for ev in dones:
        agent = str(ev["agent"])
        task = task_map.get(str(ev["task_id"]))
        if agent in agent_done_times and task is not None and str(ev.get("outcome")) == task.expected:
            agent_done_times[agent].append(int(ev["ts_ns"]))

    def gap_ms(times: list[int]) -> float:
        ordered = sorted(times)
        if not ordered:
            return wall_ms
        gaps = [max(0, ordered[0] - start_ns)]
        gaps.extend(max(0, b - a) for a, b in zip(ordered, ordered[1:]))
        return max(gaps) / 1e6

    completion_counts = [verified_by_agent[a] for a in sorted(verified_by_agent)]
    starvation_gaps_ms = {a: round(gap_ms(times), 4) for a, times in sorted(agent_done_times.items())}
    per_project: dict[str, Any] = {}
    total_verified = max(1, verification["tasks_verified"])
    for p in (f"p{idx}" for idx in range(3)):
        waits = wait_by_project.get(p, [])
        times = done_ns_by_project.get(p, [])
        count = int(verification["verified_by_project"].get(p, 0))
        per_project[p] = {
            "service_completions": count,
            "service_share": round(count / total_verified, 6),
            "service_wait_p50_ms": _pct(waits, 50),
            "service_wait_p95_ms": _pct(waits, 95),
            "service_wait_max_ms": round(max(waits), 4) if waits else None,
            "service_starvation_gap_ms": round(gap_ms(times), 4),
        }
    poll_counts = {a: int(recorder.poll_attempts.get(a, 0)) for a in sorted(assignments)}
    per_agent = {
        agent: {
            "allowed_projects": assignments[agent],
            "completions": completions_by_agent[agent],
            "verified": verified_by_agent[agent],
            "starvation_gap_ms": starvation_gaps_ms[agent],
            "poll_calls": poll_counts[agent],
            "mean_wait_ms": round(
                sum(t["wait_ms"] for t in task_rows if t["agent"] == agent and t["wait_ms"] is not None)
                / max(1, sum(1 for t in task_rows if t["agent"] == agent and t["wait_ms"] is not None)),
                4,
            ),
        }
        for agent in sorted(assignments)
    }
    dead_letters = int(snap.get("dead_letters", 0))
    redelivered = int(snap.get("redelivered_tasks", 0))
    isolation_total = (
        cross_project_claims
        + requested_project_mismatches
        + len(dependency_violations)
        + len(duplicate_claim_events)
        + len(duplicate_done_events)
    )
    correctness_total = (
        len(verification["missing_tasks"])
        + len(verification["wrong_results"])
        + len(verification["unknown_completions"])
        + len(verification["duplicate_completions"])
        + len(recorder.done_errors)
        + dead_letters
        + redelivered
    )
    completion_window_ms = max(
        (float(t["done_rel_ms"]) for t in task_rows if t.get("verified") and t.get("done_rel_ms") is not None),
        default=0.0,
    )
    metrics: dict[str, Any] = {
        **verification,
        "trials_total": 1,
        "wall_ms": round(wall_ms, 4),
        "completion_window_ms": round(completion_window_ms, 4),
        "active_tasks_per_s": round(
            verification["tasks_verified"] / (completion_window_ms / 1000.0), 4
        )
        if completion_window_ms > 0
        else None,
        "setup_ms": round(setup_ms, 4),
        "worker_startup_ms": round(worker_startup_ms, 4),
        "cpu_ms": round(cpu_ms, 4),
        "tasks_per_s": round(verification["tasks_verified"] / (wall_ms / 1000.0), 4),
        "cross_project_claims": cross_project_claims,
        "requested_project_mismatches": requested_project_mismatches,
        "dependency_violations": sorted(dependency_violations),
        "dependency_order_overlaps": sorted(dependency_overlaps),
        "duplicate_claim_events": sorted(duplicate_claim_events),
        "duplicate_done_events": sorted(duplicate_done_events),
        "done_errors": recorder.done_errors,
        "isolation_violations_total": isolation_total,
        "correctness_violations_total": correctness_total,
        "dead_letters": dead_letters,
        "redelivered_tasks": redelivered,
        "poll_calls_total": sum(poll_counts.values()),
        "gini_completions": _gini(completion_counts),
        "jain_completions": _jain(completion_counts),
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
        "per_project": per_project,
        "max_project_starvation_gap_ms": round(
            max(v["service_starvation_gap_ms"] for v in per_project.values()), 4
        ),
        "min_project_starvation_gap_ms": round(
            min(v["service_starvation_gap_ms"] for v in per_project.values()), 4
        ),
        "snapshot": snap,
        "all_tasks_acked": snap.get("status_counts", {}).get("acked")
        == verification["tasks_total"],
        "timed_out": verification["tasks_verified"] < verification["tasks_total"],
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
                    "start_rel_ms": round((ev["claim_start_ns"] - start_ns) / 1e6, 4),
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
                    "start_rel_ms": round((ev["done_start_ns"] - start_ns) / 1e6, 4),
                    "rel_ms": round((ev["ts_ns"] - start_ns) / 1e6, 4),
                }
            )
    return {
        "trial_index": trial_index,
        "protocol": protocol,
        "seed": seed,
        "profile": profile,
        "config": config,
        "membership": assignments,
        "membership_graph": graph,
        "boundary": {
            "work_root": str(work_root),
            "scheduler": "mansio_v1.scheduler.BipartiteScheduler",
        },
        "metrics": metrics,
        "per_agent": per_agent,
        "tasks": task_rows,
        "events": event_export,
    }


def _summarize_host(work_root: Path) -> dict[str, Any]:
    uname = platform.uname()
    return {
        "hostname": socket.gethostname(),
        "system": uname.system,
        "release": uname.release,
        "version": uname.version,
        "machine": uname.machine,
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "work_root_fs": _filesystem_type(work_root),
        "process_nice": _nice_value(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
    }


def run_matrix(
    *,
    seeds: Sequence[int],
    profiles: Sequence[str],
    protocols: Sequence[str],
    lease_ms: int,
    max_attempts: int,
    timeout_s: float,
    drain_idle_s: float,
    work_root: Path,
) -> dict[str, Any]:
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
        "poll_idle_ms": 20.0,
        "equal_capacity": {
            "agents": 6,
            "agent_degree": 2,
            "project_member_agents": 4,
            "tasks_per_project": {
                name: {
                    f"p{p}": int(PROFILES[name].get("chains_per_project", (4, 4, 4))[p]) * 4
                    for p in range(3)
                }
                for name in profiles
            },
            "project_total_work_ms": {
                name: {
                    f"p{p}": int(PROFILES[name].get("chains_per_project", (4, 4, 4))[p])
                    * sum(PROFILES[name]["stage_work_ms"])
                    for p in range(3)
                }
                for name in profiles
            },
        },
    }
    # Keep per-profile drain_idle for bursty arrivals; caller may override via config if needed.
    config["drain_idle_s_by_profile"] = {
        name: (2.0 if PROFILES[name].get("arrival") == "staggered" else drain_idle_s)
        for name in profiles
    }
    trials: list[dict[str, Any]] = []
    membership_by_seed = {str(seed): membership_matrix(seed) for seed in seeds}
    for profile in profiles:
        for seed in seeds:
            order = list(protocols)
            random.Random(seed ^ 0xA11CE ^ (0 if profile == "uniform" else 0x51E7)).shuffle(order)
            for protocol in order:
                trial = _run_trial(
                    protocol=protocol,
                    seed=seed,
                    profile=profile,
                    config=config,
                    work_root=work_root,
                    trial_index=len(trials),
                )
                trial["protocol_order"] = order
                trials.append(trial)
    return {
        "schema_version": 1,
        "generated_at": _utc_now(),
        "provenance": _source_provenance(),
        "command_argv": list(sys.argv),
        "script_sha256": _sha_map(),
        "host": _summarize_host(work_root),
        "config": config,
        "seeds": list(seeds),
        "profiles": list(profiles),
        "protocols": list(protocols),
        "membership_by_seed": membership_by_seed,
        "membership_graph_by_seed": {
            str(seed): membership_graph_summary(membership_matrix(seed)) for seed in seeds
        },
        "trials": trials,
    }


def _parse_int_csv(value: str) -> list[int]:
    return [int(part.strip()) for part in value.split(",") if part.strip()]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("research/rq2_matched_baseline/results/raw.json"))
    parser.add_argument("--seeds", default=DEFAULT_SEEDS)
    parser.add_argument("--profiles", default=DEFAULT_PROFILES)
    parser.add_argument("--protocols", default=DEFAULT_PROTOCOLS)
    parser.add_argument("--lease-ms", type=int, default=5000)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--timeout-s", type=float, default=30.0)
    parser.add_argument("--drain-idle-s", type=float, default=0.2)
    parser.add_argument("--work-root", type=Path, default=Path(tempfile.gettempdir()))
    args = parser.parse_args(argv)
    args.work_root.mkdir(parents=True, exist_ok=True)
    payload = run_matrix(
        seeds=_parse_int_csv(args.seeds),
        profiles=[p.strip() for p in args.profiles.split(",") if p.strip()],
        protocols=[p.strip() for p in args.protocols.split(",") if p.strip()],
        lease_ms=args.lease_ms,
        max_attempts=args.max_attempts,
        timeout_s=args.timeout_s,
        drain_idle_s=args.drain_idle_s,
        work_root=args.work_root.resolve(),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_suffix(args.out.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, args.out)
    print(
        f"wrote {args.out} trials={len(payload['trials'])} "
        f"source_commit={payload['provenance']['source_commit']} "
        f"source_dirty={payload['provenance']['source_dirty']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
