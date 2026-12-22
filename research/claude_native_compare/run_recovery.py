#!/usr/bin/env python3
"""Exact bounded recovery/reassignment probes (R1) for arms A/B/C."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.mailbox import Mailbox

from research.background.swarm import log_event, sha256_text
from research.claude_native_compare.common import (
    collect_native_metrics,
    install_run_helpers,
    recovery_prompt,
    recovery_resume_prompt,
    save_json,
    transcript_path,
)
from research.claude_native_compare.native_session import (
    NativeTeamSession,
    cleanup_session,
    kill_claude_session,
)
from research.claude_native_compare.postrun import validate_outputs
from research.claude_native_compare.run_arms import (
    _collect_hybrid,
    _file_manifest,
    _publish_task,
    git_info,
    run_arm_b,
)
from research.claude_native_compare.watchdog import (
    CAPS_RECOVERY,
    Watchdog,
    native_usage,
)
from research.claude_native_compare.workload import RECOVERY_TASK


def _task_files_snapshot(session_id: str) -> dict[str, Any]:
    short = session_id[:8]
    root = Path.home() / ".claude" / "tasks" / f"session-{short}"
    files: dict[str, Any] = {}
    if root.is_dir():
        for path in sorted(root.glob("*")):
            if path.is_file():
                try:
                    files[path.name] = path.read_text(encoding="utf-8")[:2000]
                except OSError:
                    files[path.name] = "<unreadable>"
    return {"root_exists": root.is_dir(), "files": files}


def _team_config_snapshot(session_id: str) -> dict[str, Any]:
    short = session_id[:8]
    root = Path.home() / ".claude" / "teams" / f"session-{short}"
    config = root / "config.json"
    data: dict[str, Any] = {"team_dir_exists": root.is_dir()}
    if config.is_file():
        try:
            cfg = json.loads(config.read_text(encoding="utf-8"))
            data["members"] = [
                {
                    "name": m.get("name"),
                    "agentId": m.get("agentId"),
                    "backendType": m.get("backendType"),
                }
                for m in cfg.get("members", [])
            ]
        except Exception:  # noqa: BLE001
            data["config_error"] = True
    return data


def _claim_observed(run_dir: Path, arm: str, session_id: str) -> bool:
    if arm.upper() == "C":
        events_path = run_dir / "hybrid_events.jsonl"
        if events_path.is_file():
            for line in events_path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if ev.get("op") == "claim" and ev.get("task_id") == RECOVERY_TASK["task_id"]:
                    return True
        return False
    short = session_id[:8]
    task_dir = Path.home() / ".claude" / "tasks" / f"session-{short}"
    if task_dir.is_dir():
        for path in task_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                continue
            subject = str(data.get("subject") or "")
            if "R1" in subject or "recovery" in subject.lower():
                if data.get("status") == "in_progress" or data.get("owner"):
                    return True
    base = transcript_path(run_dir / "work", session_id)
    if base.is_file():
        text = base.read_text(encoding="utf-8", errors="replace")
        if "R1_recovery_probe" in text and "in_progress" in text:
            return True
    return False


def _launch_native_probe_session(
    *,
    arm: str,
    run_dir: Path,
    session_id: str,
    prompt: str,
    resume: bool,
    timeout_s: float,
    watchdog: Watchdog | None = None,
) -> dict[str, Any]:
    work_dir = run_dir / "work"
    tmux_name = f"mansio-rec-{arm.lower()}-{uuid.uuid4().hex[:6]}"
    session = NativeTeamSession(
        tmux_name=tmux_name,
        work_dir=work_dir,
        run_dir=run_dir,
        session_id=session_id,
    )
    session.launch(resume=resume)
    session.send_prompt(prompt)
    wait_info = session.wait_turn_complete(
        timeout_s=timeout_s, stable_s=10.0, watchdog=watchdog
    )
    metrics = collect_native_metrics(work_dir, session_id)
    raw = session.snapshot_raw(label="after_resume_raw" if resume else "initial_raw")
    cleanup_session(tmux_name, session_id)
    result = {
        "tmux_name": tmux_name,
        "wait": wait_info,
        "metrics": metrics,
        "raw": raw,
    }
    final_transcript = transcript_path(work_dir, session_id)
    if final_transcript.is_file():
        shutil.copy2(final_transcript, Path(raw["dest"]) / final_transcript.name)
        result["final_metrics"] = collect_native_metrics(work_dir, session_id)
    return result


def run_native_recovery(
    arm: str,
    run_dir: Path,
    out_dir: Path,
    *,
    source: dict[str, Any] | None = None,
) -> int:
    source = source or git_info()
    if run_dir.exists():
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    work_dir = run_dir / "work"
    work_dir.mkdir(exist_ok=True)
    (run_dir / "evidence").mkdir(exist_ok=True)
    hybrid = arm.upper() == "C"
    install_run_helpers(run_dir, hybrid=hybrid)
    if hybrid:
        db = run_dir / "hybrid.db"
        mailbox = Mailbox(db)
        LocalCas(run_dir / "hybrid_cas", db_path=db)
        events = run_dir / "hybrid_events.jsonl"
        _publish_task(mailbox, RECOVERY_TASK, events)
        mailbox.close()
    session_id = str(uuid.uuid4())
    (run_dir / "session_id.txt").write_text(session_id + "\n", encoding="utf-8")
    prompt = recovery_prompt(arm, run_dir, hybrid=hybrid)
    (run_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    cli_state = {"count": 1}

    def recovery_usage() -> dict[str, Any]:
        usage = native_usage(work_dir, session_id)
        usage["cli_invocations"] = cli_state["count"]
        return usage

    recovery_watchdog = Watchdog(
        caps=CAPS_RECOVERY,
        usage_fn=recovery_usage,
        log_path=run_dir / "watchdog.jsonl",
    )
    initial_tmux = f"mansio-rec-{arm.lower()}-{uuid.uuid4().hex[:6]}"
    first_session = NativeTeamSession(
        tmux_name=initial_tmux,
        work_dir=work_dir,
        run_dir=run_dir,
        session_id=session_id,
    )
    first_session.launch(resume=False)
    first_session.send_prompt(prompt)
    initial_launch_time = time.monotonic()
    # Poll for observed claim while the initial session is still running,
    # then SIGKILL mid-claim (never wait for the initial turn to complete).
    deadline = initial_launch_time + 60
    claimed = False
    budget_exceeded = False
    while time.monotonic() < deadline:
        if recovery_watchdog.check():
            budget_exceeded = True
            break
        if _claim_observed(run_dir, arm, session_id):
            claimed = True
            break
        time.sleep(1)
    before_tasks = _task_files_snapshot(session_id)
    before_team = _team_config_snapshot(session_id)
    first_session.snapshot_raw(label="pre_kill_raw")
    initial_metrics = collect_native_metrics(work_dir, session_id)
    kill_time = time.monotonic()
    # Find the active session process and kill its process group + tmux panes.
    kill_info = kill_claude_session(session_id)
    subprocess.run(
        ["tmux", "kill-session", "-t", initial_tmux],
        capture_output=True,
        text=True,
        check=False,
    )
    # Kill any remaining Claude process in the session cwd as best effort.
    try:
        out = subprocess.check_output(
            ["claude", "agents", "--json"], text=True, timeout=10, stderr=subprocess.DEVNULL
        )
        for item in json.loads(out):
            if isinstance(item, dict) and item.get("sessionId") == session_id:
                pid = item.get("pid")
                if isinstance(pid, int):
                    try:
                        os.kill(pid, signal.SIGKILL)
                        kill_info.setdefault("killed_pids", []).append(pid)
                    except OSError:
                        pass
    except Exception:  # noqa: BLE001
        pass
    partial_raw_files = _file_manifest(run_dir / "pre_kill_raw")
    log_event(
        run_dir / "events.jsonl",
        {
            "op": "recovery_kill",
            "arm": arm.upper(),
            "task_id": RECOVERY_TASK["task_id"],
            "claimed_before_kill": claimed,
            "signal": "SIGKILL",
            "unknown_cost": True,
            "unknown_tokens": True,
            "unknown_cost_reason": (
                "SIGKILL interrupted an in-flight native model turn; usage/cost "
                "after the last transcript snapshot is unknown"
            ),
            "partial_raw_files": partial_raw_files,
        },
    )
    wait_s = 12.0 if hybrid else 2.0
    time.sleep(wait_s)
    after_kill_tasks = _task_files_snapshot(session_id)
    after_kill_team = _team_config_snapshot(session_id)
    resume_prompt = recovery_resume_prompt(arm, run_dir, hybrid=hybrid)
    (run_dir / "resume_prompt.txt").write_text(resume_prompt, encoding="utf-8")
    resumed: dict[str, Any] = {}
    if not budget_exceeded:
        cli_state["count"] = 2
        resumed = _launch_native_probe_session(
            arm=arm,
            run_dir=run_dir,
            session_id=session_id,
            prompt=resume_prompt,
            resume=True,
            timeout_s=240.0,
            watchdog=recovery_watchdog,
        )
    if recovery_watchdog.breaches:
        budget_exceeded = True
    resume_wait = resumed.get("wait")
    if isinstance(resume_wait, dict) and resume_wait.get("budget_exceeded"):
        budget_exceeded = True
    recovery_wall_s = round(time.monotonic() - kill_time, 3)
    after_resume_tasks = _task_files_snapshot(session_id)
    after_resume_team = _team_config_snapshot(session_id)
    config = {
        "arm": f"{arm.upper()}_{'hybrid' if hybrid else 'native'}_recovery",
        "run_source": source,
        "session_id": session_id,
        "caps": CAPS_RECOVERY,
        "scripted_restart": True,
        "content_interventions": 1,
        "kill_signal": "SIGKILL",
        "prompt_sha256": sha256_text(prompt),
        "resume_prompt_sha256": sha256_text(resume_prompt),
        "budget_exceeded": budget_exceeded,
        "watchdog_breaches": recovery_watchdog.breaches,
        "unknown_cost": True,
        "unknown_tokens": True,
        "unknown_cost_reason": (
            "SIGKILL interrupted an in-flight native model turn; usage/cost after "
            "the last transcript snapshot is unknown"
        ),
    }
    summary: dict[str, Any] = {
        "arm": config["arm"],
        "source": source,
        "config": config,
        "claimed_before_kill": claimed,
        "budget_exceeded": budget_exceeded,
        "unknown_cost": True,
        "unknown_tokens": True,
        "unknown_cost_reason": config["unknown_cost_reason"],
        "partial_raw_files": partial_raw_files,
        "kill": kill_info,
        "wait_after_kill_s": wait_s,
        "task_files_before_kill": before_tasks,
        "team_before_kill": before_team,
        "task_files_after_kill": after_kill_tasks,
        "team_after_kill": after_kill_team,
        "task_files_after_resume": after_resume_tasks,
        "team_after_resume": after_resume_team,
        "initial_metrics": initial_metrics,
        "resume_wait": resumed.get("wait"),
        "resume_metrics": resumed.get("metrics"),
        "resume_final_metrics": resumed.get("final_metrics"),
        "recovery_wall_s": recovery_wall_s,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    if hybrid:
        native_result = (
            {
                "metrics": resumed.get("metrics"),
                "final_metrics": resumed.get("final_metrics"),
                "wait": resumed.get("wait"),
            }
            if resumed
            else None
        )
        _collect_hybrid(run_dir, out_dir, source, config, native_result=native_result)
        # merge hybrid summary with recovery metadata
        hybrid_summary = json.loads((out_dir / "run_summary.json").read_text(encoding="utf-8"))
        hybrid_summary["recovery"] = summary
        hybrid_summary["unknown_cost"] = True
        hybrid_summary["unknown_tokens"] = True
        hybrid_summary["unknown_cost_reason"] = config["unknown_cost_reason"]
        save_json(out_dir / "run_summary.json", hybrid_summary)
    else:
        save_json(out_dir / "recovery_summary.json", summary)
        save_json(
            out_dir / "run_summary.json",
            {
                "arm": config["arm"],
                "source": source,
                "config": config,
                "recovery": summary,
            },
        )
    # Copy native raw snapshots for redaction/commit (raw kept locally by harness
    # path recorded in summary; sanitized copies under out_dir/sanitized_native).
    raw_dest = out_dir / "native_raw"
    if raw_dest.exists():
        shutil.rmtree(raw_dest)
    if (run_dir / "after_resume_raw").is_dir():
        shutil.copytree(run_dir / "after_resume_raw", raw_dest)
    pre_dest = out_dir / "pre_kill_raw"
    if pre_dest.exists():
        shutil.rmtree(pre_dest)
    if (run_dir / "pre_kill_raw").is_dir():
        shutil.copytree(run_dir / "pre_kill_raw", pre_dest)
    if (run_dir / "events.jsonl").is_file():
        shutil.copy2(run_dir / "events.jsonl", out_dir / "recovery_events.jsonl")
    ev_src = run_dir / "evidence"
    if ev_src.is_dir():
        shutil.copytree(ev_src, out_dir / "evidence", dirs_exist_ok=True)
    validate_outputs(out_dir, recovery=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["A", "B", "C"], required=True)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    run_dir = Path(args.run_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    source = git_info()
    if args.arm == "B":
        return run_arm_b(run_dir, out_dir, recovery=True, source=source)
    return run_native_recovery(args.arm, run_dir, out_dir, source=source)


if __name__ == "__main__":
    raise SystemExit(main())
