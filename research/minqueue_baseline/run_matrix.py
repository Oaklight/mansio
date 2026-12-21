#!/usr/bin/env python3
"""Deterministic bounded matrix: minimal reliable SQLite queues vs Mansio Mailbox.

Runs only local deterministic simulated work (no network, no model calls)
unless explicitly extended later. Emits raw per-trial JSON with provenance,
parameters, resource/IO counters, fairness, and fault outcomes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import resource
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = ROOT / "src"
for p in (str(ROOT), str(SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)

from research.minqueue_baseline.baseline_queue import StaleClaim  # noqa: E402
from research.minqueue_baseline.protocols import (  # noqa: E402
    ClaimHandle,
    WorkerHandle,
    _project_recipient,
    list_protocols,
    setup_database,
)
from research.minqueue_baseline.workload import (  # noqa: E402
    Task,
    build_dag,
    execute,
    verify,
    worker_assignments,
)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_io() -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in Path("/proc/self/io").read_text().splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = int(v.strip())
    except OSError:
        pass
    return out


def _fs_type(path: str) -> str:
    try:
        return subprocess.check_output(
            ["findmnt", "-T", path, "-o", "FSTYPE", "-n"], text=True, timeout=5
        ).strip()
    except Exception:
        return "unknown"


def _git_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, timeout=10
        ).strip()
    except Exception:
        return "unknown"


def _dirty_source() -> bool | None:
    try:
        out = subprocess.check_output(
            [
                "git", "-C", str(ROOT), "status", "--porcelain", "--",
                "src", "research/minqueue_baseline/README.md",
                "research/minqueue_baseline/*.py", "research/minqueue_baseline/tests",
            ],
            text=True, timeout=10,
        )
        return bool(out.strip())
    except Exception:
        return None


def script_hashes() -> dict[str, str]:
    names = [
        "baseline_queue.py", "protocols.py", "workload.py",
        "run_matrix.py", "crash_worker.py", "analyze.py",
    ]
    return {name: sha256_file(HERE / name) for name in names if (HERE / name).exists()}


def db_bytes(db_path: str) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(db_path + suffix)
        if p.exists():
            total += p.stat().st_size
    return total


def gini(values: list[float]) -> float:
    n = len(values)
    if n == 0 or sum(values) == 0:
        return 0.0
    diffs = sum(abs(a - b) for a in values for b in values)
    return diffs / (2 * n * sum(values))


def jain(values: list[float]) -> float:
    n = len(values)
    if n == 0:
        return 0.0
    s = sum(values)
    ss = sum(v * v for v in values)
    if ss == 0:
        return 1.0
    return (s * s) / (n * ss)


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    # nearest-rank
    rank = max(1, min(len(ordered), int((p / 100.0) * len(ordered) + 0.999999)))
    return round(ordered[rank - 1], 3)


def stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "min": round(min(values), 3),
        "p50": pct(values, 50),
        "p95": pct(values, 95),
        "max": round(max(values), 3),
        "mean": round(statistics.fmean(values), 3),
    }


def run_dag_trial(
    *, protocol: str, workers: int, projects: int, seed: int,
    work_ms: float, lease_ms: int, poll_ms: float, timeout_s: float, db_root: Path,
) -> dict:
    tasks = build_dag(projects=projects, seed=seed)
    assignments = worker_assignments(workers, projects)
    db_path = str(db_root / f"dag-{protocol}-w{workers}-p{projects}-s{seed}.sqlite")
    setup_database(db_path, protocol, tasks)
    tasks_by_id = {t.id: t for t in tasks}

    lock = threading.Lock()
    completed: dict[str, dict] = {}
    latencies_ms: dict[str, float] = {}
    completions_ms: dict[str, float] = {}
    worker_completed = [0] * workers
    worker_posts = [0] * workers
    worker_claims_none = [0] * workers
    worker_projects: dict[str, dict[str, int]] = {f"w{i}": {} for i in range(workers)}
    errors: list[str] = []
    duplicate_effects = 0
    wrong_results = 0
    statuses: dict[str, int] = {}
    start_event = threading.Event()
    stop_event = threading.Event()
    ready_event = threading.Event()
    ready_count = [0]
    shared_start = [0.0]

    def worker(idx: int) -> None:
        nonlocal duplicate_effects, wrong_results
        wid = f"w{idx}"
        handle = None
        marked_ready = False
        try:
            handle = WorkerHandle(protocol, db_path, wid, assignments[idx], lease_ms, tasks)
            with lock:
                marked_ready = True
                ready_count[0] += 1
                if ready_count[0] == workers:
                    ready_event.set()
            if not start_event.wait(timeout=timeout_s) or stop_event.is_set():
                return
            t_start = shared_start[0]
            while not stop_event.is_set():
                with lock:
                    if len(completed) >= len(tasks):
                        break
                claim = handle.claim()
                if claim is None:
                    with lock:
                        worker_claims_none[idx] += 1
                    if poll_ms > 0:
                        time.sleep(poll_ms / 1000.0)
                    continue
                t_claim = time.perf_counter()
                task = tasks_by_id[claim.task_id]
                result = execute(task.payload, work_ms=work_ms)
                ok = verify(task, result)
                status = handle.complete(claim, result)
                t_ack = time.perf_counter()
                with lock:
                    if claim.task_id in completed:
                        duplicate_effects += 1
                    else:
                        completions_ms[claim.task_id] = (t_ack - t_start) * 1000.0
                    latencies_ms[claim.task_id] = max(
                        latencies_ms.get(claim.task_id, 0.0), (t_ack - t_claim) * 1000.0
                    )
                    completed[claim.task_id] = {"result": result, "verified": ok}
                    if not ok:
                        wrong_results += 1
                    worker_completed[idx] += 1
                    worker_posts[idx] += 1
                    proj = claim.project
                    worker_projects[wid][proj] = worker_projects[wid].get(proj, 0) + 1
                    statuses[status] = statuses.get(status, 0) + 1
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(f"w{idx}: {type(exc).__name__}: {exc}")
                if not marked_ready:
                    ready_count[0] += 1
                    if ready_count[0] == workers:
                        ready_event.set()
            stop_event.set()
        finally:
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass

    setup_deadline = time.perf_counter() + timeout_s
    threads = [threading.Thread(target=worker, args=(i,), name=f"w{i}") for i in range(workers)]
    setup_t0 = time.perf_counter()
    for th in threads:
        th.start()
    ready_ok = ready_event.wait(timeout=max(0.0, setup_deadline - time.perf_counter()))
    setup_ms = (time.perf_counter() - setup_t0) * 1000.0
    if not ready_ok:
        with lock:
            errors.append("workers not ready before timeout")
    io_before = read_io()
    cpu_before = time.process_time()
    started_at = utc_now()
    t_wall0 = time.perf_counter()
    shared_start[0] = t_wall0
    start_event.set()
    deadline = time.perf_counter() + timeout_s
    for th in threads:
        th.join(timeout=max(0.0, deadline - time.perf_counter()))
    alive = [th.name for th in threads if th.is_alive()]
    if alive:
        stop_event.set()
        for th in threads:
            th.join(timeout=2.0)
        alive = [th.name for th in threads if th.is_alive()]
    wall_ms = (time.perf_counter() - t_wall0) * 1000.0
    cpu_seconds = time.process_time() - cpu_before
    io_after = read_io()
    finished_at = utc_now()
    io_delta = {
        k: io_after.get(k, 0) - io_before.get(k, 0)
        for k in ("rchar", "wchar", "read_bytes", "write_bytes", "syscr", "syscw")
    }

    verified_tasks = sum(1 for v in completed.values() if v["verified"])
    checks = {
        "all_tasks_verified": len(completed) == len(tasks) and verified_tasks == len(tasks),
        "no_wrong_results": wrong_results == 0,
        "no_duplicate_effects": duplicate_effects == 0,
        "no_errors": len(errors) == 0,
        "no_threads_alive": len(alive) == 0,
    }
    return {
        "trial_id": f"dag-{protocol}-w{workers}-p{projects}-s{seed}",
        "suite": "dag",
        "protocol": protocol,
        "workers": workers,
        "projects": projects,
        "seed": seed,
        "started_at": started_at,
        "finished_at": finished_at,
        "metrics": {
            "tasks_total": len(tasks),
            "tasks_completed": len(completed),
            "tasks_verified": verified_tasks,
            "wrong_results": wrong_results,
            "incomplete_tasks": len(tasks) - len(completed),
            "duplicate_effects": duplicate_effects,
            "wall_ms": round(wall_ms, 3),
            "task_latency_ms_stats": stats(list(latencies_ms.values())),
            "task_completion_ms_stats": stats(list(completions_ms.values())),
            "completion_status_counts": statuses,
            "cpu_seconds": round(cpu_seconds, 6),
            "io_delta": io_delta,
            "db_bytes_total": db_bytes(db_path),
            "worker_completed": worker_completed,
            "workers_ready": ready_count[0],
            "workers_active": sum(1 for n in worker_completed if n > 0),
            "setup_ms": round(setup_ms, 3),
            "worker_projects": worker_projects,
            "worker_claims_none": sum(worker_claims_none),
            "fairness": {
                "completion_gini": round(gini(worker_completed), 6),
                "completion_jain": round(jain(worker_completed), 6),
            },
            "threads_alive_after_join": alive,
            "errors": errors,
            "checks": checks,
            "resources": {"lease_ms": lease_ms, "poll_ms": poll_ms, "work_ms": work_ms},
        },
    }


def _reconstruct_raw(protocol: str, marker: dict):
    if protocol == "mansio_mailbox":
        from mansio_v1.mailbox import Claim as MClaim

        return MClaim(
            message_id=marker["task_id"],
            recipient=_project_recipient(marker["project"]),
            sender="dispatcher",
            body=marker["payload"],
            owner=marker["owner"],
            fence=marker["fence"],
            revision=marker["revision"],
            attempt=1,
            claimed_at_ms=marker["claimed_at_ms"],
            lease_until_ms=marker["lease_until_ms"],
        )
    from research.minqueue_baseline.baseline_queue import Claim as QClaim

    return QClaim(
        task_id=marker["task_id"],
        owner=marker["owner"],
        fence=marker["fence"],
        payload=marker["payload"],
        lease_until_ms=marker["lease_until_ms"],
    )


def run_crash_trial(
    *, protocol: str, seed: int, work_ms: float, lease_ms: int, poll_ms: float,
    timeout_s: float, db_root: Path,
) -> dict:
    tasks = build_dag(projects=1, chains=1, stages=2, seed=seed)
    task = tasks[0]
    successor = tasks[1]
    db_path = str(db_root / f"crash-{protocol}-s{seed}.sqlite")
    setup_database(db_path, protocol, tasks)
    marker_path = str(db_root / f"marker-{protocol}-s{seed}.json")
    if os.path.exists(marker_path):
        os.unlink(marker_path)
    owner = "w0"  # same agent id before and after restart (same-agent stale test)
    cmd = [
        sys.executable, str(HERE / "crash_worker.py"),
        protocol, db_path, owner, "p0", str(lease_ms), marker_path, str(seed),
    ]
    started_at = utc_now()
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    marker = None
    marker_deadline = time.perf_counter() + 10.0
    while time.perf_counter() < marker_deadline:
        if os.path.exists(marker_path):
            try:
                marker = json.loads(Path(marker_path).read_text())
                break
            except json.JSONDecodeError:
                pass
        if proc.poll() is not None:
            break
        time.sleep(0.005)
    if marker is None:
        out, err = proc.communicate(timeout=5)
        return {
            "trial_id": f"crash-{protocol}-s{seed}", "suite": "crash", "protocol": protocol,
            "seed": seed, "started_at": started_at, "finished_at": utc_now(),
            "metrics": {"error": f"marker missing; rc={proc.returncode} err={err[-400:]}"},
        }
    t_kill = time.perf_counter()
    os.kill(marker["pid"], signal.SIGKILL)
    proc.wait(timeout=5)
    kill_ms = time.time() * 1000.0

    handle = WorkerHandle(protocol, db_path, owner, ["p0"], lease_ms, tasks)
    try:
        premature = handle.claim()
        premature_claim_success = premature is not None
        if premature is not None:
            new_claim = premature
        else:
            wait_until = marker["lease_until_ms"] + 40.0
            remaining = (wait_until - time.time() * 1000.0) / 1000.0
            if remaining > 0:
                time.sleep(remaining)
            new_claim = None
            claim_deadline = time.perf_counter() + 3.0
            while time.perf_counter() < claim_deadline and new_claim is None:
                new_claim = handle.claim()
                if new_claim is None:
                    time.sleep(max(poll_ms, 5) / 1000.0)
        if new_claim is None:
            return {
                "trial_id": f"crash-{protocol}-s{seed}", "suite": "crash", "protocol": protocol,
                "seed": seed, "started_at": started_at, "finished_at": utc_now(),
                "metrics": {"error": "recovery claim failed", "crash_marker": marker},
            }
        recovery_claim_ms = (time.perf_counter() - t_kill) * 1000.0
        old_raw = _reconstruct_raw(protocol, marker)
        old_handle = ClaimHandle(
            marker["task_id"], marker["owner"], marker["fence"], old_raw, marker["project"]
        )
        stale_ack_rejected = False
        try:
            handle.complete(old_handle, "stale-result")
        except StaleClaim:
            stale_ack_rejected = True
        stale_release_rejected = False
        try:
            handle.release(old_handle, "stale-release")
        except StaleClaim:
            stale_release_rejected = True
        result = execute(task.payload, work_ms=work_ms)
        status = handle.complete(new_claim, result)
        verified = verify(task, result)
        # Idempotent replay must not duplicate effects.
        replay_status = handle.complete(new_claim, result)
        # After root ack, A/Mansio release the successor; B had it enqueued with deps.
        succ_claim = None
        succ_deadline = time.perf_counter() + 3.0
        while time.perf_counter() < succ_deadline and succ_claim is None:
            succ_claim = handle.claim()
            if succ_claim is None:
                time.sleep(max(poll_ms, 5) / 1000.0)
        succ_verified = False
        succ_status = None
        if succ_claim is not None and succ_claim.task_id == successor.id:
            succ_result = execute(successor.payload, work_ms=work_ms)
            succ_verified = verify(successor, succ_result)
            succ_status = handle.complete(succ_claim, succ_result)
        recovery_done_ms = (time.perf_counter() - t_kill) * 1000.0
        state = handle._status(task.id)
        successor_state = handle._status(successor.id)
        fence_advanced = new_claim.fence > marker["fence"]
        same_owner = new_claim.owner == marker["owner"]
        duplicate_effects = 0 if replay_status == "replay" else 1
        root_successor_released = succ_claim is not None and succ_claim.task_id == successor.id
        return {
            "trial_id": f"crash-{protocol}-s{seed}", "suite": "crash", "protocol": protocol,
            "seed": seed, "started_at": started_at, "finished_at": utc_now(),
            "metrics": {
                "crash_killed": True,
                "same_owner_reclaim": same_owner,
                "premature_claim_success": premature_claim_success,
                "fence_advanced": fence_advanced,
                "old_fence": marker["fence"], "new_fence": new_claim.fence,
                "stale_ack_rejected": stale_ack_rejected,
                "stale_release_rejected": stale_release_rejected,
                "recovery_claim_ms": round(recovery_claim_ms, 3),
                "recovery_done_ms": round(recovery_done_ms, 3),
                "recovered_tasks_verified": int(verified) + int(succ_verified),
                "tasks_total": len(tasks),
                "root_verified": verified,
                "successor_verified": succ_verified,
                "root_successor_released": root_successor_released,
                "successor_complete_status": succ_status,
                "replay_status": replay_status,
                "duplicate_effects": duplicate_effects,
                "final_task_status": state,
                "successor_task_status": successor_state,
                "complete_status": status,
                "checks": {
                    "recovered_verified": verified,
                    "successor_verified": succ_verified,
                    "root_successor_released": root_successor_released,
                    "replay_no_duplicate": replay_status == "replay" and duplicate_effects == 0,
                    "stale_ack_rejected": stale_ack_rejected,
                    "stale_release_rejected": stale_release_rejected,
                    "same_owner_reclaim": same_owner,
                    "fence_advanced": fence_advanced,
                    "no_premature_claim": not premature_claim_success,
                },
                "crash_marker": marker,
            },
        }
    finally:
        handle.close()


def run_stale_trial(*, protocol: str, seed: int, lease_ms: int, db_root: Path) -> dict:
    """Deterministic stale same-agent fencing and duplicate ack replay."""
    tasks = build_dag(projects=1, chains=1, stages=1, seed=seed)
    task = tasks[0]
    db_path = str(db_root / f"stale-{protocol}-s{seed}.sqlite")
    setup_database(db_path, protocol, tasks)
    owner = "w-same"
    h1 = WorkerHandle(protocol, db_path, owner, ["p0"], lease_ms, tasks)
    h2 = WorkerHandle(protocol, db_path, owner, ["p0"], lease_ms, tasks)
    started_at = utc_now()
    try:
        claim1 = h1.claim()
        time.sleep((lease_ms + 40) / 1000.0)
        # Lease expired, no reclaim yet: stale release before reclaim must fail.
        expired_release_rejected = False
        try:
            h1.release(claim1, "expired-before-reclaim")
        except StaleClaim:
            expired_release_rejected = True
        claim2 = h2.claim()
        stale_ack_rejected = False
        try:
            h1.complete(claim1, "stale")
        except StaleClaim:
            stale_ack_rejected = True
        stale_release_rejected = False
        try:
            h1.release(claim1, "stale")
        except StaleClaim:
            stale_release_rejected = True
        result = execute(task.payload, work_ms=0)
        status1 = h2.complete(claim2, result)
        status2 = h2.complete(claim2, result)  # idempotent replay
        final = h2._status(task.id)
        return {
            "trial_id": f"stale-{protocol}-s{seed}", "suite": "stale", "protocol": protocol,
            "seed": seed, "started_at": started_at, "finished_at": utc_now(),
            "metrics": {
                "claim1_fence": claim1.fence if claim1 else None,
                "claim2_fence": claim2.fence if claim2 else None,
                "same_owner": True,
                "expired_release_rejected": expired_release_rejected,
                "stale_ack_rejected": stale_ack_rejected,
                "stale_release_rejected": stale_release_rejected,
                "first_complete_status": status1,
                "replay_complete_status": status2,
                "recovered_verified": int(verify(task, result)),
                "final_status": final,
                "duplicate_effects": 0 if status2 == "replay" else 1,
                "checks": {
                    "expired_release_rejected": expired_release_rejected,
                    "stale_ack_rejected": stale_ack_rejected,
                    "stale_release_rejected": stale_release_rejected,
                    "fence_advanced": bool(claim1 and claim2 and claim2.fence > claim1.fence),
                    "idempotent_replay": status2 == "replay",
                    "final_acked": final == "acked",
                },
            },
        }
    finally:
        h1.close()
        h2.close()


def _process_constraints() -> dict:
    def rlimit(name: str, kind: int) -> list[int | str]:
        try:
            soft, hard = resource.getrlimit(kind)
            conv = lambda v: v if isinstance(v, int) else str(v)
            return [conv(soft), conv(hard)]
        except Exception:
            return ["unknown", "unknown"]

    try:
        affinity = sorted(os.sched_getaffinity(0))
    except Exception:
        affinity = []
    try:
        nice = os.getpriority(os.PRIO_PROCESS, 0)
    except Exception:
        nice = None
    return {
        "cpu_affinity": affinity,
        "nice": nice,
        "rlimit_cpu_seconds": rlimit("cpu", resource.RLIMIT_CPU),
        "rlimit_as_bytes": rlimit("as", resource.RLIMIT_AS),
        "rlimit_nofile": rlimit("nofile", resource.RLIMIT_NOFILE),
        "rlimit_fsize_bytes": rlimit("fsize", resource.RLIMIT_FSIZE),
    }


def provenance(args, db_root: Path) -> dict:
    return {
        "git_head": _git_head(),
        "source_dirty": _dirty_source(),
        "script_sha256": script_hashes(),
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "db_root_fs": _fs_type(str(db_root)),
        "process_constraints": _process_constraints(),
        "parameters": vars(args),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(HERE / "results"))
    ap.add_argument("--seeds", default="20261220,20261221,20261222")
    ap.add_argument("--workers", default="1,2,4,8")
    ap.add_argument("--projects-multi", type=int, default=3)
    ap.add_argument("--work-ms", type=float, default=2.0)
    ap.add_argument("--poll-ms", type=float, default=5.0)
    ap.add_argument("--lease-ms", type=int, default=5000)
    ap.add_argument("--crash-lease-ms", type=int, default=2000)
    ap.add_argument("--stale-lease-ms", type=int, default=1000)
    ap.add_argument("--timeout-s", type=float, default=30.0)
    ap.add_argument("--suites", default="dag,crash,stale")
    ap.add_argument("--db-root", default=None)
    args = ap.parse_args()
    seeds = [int(x) for x in args.seeds.split(",") if x]
    workers_list = [int(x) for x in args.workers.split(",") if x]
    suites = [x.strip() for x in args.suites.split(",") if x.strip()]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.db_root:
        db_root = Path(args.db_root)
        db_root.mkdir(parents=True, exist_ok=True)
        cleanup = False
    else:
        db_root = Path(tempfile.mkdtemp(prefix="mansio-minqueue-", dir="/var/tmp"))
        cleanup = True
    if not seeds:
        ap.error("at least one seed is required")
    if not workers_list or any(w < 1 for w in workers_list):
        ap.error("--workers must contain positive integers")
    if args.projects_multi < 1:
        ap.error("--projects-multi must be >= 1")
    configs = [(w, 1) for w in workers_list]
    if args.projects_multi > 1:
        configs.append((workers_list[-1], args.projects_multi))
    for w, pr in configs:
        try:
            worker_assignments(w, pr)
        except ValueError as exc:
            ap.error(f"invalid config workers={w}, projects={pr}: {exc}")
    run_started = utc_now()
    prov = provenance(args, db_root)
    protocols = list_protocols()
    all_results = {}
    try:
        if "dag" in suites:
            trials = []
            for protocol in protocols:
                for workers, projects in configs:
                    for seed in seeds:
                        t = run_dag_trial(
                            protocol=protocol, workers=workers, projects=projects, seed=seed,
                            work_ms=args.work_ms, lease_ms=args.lease_ms, poll_ms=args.poll_ms,
                            timeout_s=args.timeout_s, db_root=db_root,
                        )
                        trials.append(t)
            all_results["dag"] = {
                "suite": "dag", "started_at": run_started, "finished_at": utc_now(),
                "parameters": vars(args), "provenance": prov, "trials": trials,
            }
        if "crash" in suites:
            trials = []
            for protocol in protocols:
                for seed in seeds:
                    trials.append(
                        run_crash_trial(
                            protocol=protocol, seed=seed, work_ms=args.work_ms,
                            lease_ms=args.crash_lease_ms, poll_ms=args.poll_ms,
                            timeout_s=args.timeout_s, db_root=db_root,
                        )
                    )
            all_results["crash"] = {
                "suite": "crash", "started_at": run_started, "finished_at": utc_now(),
                "parameters": vars(args), "provenance": prov, "trials": trials,
            }
        if "stale" in suites:
            trials = []
            for protocol in protocols:
                for seed in seeds:
                    trials.append(run_stale_trial(protocol=protocol, seed=seed, lease_ms=args.stale_lease_ms, db_root=db_root))
            all_results["stale"] = {
                "suite": "stale", "started_at": run_started, "finished_at": utc_now(),
                "parameters": vars(args), "provenance": prov, "trials": trials,
            }
    finally:
        if cleanup:
            shutil.rmtree(db_root, ignore_errors=True)
    for name, data in all_results.items():
        path = out_dir / f"{name}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, path)
    print(f"wrote {', '.join(str(out_dir / (n + '.json')) for n in all_results)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
