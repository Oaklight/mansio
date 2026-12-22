"""Bounded live model-worker SIGKILL/reclaim experiment.

Predeclared sequence: one shared-board literature task is published; a real
``claude -p`` worker claims it and starts an in-flight model call; the harness
kills that worker process group with SIGKILL before ACK; after the claim lease
expires, two fresh OS worker processes poll the same Mansio board, one
reclaims the expired claim (attempt 2, higher fence), runs the real model call,
publishes a LocalCas artifact, and ACKs while the other remains idle.  The
killed in-flight call's usage/cost is unknown and recorded as unknown, not zero.
All raw events, model calls, logs, and artifacts are saved under a 0700/0600
run directory.  Single-host bounded feasibility evidence only.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .adapter import collect_reports, publish_task
from .model_experiment import (
    _git_source,
    _restrict_permissions,
    _sha256_file,
    _worker_env,
)
from .protocol import EVENT_FIELDS, read_events

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_TASK = Path(__file__).resolve().parent / "MODEL_RECOVERY_TASK.md"
_TASK_ID = "recovery-live"
_BOARD = "board"
_COLLECTOR = "collector"


def _proc_tree(root_pid: int) -> list[dict[str, Any]]:
    """Return descendants of root_pid with pid/ppid/comm/cmdline."""
    table: dict[int, tuple[int, str, str]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat = (entry / "stat").read_text(encoding="utf-8", errors="replace")
            # comm can contain spaces/parentheses; split after last ')'
            close = stat.rfind(")")
            ppid = int(stat[close + 2 :].split()[1])
            comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            cmdline = (
                (entry / "cmdline")
                .read_bytes()
                .replace(b"\x00", b" ")
                .decode("utf-8", errors="replace")
                .strip()
            )
        except (OSError, ValueError, IndexError):
            continue
        table[pid] = (ppid, comm, cmdline)
    descendants: list[dict[str, Any]] = []
    frontier = {root_pid}
    seen = {root_pid}
    while frontier:
        next_frontier: set[int] = set()
        for pid, (ppid, comm, cmdline) in table.items():
            if ppid in frontier and pid not in seen:
                seen.add(pid)
                next_frontier.add(pid)
                descendants.append(
                    {"pid": pid, "ppid": ppid, "comm": comm, "cmdline": cmdline}
                )
        frontier = next_frontier
    return descendants


def _worker_cmd(
    *,
    agent_id: str,
    db_path: Path,
    cas_dir: Path,
    events_path: Path,
    calls_dir: Path,
    stop_file: Path,
    lease_ms: int,
    model: str,
    claude_bin: str,
    model_max_turns: int,
    max_budget_usd: float,
    call_timeout_s: float,
    parse_retries: int,
    deadline_s: float,
) -> list[str]:
    return [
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
        "agent-1,agent-2,agent-3",
        "--board-id",
        _BOARD,
        "--events",
        str(events_path),
        "--mode",
        "self-organizing",
        "--handler",
        "model",
        "--claude-bin",
        claude_bin,
        "--model",
        model,
        "--calls-dir",
        str(calls_dir),
        "--model-max-turns",
        str(model_max_turns),
        "--max-budget-usd",
        str(max_budget_usd),
        "--call-timeout-s",
        str(call_timeout_s),
        "--parse-retries",
        str(parse_retries),
        "--lease-ms",
        str(lease_ms),
        "--poll-interval",
        "0.1",
        "--max-turns",
        "1",
        "--max-errors",
        "5",
        "--stop-file",
        str(stop_file),
        "--deadline-seconds",
        str(deadline_s),
    ]


def run_model_recovery_experiment(
    outdir: str | os.PathLike[str],
    *,
    task_file: str | os.PathLike[str] = _DEFAULT_TASK,
    lease_ms: int = 180_000,
    timeout: float = 600.0,
    model: str = "sonnet",
    claude_bin: str = "claude",
    model_max_turns: int = 8,
    max_budget_usd: float = 0.8,
    call_timeout_s: float = 180.0,
    parse_retries: int = 2,
    seed: int = 0,
) -> dict[str, Any]:
    from mansio_v1.mailbox import Mailbox

    out_path = Path(outdir).resolve()
    if out_path.exists():
        raise FileExistsError(f"output directory already exists: {out_path}")
    out_path.mkdir(parents=True, mode=0o700)
    run_dir = out_path / "run"
    run_dir.mkdir(mode=0o700)
    db_path = run_dir / "mansio.db"
    cas_dir = run_dir / "cas"
    events_path = run_dir / "events.jsonl"
    calls_dir = run_dir / "calls"
    calls_dir.mkdir(mode=0o700)
    stop_file = run_dir / "stop"
    task_text = Path(task_file).read_text(encoding="utf-8").strip()
    if len(task_text) < 100:
        raise ValueError("recovery task text is too short")
    (run_dir / "task.txt").write_text(task_text + "\n", encoding="utf-8")
    source_at_start = _git_source()
    config = {
        "mode": "model-recovery",
        "task_id": _TASK_ID,
        "task_file": str(task_file),
        "task_sha256": _sha256_file(Path(task_file)),
        "lease_ms": lease_ms,
        "timeout_s": timeout,
        "requested_model": model,
        "claude_bin": claude_bin,
        "model_max_turns": model_max_turns,
        "max_budget_usd": max_budget_usd,
        "call_timeout_s": call_timeout_s,
        "parse_retries": parse_retries,
        "seed": seed,
        "seed_note": (
            "Recorded for harness bookkeeping only; model sampling and timing "
            "are nondeterministic, so no deterministic replay claim is made."
        ),
        "source_at_start": source_at_start,
        "labels": {
            "task_publication": "scripted by controller harness",
            "claim": "real worker process claims from shared Mansio board",
            "killed_call": "harness sends SIGKILL to worker process group during in-flight real claude -p call",
            "reclaim": "after lease expiry fresh OS workers poll board; one reclaims attempt 2",
            "post_reclaim_model": "real claude -p call by reclaiming worker",
            "unknown_cost": "killed in-flight call usage/cost unknown, never zero",
        },
    }
    (out_path / "run_config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    with Mailbox(db_path) as mailbox:
        publish_task(
            mailbox,
            task_id=_TASK_ID,
            recipient=_BOARD,
            objective=task_text,
            payload={"task_kind": "literature", "root_objective": task_text},
            mode="self-organizing",
            events_path=events_path,
        )
    env = _worker_env()
    # First worker process group.
    log1_path = run_dir / "agent-1.log"
    log1 = open(log1_path, "wb")
    cmd1 = _worker_cmd(
        agent_id="agent-1",
        db_path=db_path,
        cas_dir=cas_dir,
        events_path=events_path,
        calls_dir=calls_dir,
        stop_file=stop_file,
        lease_ms=lease_ms,
        model=model,
        claude_bin=claude_bin,
        model_max_turns=model_max_turns,
        max_budget_usd=max_budget_usd,
        call_timeout_s=call_timeout_s,
        parse_retries=parse_retries,
        deadline_s=timeout,
    )
    proc1 = subprocess.Popen(
        cmd1,
        cwd=str(_REPO_ROOT),
        env=env,
        stdout=log1,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    claim1: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and claim1 is None:
        if events_path.is_file():
            for event in read_events(events_path):
                if (
                    event.get("op") == "claim"
                    and event.get("task_id") == _TASK_ID
                    and event.get("pid") == proc1.pid
                ):
                    claim1 = event
                    break
        if proc1.poll() is not None and claim1 is None:
            raise RuntimeError("first worker exited before claiming task")
        time.sleep(0.02)
    if claim1 is None:
        os.killpg(proc1.pid, signal.SIGKILL)
        raise RuntimeError("first worker did not claim task")
    # Wait until the worker has spawned its real model call subprocess.
    in_flight: list[dict[str, Any]] = []
    model_probe_deadline = time.monotonic() + 20.0
    while time.monotonic() < model_probe_deadline:
        tree = _proc_tree(proc1.pid)
        in_flight = [
            item
            for item in tree
            if item.get("comm") not in ("bash", "sh")
            and (
                str(item.get("cmdline") or "").find(Path(claude_bin).name) >= 0
                or "claude" in str(item.get("comm") or "")
                or "python" in str(item.get("comm") or "")
            )
        ]
        if in_flight:
            break
        if proc1.poll() is not None:
            break
        time.sleep(0.02)
    killed_during_inflight = bool(in_flight)
    try:
        os.killpg(proc1.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        proc1.wait(timeout=5.0)
    except subprocess.TimeoutExpired:
        pass
    log1.close()
    first_returncode = proc1.returncode
    # Wait for the claim lease to expire using the recorded lease timestamp.
    lease_until_ms = int(claim1.get("lease_until_ms") or 0)
    wait_s = max(0.0, (lease_until_ms - int(time.time() * 1000)) / 1000.0 + 1.5)
    time.sleep(wait_s)
    # Two fresh OS workers compete to reclaim the expired claim.
    procs: list[tuple[str, subprocess.Popen[bytes], Any, Path]] = []
    for agent_id in ("agent-2", "agent-3"):
        log_path = run_dir / f"{agent_id}.log"
        log_handle = open(log_path, "wb")
        cmd = _worker_cmd(
            agent_id=agent_id,
            db_path=db_path,
            cas_dir=cas_dir,
            events_path=events_path,
            calls_dir=calls_dir,
            stop_file=stop_file,
            lease_ms=lease_ms,
            model=model,
            claude_bin=claude_bin,
            model_max_turns=model_max_turns,
            max_budget_usd=max_budget_usd,
            call_timeout_s=call_timeout_s,
            parse_retries=parse_retries,
            deadline_s=timeout,
        )
        process = subprocess.Popen(
            cmd,
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        procs.append((agent_id, process, log_handle, log_path))
    ack_seen = False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if events_path.is_file():
            events_now = read_events(events_path)
            if any(
                event.get("op") == "ack" and event.get("task_id") == _TASK_ID
                for event in events_now
            ):
                ack_seen = True
                break
        if all(process.poll() is not None for _, process, _, _ in procs):
            break
        time.sleep(0.25)
    stop_file.write_text("stop\n", encoding="utf-8")
    process_rows: list[dict[str, Any]] = []
    for agent_id, process, log_handle, _log_path in procs:
        try:
            returncode = process.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            returncode = process.wait(timeout=5.0)
        finally:
            log_handle.close()
        process_rows.append(
            {"agent_id": agent_id, "pid": process.pid, "returncode": returncode}
        )
    events = read_events(events_path)
    collection = collect_reports(db_path, cas_dir, collector_id=_COLLECTOR, caller=_COLLECTOR)
    artifacts_dir = out_path / "artifacts"
    artifacts_dir.mkdir(mode=0o700)
    artifact_exports: dict[str, Any] = {}
    for report in collection.get("reports", []):
        content = report.get("artifact_content")
        if not isinstance(content, str):
            continue
        task_id = str(report.get("task_id") or "unknown")
        suffix = ".md" if content.lstrip().startswith("#") else ".json"
        artifact_file = artifacts_dir / f"{task_id}{suffix}"
        artifact_file.write_text(content, encoding="utf-8")
        artifact_exports[task_id] = {
            "file": str(artifact_file.relative_to(out_path)),
            "sha256": _sha256_file(artifact_file),
            "digest": report.get("artifact_digest"),
            "characters": len(content),
        }
    raw_calls: list[dict[str, Any]] = []
    for path in sorted(calls_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            payload = {}
        raw_calls.append(
            {
                "file": str(path.relative_to(out_path)),
                "sha256": _sha256_file(path),
                "agent_id": payload.get("agent_id"),
                "task_id": payload.get("task_id"),
                "attempt": payload.get("attempt"),
                "returncode": payload.get("returncode"),
                "wall_ms": payload.get("wall_ms"),
                "num_turns": payload.get("num_turns"),
                "tokens_total": payload.get("tokens_total"),
                "cost_usd": payload.get("cost_usd"),
                "requested_model": payload.get("requested_model"),
                "reported_models": payload.get("reported_models"),
                "is_error": payload.get("is_error"),
                "timed_out": payload.get("timed_out"),
            }
        )
    claims = [event for event in events if event.get("op") == "claim"]
    acks = [event for event in events if event.get("op") == "ack"]
    releases = [event for event in events if event.get("op") == "release"]
    model_calls = [event for event in events if event.get("op") == "model_call"]
    error_events = [event for event in events if event.get("op") == "error"]
    stale_events = [event for event in events if event.get("op") == "stale_fence"]
    missing_fields = [
        index
        for index, event in enumerate(events)
        if any(field not in event for field in EVENT_FIELDS)
    ]
    pids = sorted({proc1.pid, *(row["pid"] for row in process_rows)})
    ok = bool(
        ack_seen
        and collection.get("ok") is True
        and collection.get("unacked_task_ids") == []
        and len(claims) == 2
        and claims[0].get("attempt") == 1
        and claims[0].get("fence") == 1
        and claims[0].get("pid") == proc1.pid
        and claims[1].get("attempt") == 2
        and claims[1].get("fence") == 2
        and claims[1].get("pid") in {row["pid"] for row in process_rows}
        and claims[1].get("agent_id") in {row["agent_id"] for row in process_rows}
        and len(acks) == 1
        and acks[0].get("attempt") == 2
        and acks[0].get("fence") == 2
        and acks[0].get("task_id") == _TASK_ID
        and first_returncode == -signal.SIGKILL
        and killed_during_inflight
        and len(set(pids)) == 3
        and all(row["returncode"] == 0 for row in process_rows)
        and not error_events
        and not stale_events
        and not missing_fields
        and bool(model_calls)
        and bool(raw_calls)
        and _TASK_ID in artifact_exports
    )
    source_at_end = _git_source()
    summary = {
        "ok": ok,
        "mode": "model-recovery",
        "host": socket.gethostname(),
        "task_id": _TASK_ID,
        "events_path": str(events_path),
        "events_sha256": _sha256_file(events_path),
        "event_count": len(events),
        "events_by_op": dict(sorted(Counter(e.get("op") for e in events).items())),
        "lease_ms": lease_ms,
        "seed": seed,
        "seed_note": config["seed_note"],
        "first_worker": {
            "agent_id": "agent-1",
            "pid": proc1.pid,
            "returncode": first_returncode,
            "signal": "SIGKILL",
            "in_flight_model_call_observed": killed_during_inflight,
            "descendants_observed": in_flight,
        },
        "lease_expiry_wait_s": round(wait_s, 3),
        "recovery_workers": process_rows,
        "distinct_worker_pids": pids,
        "claims": claims,
        "release_events": releases,
        "acks": acks,
        "model_call_events": model_calls,
        "unknown_cost": True,
        "unknown_tokens": True,
        "unknown_cost_reason": (
            "SIGKILL killed the worker process group during its in-flight "
            "claude -p call; killed-attempt usage/cost are unknown, not zero"
        ),
        "error_event_count": len(error_events),
        "stale_fence_event_count": len(stale_events),
        "missing_event_fields": missing_fields,
        "raw_calls": raw_calls,
        "raw_call_count": len(raw_calls),
        "raw_total_tokens": sum(int(item.get("tokens_total") or 0) for item in raw_calls),
        "raw_total_cost_usd": round(
            sum(float(item.get("cost_usd") or 0.0) for item in raw_calls), 6
        ),
        "reported_models": sorted(
            {
                str(model)
                for item in raw_calls
                for model in (item.get("reported_models") or [])
            }
        ),
        "artifact_exports": artifact_exports,
        "collection": {
            "ok": collection.get("ok"),
            "report_count": collection.get("report_count"),
            "task_count": collection.get("task_count"),
            "unacked_task_ids": collection.get("unacked_task_ids"),
            "artifact_errors": collection.get("artifact_errors"),
            "parse_errors": collection.get("parse_errors"),
            "tasks": collection.get("tasks"),
        },
        "source_at_start": source_at_start,
        "source_at_end": source_at_end,
        "labels": config["labels"],
    }
    (out_path / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _restrict_permissions(out_path)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--task-file", default=str(_DEFAULT_TASK))
    parser.add_argument("--lease-ms", type=int, default=180_000)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--model-max-turns", type=int, default=8)
    parser.add_argument("--max-budget-usd", type=float, default=0.8)
    parser.add_argument("--call-timeout-s", type=float, default=180.0)
    parser.add_argument("--parse-retries", type=int, default=2)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    result = run_model_recovery_experiment(
        args.outdir,
        task_file=args.task_file,
        lease_ms=args.lease_ms,
        timeout=args.timeout,
        model=args.model,
        claude_bin=args.claude_bin,
        model_max_turns=args.model_max_turns,
        max_budget_usd=args.max_budget_usd,
        call_timeout_s=args.call_timeout_s,
        parse_retries=args.parse_retries,
        seed=args.seed,
    )
    print(
        json.dumps(
            {
                k: result[k]
                for k in (
                    "ok",
                    "event_count",
                    "raw_call_count",
                    "raw_total_tokens",
                    "raw_total_cost_usd",
                    "events_sha256",
                )
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
