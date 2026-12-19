#!/usr/bin/env python3
"""R4: bounded fixed-work scaling ladder for the v1 SQLite mailbox.

Sweeps messages (default 24/100/300/1000) and consumer processes
(default 1/2/4/8/16/32) with a warmup and repeated trials per cell. Each trial
uses a fresh node-local ext4 SQLite WAL database under ``--active-root`` and
removes it afterward. This is a bounded correctness/scaling experiment, not a
sustained load or capacity benchmark; safety stop conditions abort early if
the shared host is busy or the time/memory budget is exceeded.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import scaling_runtime as rt  # noqa: E402


class StopLadder(Exception):
    """Raised when a safety stop condition is reached."""


class TrialFailure(Exception):
    """Raised when a trial fails correctness invariants."""


def _parse_int_list(text: str) -> list[int]:
    values = [int(item.strip()) for item in text.split(",") if item.strip()]
    if not values or any(value <= 0 for value in values):
        raise argparse.ArgumentTypeError(f"invalid positive integer list: {text}")
    return values


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--mailbox-src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--messages-ladder", default="24,100,300,1000")
    parser.add_argument("--consumers-ladder", default="1,2,4,8,16,32")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=1)
    parser.add_argument("--work-ms", type=float, default=1.0)
    parser.add_argument("--lease-ms", type=int, default=30_000)
    parser.add_argument("--busy-timeout-ms", type=int, default=10_000)
    parser.add_argument("--cell-timeout-s", type=float, default=30.0)
    parser.add_argument("--ready-timeout-s", type=float, default=15.0)
    parser.add_argument("--total-budget-s", type=float, default=300.0)
    parser.add_argument("--max-load1", type=float, default=4.0)
    parser.add_argument("--min-avail-mb", type=float, default=32768.0)
    parser.add_argument("--max-total-rss-mb", type=float, default=2048.0)
    parser.add_argument("--label", default="")
    args = parser.parse_args()
    args.messages = _parse_int_list(args.messages_ladder)
    args.consumers = _parse_int_list(args.consumers_ladder)
    if args.repeats < 1 or args.warmups < 0:
        parser.error("--repeats must be >= 1 and --warmups >= 0")
    return args


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _trial_summary(result: dict) -> dict:
    summary = {
        "ok": result["ok"],
        "error_count": len(result["errors"]),
        "errors": result["errors"][:8],
    }
    summary.update(result["metrics"])
    return summary


def _aggregate_cell(trials: list[dict]) -> dict:
    def scalar(path: str) -> dict:
        return rt.scalar_aggregate(trials, path)

    return {
        "repeats": len(trials),
        "all_ok": all(bool(trial["ok"]) for trial in trials),
        "wall_ms": scalar("wall_ms"),
        "process_wall_ms": scalar("process_wall_ms"),
        "throughput_msg_s": scalar("throughput_msg_s"),
        "gini_acked": scalar("fairness.gini_acked"),
        "gini_claims": scalar("fairness.gini_claims"),
        "queue_p50_ms": scalar("latency_ms.queue.p50"),
        "queue_p95_ms": scalar("latency_ms.queue.p95"),
        "queue_p99_ms": scalar("latency_ms.queue.p99"),
        "service_p50_ms": scalar("latency_ms.service.p50"),
        "service_p95_ms": scalar("latency_ms.service.p95"),
        "service_p99_ms": scalar("latency_ms.service.p99"),
        "barrier_p50_ms": scalar("latency_ms.barrier_to_ack.p50"),
        "barrier_p95_ms": scalar("latency_ms.barrier_to_ack.p95"),
        "barrier_p99_ms": scalar("latency_ms.barrier_to_ack.p99"),
        "lock_wait_total_ms": scalar("lock_wait_ms.total_ms"),
        "lock_wait_p95_ms": scalar("lock_wait_ms.all.p95"),
        "lock_wait_p99_ms": scalar("lock_wait_ms.all.p99"),
        "lock_wait_gt_1ms_events": scalar("lock_wait_ms.gt_1ms"),
        "workers_cpu_s": scalar("cpu_memory.workers_cpu_s"),
        "workers_maxrss_kb": scalar("cpu_memory.workers_maxrss_kb"),
        "workers_sum_maxrss_kb": scalar("cpu_memory.workers_sum_maxrss_kb"),
        "duplicates": scalar("correctness.duplicates"),
        "redelivered": scalar("correctness.redelivered_attempt_gt_1"),
        "active_workers": scalar("fairness.active_workers"),
    }


def main() -> int:
    args = _parse_args()
    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    started_monotonic = time.monotonic()
    active_root = Path(args.active_root).resolve()
    shared_root = Path(args.shared_root).resolve()
    mailbox_src = Path(args.mailbox_src).resolve()
    out_path = Path(args.out)

    shared_fs = rt.fs_type(shared_root)
    active_fs = rt.fs_type(active_root)
    if shared_fs not in ("nfs", "nfs4"):
        print(
            f"ERROR: shared root {shared_root} is not NFS ({shared_fs})",
            file=sys.stderr,
        )
        return 1
    if active_fs != "ext4":
        print(
            f"ERROR: active root {active_root} is not ext4 ({active_fs})",
            file=sys.stderr,
        )
        return 1
    if not mailbox_src.joinpath("mansio_v1", "mailbox.py").is_file():
        print(f"ERROR: mailbox source missing under {mailbox_src}", file=sys.stderr)
        return 1
    if not active_root.is_dir():
        print(f"ERROR: active root missing: {active_root}", file=sys.stderr)
        return 1
    shared_sqlite = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite:
        print(
            f"ERROR: SQLite files under shared root before run: {shared_sqlite[:5]}",
            file=sys.stderr,
        )
        return 1

    common.configure_sources(cas_src=None, mailbox_src=mailbox_src)
    mailbox_mod = common.import_mailbox()
    host = rt.host_snapshot()
    work_root = Path(tempfile.mkdtemp(prefix="r4-work-", dir=active_root))
    os.chmod(work_root, 0o700)

    policy = {
        "checked": True,
        "sources": rt.POLICY_SOURCES,
        "lambda10_classification": (
            "CELS managed compute environment (LAMBDA) listed under managed compute "
            "for the 240 data center; CELS policy directs CPU-heavy jobs to compute "
            "nodes and prohibits them on home/login nodes"
        ),
        "site_owner_specific_approval": (
            "unconfirmed: no local permission/quota file or ticket found; "
            "user explicitly confirmed lambda10 for Mansio research within site "
            "policy and bounded resource safety"
        ),
        "decision": (
            "bounded fixed-work scaling ladder with 1-CPU affinity, nice 19, "
            "ulimits, per-cell timeout, total budget, and load/memory stop "
            "conditions; no sustained load/stress beyond the fixed ladder"
        ),
    }
    safety = {
        "cpu_affinity": host["cpu_affinity"],
        "nice": host["nice"],
        "max_load1": args.max_load1,
        "contention_stop_metric": "other_user_runnable_tasks",
        "max_other_user_runnable": args.max_load1,
        "min_avail_mb": args.min_avail_mb,
        "total_budget_s": args.total_budget_s,
        "cell_timeout_s": args.cell_timeout_s,
        "ready_timeout_s": args.ready_timeout_s,
        "max_total_rss_mb": args.max_total_rss_mb,
        "worker_rlimits": {
            "RLIMIT_AS_mib": 512,
            "RLIMIT_CPU_s": 20,
            "RLIMIT_NOFILE": 128,
            "RLIMIT_FSIZE_mib": 64,
        },
        "outer_runner_ulimits": {
            "cpu_s": 120,
            "virtual_memory_kib": 2097152,
            "open_files": 256,
            "file_size_kib": 65536,
        },
    }

    cells: list[dict] = []
    failures: list[dict] = []
    stopped: dict | None = None
    status = "running"
    trials_total = 0
    trials_ok = 0
    trials_failed = 0
    warmups_total = 0
    try:
        reason = rt.check_safety(
            max_load1=args.max_load1,
            min_avail_mb=args.min_avail_mb,
            total_budget_s=args.total_budget_s,
            started_monotonic=started_monotonic,
            where="preflight",
        )
        if reason:
            raise StopLadder(reason)
        for messages in args.messages:
            if status != "running":
                break
            for consumers in args.consumers:
                if status != "running":
                    break
                cell_name = f"m{messages}-c{consumers}"
                cell: dict = {
                    "messages": messages,
                    "consumers": consumers,
                    "warmups": [],
                    "trials": [],
                    "status": "running",
                }
                warmups: list[dict] = []
                trials: list[dict] = []
                try:
                    for warmup_index in range(args.warmups):
                        where = f"{cell_name} warmup {warmup_index + 1}/{args.warmups}"
                        reason = rt.check_safety(
                            max_load1=args.max_load1,
                            min_avail_mb=args.min_avail_mb,
                            total_budget_s=args.total_budget_s,
                            started_monotonic=started_monotonic,
                            where=where,
                        )
                        if reason:
                            raise StopLadder(reason)
                        t0 = time.perf_counter()
                        result = rt.execute_trial(
                            mailbox_mod=mailbox_mod,
                            mailbox_src=mailbox_src,
                            active_root=active_root,
                            work_root=work_root,
                            trial_name=f"{cell_name}-warmup{warmup_index + 1}",
                            queues={"alice": [f"m-{i:05d}" for i in range(messages)]},
                            workers=[
                                {
                                    "owner": f"w-{i}",
                                    "recipient": "alice",
                                    "max_acks": messages,
                                }
                                for i in range(consumers)
                            ],
                            work_ms=args.work_ms,
                            lease_ms=args.lease_ms,
                            busy_timeout_ms=args.busy_timeout_ms,
                            timeout_s=args.cell_timeout_s,
                            ready_timeout_s=args.ready_timeout_s,
                        )
                        summary = _trial_summary(result)
                        summary["parent_elapsed_ms"] = round(
                            (time.perf_counter() - t0) * 1000.0, 3
                        )
                        warmups.append(summary)
                        warmups_total += 1
                        if not result["ok"]:
                            failures.append(
                                {
                                    "cell": cell_name,
                                    "phase": f"warmup{warmup_index + 1}",
                                    "errors": result["errors"][:8],
                                }
                            )
                            raise TrialFailure(
                                f"{cell_name} warmup{warmup_index + 1} failed"
                            )
                        rss_limit_kb = args.max_total_rss_mb * 1024
                        if (
                            summary["cpu_memory"]["workers_sum_maxrss_kb"]
                            > rss_limit_kb
                        ):
                            raise StopLadder(
                                f"worker RSS sum "
                                f"{summary['cpu_memory']['workers_sum_maxrss_kb']} KiB > "
                                f"{args.max_total_rss_mb} MiB at {where}"
                            )
                    for repeat in range(args.repeats):
                        where = f"{cell_name} repeat {repeat + 1}/{args.repeats}"
                        reason = rt.check_safety(
                            max_load1=args.max_load1,
                            min_avail_mb=args.min_avail_mb,
                            total_budget_s=args.total_budget_s,
                            started_monotonic=started_monotonic,
                            where=where,
                        )
                        if reason:
                            raise StopLadder(reason)
                        t0 = time.perf_counter()
                        result = rt.execute_trial(
                            mailbox_mod=mailbox_mod,
                            mailbox_src=mailbox_src,
                            active_root=active_root,
                            work_root=work_root,
                            trial_name=f"{cell_name}-r{repeat + 1}",
                            queues={"alice": [f"m-{i:05d}" for i in range(messages)]},
                            workers=[
                                {
                                    "owner": f"w-{i}",
                                    "recipient": "alice",
                                    "max_acks": messages,
                                }
                                for i in range(consumers)
                            ],
                            work_ms=args.work_ms,
                            lease_ms=args.lease_ms,
                            busy_timeout_ms=args.busy_timeout_ms,
                            timeout_s=args.cell_timeout_s,
                            ready_timeout_s=args.ready_timeout_s,
                        )
                        summary = _trial_summary(result)
                        summary["parent_elapsed_ms"] = round(
                            (time.perf_counter() - t0) * 1000.0, 3
                        )
                        trials.append(summary)
                        trials_total += 1
                        if result["ok"]:
                            trials_ok += 1
                        else:
                            trials_failed += 1
                            failures.append(
                                {
                                    "cell": cell_name,
                                    "phase": f"repeat{repeat + 1}",
                                    "errors": result["errors"][:8],
                                }
                            )
                            raise TrialFailure(f"{cell_name} repeat{repeat + 1} failed")
                        rss_limit_kb = args.max_total_rss_mb * 1024
                        if (
                            summary["cpu_memory"]["workers_sum_maxrss_kb"]
                            > rss_limit_kb
                        ):
                            raise StopLadder(
                                f"worker RSS sum "
                                f"{summary['cpu_memory']['workers_sum_maxrss_kb']} KiB > "
                                f"{args.max_total_rss_mb} MiB at {where}"
                            )
                        print(
                            f"TRIAL {cell_name} r{repeat + 1}: "
                            f"wall={summary['wall_ms']}ms "
                            f"tput={summary['throughput_msg_s']}/s "
                            f"gini={summary['fairness']['gini_acked']} "
                            f"p95={summary['latency_ms']['queue']['p95']}ms "
                            f"lock={summary['lock_wait_ms']['total_ms']}ms "
                            f"dup={summary['correctness']['duplicates']} "
                            f"redel={summary['correctness']['redelivered_attempt_gt_1']}",
                            flush=True,
                        )
                    cell["warmups"] = warmups
                    cell["trials"] = trials
                    cell["aggregate"] = _aggregate_cell(trials)
                    cell["status"] = "complete"
                    cells.append(cell)
                except StopLadder as exc:
                    cell["warmups"] = warmups
                    cell["trials"] = trials
                    if trials:
                        cell["aggregate"] = _aggregate_cell(trials)
                    cell["status"] = "stopped"
                    cell["stop_reason"] = str(exc)
                    cells.append(cell)
                    stopped = {
                        "reason": str(exc),
                        "at_cell": cell_name,
                        "elapsed_s": round(time.monotonic() - started_monotonic, 3),
                    }
                    status = "stopped"
                    print(f"STOP {exc}", flush=True)
                    break
                except TrialFailure as exc:
                    cell["warmups"] = warmups
                    cell["trials"] = trials
                    if trials:
                        cell["aggregate"] = _aggregate_cell(trials)
                    cell["status"] = "failed"
                    cells.append(cell)
                    status = "failed"
                    print(f"FAIL {exc}", flush=True)
                    break

        if status == "running":
            status = "complete"
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    shared_sqlite_after = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite_after:
        failures.append(
            {
                "cell": "post_run",
                "phase": "shared_root_check",
                "errors": [
                    {
                        "stage": "post_run",
                        "type": "SharedSqlite",
                        "message": str(shared_sqlite_after[:10]),
                    }
                ],
            }
        )
        status = "failed"

    result_payload = {
        "experiment": "r4_scaling_ladder",
        "label": args.label,
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "status": status,
        "stopped": stopped,
        "failures": failures,
        "passed_cells": sum(1 for cell in cells if cell["status"] == "complete"),
        "failed_cells": sum(1 for cell in cells if cell["status"] == "failed"),
        "stopped_cells": sum(1 for cell in cells if cell["status"] == "stopped"),
        "cells_requested": len(args.messages) * len(args.consumers),
        "cells_completed": sum(1 for cell in cells if cell["status"] == "complete"),
        "trials_total": trials_total,
        "trials_ok": trials_ok,
        "trials_failed": trials_failed,
        "warmups_total": warmups_total,
        "parameters": {
            "messages_ladder": args.messages,
            "consumers_ladder": args.consumers,
            "repeats": args.repeats,
            "warmups": args.warmups,
            "work_ms": args.work_ms,
            "lease_ms": args.lease_ms,
            "busy_timeout_ms": args.busy_timeout_ms,
            "cell_timeout_s": args.cell_timeout_s,
            "ready_timeout_s": args.ready_timeout_s,
            "total_budget_s": args.total_budget_s,
        },
        "policy": policy,
        "safety": safety,
        "host_snapshot": host,
        "source_commits": common.source_commits(
            mailbox_src=mailbox_src, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [
                __file__,
                Path(__file__).parent / "common.py",
                Path(__file__).parent / "scaling_runtime.py",
                Path(__file__).parent / "scaling_worker.py",
            ]
        ),
        "paths": {
            "active_root": str(active_root),
            "shared_root": str(shared_root),
            "shared_fs": shared_fs,
            "active_fs": active_fs,
            "mailbox_src": str(mailbox_src),
        },
        "shared_sqlite_artifacts_after": shared_sqlite_after,
        "cells": cells,
    }
    _write_json(out_path, result_payload)
    print(
        f"RESULT r4 status={status} cells={result_payload['passed_cells']}/"
        f"{result_payload['cells_requested']} trials={trials_ok}/{trials_total}",
        flush=True,
    )
    if status == "complete":
        return 0
    if status == "stopped":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
