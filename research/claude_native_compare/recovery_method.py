"""Structured R1 recovery-probe methodology helpers (pure, testable)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

TASK_ID = "R1_recovery_probe"


def _text_matches_task(value: Any, task_id: str) -> bool:
    """Match only the exact canonical task id token, never broad words."""
    if not isinstance(value, str) or not task_id:
        return False
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(task_id)}(?![A-Za-z0-9_])"
    return re.search(pattern, value) is not None


def parse_task_root_claim(task_root: Path | None, task_id: str = TASK_ID) -> dict[str, Any]:
    """Inspect structured Claude task JSON files for a claimed R1 task."""
    evidence: list[dict[str, Any]] = []
    if task_root is None or not task_root.is_dir():
        return {"observed": False, "source": "task_files", "files_scanned": 0, "evidence": evidence}
    files = sorted(task_root.glob("*.json"))
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        candidates = [data] if isinstance(data, dict) else []
        for item in candidates:
            subject = item.get("subject") or item.get("title") or ""
            description = item.get("description") or item.get("prompt") or ""
            item_id = item.get("id") or item.get("taskId") or ""
            matches = (
                _text_matches_task(subject, task_id)
                or _text_matches_task(description, task_id)
                or str(item_id) == task_id
            )
            if not matches:
                continue
            status = str(item.get("status") or "")
            owner = item.get("owner")
            claimed = status == "in_progress" or bool(owner)
            if claimed:
                evidence.append(
                    {
                        "file": path.name,
                        "task_id": item_id,
                        "subject": subject,
                        "status": status,
                        "owner": owner,
                    }
                )
    return {
        "observed": bool(evidence),
        "source": "task_files",
        "files_scanned": len(files),
        "evidence": evidence,
    }


def parse_transcript_claim(
    transcript_path: Path | None, task_id: str = TASK_ID
) -> dict[str, Any]:
    """Inspect structured TaskCreate/TaskUpdate tool_use blocks only.

    Plain prompt/assistant text mentioning R1 or 'in_progress' is ignored to
    avoid the old substring false-positive heuristic.
    """
    evidence: list[dict[str, Any]] = []
    if transcript_path is None or not transcript_path.is_file():
        return {
            "observed": False,
            "source": "transcript_tool_use",
            "files_scanned": 0,
            "evidence": evidence,
        }
    for line in transcript_path.read_text(
        encoding="utf-8", errors="replace"
    ).splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "assistant":
            continue
        message = event.get("message") or {}
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            name = block.get("name")
            if name not in ("TaskCreate", "TaskUpdate"):
                continue
            inp = block.get("input")
            if not isinstance(inp, dict):
                continue
            subject = inp.get("subject") or ""
            description = inp.get("description") or ""
            item_id = inp.get("taskId") or inp.get("id") or ""
            matches = (
                _text_matches_task(subject, task_id)
                or _text_matches_task(description, task_id)
                or str(item_id) == task_id
            )
            if not matches:
                continue
            status = str(inp.get("status") or "")
            owner = inp.get("owner")
            claimed = status == "in_progress" or bool(owner)
            if claimed:
                evidence.append(
                    {
                        "tool": name,
                        "taskId": item_id,
                        "subject": subject,
                        "status": status,
                        "owner": owner,
                    }
                )
    return {
        "observed": bool(evidence),
        "source": "transcript_tool_use",
        "files_scanned": 1,
        "evidence": evidence,
    }


def parse_hybrid_claim(
    events_path: Path | None, task_id: str = TASK_ID
) -> dict[str, Any]:
    evidence: list[dict[str, Any]] = []
    if events_path is None or not events_path.is_file():
        return {"observed": False, "source": "hybrid_events", "files_scanned": 0, "evidence": evidence}
    for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("op") == "claim" and event.get("task_id") == task_id:
            owner = event.get("owner") or event.get("agent_id")
            evidence.append(
                {
                    "agent_id": event.get("agent_id"),
                    "owner": event.get("owner"),
                    "fence": event.get("fence"),
                    "revision": event.get("revision"),
                    "attempt": event.get("attempt"),
                    "has_owner": bool(owner),
                }
            )
    return {
        "observed": bool(evidence),
        "source": "hybrid_events",
        "files_scanned": 1,
        "evidence": evidence,
    }


def structured_native_claim_observation(
    *,
    arm: str,
    task_id: str = TASK_ID,
    task_root: Path | None = None,
    transcript_path: Path | None = None,
    hybrid_events_path: Path | None = None,
) -> dict[str, Any]:
    if arm.upper() == "C":
        result = parse_hybrid_claim(hybrid_events_path, task_id)
        return result
    task_result = parse_task_root_claim(task_root, task_id)
    if task_result["observed"]:
        return task_result
    return parse_transcript_claim(transcript_path, task_id)


def kill_methodology(
    *,
    claimed: bool,
    budget_exceeded_before_kill: bool = False,
    kill_phase: str,
    resume_mode: str,
    attempted_resume: bool = True,
) -> dict[str, Any]:
    if claimed:
        kill_reason = "claim_observed"
    elif budget_exceeded_before_kill:
        kill_reason = "budget_exceeded_before_claim"
    else:
        kill_reason = "fallback_no_claim_observed"
    limitations: list[str] = []
    if not claimed:
        limitations.append(
            "kill fired without structured claim observation; not a valid crash-after-claim probe"
        )
    if budget_exceeded_before_kill:
        limitations.append("budget exceeded before claim observation")
    return {
        "kill_reason": kill_reason,
        "probe_valid": bool(claimed and not budget_exceeded_before_kill),
        "probe_validity_limitations": limitations,
        "kill_phase": kill_phase,
        "resume_mode": resume_mode,
        "session_continuity": resume_mode == "same_session_resume",
        "attempted_resume": attempted_resume,
    }
