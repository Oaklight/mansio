"""Reproducible bounded multi-process experiment for the swarm adapter.

Two modes share the same mailbox/CAS/event schema:

* ``static``: the controller publishes the complete fixed task plan up front;
  no worker decomposes work.
* ``self-organizing``: the controller publishes one objective task; the worker
  handling it emits leaf subtasks plus a dependency-gated synthesis subtask.

Agent workers are real OS subprocesses (one Python process per agent), not
threads.  The experiment writes raw ``events.jsonl``, mailbox/CAS state, worker
logs, and a canonical ``summary.json``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .adapter import collect_reports, publish_task
from .protocol import EVENT_FIELDS, read_events

try:
    from mansio_v1.mailbox import Mailbox
except ModuleNotFoundError:  # pragma: no cover
    _SRC = Path(__file__).resolve().parents[2] / "src"
    sys.path.insert(0, str(_SRC))
    from mansio_v1.mailbox import Mailbox

_REPO_ROOT = Path(__file__).resolve().parents[2]
_COLLECTOR = "collector"
_STATIC_PLAN = (
    ("leaf-0", "agent-2", "Complete leaf 0", (), {"work": 10}),
    ("leaf-1", "agent-3", "Complete leaf 1", (), {"work": 20}),
    ("synth-0", "agent-1", "Synthesize leaves", ("leaf-0", "leaf-1"), {"synthesize": True}),
)
_SELF_ROOT = (
    "root-0",
    "agent-1",
    "Decompose the bounded objective",
    (),
    {"decompose": True, "work": 10, "max_depth": 1, "fanout": 2},
)
_SELF_EXPECTED = ("root-0", "root-0.leaf0", "root-0.leaf1", "root-0.synth")


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    parts = [str(_REPO_ROOT), str(_REPO_ROOT / "src")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _publish(
    mailbox: Mailbox,
    events_path: Path,
    mode: str,
    *,
    task_id: str,
    recipient: str,
    objective: str,
    dependencies: tuple[str, ...],
    payload: dict[str, Any],
) -> None:
    publish_task(
        mailbox,
        task_id=task_id,
        recipient=recipient,
        objective=objective,
        dependencies=dependencies,
        payload=payload,
        mode=mode,
        events_path=events_path,
    )


def run_mode(
    outdir: str | os.PathLike[str],
    mode: str,
    *,
    agents: int = 3,
    timeout: float = 60.0,
    lease_ms: int = 10_000,
) -> dict[str, Any]:
    if mode not in ("static", "self-organizing"):
        raise ValueError("mode must be 'static' or 'self-organizing'")
    if agents != 3:
        raise ValueError(
            "bounded experiment requires exactly 3 agent processes "
            f"(fixed static/self-organizing plan uses agent-1..3), got {agents}"
        )
    base = Path(outdir)
    base.mkdir(parents=True, exist_ok=True)
    run_dir = base / mode
    if run_dir.exists():
        raise FileExistsError(f"run directory already exists: {run_dir}")
    run_dir.mkdir(parents=True)
    db_path = run_dir / "mansio.db"
    cas_dir = run_dir / "cas"
    events_path = run_dir / "events.jsonl"
    stop_file = run_dir / "stop"
    agent_ids = [f"agent-{index + 1}" for index in range(agents)]
    handler = "static" if mode == "static" else "self-organizing"
    if mode == "static":
        plan = [
            {
                "task_id": task_id,
                "recipient": recipient,
                "objective": objective,
                "dependencies": dependencies,
                "payload": payload,
            }
            for task_id, recipient, objective, dependencies, payload in _STATIC_PLAN
        ]
        expected_task_ids = sorted(item["task_id"] for item in plan)
    else:
        task_id, recipient, objective, dependencies, payload = _SELF_ROOT
        plan = [
            {
                "task_id": task_id,
                "recipient": recipient,
                "objective": objective,
                "dependencies": dependencies,
                "payload": payload,
            }
        ]
        expected_task_ids = sorted(_SELF_EXPECTED)

    with Mailbox(db_path) as mailbox:
        for item in plan:
            _publish(
                mailbox,
                events_path,
                mode,
                task_id=item["task_id"],
                recipient=item["recipient"],
                objective=item["objective"],
                dependencies=item["dependencies"],
                payload=item["payload"],
            )

    env = _worker_env()
    processes: list[tuple[str, subprocess.Popen[bytes], Any, Path]] = []
    worker_logs: dict[str, Any] = {}
    for agent_id in agent_ids:
        log_path = run_dir / f"{agent_id}.log"
        log_handle = open(log_path, "wb")
        worker_logs[agent_id] = log_handle
        cmd = [
            sys.executable,
            "-m",
            "research.background_swarm.cli",
            "run-agent",
            "--agent-id",
            agent_id,
            "--db",
            str(db_path),
            "--cas-root",
            str(cas_dir),
            "--collector",
            _COLLECTOR,
            "--peers",
            ",".join(agent_ids),
            "--events",
            str(events_path),
            "--mode",
            mode,
            "--handler",
            handler,
            "--lease-ms",
            str(lease_ms),
            "--poll-interval",
            "0.02",
            "--stop-file",
            str(stop_file),
            "--deadline-seconds",
            str(timeout + 10.0),
        ]
        process = subprocess.Popen(
            cmd,
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
        processes.append((agent_id, process, log_handle, log_path))

    quiescent = False
    failure: str | None = None
    with Mailbox(db_path) as monitor:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            messages = monitor.list_messages()
            active = [
                message
                for message in messages
                if message.recipient != _COLLECTOR
                and message.status in ("pending", "claimed")
            ]
            reports = [
                message
                for message in messages
                if message.recipient == _COLLECTOR
            ]
            if not active and reports:
                quiescent = True
                break
            failed = [
                agent_id
                for agent_id, process, _, _ in processes
                if process.poll() not in (None, 0)
            ]
            if failed:
                failure = "worker exited with error: " + ",".join(failed)
                break
            if all(process.poll() is not None for _, process, _, _ in processes):
                failure = "all workers exited before quiescence"
                break
            time.sleep(0.05)
        else:
            failure = "bounded experiment timed out waiting for quiescence"

    stop_file.write_text("stop\n", encoding="utf-8")
    process_rows: list[dict[str, Any]] = []
    for agent_id, process, log_handle, log_path in processes:
        try:
            returncode = process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                returncode = process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                process.kill()
                returncode = process.wait(timeout=2.0)
        finally:
            log_handle.close()
        process_rows.append(
            {
                "agent_id": agent_id,
                "pid": process.pid,
                "returncode": returncode,
                "log": str(log_path),
            }
        )

    collection = collect_reports(
        db_path, cas_dir, collector_id=_COLLECTOR, caller=_COLLECTOR
    )
    events = read_events(events_path)
    missing_fields: list[int] = []
    for index, event in enumerate(events):
        if any(field not in event for field in EVENT_FIELDS):
            missing_fields.append(index)
    controller_enqueues = sorted(
        {
            str(event.get("task_id"))
            for event in events
            if event.get("op") == "enqueue"
            and event.get("agent_id") == "controller"
            and event.get("kind") == "task"
            and event.get("task_id")
        }
    )
    decompose_events = [
        event for event in events if event.get("op") == "task_decompose"
    ]
    agent_created_tasks = sorted(
        {
            str(subtask["task_id"])
            for event in decompose_events
            for subtask in event.get("subtasks", [])
            if isinstance(subtask, dict) and subtask.get("task_id")
        }
    )
    agent_pids: dict[str, set[int]] = {agent_id: set() for agent_id in agent_ids}
    for event in events:
        agent_id = event.get("agent_id")
        if (
            agent_id in agent_pids
            and event.get("op") in ("claim", "ack", "task_decompose", "model_call")
            and isinstance(event.get("pid"), int)
        ):
            agent_pids[agent_id].add(event["pid"])
    distinct_worker_pids = sorted(
        {pid for pids in agent_pids.values() for pid in pids}
    )
    error_events = [event for event in events if event.get("op") == "error"]
    stale_events = [event for event in events if event.get("op") == "stale_fence"]
    report_task_ids = sorted(
        str(report["task_id"]) for report in collection["reports"]
    )

    provenance_ok = True
    if mode == "static":
        provenance_ok = (
            controller_enqueues == expected_task_ids
            and not decompose_events
            and not agent_created_tasks
        )
    else:
        provenance_ok = (
            controller_enqueues == [_SELF_ROOT[0]]
            and bool(decompose_events)
            and agent_created_tasks == sorted(set(_SELF_EXPECTED) - {_SELF_ROOT[0]})
        )
    pids_ok = len(distinct_worker_pids) == len(agent_ids) and all(
        len(pids) >= 1 for pids in agent_pids.values()
    )
    ok = bool(
        quiescent
        and failure is None
        and collection["ok"]
        and report_task_ids == expected_task_ids
        and provenance_ok
        and pids_ok
        and not missing_fields
        and not error_events
        and not stale_events
        and all(row["returncode"] == 0 for row in process_rows)
    )
    summary = {
        "ok": ok,
        "mode": mode,
        "host": socket.gethostname(),
        "run_dir": str(run_dir),
        "events_path": str(events_path),
        "events_sha256": _sha256_file(events_path),
        "event_count": len(events),
        "agents": agent_ids,
        "expected_task_ids": expected_task_ids,
        "report_count": collection["report_count"],
        "report_task_ids": report_task_ids,
        "controller_enqueued_task_ids": controller_enqueues,
        "agent_created_task_ids": agent_created_tasks,
        "task_decompose_count": len(decompose_events),
        "agent_pids": {key: sorted(value) for key, value in agent_pids.items()},
        "distinct_worker_pids": distinct_worker_pids,
        "worker_processes": process_rows,
        "quiescent": quiescent,
        "failure": failure,
        "provenance_ok": provenance_ok,
        "pids_ok": pids_ok,
        "missing_event_fields": missing_fields,
        "error_event_count": len(error_events),
        "stale_fence_event_count": len(stale_events),
        "collection": collection,
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def run_bounded_experiment(
    outdir: str | os.PathLike[str],
    *,
    mode: str = "both",
    agents: int = 3,
    timeout: float = 60.0,
    lease_ms: int = 10_000,
) -> dict[str, dict[str, Any]]:
    modes = ["static", "self-organizing"] if mode == "both" else [mode]
    results: dict[str, dict[str, Any]] = {}
    for selected in modes:
        results[selected] = run_mode(
            outdir,
            selected,
            agents=agents,
            timeout=timeout,
            lease_ms=lease_ms,
        )
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--mode", choices=["static", "self-organizing", "both"], default="both")
    parser.add_argument("--agents", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--lease-ms", type=int, default=10_000)
    args = parser.parse_args(argv)
    result = run_bounded_experiment(
        args.outdir,
        mode=args.mode,
        agents=args.agents,
        timeout=args.timeout,
        lease_ms=args.lease_ms,
    )
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0 if all(summary["ok"] for summary in result.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
