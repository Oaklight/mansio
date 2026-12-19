#!/usr/bin/env python3
"""Bounded mailbox worker for the R4/R5 scaling ladder.

The worker drains one recipient queue through the public ``Mailbox`` API and
returns per-message timing, per-transaction lock-wait timing, and process
resource usage. Test-only instrumentation wraps ``Mailbox._tx`` in this
process so ``BEGIN IMMEDIATE`` acquisition time (including SQLite busy waits)
is measured without changing production code.

Every loop is bounded by ``--max-acks``: a non-negative value stops after that
many acks, and a worker with ``--max-acks 0`` performs no claims.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import resource
import sys
import time
import traceback
from contextlib import contextmanager
from pathlib import Path


def _load_mailbox(src: str):
    module_path = Path(src).resolve() / "mansio_v1" / "mailbox.py"
    spec = importlib.util.spec_from_file_location(
        "mansio_v1_mailbox_scaling_worker", module_path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_json(path: str, payload: dict) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _set_limit(kind: str, soft: int, hard: int | None = None) -> list[int] | None:
    if soft <= 0:
        current = resource.getrlimit(getattr(resource, kind))
        return [current[0], current[1]]
    if hard is None:
        hard = soft
    try:
        resource.setrlimit(getattr(resource, kind), (soft, hard))
    except (ValueError, OSError):
        pass
    current = resource.getrlimit(getattr(resource, kind))
    return [current[0], current[1]]


def _apply_limits(args: argparse.Namespace) -> dict[str, list[int] | None]:
    return {
        "RLIMIT_AS": _set_limit(
            "RLIMIT_AS",
            args.rlimit_as_mib * 1024 * 1024 if args.rlimit_as_mib > 0 else 0,
        ),
        "RLIMIT_CPU": _set_limit("RLIMIT_CPU", args.rlimit_cpu_s, args.rlimit_cpu_s + 5)
        if args.rlimit_cpu_s > 0
        else _set_limit("RLIMIT_CPU", 0),
        "RLIMIT_NOFILE": _set_limit("RLIMIT_NOFILE", args.rlimit_nofile)
        if args.rlimit_nofile > 0
        else _set_limit("RLIMIT_NOFILE", 0),
        "RLIMIT_FSIZE": _set_limit(
            "RLIMIT_FSIZE",
            args.rlimit_fsize_mib * 1024 * 1024 if args.rlimit_fsize_mib > 0 else 0,
        ),
    }


def _install_tx_timing(mailbox_mod, state: dict, tx_events: list[dict]) -> None:
    @contextmanager
    def timed_tx(self):
        conn = self._conn
        op = state["op"]
        begin = getattr(self, "_begin_immediate", None)
        t0 = time.perf_counter_ns()
        if begin is not None:
            begin(conn)
        else:
            conn.execute("BEGIN IMMEDIATE")
        t1 = time.perf_counter_ns()
        try:
            yield conn
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            t3 = time.perf_counter_ns()
            tx_events.append(
                {
                    "op": op,
                    "lock_wait_ns": t1 - t0,
                    "body_ns": 0,
                    "commit_ns": 0,
                    "failed": True,
                }
            )
            raise
        else:
            t2 = time.perf_counter_ns()
            conn.execute("COMMIT")
            t3 = time.perf_counter_ns()
            tx_events.append(
                {
                    "op": op,
                    "lock_wait_ns": t1 - t0,
                    "body_ns": t2 - t1,
                    "commit_ns": t3 - t2,
                    "failed": False,
                }
            )

    mailbox_mod.Mailbox._tx = timed_tx  # type: ignore[method-assign]


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--recipient", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--max-acks", type=int, required=True)
    parser.add_argument("--lease-ms", type=int, default=30_000)
    parser.add_argument("--busy-timeout-ms", type=int, default=10_000)
    parser.add_argument("--work-ms", type=float, default=0.0)
    parser.add_argument("--ready-file", required=True)
    parser.add_argument("--start-file", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--worker-index", type=int, default=0)
    parser.add_argument("--ready-timeout-s", type=float, default=30.0)
    parser.add_argument("--rlimit-as-mib", type=int, default=512)
    parser.add_argument("--rlimit-cpu-s", type=int, default=20)
    parser.add_argument("--rlimit-nofile", type=int, default=128)
    parser.add_argument("--rlimit-fsize-mib", type=int, default=16)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    rlimits = _apply_limits(args)
    mailbox_mod = _load_mailbox(args.src)
    state: dict[str, str] = {"op": "init"}
    tx_events: list[dict] = []
    _install_tx_timing(mailbox_mod, state, tx_events)

    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ready_wall_ns = time.time_ns()
    _write_json(args.ready_file, {"ready": True, "pid": os.getpid()})

    deadline = time.monotonic() + args.ready_timeout_s
    while not os.path.exists(args.start_file):
        if time.monotonic() >= deadline:
            _write_json(
                args.out,
                {
                    "worker_index": args.worker_index,
                    "owner": args.owner,
                    "recipient": args.recipient,
                    "error": "start_file_timeout",
                    "rlimits": rlimits,
                },
            )
            return 1
        time.sleep(0.001)
    barrier_release_wall_ns = time.time_ns()

    events: list[dict] = []
    acked_ids: list[str] = []
    errors: list[dict] = []
    claim_attempts = 0
    claims = 0
    empty_polls = 0
    finished_wall_ns = barrier_release_wall_ns
    box = None
    try:
        box = mailbox_mod.Mailbox(args.db, busy_timeout_ms=args.busy_timeout_ms)
        while args.max_acks < 0 or len(acked_ids) < args.max_acks:
            state["op"] = "claim"
            claim_start_ns = time.time_ns()
            claim_start_perf = time.perf_counter_ns()
            claim_attempts += 1
            try:
                claim = box.claim(args.recipient, args.owner, lease_ms=args.lease_ms)
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "stage": "claim",
                        "type": type(exc).__name__,
                        "message": str(exc)[:300],
                    }
                )
                break
            claim_end_perf = time.perf_counter_ns()
            claim_end_ns = time.time_ns()
            if claim is None:
                empty_polls += 1
                if args.max_acks >= 0:
                    break
                continue
            claims += 1
            if args.work_ms > 0:
                time.sleep(args.work_ms / 1000.0)
            state["op"] = "ack"
            ack_start_ns = time.time_ns()
            ack_start_perf = time.perf_counter_ns()
            try:
                ack_msg = box.ack(claim, result=f"worker-{args.worker_index}")
            except Exception as exc:  # noqa: BLE001
                errors.append(
                    {
                        "stage": "ack",
                        "type": type(exc).__name__,
                        "message": str(exc)[:300],
                        "message_id": claim.message_id,
                        "traceback": traceback.format_exc()[-1200:],
                    }
                )
                events.append(
                    {
                        "message_id": claim.message_id,
                        "attempt": claim.attempt,
                        "fence": claim.fence,
                        "revision": claim.revision,
                        "claim_start_wall_ns": claim_start_ns,
                        "claim_end_wall_ns": claim_end_ns,
                        "ack_start_wall_ns": ack_start_ns,
                        "ack_end_wall_ns": None,
                        "claim_call_ns": claim_end_perf - claim_start_perf,
                        "ack_call_ns": None,
                        "claimed_at_ms": claim.claimed_at_ms,
                        "lease_until_ms": claim.lease_until_ms,
                        "ack_status": None,
                    }
                )
                break
            ack_end_perf = time.perf_counter_ns()
            ack_end_ns = time.time_ns()
            acked_ids.append(claim.message_id)
            events.append(
                {
                    "message_id": claim.message_id,
                    "attempt": claim.attempt,
                    "fence": claim.fence,
                    "revision": claim.revision,
                    "claim_start_wall_ns": claim_start_ns,
                    "claim_end_wall_ns": claim_end_ns,
                    "ack_start_wall_ns": ack_start_ns,
                    "ack_end_wall_ns": ack_end_ns,
                    "claim_call_ns": claim_end_perf - claim_start_perf,
                    "ack_call_ns": ack_end_perf - ack_start_perf,
                    "claimed_at_ms": claim.claimed_at_ms,
                    "lease_until_ms": claim.lease_until_ms,
                    "ack_status": ack_msg.status,
                }
            )
        finished_wall_ns = time.time_ns()
    except Exception as exc:  # noqa: BLE001
        errors.append(
            {
                "stage": "open",
                "type": type(exc).__name__,
                "message": str(exc)[:300],
                "traceback": traceback.format_exc()[-1200:],
            }
        )
    finally:
        if box is not None:
            try:
                box.close()
            except Exception:  # noqa: BLE001
                pass
        if finished_wall_ns == barrier_release_wall_ns:
            finished_wall_ns = time.time_ns()

    usage = resource.getrusage(resource.RUSAGE_SELF)
    cpu_s = usage.ru_utime + usage.ru_stime
    payload = {
        "worker_index": args.worker_index,
        "owner": args.owner,
        "recipient": args.recipient,
        "max_acks": args.max_acks,
        "acked": len(acked_ids),
        "acked_ids": acked_ids,
        "claim_attempts": claim_attempts,
        "claims": claims,
        "empty_polls": empty_polls,
        "errors": errors,
        "events": events,
        "tx": tx_events,
        "rusage": {
            "user_s": round(usage.ru_utime, 6),
            "system_s": round(usage.ru_stime, 6),
            "cpu_s": round(cpu_s, 6),
            "maxrss_kb": usage.ru_maxrss,
        },
        "rlimits": rlimits,
        "ready_wall_ns": ready_wall_ns,
        "barrier_release_wall_ns": barrier_release_wall_ns,
        "finished_wall_ns": finished_wall_ns,
        "started_at": started_at,
        "ended_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _write_json(args.out, payload)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
