"""Parent harness: spawn protocol child processes, SIGKILL on markers, validate."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Mailbox
from mansio_v1.rosetta import RosettaChatAdapter

from research.rq3_dialogue.adapters import load_calls
from research.rq3_dialogue.analyze import summarize
from research.rq3_dialogue.baseline_child import _connect_outbox
from research.rq3_dialogue.workload import (
    AGENTS,
    TURNS_PER_PROJECT,
    OracleError,
    prompt_builder,
    response_builder,
    verify_messages,
)

ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(ROOT), *args], text=True, timeout=10
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _fs_type(path: str) -> str:
    try:
        return subprocess.check_output(
            ["stat", "-f", "-c", "%T", path], text=True, timeout=5
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    parts = [str(ROOT), str(ROOT / "src")]
    old = env.get("PYTHONPATH")
    if old:
        parts.append(old)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _child_cmd(
    args: argparse.Namespace,
    *,
    protocol: str,
    workdir: Path,
    projects: tuple[str, ...],
    safe_point_verified: bool,
) -> list[str]:
    cmd = [
        sys.executable,
        "-m",
        "research.rq3_dialogue.child",
        "--protocol",
        protocol,
        "--workdir",
        str(workdir),
        "--projects",
        ",".join(projects),
        "--lease-ms",
        str(args.lease_ms),
        "--max-calls",
        str(args.max_model_calls),
        "--max-tokens",
        str(args.max_total_tokens),
        "--adapter",
        args.adapter,
        "--fake-mode",
        args.fake_mode,
        "--model",
        args.model,
        "--host",
        args.host,
        "--connect-to",
        args.connect_to,
        "--request-timeout",
        str(args.request_timeout),
        "--max-call-tokens",
        str(args.max_call_tokens),
        "--temperature",
        str(args.temperature),
        "--max-hop",
        str(TURNS_PER_PROJECT + 2),
        "--worker-max-turns",
        str(args.worker_max_turns),
    ]
    if safe_point_verified:
        cmd.append("--safe-point-verified")
    return cmd


def _normalized_l3_messages(box: Mailbox) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for msg in box.list_messages():
        if msg.sender not in AGENTS:
            continue
        env = Envelope.from_body(msg.body)
        records.append(
            {
                "id": msg.id,
                "sender": msg.sender,
                "recipient": msg.recipient,
                "text": env.text,
                "artifact": env.artifact.to_dict() if env.artifact is not None else None,
                "hop": env.hop,
                "revises": env.revises,
                "retracts": env.retracts,
                "status": msg.status,
            }
        )
    return records


def _validate_trial(
    args: argparse.Namespace,
    *,
    protocol: str,
    workdir: Path,
    projects: tuple[str, ...],
    calls: list[dict[str, Any]],
    crash_projects: list[str],
) -> dict[str, Any]:
    errors: list[str] = []
    expected_calls = len(projects) * TURNS_PER_PROJECT
    if len(calls) != expected_calls:
        errors.append(f"expected {expected_calls} model calls, got {len(calls)}")
    failed_calls = [c for c in calls if not c.get("ok")]
    if failed_calls:
        errors.append(f"{len(failed_calls)} model calls failed")
    tokens_total = sum(
        int(((c.get("metadata") or {}).get("usage") or {}).get("total_tokens") or 0)
        for c in calls
    )
    if tokens_total > args.max_total_tokens:
        errors.append(
            f"token budget exceeded: {tokens_total} > {args.max_total_tokens}"
        )
    if len(crash_projects) != len(projects):
        errors.append(
            f"expected {len(projects)} SIGKILL events, got {len(crash_projects)}"
        )
    if set(crash_projects) != set(projects):
        errors.append(
            f"crash projects {sorted(set(crash_projects))} != {sorted(projects)}"
        )
    records: list[dict[str, Any]] = []
    final_values: dict[str, int] = {}
    oracle_report: dict[str, Any] = {}
    try:
        if protocol == "mansio_l3":
            db = workdir / "mansio.db"
            box = Mailbox(db)
            cas = LocalCas(workdir / "cas", db_path=db)
            try:
                records = _normalized_l3_messages(box)
                if len(records) != expected_calls:
                    errors.append(
                        f"expected {expected_calls} produced messages, got {len(records)}"
                    )
                acked_tasks = len(box.list_messages(status="acked"))
                if acked_tasks != expected_calls:
                    errors.append(
                        f"expected {expected_calls} acked tasks, got {acked_tasks}"
                    )
                for rec in records:
                    if rec["recipient"] == "user":
                        if rec["status"] != "pending":
                            errors.append(
                                f"final user message {rec['id']} status={rec['status']}"
                            )
                    elif rec["status"] != "acked":
                        errors.append(
                            f"dialogue message {rec['id']} status={rec['status']}"
                        )
                oracle_report = verify_messages(records, cas, projects)
                final_values = {
                    p: int(info["final_value"])
                    for p, info in oracle_report["projects"].items()
                }
                for project in projects:
                    final_id = oracle_report["projects"][project]["final_message_id"]
                    final_msg = box.get(final_id)
                    if (
                        final_msg is None
                        or final_msg.recipient != "user"
                        or final_msg.status != "pending"
                    ):
                        errors.append(
                            f"{project}: final user message missing or wrong state: {final_id}"
                        )
            finally:
                try:
                    cas.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    box.close()
                except Exception:  # noqa: BLE001
                    pass
        elif protocol == "queue_plus_app_protocol":
            outbox = _connect_outbox(workdir / "outbox.db")
            cas = LocalCas(workdir / "cas", db_path=workdir / "cas.db")
            try:
                rows = outbox.execute(
                    "SELECT task_id, result, dispatched FROM app_outbox ORDER BY rowid"
                ).fetchall()
                if len(rows) != expected_calls:
                    errors.append(
                        f"expected {expected_calls} outbox rows, got {len(rows)}"
                    )
                if any(int(row["dispatched"]) != 1 for row in rows):
                    errors.append("undispatched outbox rows remain")
                finals = 0
                for row in rows:
                    result = json.loads(row["result"])
                    env = result["envelope"]
                    if result["recipient"] == "user":
                        finals += 1
                    records.append(
                        {
                            "id": result["message_id"],
                            "sender": result["sender"],
                            "recipient": result["recipient"],
                            "text": env["text"],
                            "artifact": env["artifact"],
                            "hop": env["hop"],
                            "revises": env["revises"],
                            "retracts": env["retracts"],
                            "status": "pending" if result["recipient"] == "user" else "acked",
                        }
                    )
                if finals != len(projects):
                    errors.append(
                        f"expected {len(projects)} final messages, got {finals}"
                    )
                oracle_report = verify_messages(records, cas, projects)
                final_values = {
                    p: int(info["final_value"])
                    for p, info in oracle_report["projects"].items()
                }
            finally:
                try:
                    cas.close()
                except Exception:  # noqa: BLE001
                    pass
                try:
                    outbox.close()
                except Exception:  # noqa: BLE001
                    pass
        else:
            raise ValueError(f"unknown protocol {protocol!r}")
    except OracleError as exc:
        errors.append(f"OracleError: {exc}")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{type(exc).__name__}: {exc}")
    return {
        "errors": errors,
        "messages": records,
        "oracle": oracle_report,
        "final_values": final_values,
        "tokens_total": tokens_total,
        "within_budget": tokens_total <= args.max_total_tokens
        and len(calls) <= args.max_model_calls,
    }


def run_trial(
    args: argparse.Namespace,
    *,
    protocol: str,
    seed: int,
    projects: tuple[str, ...],
    safe_point_verified: bool,
) -> dict[str, Any]:
    prefix = f"mansio-rq3-dialogue-{protocol}-s{seed}-"
    workdir = Path(tempfile.mkdtemp(prefix=prefix, dir=args.db_root))
    calls_path = workdir / "calls.jsonl"
    errors: list[str] = []
    child_runs: list[dict[str, Any]] = []
    crash_events: list[dict[str, Any]] = []
    seen_markers: set[str] = set()
    env = _child_env()
    started = time.perf_counter()
    proc: subprocess.Popen[bytes] | None = None
    log_handles: list[Any] = []
    attempt = 0
    completed = False
    try:
        while True:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            if elapsed_ms > args.max_wall_ms:
                errors.append(
                    f"wall budget exceeded: {round(elapsed_ms, 3)} > {args.max_wall_ms}"
                )
                if proc is not None and proc.poll() is None:
                    os.kill(proc.pid, signal.SIGKILL)
                    rc = proc.wait(timeout=10)
                    attempt += 1
                    child_runs.append(
                        {
                            "attempt": attempt,
                            "pid": proc.pid,
                            "exit_code": rc,
                            "killed_by_harness": True,
                            "reason": "wall_timeout",
                        }
                    )
                    proc = None
                break
            if proc is not None:
                new_markers = sorted(
                    p.name for p in workdir.glob("crash-*.json") if p.name not in seen_markers
                )
                if new_markers and proc.poll() is None:
                    marker_name = new_markers[0]
                    marker = json.loads((workdir / marker_name).read_text(encoding="utf-8"))
                    os.kill(proc.pid, signal.SIGKILL)
                    rc = proc.wait(timeout=10)
                    attempt += 1
                    child_runs.append(
                        {
                            "attempt": attempt,
                            "pid": proc.pid,
                            "exit_code": rc,
                            "killed_by_harness": True,
                            "reason": "after_ack_marker",
                            "project": marker.get("project"),
                            "message_id": marker.get("message_id"),
                        }
                    )
                    crash_events.append(
                        {
                            "attempt": attempt,
                            "pid": proc.pid,
                            "project": marker.get("project"),
                            "message_id": marker.get("message_id"),
                            "exit_code": rc,
                        }
                    )
                    seen_markers.add(marker_name)
                    proc = None
                    continue
                rc = proc.poll()
                if rc is not None:
                    attempt += 1
                    child_runs.append(
                        {
                            "attempt": attempt,
                            "pid": proc.pid,
                            "exit_code": rc,
                            "killed_by_harness": False,
                        }
                    )
                    if rc == 0:
                        completed = True
                    else:
                        status_path = workdir / "status.json"
                        detail = ""
                        if status_path.exists():
                            detail = status_path.read_text(encoding="utf-8")
                        errors.append(f"child exited with code {rc}: {detail}")
                    proc = None
                    break
                time.sleep(0.02)
                continue
            cmd = _child_cmd(
                args,
                protocol=protocol,
                workdir=workdir,
                projects=projects,
                safe_point_verified=safe_point_verified,
            )
            log_path = workdir / f"attempt-{attempt + 1}.log"
            log_handle = log_path.open("wb")
            log_handles.append(log_handle)
            proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                env=env,
                stdout=log_handle,
                stderr=subprocess.STDOUT,
            )
            continue
    finally:
        for handle in log_handles:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass
    wall_ms = round((time.perf_counter() - started) * 1000.0, 3)
    calls = load_calls(calls_path)
    validation: dict[str, Any] = {
        "errors": [],
        "messages": [],
        "oracle": {},
        "final_values": {},
        "tokens_total": 0,
        "within_budget": False,
    }
    if completed:
        validation = _validate_trial(
            args,
            protocol=protocol,
            workdir=workdir,
            projects=projects,
            calls=calls,
            crash_projects=[str(e.get("project")) for e in crash_events],
        )
        errors.extend(validation["errors"])
    else:
        errors.append("trial did not complete")
        validation["errors"] = list(errors)
    outcome = {
        "protocol": protocol,
        "seed": seed,
        "projects": list(projects),
        "ok": not errors,
        "wall_ms": wall_ms,
        "model_calls": len(calls),
        "crash_events": len(crash_events),
        "crash_projects": [str(e.get("project")) for e in crash_events],
        "crashes": crash_events,
        "child_runs": child_runs,
        "budget": {
            "max_model_calls": args.max_model_calls,
            "max_total_tokens": args.max_total_tokens,
            "max_wall_ms": args.max_wall_ms,
        },
        "tokens": {
            "total_tokens": validation["tokens_total"],
        },
        "within_budget": validation["within_budget"],
        "errors": errors,
        "oracle": validation["oracle"],
        "final_values": validation["final_values"],
        "messages": validation["messages"],
        "calls": calls,
    }
    if args.keep_workdir:
        outcome["workdir"] = str(workdir)
    else:
        shutil.rmtree(workdir, ignore_errors=True)
    return outcome


def _probe(args: argparse.Namespace) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        if args.adapter == "fake":
            caps = {
                "runtime": "fake",
                "idle": "verified",
                "safe_point": "verified",
            }
            metadata = {"model": args.model, "usage": None}
        else:
            adapter = RosettaChatAdapter(
                model=args.model,
                host=args.host,
                connect_to=args.connect_to,
                max_tokens=args.max_call_tokens,
                temperature=args.temperature,
                timeout=args.request_timeout,
                prompt_builder=prompt_builder,
                response_builder=response_builder,
            )
            caps_obj = adapter.probe()
            caps = {
                "runtime": caps_obj.runtime,
                "idle": caps_obj.idle,
                "safe_point": caps_obj.safe_point,
            }
            metadata = adapter.last_response_metadata
        elapsed = round((time.perf_counter() - started) * 1000.0, 3)
        return {
            "ok": True,
            "error": None,
            "duration_ms": elapsed,
            "capabilities": caps,
            "metadata": metadata,
        }
    except Exception as exc:  # noqa: BLE001
        elapsed = round((time.perf_counter() - started) * 1000.0, 3)
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "duration_ms": elapsed,
            "capabilities": None,
            "metadata": None,
        }


def ordered_projects(projects: tuple[str, ...], seed_index: int) -> tuple[str, ...]:
    if len(projects) <= 1:
        return projects
    if seed_index % 2 == 1:
        return tuple(reversed(projects))
    shift = seed_index % len(projects)
    return projects[shift:] + projects[:shift]


def run_matrix(
    args: argparse.Namespace,
    *,
    seeds: list[int],
    projects: tuple[str, ...],
    protocols: tuple[str, ...],
) -> dict[str, Any]:
    started_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    Path(args.db_root).mkdir(parents=True, exist_ok=True)
    db_root_fs = _fs_type(args.db_root)
    probe = _probe(args)
    if not probe["ok"]:
        raise RuntimeError(f"adapter probe failed: {probe['error']}")
    safe_point_verified = bool(probe["ok"])
    trials: list[dict[str, Any]] = []
    for protocol in protocols:
        for idx, seed in enumerate(seeds):
            ordered = ordered_projects(projects, idx)
            trial_args = argparse.Namespace(**vars(args))
            trial_args.projects = ordered
            trials.append(
                run_trial(
                    trial_args,
                    protocol=protocol,
                    seed=seed,
                    projects=ordered,
                    safe_point_verified=safe_point_verified,
                )
            )
    raw: dict[str, Any] = {
        "schema_version": 1,
        "experiment": "rq3_sigkill_dialogue",
        "generated_at": started_at,
        "host": socket.gethostname(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "python": sys.version.split()[0],
        },
        "git_head": _git("rev-parse", "HEAD"),
        "source_dirty": bool(
            _git(
                "status",
                "--porcelain",
                "--",
                "src",
                "research/rq3_dialogue",
                ":(exclude)research/rq3_dialogue/results",
            )
        ),
        "db_root": str(args.db_root),
        "db_root_fs": db_root_fs,
        "adapter": args.adapter,
        "model": args.model,
        "host_gateway": args.host,
        "connect_to": args.connect_to,
        "budgets": {
            "agents": list(AGENTS),
            "projects": list(projects),
            "turns_per_project": TURNS_PER_PROJECT,
            "max_model_calls_per_trial": args.max_model_calls,
            "max_total_tokens_per_trial": args.max_total_tokens,
            "max_wall_ms_per_trial": args.max_wall_ms,
            "max_call_tokens": args.max_call_tokens,
            "temperature": args.temperature,
            "request_timeout_s": args.request_timeout,
            "lease_ms": args.lease_ms,
            "l3_worker_wake_budget_max_turns": args.worker_max_turns,
        },
        "seeds": seeds,
        "protocols": list(protocols),
        "probe": probe,
        "trials": trials,
    }
    raw["summary"] = summarize(raw)
    return raw


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--summary-out", default="")
    parser.add_argument("--db-root", default="/tmp")
    parser.add_argument("--adapter", default="rosetta", choices=["rosetta", "fake"])
    parser.add_argument("--fake-mode", default="correct")
    parser.add_argument("--model", default="inkling-2-small")
    parser.add_argument("--host", default="rosetta.service.oaklight.top")
    parser.add_argument("--connect-to", default="rosetta.service.oaklight.top:443")
    parser.add_argument("--request-timeout", type=float, default=20.0)
    parser.add_argument("--max-call-tokens", type=int, default=512)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--lease-ms", type=int, default=25000)
    parser.add_argument("--max-model-calls", type=int, default=0)
    parser.add_argument("--max-total-tokens", type=int, default=40000)
    parser.add_argument("--max-wall-ms", type=int, default=240000)
    parser.add_argument("--worker-max-turns", type=int, default=100)
    parser.add_argument("--seeds", default="20261221,20261222,20261223")
    parser.add_argument("--projects", default="P1,P2,P3")
    parser.add_argument("--protocols", default="mansio_l3,queue_plus_app_protocol")
    parser.add_argument("--keep-workdir", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    projects = tuple(p.strip() for p in args.projects.split(",") if p.strip())
    if not args.max_model_calls:
        args.max_model_calls = len(projects) * TURNS_PER_PROJECT
    seeds = [int(x) for x in args.seeds.split(",") if x.strip()]
    protocols = tuple(p.strip() for p in args.protocols.split(",") if p.strip())
    raw = run_matrix(args, seeds=seeds, projects=projects, protocols=protocols)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(json.dumps(raw, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(out)
    summary_out = (
        Path(args.summary_out)
        if args.summary_out
        else out.parent / (out.stem + "-summary.json")
    )
    summary_out.parent.mkdir(parents=True, exist_ok=True)
    summary_out.write_text(
        json.dumps(raw["summary"], indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"wrote {out} and {summary_out}")
    return 0 if all(t.get("ok") for t in raw["trials"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
