#!/usr/bin/env python3
"""Execute the three matched arms (A native, B Mansio, C hybrid)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.mailbox import Mailbox

from research.background.swarm import (
    AGENTS,
    AUDITOR,
    BOARD,
    COORDINATOR,
    build_prompt,
    export_run,
    log_event,
    now_ms,
    parse_json_object,
    real_claude_call,
    sha256_text,
    task_body,
    validate_result,
)
from research.claude_native_compare.common import (
    ROOT,
    collect_native_metrics,
    common_rules,
    env_with_pythonpath,
    install_run_helpers,
    native_team_prompt,
    save_json,
    transcript_path,
)
from research.claude_native_compare.native_session import (
    cleanup_session,
    run_native_arm_once,
)
from research.claude_native_compare.postrun import validate_outputs
from research.claude_native_compare.recovery_method import kill_methodology
from research.claude_native_compare.watchdog import (
    CAPS_MAIN,
    CAPS_RECOVERY,
    Watchdog,
    log_watchdog,
    mansio_usage,
)
from research.claude_native_compare.workload import (
    ACCESS_DATE,
    OBJECTIVE,
    RECOVERY_TASK,
    TASK_ORDER,
    TASKS,
)


def git_info() -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(ROOT), *args], text=True, timeout=10
            ).strip()
        except Exception:  # noqa: BLE001
            return "unknown"

    status = git("status", "--porcelain")
    return {
        "head": git("rev-parse", "HEAD"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status),
    }


def b_constraints(*, recovery: bool = False, run_dir: Path | None = None) -> str:
    text = common_rules(recovery=recovery)
    validator = (
        f"\nEvidence validator: python3 {run_dir / 'validate_evidence.py'} "
        "<file> --task <task_id>. Before returning your JSON, write it to a "
        "temporary file, run the validator, and fix all errors."
        if run_dir is not None
        else ""
    )
    if recovery:
        return (
            text
            + "\nReturn evidence JSON for R1_recovery_probe using the schema in the "
            "prompt. Prefix every Bash command with cd /tmp && so no absolute "
            "harness path appears in prompts. Fixed matched workload; do not "
            "create additional subtasks; set `subtasks` to []."
            + validator
        )
    return (
        text
        + "\nFixed matched workload T1..T8 is predeclared: do not create "
        "additional subtasks; set `subtasks` to []. Prefix every Bash command "
        "with cd /tmp && so no absolute harness path appears in prompts."
        + validator
    )


def _publish_task(mailbox: Mailbox, spec: dict[str, Any], events: Path) -> None:
    payload = dict(spec)
    payload["parent"] = None
    payload["origin_agent"] = COORDINATOR
    payload["created_ms"] = now_ms()
    mailbox.enqueue(
        BOARD,
        task_body(payload),
        sender=COORDINATOR,
        message_id=str(spec["task_id"]),
    )
    log_event(
        events,
        {
            "op": "enqueue",
            "agent_id": COORDINATOR,
            "owner": COORDINATOR,
            "task_id": spec["task_id"],
            "project": spec.get("project"),
            "kind": spec.get("kind"),
            "dependencies": spec.get("dependencies", []),
            "message_id": spec["task_id"],
        },
    )


def _setup_objective(mailbox: Mailbox, events: Path) -> None:
    mailbox.enqueue(
        BOARD,
        task_body(
            {
                "task_id": "objective",
                "kind": "objective",
                "title": "Fixed matched objective context",
                "prompt": OBJECTIVE,
                "dependencies": [],
                "parent": None,
                "origin_agent": COORDINATOR,
            }
        ),
        sender=COORDINATOR,
        message_id="objective",
    )
    claim = mailbox.claim_specific("objective", BOARD, "coordinator-setup", lease_ms=5000)
    if claim is not None:
        mailbox.ack(claim, result=json.dumps({"status": "setup-context-only"}))
    log_event(
        events,
        {
            "op": "enqueue",
            "agent_id": COORDINATOR,
            "owner": COORDINATOR,
            "task_id": "objective",
            "kind": "objective",
            "setup_context_only": True,
        },
    )


def _b_config(
    *,
    source: dict[str, Any],
    lease_ms: int,
    agents: list[str],
    budget_usd: float,
    max_turns: int,
    recovery: bool,
) -> dict[str, Any]:
    caps = {
        "wall_s": 300 if recovery else 900,
        "api_turns": 20 if recovery else 80,
        "tokens": 150000 if recovery else 750000,
        "cost_usd": 2.0 if recovery else 8.0,
        "cli_invocations": 4 if recovery else 12,
    }
    return {
        "arm": "B_mansio" + ("_recovery" if recovery else ""),
        "run_source": source,
        "model_requested": "sonnet",
        "tools": ["Bash"],
        "lease_ms": lease_ms,
        "max_budget_usd_per_invocation": budget_usd,
        "max_turns_per_invocation": max_turns,
        "concurrency_research_workers": 1 if recovery else 3,
        "model_contexts": 1 if recovery else 4,
        "caps": caps,
        "recovery_probe": recovery,
        "call_timeout_s": 300.0 if recovery else 880.0,
        "scripted_workload": True,
        "matched_constraints_sha256": sha256_text(b_constraints(recovery=recovery)),
        "unknown_cost": bool(recovery),
        "unknown_tokens": bool(recovery),
        "unknown_cost_reason": (
            "SIGKILL during recovery probe may interrupt an in-flight model call; "
            "killed attempt usage/cost is unknown"
            if recovery
            else None
        ),
    }


def _spawn_worker(
    *,
    agent: str,
    run_dir: Path,
    lease_ms: int,
    budget_usd: float,
    max_turns: int,
    worker_timeout_s: float,
    constraints: str = "",
    call_timeout_s: float = 300.0,
) -> subprocess.Popen[str]:
    cmd = [
        sys.executable,
        "-m",
        "research.background.swarm",
        "worker",
        "--agent",
        agent,
        "--db",
        str(run_dir / "swarm.db"),
        "--cas-root",
        str(run_dir / "cas"),
        "--events",
        str(run_dir / "events.jsonl"),
        "--calls-dir",
        str(run_dir / "calls"),
        "--lease-ms",
        str(lease_ms),
        "--model",
        "sonnet",
        "--claude-bin",
        "claude",
        "--max-turns",
        str(max_turns),
        "--max-budget-usd",
        str(budget_usd),
        "--call-timeout-s",
        str(call_timeout_s),
        "--worker-timeout-s",
        str(worker_timeout_s),
        "--poll-s",
        "0.2",
        "--parse-retries",
        "2",
    ]
    log_path = run_dir / f"{agent}.log"
    log_file = log_path.open("a", encoding="utf-8")
    worker_env = env_with_pythonpath()
    worker_env["MANSIO_PERSIST_SESSION"] = "1"
    worker_env["MANSIO_EVIDENCE_CONTRACT_V2"] = "1"
    worker_env["MANSIO_B_CONSTRAINTS"] = constraints
    proc = subprocess.Popen(
        cmd,
        env=worker_env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    log_event(
        run_dir / "events.jsonl",
        {
            "op": "worker_spawn",
            "agent_id": agent,
            "owner": f"{agent}-pid-{proc.pid}",
            "pid": proc.pid,
            "command": cmd,
        },
    )
    return proc


def _file_manifest(root: Path) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        entries.append(
            {
                "path": str(path.relative_to(root)),
                "size": path.stat().st_size,
                "sha256": digest.hexdigest(),
            }
        )
    return entries


def _partial_b_transcripts(run_dir: Path) -> list[dict[str, Any]]:
    """Capture any persisted in-flight claude -p transcript for killed worker-1."""
    calls_dir = (run_dir / "calls").resolve()
    dest = run_dir / "partial_transcripts"
    found: list[dict[str, Any]] = []
    work_dirs = [
        calls_dir / f"worker-1-{RECOVERY_TASK['task_id']}-{attempt}"
        for attempt in (1, 2, 3)
    ]
    work_dirs.append(calls_dir / "worker-1-session")
    for work_dir in work_dirs:
        slug = re.sub(r"[^A-Za-z0-9]", "-", str(work_dir.resolve()))
        project_dir = Path.home() / ".claude" / "projects" / slug
        if not project_dir.is_dir():
            continue
        for path in sorted(project_dir.glob("*.jsonl")):
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / path.name
            shutil.copy2(path, target)
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(chunk)
            found.append(
                {
                    "file": path.name,
                    "sha256": digest.hexdigest(),
                    "size": path.stat().st_size,
                    "home_relative_path": str(path.relative_to(Path.home())),
                    "export_path": str(target.relative_to(run_dir)),
                }
            )
    return found


def _kill_procs(procs: list[subprocess.Popen[str]]) -> None:
    for proc in procs:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass


def _run_b_lead(
    run_dir: Path, *, watchdog: Watchdog | None = None
) -> dict[str, Any]:
    """Fourth model context for B: claim T8, call claude -p, publish/report, ACK."""
    db = run_dir / "swarm.db"
    mailbox = Mailbox(db)
    cas = LocalCas(run_dir / "cas", db_path=db)
    events = run_dir / "events.jsonl"
    spec = dict(TASKS["T8_synthesis"])
    spec["parent"] = None
    spec["origin_agent"] = COORDINATOR
    spec["created_ms"] = now_ms()
    try:
        _publish_task(mailbox, spec, events)
    except Exception:  # noqa: BLE001
        pass
    owner = f"lead-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    claim = mailbox.claim_specific("T8_synthesis", BOARD, owner, lease_ms=600_000)
    if claim is None:
        mailbox.close()
        return {"status": "claim_failed", "task_id": "T8_synthesis"}
    log_event(
        events,
        {
            "op": "claim",
            "agent_id": "lead",
            "owner": owner,
            "task_id": "T8_synthesis",
            "message_id": "T8_synthesis",
            "project": spec.get("project"),
            "kind": "synthesis",
            "dependencies": spec.get("dependencies", []),
            "fence": claim.fence,
            "revision": claim.revision,
            "attempt": claim.attempt,
            "lease_until_ms": claim.lease_until_ms,
        },
    )
    prompt = build_prompt(
        agent_id="lead",
        spec=spec,
        mailbox=mailbox,
        cas=cas,
        access_date=ACCESS_DATE,
        constraints=b_constraints(run_dir=run_dir),
    )
    ns = argparse.Namespace(
        claude_bin="claude",
        model="sonnet",
        max_turns=80,
        max_budget_usd=8.0,
        call_timeout_s=880.0,
    )
    result_obj: dict[str, Any] | None = None
    validation_errors: list[str] = []
    working_prompt = prompt
    for attempt in range(1, 3):
        if watchdog is not None:
            breaches = watchdog.check()
            if breaches:
                mailbox.close()
                return {"status": "budget_exceeded", "breaches": breaches}
            remaining = float(watchdog.caps["wall_s"]) - (
                time.monotonic() - watchdog.started
            )
            if remaining <= 1.0:
                mailbox.close()
                return {
                    "status": "budget_exceeded",
                    "breaches": [f"wall_s remaining {remaining:.1f} <= 1.0"],
                }
            ns.call_timeout_s = min(880.0, remaining)
        call = real_claude_call(
            working_prompt,
            agent_id="lead",
            task_id="T8_synthesis",
            args=ns,
            attempt=attempt,
            calls_dir=run_dir / "calls",
            events_path=events,
            persist_session=True,
        )
        usage = call.get("usage") or {}
        tokens_total = (
            int(usage.get("input_tokens", 0) or 0)
            + int(usage.get("output_tokens", 0) or 0)
            + int(usage.get("cache_creation_input_tokens", 0) or 0)
            + int(usage.get("cache_read_input_tokens", 0) or 0)
            if usage
            else 0
        )
        log_event(
            events,
            {
                "op": "model_call",
                "agent_id": "lead",
                "owner": owner,
                "task_id": "T8_synthesis",
                "kind": "synthesis",
                "attempt": attempt,
                "model": "sonnet",
                "reported_models": sorted((call.get("model_usage") or {}).keys()),
                "message_models": call.get("message_models"),
                "session_id": call.get("session_id"),
                "transcript_path": call.get("transcript_path"),
                "transcript_sha256": call.get("transcript_sha256"),
                "prompt_sha256": sha256_text(working_prompt),
                "num_turns": call.get("num_turns"),
                "is_error": call.get("is_error"),
                "subtype": call.get("subtype"),
                "returncode": call.get("returncode"),
                "timed_out": call.get("timed_out"),
                "wall_ms": call.get("wall_ms"),
                "usage": usage,
                "tokens_total": tokens_total,
                "cost_usd": call.get("cost_usd"),
                "cost_usd_cumulative": call.get("cost_usd_cumulative"),
                "previous_cumulative_cost_usd": call.get(
                    "previous_cumulative_cost_usd"
                ),
                "session_mode": call.get("session_mode"),
                "raw_path": str(call.get("raw_path", "")),
            },
        )
        if watchdog is not None:
            breaches = watchdog.check()
            if breaches:
                mailbox.close()
                return {"status": "budget_exceeded", "breaches": breaches}
        text = call.get("result_text") or ""
        parsed = parse_json_object(text) if text else None
        if parsed is None:
            validation_errors = ["lead result is not a JSON object"]
        else:
            validation_errors = validate_result(
                "synthesis",
                parsed,
                expected_task_id="T8_synthesis",
                strict_contract=True,
            )
        if not validation_errors and parsed is not None:
            result_obj = parsed
            break
        log_event(
            events,
            {
                "op": "validation_error",
                "agent_id": "lead",
                "owner": owner,
                "task_id": "T8_synthesis",
                "attempt": attempt,
                "errors": validation_errors,
            },
        )
        working_prompt += (
            "\nYour previous response was invalid: "
            + "; ".join(validation_errors)
            + "\nReturn ONLY corrected JSON."
        )
    try:
        claim = mailbox.renew(claim, lease_ms=600_000)
        log_event(
            events,
            {
                "op": "renew",
                "agent_id": "lead",
                "owner": owner,
                "task_id": "T8_synthesis",
                "fence": claim.fence,
                "revision": claim.revision,
                "lease_until_ms": claim.lease_until_ms,
            },
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            events,
            {
                "op": "stale_fence",
                "agent_id": "lead",
                "owner": owner,
                "task_id": "T8_synthesis",
                "fence": claim.fence,
                "revision": claim.revision,
                "error": str(exc),
            },
        )
        mailbox.close()
        return {"status": "stale_fence", "error": str(exc)}
    if result_obj is None:
        error_payload = {
            "status": "error",
            "kind": "synthesis",
            "errors": validation_errors,
            "summary": "lead synthesis validation failed",
        }
        try:
            acked = mailbox.ack(claim, result=json.dumps(error_payload))
            log_event(
                events,
                {
                    "op": "ack",
                    "agent_id": "lead",
                    "owner": owner,
                    "task_id": "T8_synthesis",
                    "status": acked.status,
                    "fence": claim.fence,
                    "revision": claim.revision,
                    "ack_revision": acked.revision,
                    "outcome": "error",
                },
            )
        except Exception:  # noqa: BLE001
            pass
        mailbox.close()
        return {"status": "validation_failed", "errors": validation_errors}
    report = str(result_obj.get("report_markdown") or "").encode("utf-8")
    readers = [COORDINATOR, AUDITOR, *AGENTS, "lead"]
    artifact = cas.publish(
        report,
        media_type="text/markdown",
        producer="lead",
        task="T8_synthesis",
        base_revision=str(claim.revision),
        readers=readers,
    )
    log_event(
        events,
        {
            "op": "artifact_publish",
            "agent_id": "lead",
            "owner": owner,
            "task_id": "T8_synthesis",
            "artifact_digest": artifact.digest,
            "artifact_uri": artifact.uri,
            "artifact_size": artifact.size,
            "media_type": "text/markdown",
            "base_revision": str(claim.revision),
            "readers": readers,
            "producer": "lead",
        },
    )
    ack_payload = {
        "status": "ok",
        "kind": "synthesis",
        "summary": str(result_obj.get("summary") or ""),
        "artifact": artifact.to_json(),
        "project": "BOTH",
    }
    try:
        acked = mailbox.ack_with_messages(
            claim,
            result=json.dumps(ack_payload, sort_keys=True),
            next_messages=(),
        )
    except Exception as exc:  # noqa: BLE001
        log_event(
            events,
            {
                "op": "stale_fence",
                "agent_id": "lead",
                "owner": owner,
                "task_id": "T8_synthesis",
                "fence": claim.fence,
                "revision": claim.revision,
                "error": str(exc),
            },
        )
        mailbox.close()
        return {"status": "stale_fence", "error": str(exc)}
    log_event(
        events,
        {
            "op": "ack",
            "agent_id": "lead",
            "owner": owner,
            "task_id": "T8_synthesis",
            "status": acked.status,
            "fence": claim.fence,
            "revision": claim.revision,
            "ack_revision": acked.revision,
            "ack_fence": acked.fence,
            "outcome": "ok",
            "artifact_digest": artifact.digest,
            "project": "BOTH",
        },
    )
    mailbox.close()
    return {"status": "ok", "artifact": artifact.to_json()}


def run_arm_b(
    run_dir: Path,
    out_dir: Path,
    *,
    recovery: bool = False,
    source: dict[str, Any] | None = None,
) -> int:
    source = source or git_info()
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    install_run_helpers(run_dir, hybrid=False)
    db = run_dir / "swarm.db"
    mailbox = Mailbox(db)
    LocalCas(run_dir / "cas", db_path=db)
    events = run_dir / "events.jsonl"
    _setup_objective(mailbox, events)
    if recovery:
        _publish_task(mailbox, RECOVERY_TASK, events)
    else:
        for tid in TASK_ORDER:
            if tid != "T8_synthesis":
                _publish_task(mailbox, TASKS[tid], events)
    mailbox.close()
    agents = ["worker-1"] if recovery else ["worker-1", "worker-2", "worker-3"]
    lease_ms = 10_000 if recovery else 600_000
    # Per-invocation CLI limits equal the arm-wide total caps so the CLI does
    # not add a stricter per-call cap than the shared total budget; the
    # watchdog still enforces the arm-wide totals across calls.
    budget_usd = 2.0 if recovery else 8.0
    max_turns = 20 if recovery else 80
    config = _b_config(
        source=source,
        lease_ms=lease_ms,
        agents=agents,
        budget_usd=budget_usd,
        max_turns=max_turns,
        recovery=recovery,
    )
    save_json(run_dir / "run_config.json", config)
    watchdog = Watchdog(
        caps=CAPS_RECOVERY if recovery else CAPS_MAIN,
        usage_fn=lambda: mansio_usage(run_dir),
        log_path=run_dir / "watchdog.jsonl",
    )
    started = time.monotonic()
    budget_exceeded = False
    partial_calls: list[dict[str, Any]] = []
    partial_transcripts: list[dict[str, Any]] = []
    claimed = False
    recovery_method: dict[str, Any] | None = None
    if recovery:
        proc = _spawn_worker(
            agent="worker-1",
            run_dir=run_dir,
            lease_ms=lease_ms,
            budget_usd=budget_usd,
            max_turns=max_turns,
            worker_timeout_s=120,
            constraints=b_constraints(recovery=True, run_dir=run_dir),
        )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if events.is_file():
                for line in events.read_text(encoding="utf-8").splitlines():
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("op") == "claim" and ev.get("task_id") == RECOVERY_TASK["task_id"]:
                        claimed = True
                        break
            if claimed:
                break
            time.sleep(0.05)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=10)
        partial_calls = _file_manifest(run_dir / "calls")
        partial_transcripts = _partial_b_transcripts(run_dir)
        recovery_method = kill_methodology(
            claimed=claimed,
            budget_exceeded_before_kill=watchdog.check() != [],
            kill_phase="after_claim_before_model_call",
            resume_mode="new_worker_process_fresh_session",
            attempted_resume=True,
        )
        log_event(
            events,
            {
                "op": "intervention_kill",
                "task_id": RECOVERY_TASK["task_id"],
                "killed_at_claim": claimed,
                "recovery_method": recovery_method,
                "signal": "SIGKILL",
                "pid": proc.pid,
                "unknown_cost": True,
                "unknown_tokens": True,
                "unknown_cost_reason": (
                    "SIGKILL during recovery probe may interrupt an in-flight "
                    "model call; killed attempt usage/cost is unknown"
                ),
                "partial_call_files": partial_calls,
                "partial_transcript_files": partial_transcripts,
            },
        )
        time.sleep(lease_ms / 1000.0 + 2.0)
        proc2 = _spawn_worker(
            agent="worker-2",
            run_dir=run_dir,
            lease_ms=lease_ms,
            budget_usd=budget_usd,
            max_turns=max_turns,
            worker_timeout_s=180,
            constraints=b_constraints(recovery=True, run_dir=run_dir),
        )
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline:
            box = Mailbox(db)
            msg = box.get(RECOVERY_TASK["task_id"])
            box.close()
            if msg is not None and msg.status == "acked":
                break
            if watchdog.check():
                budget_exceeded = True
                _kill_procs([proc2])
                break
            time.sleep(1)
        if proc2.poll() is None:
            try:
                proc2.wait(timeout=30)
            except subprocess.TimeoutExpired:
                _kill_procs([proc2])
        if proc2.poll() is None:
            _kill_procs([proc2])
        returncodes = {"worker-1": proc.returncode, "worker-2": proc2.returncode}
        lead_result = None
    else:
        procs = [
            _spawn_worker(
                agent=agent,
                run_dir=run_dir,
                lease_ms=lease_ms,
                budget_usd=budget_usd,
                max_turns=max_turns,
                worker_timeout_s=900,
                constraints=b_constraints(run_dir=run_dir),
                call_timeout_s=880.0,
            )
            for agent in agents
        ]
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            box = Mailbox(db)
            msgs = box.list_messages(recipient=BOARD)
            box.close()
            if msgs and all(m.status == "acked" for m in msgs if m.id != "objective"):
                break
            if watchdog.check():
                budget_exceeded = True
                _kill_procs(procs)
                log_watchdog(
                    run_dir / "watchdog.jsonl",
                    {"op": "watchdog_kill", "breaches": watchdog.breaches},
                )
                break
            if all(p.poll() is not None for p in procs):
                break
            time.sleep(2)
        _kill_procs(procs)
        returncodes = {agent: p.returncode for agent, p in zip(agents, procs)}
        lead_result = None
        if not budget_exceeded:
            box = Mailbox(db)
            evidence = [box.get(tid) for tid in TASK_ORDER if tid != "T8_synthesis"]
            box.close()
            if all(m is not None and m.status == "acked" for m in evidence):
                lead_result = _run_b_lead(run_dir, watchdog=watchdog)
                if isinstance(lead_result, dict) and lead_result.get("status") == "budget_exceeded":
                    budget_exceeded = True
            if watchdog.check():
                budget_exceeded = True
    wall_s = round(time.monotonic() - started, 3)
    summary = export_run(run_dir, out_dir)
    summary["source"] = source
    config["worker_returncodes"] = returncodes
    config["wall_s"] = wall_s
    config["budget_exceeded"] = budget_exceeded
    config["lead_result"] = lead_result
    summary["config"] = config
    if recovery:
        config["recovery_method"] = recovery_method
        config["recovery_agents"] = ["worker-1", "worker-2"]
        summary["claimed_before_kill"] = claimed
        summary["recovery_method"] = recovery_method
        summary["budget_exceeded"] = budget_exceeded
        summary["unknown_cost"] = True
        summary["unknown_tokens"] = True
        summary["unknown_cost_reason"] = (
            "SIGKILL during recovery probe may interrupt an in-flight model "
            "call; killed attempt usage/cost is unknown"
        )
        summary["partial_call_files"] = partial_calls
        summary["partial_transcript_files"] = partial_transcripts
        partial_src = run_dir / "partial_transcripts"
        if partial_src.is_dir():
            shutil.copytree(
                partial_src, out_dir / "partial_transcripts", dirs_exist_ok=True
            )
    save_json(out_dir / "run_summary.json", summary)
    if not recovery:
        synth = out_dir / "artifacts" / "T8_synthesis.md"
        if synth.is_file():
            shutil.copy2(synth, out_dir / "report.md")
    validate_outputs(out_dir, recovery=recovery)
    return 0


def _collect_hybrid(
    run_dir: Path,
    out_dir: Path,
    source: dict[str, Any],
    config: dict[str, Any],
    native_result: dict[str, Any] | None = None,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    db = run_dir / "hybrid.db"
    cas_root = run_dir / "hybrid_cas"
    if not db.is_file():
        save_json(out_dir / "run_summary.json", {"error": "missing hybrid db"})
        return
    mailbox = Mailbox(db)
    cas = LocalCas(cas_root, db_path=db)
    tasks: list[dict[str, Any]] = []
    artifact_dir = out_dir / "artifacts"
    artifact_dir.mkdir(exist_ok=True)
    from mansio_v1.envelope import Envelope

    for message in mailbox.list_messages(recipient=BOARD):
        try:
            spec = json.loads(Envelope.from_body(message.body).text)
        except Exception:  # noqa: BLE001
            spec = {"task_id": message.id}
        result: dict[str, Any] | None = None
        if message.result:
            try:
                result = json.loads(message.result)
            except json.JSONDecodeError:
                result = None
        art_info = None
        if isinstance(result, dict) and result.get("artifact"):
            try:
                ref = ArtifactRef.from_json(result["artifact"])
                raw = cas.resolve(ref, caller=AUDITOR)
                suffix = ".md" if ref.media_type == "text/markdown" else ".json"
                path = artifact_dir / f"{message.id}{suffix}"
                path.write_bytes(raw)
                art_info = {
                    "digest": ref.digest,
                    "size": ref.size,
                    "media_type": ref.media_type,
                    "producer": ref.producer,
                    "export_path": str(path.relative_to(out_dir)),
                }
            except Exception as exc:  # noqa: BLE001
                art_info = {"error": str(exc)}
        tasks.append(
            {
                "task_id": message.id,
                "project": spec.get("project"),
                "dependencies": spec.get("dependencies", []),
                "kind": spec.get("kind"),
                "status": message.status,
                "attempt": message.attempt,
                "fence": message.fence,
                "revision": message.revision,
                "claim_owner": message.claim_owner,
                "lease_until_ms": message.lease_until_ms,
                "result": result,
                "artifact": art_info,
            }
        )
    events: list[dict[str, Any]] = []
    events_path = run_dir / "hybrid_events.jsonl"
    if events_path.is_file():
        for line in events_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    summary = {
        "arm": "C_hybrid",
        "source": source,
        "config": config,
        "tasks": tasks,
        "events": events,
        "artifact_count": sum(
            1 for t in tasks if t.get("artifact") and "export_path" in t["artifact"]
        ),
        "all_tasks_acked": bool(tasks) and all(t["status"] == "acked" for t in tasks),
        "hybrid_model_calls": sum(1 for e in events if e.get("op") == "model_call"),
    }
    if native_result is not None:
        native_metrics = (
            native_result.get("final_metrics")
            or native_result.get("metrics")
            or {}
        )
        summary.update(
            {
                "native_metrics_pre_cleanup": native_result.get("metrics"),
                "final_metrics": native_metrics,
                "api_turns": native_metrics.get("assistant_turns"),
                "tokens_total": native_metrics.get("tokens_total"),
                "gateway_cost_usd": native_metrics.get("gateway_cost_usd"),
                "models": native_metrics.get("models"),
                "tool_calls": native_metrics.get("tool_calls"),
                "send_messages": native_metrics.get("send_messages"),
                "task_ops": native_metrics.get("task_ops"),
                "wait": native_result.get("wait"),
                "final_transcript_sha256": native_result.get(
                    "final_transcript_sha256"
                ),
                "result": native_result,
            }
        )
    save_json(out_dir / "run_summary.json", summary)
    if (artifact_dir / "T8_synthesis.md").is_file():
        shutil.copy2(artifact_dir / "T8_synthesis.md", out_dir / "report.md")
    mailbox.close()


def run_native_arm(
    arm: str,
    run_dir: Path,
    out_dir: Path,
    *,
    source: dict[str, Any] | None = None,
) -> int:
    source = source or git_info()
    out_dir.mkdir(parents=True, exist_ok=True)
    work_dir = run_dir / "work"
    run_dir.mkdir(parents=True, exist_ok=True)
    session_id = str(uuid.uuid4())
    (run_dir / "session_id.txt").write_text(session_id + "\n", encoding="utf-8")
    (run_dir / "evidence").mkdir(exist_ok=True)
    hybrid = arm.upper() == "C"
    install_run_helpers(run_dir, hybrid=hybrid)
    if hybrid:
        hybrid_args = [
            sys.executable,
            "-m",
            "research.claude_native_compare.hybrid_cli",
            "--db",
            str(run_dir / "hybrid.db"),
            "--cas",
            str(run_dir / "hybrid_cas"),
            "--events",
            str(run_dir / "hybrid_events.jsonl"),
            "--claims-dir",
            str(run_dir / "hybrid_claims"),
            "--lease-ms",
            "180000",
        ]
        proc = subprocess.run(
            hybrid_args + ["init"],
            env=env_with_pythonpath(),
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"hybrid init failed: {proc.stdout} {proc.stderr}")
    prompt = native_team_prompt(arm, run_dir, hybrid=hybrid)
    prompt_sha256 = sha256_text(prompt)
    (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    (out_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    tmux_name = f"mansio-arm{arm.lower()}-{session_id[:8]}"
    result = run_native_arm_once(
        run_dir=run_dir,
        work_dir=work_dir,
        session_id=session_id,
        prompt=prompt,
        tmux_name=tmux_name,
        timeout_s=900,
        caps=CAPS_MAIN,
    )
    cleanup_session(tmux_name, session_id)
    final_transcript = transcript_path(work_dir, session_id)
    if final_transcript.is_file():
        snapshot_dir = run_dir / "native_raw"
        if snapshot_dir.is_dir():
            shutil.copy2(final_transcript, snapshot_dir / final_transcript.name)
        result["final_metrics"] = collect_native_metrics(work_dir, session_id)
        result["final_transcript_sha256"] = sha256_text(
            final_transcript.read_text(encoding="utf-8", errors="replace")
        )
    config = {
        "arm": f"{arm.upper()}_{'hybrid' if hybrid else 'native_teams'}",
        "run_source": source,
        "model_requested": "sonnet",
        "tools": [
            "Bash",
            "Agent",
            "TaskCreate",
            "TaskGet",
            "TaskList",
            "TaskUpdate",
            "SendMessage",
        ],
        "concurrency_research_workers": 3,
        "model_contexts": 4,
        "caps": CAPS_MAIN,
        "session_id": session_id,
        "work_dir": str(work_dir),
        "hybrid": hybrid,
        "intervening_messages_after_initial": 0,
        "scripted_workload": True,
        "prompt_sha256": prompt_sha256,
    }
    save_json(out_dir / "arm_result.json", {"source": source, "config": config, "result": result})
    raw_dest = out_dir / "native_raw"
    if raw_dest.exists():
        shutil.rmtree(raw_dest)
    if (run_dir / "native_raw").is_dir():
        shutil.copytree(run_dir / "native_raw", raw_dest)
    ev_src = run_dir / "evidence"
    if ev_src.is_dir():
        shutil.copytree(ev_src, out_dir / "evidence", dirs_exist_ok=True)
    if hybrid:
        _collect_hybrid(run_dir, out_dir, source, config, native_result=result)
    else:
        for name in ("report.md",):
            src = run_dir / name
            if src.is_file():
                shutil.copy2(src, out_dir / name)
        final_metrics = result.get("final_metrics") or result.get("metrics") or {}
        save_json(
            out_dir / "run_summary.json",
            {
                "arm": config["arm"],
                "source": source,
                "config": config,
                "metrics_pre_cleanup": result.get("metrics"),
                "final_metrics": final_metrics,
                "api_turns": final_metrics.get("assistant_turns"),
                "tokens_total": final_metrics.get("tokens_total"),
                "gateway_cost_usd": final_metrics.get("gateway_cost_usd"),
                "models": final_metrics.get("models"),
                "tool_calls": final_metrics.get("tool_calls"),
                "send_messages": final_metrics.get("send_messages"),
                "task_ops": final_metrics.get("task_ops"),
                "wait": result.get("wait"),
                "final_transcript_sha256": result.get("final_transcript_sha256"),
                "result": result,
            },
        )
    validate_outputs(out_dir, recovery=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["A", "B", "C"], required=True)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--keep-run-dir", action="store_true")
    args = parser.parse_args(argv)
    run_dir = Path(args.run_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    source = git_info()
    if args.arm == "B":
        return run_arm_b(run_dir, out_dir, recovery=False, source=source)
    return run_native_arm(args.arm, run_dir, out_dir, source=source)


if __name__ == "__main__":
    raise SystemExit(main())
