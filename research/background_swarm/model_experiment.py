"""Bounded live model-worker experiment for the Mansio-backed swarm adapter.

The controller publishes only one open-ended objective task to a shared
``board``.  Three separate OS worker processes poll the board, claim tasks with
leases/fences, call the real Claude Code CLI, publish LocalCas artifacts, and
atomically ACK while enqueuing messages/subtasks.  The runner exports the raw
event stream, raw model-call files, artifacts, worker logs, and an audited
summary.  This is a single-host bounded feasibility experiment, not a
performance or distributed-systems claim.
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
_DEFAULT_OBJECTIVE = Path(__file__).resolve().parent / "MODEL_OBJECTIVE.md"
_COLLECTOR = "collector"
_BOARD = "board"


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _restrict_permissions(root: Path) -> None:
    """Restrict a raw run archive to owner-only directories/files."""
    for dirpath, _dirnames, filenames in os.walk(root):
        os.chmod(dirpath, 0o700)
        for name in filenames:
            os.chmod(Path(dirpath) / name, 0o600)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _worker_env() -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    parts = [str(_REPO_ROOT), str(_REPO_ROOT / "src")]
    if existing:
        parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _git_source() -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(_REPO_ROOT), *args],
                text=True,
                timeout=10,
                stderr=subprocess.DEVNULL,
            ).strip()
        except Exception:  # noqa: BLE001
            return "unknown"

    status = git("status", "--porcelain")
    return {
        "head": git("rev-parse", "HEAD"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status),
        "status": status,
    }


def run_model_experiment(
    outdir: str | os.PathLike[str],
    *,
    objective_file: str | os.PathLike[str] = _DEFAULT_OBJECTIVE,
    agents: int = 3,
    timeout: float = 900.0,
    lease_ms: int = 600_000,
    model: str = "sonnet",
    claude_bin: str = "claude",
    model_max_turns: int = 18,
    max_budget_usd: float = 1.2,
    call_timeout_s: float = 300.0,
    parse_retries: int = 2,
    seed: int = 0,
) -> dict[str, Any]:
    if agents < 3:
        raise ValueError("model experiment requires at least 3 agent processes")
    out_path = Path(outdir).resolve()
    if out_path.exists():
        raise FileExistsError(f"output directory already exists: {out_path}")
    out_path.mkdir(parents=True, mode=0o700)
    run_dir = out_path / "run"
    run_dir.mkdir(mode=0o700)
    objective_path = Path(objective_file)
    objective_text = objective_path.read_text(encoding="utf-8").strip()
    if len(objective_text) < 100:
        raise ValueError("objective text is too short")
    objective_sha = _sha256_bytes(objective_text.encode("utf-8"))
    db_path = run_dir / "mansio.db"
    cas_dir = run_dir / "cas"
    events_path = run_dir / "events.jsonl"
    calls_dir = run_dir / "calls"
    stop_file = run_dir / "stop"
    agent_ids = [f"agent-{index + 1}" for index in range(agents)]
    source_at_start = _git_source()
    config = {
        "mode": "self-organizing-model",
        "decomposition_mode": "bounded-model-authored",
        "decomposition_note": (
            "Harness prescribes the 4-literature + 1-synthesis topology and "
            "synthesis dependencies; the worker model authors repositories, "
            "task IDs, titles, prompts, and messages."
        ),
        "seed": seed,
        "seed_note": (
            "Recorded for harness bookkeeping only; model sampling and timing "
            "are nondeterministic, so no deterministic replay claim is made."
        ),
        "agents": agent_ids,
        "objective_file": str(objective_path.relative_to(_REPO_ROOT))
        if objective_path.is_relative_to(_REPO_ROOT)
        else str(objective_path),
        "objective_sha256": objective_sha,
        "requested_model": model,
        "claude_bin": claude_bin,
        "model_max_turns": model_max_turns,
        "max_budget_usd": max_budget_usd,
        "call_timeout_s": call_timeout_s,
        "parse_retries": parse_retries,
        "lease_ms": lease_ms,
        "timeout_s": timeout,
        "run_source_at_start": source_at_start,
        "true_scripted_labels": {
            "initial_objective_publication": "scripted by controller harness",
            "task_decomposition": (
                "bounded model-authored decomposition: harness fixes 4 literature "
                "+ 1 synthesis topology; worker model chooses repositories/task IDs/prompts"
            ),
            "claiming_and_leases": "workers poll shared board + claim_specific",
            "research_and_citations": "real claude -p worker calls",
            "artifacts_and_messages": "Mansio LocalCas + Envelope via ack_with_messages",
            "synthesis_and_aggregation": "worker model over acked dependency artifacts",
            "final_report_file": "exported from synthesis LocalCas artifact",
        },
        "limits": [
            "single-host SQLite WAL + local LocalCas",
            "n=1 bounded open-ended run",
            "no multi-host/distributed/failover claim",
            "no Lambda10 load; no API keys recorded",
        ],
    }
    (out_path / "run_config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (run_dir / "objective.txt").write_text(objective_text + "\n", encoding="utf-8")
    with Mailbox(db_path) as mailbox:
        publish_task(
            mailbox,
            task_id="objective",
            recipient=_BOARD,
            objective=objective_text,
            payload={"task_kind": "objective", "root_objective": objective_text},
            mode="self-organizing",
            events_path=events_path,
        )
    env = _worker_env()
    processes: list[tuple[str, subprocess.Popen[bytes], Any, Path]] = []
    for agent_id in agent_ids:
        log_path = run_dir / f"{agent_id}.log"
        log_handle = open(log_path, "wb")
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
            "--max-errors",
            "5",
            "--stop-file",
            str(stop_file),
            "--deadline-seconds",
            str(timeout + 30.0),
        ]
        process = subprocess.Popen(
            cmd,
            cwd=str(_REPO_ROOT),
            env=env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
        processes.append((agent_id, process, log_handle, log_path))

    failure: str | None = None
    quiescent = False
    deadline = time.monotonic() + timeout
    with Mailbox(db_path) as monitor:
        while time.monotonic() < deadline:
            messages = monitor.list_messages()
            task_messages: list[Any] = []
            for message in messages:
                try:
                    from .protocol import parse_swarm_text
                    from mansio_v1.envelope import Envelope

                    meta = parse_swarm_text(Envelope.from_body(message.body).text)
                except Exception:  # noqa: BLE001
                    continue
                if meta.get("kind") == "task":
                    task_messages.append((message, meta))
            if (
                len(task_messages) >= 3
                and all(message.status == "acked" for message, _ in task_messages)
            ):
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
            time.sleep(0.25)
        else:
            failure = "bounded model experiment timed out waiting for quiescence"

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
                "log": str(log_path.relative_to(out_path)),
            }
        )
    collection = collect_reports(
        db_path, cas_dir, collector_id=_COLLECTOR, caller=_COLLECTOR
    )
    artifacts_dir = out_path / "artifacts"
    artifacts_dir.mkdir(exist_ok=True)
    export_artifacts: dict[str, dict[str, Any]] = {}
    report_path = out_path / "report.md"
    synthesis_report_content: str | None = None
    events = read_events(events_path)
    decompose_events = [
        event for event in events if event.get("op") == "task_decompose"
    ]
    subtask_rows = [
        subtask
        for event in decompose_events
        for subtask in event.get("subtasks", [])
        if isinstance(subtask, dict)
    ]
    synthesized_task_id = next(
        (
            str(subtask.get("task_id"))
            for subtask in subtask_rows
            if subtask.get("dependencies")
        ),
        "synthesis",
    )
    for report in collection["reports"]:
        content = report.get("artifact_content")
        if not isinstance(content, str):
            continue
        task_id = str(report.get("task_id") or "unknown")
        suffix = ".md" if content.lstrip().startswith("#") else ".json"
        artifact_file = artifacts_dir / f"{task_id}{suffix}"
        artifact_file.write_text(content, encoding="utf-8")
        export_artifacts[task_id] = {
            "file": str(artifact_file.relative_to(out_path)),
            "sha256": _sha256_bytes(content.encode("utf-8")),
            "digest": report.get("artifact_digest"),
            "characters": len(content),
        }
        if task_id == synthesized_task_id and content.lstrip().startswith("#"):
            synthesis_report_content = content
    if synthesis_report_content is None:
        markdown_reports = [
            report
            for report in collection["reports"]
            if isinstance(report.get("artifact_content"), str)
            and report["artifact_content"].lstrip().startswith("#")
        ]
        if markdown_reports:
            synthesis_report_content = max(
                markdown_reports, key=lambda item: len(item.get("artifact_content") or "")
            )["artifact_content"]
    if synthesis_report_content is not None:
        report_path.write_text(synthesis_report_content, encoding="utf-8")
    raw_calls = []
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
                "prompt_sha256": payload.get("prompt_sha256"),
            }
        )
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
    agent_created_tasks = sorted(
        {
            str(subtask.get("task_id"))
            for subtask in subtask_rows
            if subtask.get("task_id")
        }
    )
    missing_event_fields = [
        index
        for index, event in enumerate(events)
        if any(field not in event for field in EVENT_FIELDS)
    ]
    error_events = [event for event in events if event.get("op") == "error"]
    stale_events = [event for event in events if event.get("op") == "stale_fence"]
    model_call_events = [event for event in events if event.get("op") == "model_call"]
    message_send_events = [event for event in events if event.get("op") == "message_send"]
    ack_events = [event for event in events if event.get("op") == "ack"]
    claim_events = [event for event in events if event.get("op") == "claim"]
    agent_pids: dict[str, set[int]] = {agent_id: set() for agent_id in agent_ids}
    agent_model_calls: dict[str, int] = {agent_id: 0 for agent_id in agent_ids}
    agent_tasks: dict[str, list[str]] = {agent_id: [] for agent_id in agent_ids}
    for event in events:
        agent_id = event.get("agent_id")
        if agent_id in agent_pids and isinstance(event.get("pid"), int):
            if event.get("op") in ("claim", "ack", "model_call", "task_decompose"):
                agent_pids[agent_id].add(event["pid"])
        if agent_id in agent_model_calls and event.get("op") == "model_call":
            agent_model_calls[agent_id] += 1
        if agent_id in agent_tasks and event.get("op") == "ack" and event.get("task_id"):
            agent_tasks[agent_id].append(str(event["task_id"]))
    distinct_worker_pids = sorted(
        {pid for pids in agent_pids.values() for pid in pids}
    )
    spawned_pids = {row["pid"] for row in process_rows}
    synthesis_claim_indexes = [
        index
        for index, event in enumerate(events)
        if event.get("op") == "claim" and event.get("task_id") == synthesized_task_id
    ]
    dependency_ack_indexes = [
        index
        for index, event in enumerate(events)
        if event.get("op") == "ack"
        and event.get("task_id") in set(
            next(
                (
                    subtask.get("dependencies") or []
                    for subtask in subtask_rows
                    if subtask.get("task_id") == synthesized_task_id
                ),
                [],
            )
        )
    ]
    dependency_gating_ok = (
        bool(synthesis_claim_indexes)
        and len(dependency_ack_indexes) >= len(
            next(
                (
                    subtask.get("dependencies") or []
                    for subtask in subtask_rows
                    if subtask.get("task_id") == synthesized_task_id
                ),
                [],
            )
        )
        and max(dependency_ack_indexes) < min(synthesis_claim_indexes)
    )
    provenance_ok = bool(
        controller_enqueues == ["objective"]
        and decompose_events
        and agent_created_tasks
        and synthesized_task_id in agent_created_tasks
    )
    event_model_tokens = sum(int(event.get("tokens") or 0) for event in model_call_events)
    event_model_cost = round(
        sum(float(event.get("cost_usd") or 0.0) for event in model_call_events), 6
    )
    raw_total_tokens = sum(int(item.get("tokens_total") or 0) for item in raw_calls)
    raw_total_cost = round(
        sum(float(item.get("cost_usd") or 0.0) for item in raw_calls), 6
    )
    models = sorted(
        {
            str(model_name)
            for event in model_call_events
            for model_name in str(event.get("model") or "").split(",")
            if model_name
        }
    )
    pids_ok = (
        len(distinct_worker_pids) == len(agent_ids)
        and set(distinct_worker_pids) == spawned_pids
        and all(len(pids) >= 1 for pids in agent_pids.values())
    )
    workers_with_model_calls = {
        agent_id: count for agent_id, count in agent_model_calls.items() if count > 0
    }
    all_workers_model_called = len(workers_with_model_calls) == len(agent_ids)
    ok = bool(
        quiescent
        and failure is None
        and collection["ok"]
        and collection["unacked_task_ids"] == []
        and len(collection["tasks"]) >= 4
        and report_path.is_file()
        and report_path.stat().st_size >= 300
        and provenance_ok
        and dependency_gating_ok
        and pids_ok
        and all_workers_model_called
        and not missing_event_fields
        and not error_events
        and not stale_events
        and bool(model_call_events)
        and event_model_tokens == raw_total_tokens
        and all(row["returncode"] == 0 for row in process_rows)
    )
    source_at_end = _git_source()
    summary = {
        "ok": ok,
        "mode": "self-organizing-model",
        "decomposition_mode": "bounded-model-authored",
        "seed": seed,
        "seed_note": config["seed_note"],
        "host": socket.gethostname(),
        "run_dir": str(run_dir),
        "events_path": str(events_path),
        "events_sha256": _sha256_file(events_path),
        "event_count": len(events),
        "agents": agent_ids,
        "worker_processes": process_rows,
        "agent_pids": {key: sorted(value) for key, value in agent_pids.items()},
        "distinct_worker_pids": distinct_worker_pids,
        "spawned_pids": sorted(spawned_pids),
        "pids_ok": pids_ok,
        "quiescent": quiescent,
        "failure": failure,
        "controller_enqueued_task_ids": controller_enqueues,
        "agent_created_task_ids": agent_created_tasks,
        "task_decompose_count": len(decompose_events),
        "provenance_ok": provenance_ok,
        "synthesized_task_id": synthesized_task_id,
        "dependency_gating_ok": dependency_gating_ok,
        "claim_count": len(claim_events),
        "ack_count": len(ack_events),
        "ack_tasks": [
            {
                "task_id": event.get("task_id"),
                "agent_id": event.get("agent_id"),
                "fence": event.get("fence"),
                "revision": event.get("revision"),
                "attempt": event.get("attempt"),
                "recipient": event.get("recipient"),
                "artifact_digest": event.get("artifact_digest"),
            }
            for event in ack_events
        ],
        "message_send_count": len(message_send_events),
        "message_recipients": sorted(
            {
                str(event.get("recipient"))
                for event in message_send_events
                if event.get("recipient")
            }
        ),
        "error_event_count": len(error_events),
        "stale_fence_event_count": len(stale_events),
        "missing_event_fields": missing_event_fields,
        "model_call_count": len(model_call_events),
        "workers_with_model_calls": workers_with_model_calls,
        "agent_task_counts": {key: len(value) for key, value in agent_tasks.items()},
        "models": models,
        "requested_model": model,
        "event_model_tokens": event_model_tokens,
        "event_model_cost_usd": event_model_cost,
        "raw_total_tokens": raw_total_tokens,
        "raw_total_cost_usd": raw_total_cost,
        "raw_call_count": len(raw_calls),
        "raw_calls": raw_calls,
        "artifact_exports": export_artifacts,
        "report_path": str(report_path.relative_to(out_path))
        if report_path.exists()
        else None,
        "report_sha256": _sha256_file(report_path) if report_path.exists() else None,
        "report_characters": len(synthesis_report_content or ""),
        "collection": {
            "ok": collection["ok"],
            "report_count": collection["report_count"],
            "task_count": collection["task_count"],
            "unacked_task_ids": collection["unacked_task_ids"],
            "tasks": collection["tasks"],
            "pending_non_report_messages": collection["pending_non_report_messages"],
            "artifact_errors": collection["artifact_errors"],
            "parse_errors": collection["parse_errors"],
        },
        "source_at_start": source_at_start,
        "source_at_end": source_at_end,
        "true_scripted_labels": config["true_scripted_labels"],
    }
    (out_path / "summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    _restrict_permissions(out_path)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", required=True)
    parser.add_argument("--objective-file", default=str(_DEFAULT_OBJECTIVE))
    parser.add_argument("--agents", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--lease-ms", type=int, default=600_000)
    parser.add_argument("--model", default="sonnet")
    parser.add_argument("--claude-bin", default="claude")
    parser.add_argument("--model-max-turns", type=int, default=18)
    parser.add_argument("--max-budget-usd", type=float, default=1.2)
    parser.add_argument("--call-timeout-s", type=float, default=300.0)
    parser.add_argument("--parse-retries", type=int, default=2)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    result = run_model_experiment(
        args.outdir,
        objective_file=args.objective_file,
        agents=args.agents,
        timeout=args.timeout,
        lease_ms=args.lease_ms,
        model=args.model,
        claude_bin=args.claude_bin,
        model_max_turns=args.model_max_turns,
        max_budget_usd=args.max_budget_usd,
        call_timeout_s=args.call_timeout_s,
        parse_retries=args.parse_retries,
        seed=args.seed,
    )
    print(json.dumps({k: result[k] for k in ("ok", "failure", "model_call_count", "raw_total_tokens", "raw_total_cost_usd", "report_path")}, indent=2, sort_keys=True))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
