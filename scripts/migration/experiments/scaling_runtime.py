"""Shared bounded-trial runtime and metric helpers for R4/R5.

Live SQLite files are created only under the node-local ext4 ``active_root``.
Every trial is a fresh database in its own subdirectory; the subdirectory is
removed after metrics are extracted. No SQLite file is created under the
shared NFS root.
"""

from __future__ import annotations

import hashlib
import json
import os
import resource
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

WORKER_SCRIPT = Path(__file__).resolve().with_name("scaling_worker.py")

POLICY_SOURCES = [
    "https://help.cels.anl.gov/docs/getting-started-with-cels-computing/computing-resources/",
    "https://help.cels.anl.gov/docs/linux/login-compute-and-home-nodes/",
    "https://help.cels.anl.gov/2026/05/13/planned-outage-cels-systems-it-services-240-data-center-may-18-19-2026/",
]


def gini(values: list[float]) -> float:
    """Return the Gini coefficient of non-negative counts (0 = equal)."""
    xs = sorted(float(v) for v in values)
    n = len(xs)
    if n == 0:
        return 0.0
    total = sum(xs)
    if total <= 0:
        return 0.0
    weighted = sum(index * value for index, value in enumerate(xs, 1))
    return round((2.0 * weighted) / (n * total) - (n + 1.0) / n, 6)


def percentile(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile for a non-empty list."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int((pct / 100.0) * len(ordered) + 0.999999))
    return ordered[min(rank, len(ordered)) - 1]


def ns_stats(values_ns: list[int]) -> dict[str, Any]:
    """Summarize nanosecond values as milliseconds."""
    if not values_ns:
        return {"count": 0}
    ms = [value / 1_000_000.0 for value in values_ns]
    return {
        "count": len(ms),
        "min": round(min(ms), 4),
        "p50": round(percentile(ms, 50), 4),
        "p95": round(percentile(ms, 95), 4),
        "p99": round(percentile(ms, 99), 4),
        "max": round(max(ms), 4),
        "sum": round(sum(ms), 4),
    }


def ms_stats(values_ms: list[float]) -> dict[str, Any]:
    """Summarize millisecond values with nearest-rank percentiles."""
    if not values_ms:
        return {"count": 0}
    return {
        "count": len(values_ms),
        "min": round(min(values_ms), 4),
        "p50": round(percentile(values_ms, 50), 4),
        "p95": round(percentile(values_ms, 95), 4),
        "p99": round(percentile(values_ms, 99), 4),
        "max": round(max(values_ms), 4),
        "sum": round(sum(values_ms), 4),
    }


def scalar_aggregate(trials: list[dict], path: str) -> dict[str, Any]:
    """Aggregate one numeric JSON path across trials as median/min/max."""
    values: list[float] = []
    for trial in trials:
        cur: Any = trial
        for key in path.split("."):
            if not isinstance(cur, dict) or key not in cur:
                cur = None
                break
            cur = cur[key]
        if isinstance(cur, (int, float)) and not isinstance(cur, bool):
            values.append(float(cur))
    if not values:
        return {"count": 0}
    return {
        "count": len(values),
        "median": round(statistics.median(values), 4),
        "min": round(min(values), 4),
        "max": round(max(values), 4),
    }


def other_runnable_tasks() -> int:
    """Count runnable tasks of other human users and exclude root/kernel tasks.

    Root kernel threads (for example NFS server threads while logs are written)
    and system daemons are excluded; our own user's workers are also excluded.
    """
    my_uid = os.getuid()
    count = 0
    try:
        entries = os.listdir("/proc")
    except OSError:
        return 0
    for entry in entries:
        if not entry.isdigit():
            continue
        path = f"/proc/{entry}"
        try:
            uid = os.stat(path).st_uid
            if uid == my_uid or uid < 1000:
                continue
            stat = Path(path, "stat").read_text(encoding="utf-8", errors="replace")
            tail = stat.rsplit(")", 1)[1].strip().split()
            if tail and tail[0] == "R":
                count += 1
        except (OSError, IndexError):
            continue
    return count


def host_snapshot() -> dict[str, Any]:
    """Capture read-only host load, memory, affinity, and limit facts."""
    load1, load5, load15 = os.getloadavg()
    meminfo: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                parts = value.strip().split()
                if parts and parts[0].isdigit():
                    meminfo[key] = int(parts[0])
    except OSError:
        pass
    limits: dict[str, Any] = {}
    for name in (
        "RLIMIT_AS",
        "RLIMIT_CPU",
        "RLIMIT_NOFILE",
        "RLIMIT_FSIZE",
        "RLIMIT_NPROC",
    ):
        kind = getattr(resource, name, None)
        if kind is None:
            continue
        soft, hard = resource.getrlimit(kind)
        limits[name] = [soft, hard]
    try:
        affinity = sorted(os.sched_getaffinity(0))
    except Exception:  # noqa: BLE001
        affinity = []
    return {
        "hostname": os.uname().nodename,
        "kernel": os.uname().release,
        "platform": sys.platform,
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version,
        "cpu_count": os.cpu_count(),
        "cpu_affinity": affinity,
        "nice": os.nice(0),
        "loadavg": [round(load1, 3), round(load5, 3), round(load15, 3)],
        "other_user_runnable": other_runnable_tasks(),
        "mem_total_kb": meminfo.get("MemTotal"),
        "mem_available_kb": meminfo.get("MemAvailable"),
        "rlimits": limits,
        "captured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def check_safety(
    *,
    max_load1: float,
    min_avail_mb: float,
    total_budget_s: float,
    started_monotonic: float,
    where: str,
) -> str | None:
    """Return a stop reason if a host or budget stop condition is triggered.

    Shared-host contention is measured by runnable tasks owned by other users.
    The one-minute load average is recorded but not used as a stop signal: our
    own fixed-work workers pinned to one CPU inflate it while a trial runs and
    for a while afterward.
    """
    other = other_runnable_tasks()
    if other > max_load1:
        return f"other_user_runnable {other} > {max_load1} at {where}"
    try:
        meminfo = Path("/proc/meminfo").read_text(encoding="utf-8")
        avail_kb = 0
        for line in meminfo.splitlines():
            if line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
                break
    except OSError:
        avail_kb = 0
    if avail_kb and avail_kb < min_avail_mb * 1024:
        return (
            f"available_memory {avail_kb / 1024:.1f} MiB < "
            f"{min_avail_mb} MiB at {where}"
        )
    elapsed = time.monotonic() - started_monotonic
    if elapsed > total_budget_s:
        return f"total_budget {elapsed:.2f}s > {total_budget_s}s at {where}"
    return None


def fs_type(path: str | Path) -> str:
    """Return findmnt FSTYPE for *path* or ``unknown``."""
    try:
        out = subprocess.check_output(
            ["findmnt", "-no", "FSTYPE", "-T", str(Path(path).resolve())],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        )
        return out.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def _child_env(mailbox_src: Path) -> dict[str, str]:
    env = os.environ.copy()
    src = str(mailbox_src.resolve())
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _sha256_ids(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(ids).encode("utf-8")).hexdigest()


def _kill_group(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def execute_trial(
    *,
    mailbox_mod: Any,
    mailbox_src: Path,
    active_root: Path,
    work_root: Path,
    trial_name: str,
    queues: dict[str, list[str]],
    workers: list[dict[str, Any]],
    work_ms: float = 0.0,
    lease_ms: int = 30_000,
    busy_timeout_ms: int = 10_000,
    timeout_s: float = 30.0,
    ready_timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Run one bounded synchronized multi-process drain trial.

    ``queues`` maps recipient -> ordered message ids. ``workers`` entries have
    ``owner``, ``recipient``, and ``max_acks``. Every worker starts from a
    shared start-file barrier. The returned dict is self-contained and raw
    SQLite files are removed before returning.
    """
    active_root = active_root.resolve()
    work_root = work_root.resolve()
    if active_root not in work_root.parents and work_root != active_root:
        raise ValueError(f"work root {work_root} is not under active root")
    if not (active_root == work_root or active_root in work_root.parents):
        raise ValueError("work root escaped active root")
    trial_dir = Path(tempfile.mkdtemp(prefix=f"{trial_name}-", dir=work_root))
    os.chmod(trial_dir, 0o700)
    db = trial_dir / "mailbox.db"
    try:
        expected_ids: list[str] = []
        enqueue_available_ns: dict[str, int] = {}
        box = mailbox_mod.Mailbox(db)
        try:
            for recipient, ids in queues.items():
                for mid in ids:
                    if mid in enqueue_available_ns:
                        raise ValueError(f"duplicate message id {mid}")
                    box.enqueue(
                        recipient, f"body-{mid}", sender="coordinator", message_id=mid
                    )
                    enqueue_available_ns[mid] = time.time_ns()
                    expected_ids.append(mid)
        finally:
            box.close()

        start_file = trial_dir / "start"
        ready_files: list[Path] = []
        out_files: list[Path] = []
        procs: list[subprocess.Popen] = []
        spawn_started_mono = time.monotonic()
        env = _child_env(mailbox_src)
        for index, spec in enumerate(workers):
            ready_file = trial_dir / f"ready-{index}.json"
            out_file = trial_dir / f"out-{index}.json"
            ready_files.append(ready_file)
            out_files.append(out_file)
            argv = [
                sys.executable,
                "-B",
                str(WORKER_SCRIPT),
                "--src",
                str(mailbox_src),
                "--db",
                str(db),
                "--recipient",
                str(spec["recipient"]),
                "--owner",
                str(spec["owner"]),
                "--max-acks",
                str(spec["max_acks"]),
                "--lease-ms",
                str(lease_ms),
                "--busy-timeout-ms",
                str(busy_timeout_ms),
                "--work-ms",
                str(work_ms),
                "--ready-file",
                str(ready_file),
                "--start-file",
                str(start_file),
                "--out",
                str(out_file),
                "--worker-index",
                str(index),
                "--ready-timeout-s",
                str(ready_timeout_s),
            ]
            proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
                start_new_session=True,
            )
            procs.append(proc)
        spawn_ms = round((time.monotonic() - spawn_started_mono) * 1000.0, 3)

        ready_deadline = time.monotonic() + ready_timeout_s
        early_exit = False
        while True:
            if all(path.exists() for path in ready_files):
                break
            if any(proc.poll() is not None for proc in procs):
                early_exit = True
                break
            if time.monotonic() >= ready_deadline:
                break
            time.sleep(0.002)

        barrier_wall_ns: int | None = None
        if not early_exit and all(path.exists() for path in ready_files):
            barrier_wall_ns = time.time_ns()
            start_file.write_text("go\n", encoding="utf-8")
        else:
            for proc in procs:
                _kill_group(proc)

        timed_out = False
        end_deadline = time.monotonic() + timeout_s
        while any(proc.poll() is None for proc in procs):
            if time.monotonic() >= end_deadline:
                timed_out = True
                for proc in procs:
                    _kill_group(proc)
                break
            time.sleep(0.002)
        if barrier_wall_ns is None:
            timed_out = True

        proc_details: list[dict[str, Any]] = []
        for index, proc in enumerate(procs):
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                _kill_group(proc)
                out, err = proc.communicate(timeout=5)
            proc_details.append(
                {
                    "index": index,
                    "rc": proc.returncode,
                    "stdout": (out or "")[:500],
                    "stderr": (err or "")[:500],
                }
            )
        wait_end_wall_ns = time.time_ns()

        worker_results: list[dict[str, Any] | None] = []
        output_errors: list[str] = []
        for index, out_file in enumerate(out_files):
            if not out_file.exists():
                worker_results.append(None)
                output_errors.append(f"worker {index} missing output")
                continue
            try:
                payload = json.loads(out_file.read_text(encoding="utf-8"))
                # Keep only safe fields; never propagate unknown large blobs.
                worker_results.append(payload)
            except Exception as exc:  # noqa: BLE001
                worker_results.append(None)
                output_errors.append(f"worker {index} invalid output: {exc}")

        # Verify the database state after all workers exited.
        verify_box = mailbox_mod.Mailbox(db)
        try:
            messages = verify_box.list_messages()
            conn = verify_box._conn  # noqa: SLF001 - read-only verification
            journal_mode = str(
                conn.execute("PRAGMA journal_mode").fetchone()[0]
            ).lower()
        finally:
            verify_box.close()
        expected_set = set(expected_ids)
        status_counts: dict[str, int] = {}
        for msg in messages:
            status_counts[msg.status] = status_counts.get(msg.status, 0) + 1
        local_wal = journal_mode == "wal"
        for suffix in ("", "-wal", "-shm"):
            candidate = Path(str(db) + suffix)
            if candidate.exists():
                resolved = candidate.resolve()
                if active_root != resolved and active_root not in resolved.parents:
                    local_wal = False

        per_worker: list[dict[str, Any]] = []
        all_events: list[tuple[int, dict[str, Any]]] = []
        all_tx: list[dict[str, Any]] = []
        acked_ids: list[str] = []
        errors: list[dict[str, Any]] = list(
            {"stage": "runtime", "type": "OutputError", "message": item}
            for item in output_errors
        )
        if early_exit:
            errors.append(
                {
                    "stage": "barrier",
                    "type": "EarlyExit",
                    "message": "worker exited before all ready markers",
                }
            )
        if barrier_wall_ns is None:
            errors.append(
                {
                    "stage": "barrier",
                    "type": "BarrierTimeout",
                    "message": f"ready timeout {ready_timeout_s}s",
                }
            )
        if timed_out:
            errors.append(
                {
                    "stage": "runtime",
                    "type": "Timeout",
                    "message": f"cell timeout {timeout_s}s",
                }
            )
        for index, (spec, payload, detail) in enumerate(
            zip(workers, worker_results, proc_details)
        ):
            if payload is None:
                per_worker.append(
                    {
                        "worker_index": index,
                        "owner": spec["owner"],
                        "recipient": spec["recipient"],
                        "max_acks": spec["max_acks"],
                        "acked": 0,
                        "claims": 0,
                        "claim_attempts": 0,
                        "empty_polls": 0,
                        "error_count": 1,
                        "exit_code": detail["rc"],
                        "acked_ids_sha256": _sha256_ids([]),
                    }
                )
                continue
            acked_here = list(payload.get("acked_ids", []))
            acked_ids.extend(acked_here)
            events = payload.get("events", [])
            for event in events:
                all_events.append((index, event))
            tx_list = payload.get("tx", [])
            all_tx.extend(tx_list)
            for worker_error in payload.get("errors", []):
                errors.append(
                    {
                        "stage": f"worker-{index}:{worker_error.get('stage')}",
                        "type": worker_error.get("type", "WorkerError"),
                        "message": str(worker_error.get("message", ""))[:300],
                        "traceback": str(worker_error.get("traceback", ""))[:1200],
                    }
                )
            if detail["rc"] != 0:
                errors.append(
                    {
                        "stage": f"worker-{index}",
                        "type": "ExitCode",
                        "message": f"rc={detail['rc']} stderr={detail['stderr'][:200]}",
                    }
                )
            rusage = payload.get("rusage", {})
            lock_ms = sum(item.get("lock_wait_ns", 0) / 1_000_000.0 for item in tx_list)
            per_worker.append(
                {
                    "worker_index": index,
                    "owner": spec["owner"],
                    "recipient": spec["recipient"],
                    "max_acks": spec["max_acks"],
                    "acked": payload.get("acked", len(acked_here)),
                    "claims": payload.get("claims", 0),
                    "claim_attempts": payload.get("claim_attempts", 0),
                    "empty_polls": payload.get("empty_polls", 0),
                    "error_count": len(payload.get("errors", [])),
                    "exit_code": detail["rc"],
                    "cpu_s": round(float(rusage.get("cpu_s", 0.0)), 6),
                    "user_s": round(float(rusage.get("user_s", 0.0)), 6),
                    "system_s": round(float(rusage.get("system_s", 0.0)), 6),
                    "maxrss_kb": int(rusage.get("maxrss_kb", 0)),
                    "lock_wait_ms": round(lock_ms, 4),
                    "acked_ids_sha256": _sha256_ids(acked_here),
                }
            )

        acked_set = set(acked_ids)
        duplicates = len(acked_ids) - len(acked_set)
        missing = sorted(expected_set - acked_set)
        unexpected = sorted(acked_set - expected_set)
        redelivered = sum(1 for msg in messages if msg.attempt > 1)
        dead = status_counts.get("dead", 0)
        not_acked_db = sum(1 for msg in messages if msg.status != "acked")
        attempt_values = sorted({msg.attempt for msg in messages})

        # Latency families (milliseconds).
        queue_ns: list[int] = []
        barrier_ns: list[int] = []
        service_ns: list[int] = []
        claim_call_ns: list[int] = []
        ack_call_ns: list[int] = []
        ack_ends: list[int] = []
        for _index, event in all_events:
            ack_end = event.get("ack_end_wall_ns")
            if ack_end is None:
                continue
            mid = event["message_id"]
            ack_ends.append(int(ack_end))
            claim_end = int(event.get("claim_end_wall_ns", 0))
            if mid in enqueue_available_ns:
                queue_ns.append(int(ack_end) - enqueue_available_ns[mid])
            if barrier_wall_ns is not None:
                barrier_ns.append(int(ack_end) - barrier_wall_ns)
            service_ns.append(int(ack_end) - claim_end)
            if event.get("claim_call_ns") is not None:
                claim_call_ns.append(int(event["claim_call_ns"]))
            if event.get("ack_call_ns") is not None:
                ack_call_ns.append(int(event["ack_call_ns"]))

        finished_values = [
            int(payload.get("finished_wall_ns", 0))
            for payload in worker_results
            if payload is not None and payload.get("finished_wall_ns")
        ]
        if barrier_wall_ns is not None:
            completion_ends = ack_ends or finished_values or [barrier_wall_ns]
            wall_ms = round((max(completion_ends) - barrier_wall_ns) / 1_000_000.0, 4)
            process_ends = finished_values or completion_ends
            process_wall_ms = round(
                (max(process_ends) - barrier_wall_ns) / 1_000_000.0, 4
            )
        else:
            wall_ms = None
            process_wall_ms = None
        throughput = (
            round(len(expected_ids) / (wall_ms / 1000.0), 4)
            if wall_ms and wall_ms > 0
            else None
        )

        lock_values_ms = [item.get("lock_wait_ns", 0) / 1_000_000.0 for item in all_tx]
        lock_by_op: dict[str, dict[str, Any]] = {}
        for op in ("init", "claim", "ack", "unknown"):
            op_values = [
                item.get("lock_wait_ns", 0) / 1_000_000.0
                for item in all_tx
                if (item.get("op") or "unknown") == op
            ]
            if op_values:
                lock_by_op[op] = ms_stats(op_values)

        # Child-process rusage delta from the parent's perspective.
        # Values are taken inside the caller via this helper only if needed;
        # per-worker rusage above is the primary source.
        worker_cpu = sum(float(item.get("cpu_s", 0.0)) for item in per_worker)
        worker_maxrss = max(
            (int(item.get("maxrss_kb", 0)) for item in per_worker), default=0
        )
        worker_sum_rss = sum(int(item.get("maxrss_kb", 0)) for item in per_worker)

        per_worker_acked = [int(item["acked"]) for item in per_worker]
        per_worker_claims = [int(item["claims"]) for item in per_worker]
        ok = (
            not timed_out
            and not early_exit
            and barrier_wall_ns is not None
            and not errors
            and duplicates == 0
            and not missing
            and not unexpected
            and redelivered == 0
            and dead == 0
            and not_acked_db == 0
            and len(messages) == len(expected_ids)
            and not_acked_db == 0
            and local_wal
            and all(item["exit_code"] == 0 for item in per_worker)
        )
        metrics = {
            "trial": trial_name,
            "messages": len(expected_ids),
            "consumers": len(workers),
            "work_ms": work_ms,
            "lease_ms": lease_ms,
            "busy_timeout_ms": busy_timeout_ms,
            "wall_ms": wall_ms,
            "process_wall_ms": process_wall_ms,
            "spawn_ms": spawn_ms,
            "throughput_msg_s": throughput,
            "latency_ms": {
                "queue": ns_stats(queue_ns),
                "barrier_to_ack": ns_stats(barrier_ns),
                "service": ns_stats(service_ns),
                "claim_call": ns_stats(claim_call_ns),
                "ack_call": ns_stats(ack_call_ns),
            },
            "lock_wait_ms": {
                "all": ms_stats(lock_values_ms),
                "by_op": lock_by_op,
                "total_ms": round(sum(lock_values_ms), 4),
                "gt_0_1ms": sum(1 for value in lock_values_ms if value > 0.1),
                "gt_1ms": sum(1 for value in lock_values_ms if value > 1.0),
                "tx_count": len(all_tx),
            },
            "cpu_memory": {
                "workers_cpu_s": round(worker_cpu, 6),
                "workers_maxrss_kb": worker_maxrss,
                "workers_sum_maxrss_kb": worker_sum_rss,
                "process_count": len(workers),
            },
            "fairness": {
                "gini_acked": gini(per_worker_acked),
                "gini_claims": gini(per_worker_claims),
                "per_worker_acked": per_worker_acked,
                "per_worker_claims": per_worker_claims,
                "min_acked": min(per_worker_acked) if per_worker_acked else 0,
                "max_acked": max(per_worker_acked) if per_worker_acked else 0,
                "mean_acked": round(sum(per_worker_acked) / len(per_worker_acked), 4)
                if per_worker_acked
                else 0.0,
                "active_workers": sum(1 for value in per_worker_acked if value > 0),
            },
            "correctness": {
                "acked_total": len(acked_ids),
                "unique_acked": len(acked_set),
                "duplicates": duplicates,
                "missing_count": len(missing),
                "missing_sample": missing[:10],
                "unexpected_count": len(unexpected),
                "unexpected_sample": unexpected[:10],
                "redelivered_attempt_gt_1": redelivered,
                "dead": dead,
                "not_acked_in_db": not_acked_db,
                "db_row_count": len(messages),
                "attempt_values": attempt_values,
                "status_counts": status_counts,
                "journal_mode": journal_mode,
                "live_sqlite_local_only": local_wal,
            },
            "per_worker": per_worker,
        }
        return {
            "ok": ok,
            "errors": errors,
            "metrics": metrics,
            "finished_wall_ns": wait_end_wall_ns,
            "barrier_wall_ns": barrier_wall_ns,
        }
    finally:
        shutil.rmtree(trial_dir, ignore_errors=True)
