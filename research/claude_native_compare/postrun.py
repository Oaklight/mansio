#!/usr/bin/env python3
"""Post-run deterministic evidence validation for all arms."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from research.claude_native_compare.evidence_contract import validate_evidence
from research.claude_native_compare.workload import TASK_ORDER


def _expected_tasks(recovery: bool) -> list[str]:
    return ["R1_recovery_probe"] if recovery else list(TASK_ORDER)


def _load_json(path: Path) -> tuple[Any, str | None]:
    try:
        return json.loads(path.read_text(encoding="utf-8")), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"invalid JSON: {exc}"


def validate_outputs(out_dir: Path, *, recovery: bool = False) -> dict[str, Any]:
    """Validate every expected task's evidence artifact or evidence JSON file."""
    out_dir = out_dir.resolve()
    evidence_dir = out_dir / "evidence"
    artifacts_dir = out_dir / "artifacts"
    expected = _expected_tasks(recovery)
    tasks: dict[str, Any] = {}
    present = 0
    invalid_tasks: list[str] = []
    missing: list[str] = []
    for task_id in expected:
        kind = "synthesis" if task_id == "T8_synthesis" else "literature"
        record: dict[str, Any] = {
            "task_id": task_id,
            "kind": kind,
            "present": False,
            "source": None,
            "errors": [],
        }
        if kind == "synthesis":
            # Synthesis deliverable is report markdown; evidence wrapper optional.
            candidates = [
                ("evidence_file", evidence_dir / f"{task_id}.json"),
                ("artifact_markdown", artifacts_dir / f"{task_id}.md"),
                ("report_markdown", out_dir / "report.md"),
            ]
        else:
            # Literature tasks require their own validated evidence JSON; a
            # report.md never substitutes for missing evidence.
            candidates = [
                ("evidence_file", evidence_dir / f"{task_id}.json"),
                ("artifact_json", artifacts_dir / f"{task_id}.json"),
            ]
        for source, path in candidates:
            if not path.is_file():
                continue
            record["present"] = True
            record["source"] = source
            if source == "artifact_markdown" or source == "report_markdown":
                if source == "report_markdown" and record.get("source") not in (
                    None,
                    "report_markdown",
                ):
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                record["report_chars"] = len(text.strip())
                if len(text.strip()) < 200:
                    record["errors"].append(
                        "report markdown shorter than 200 chars"
                    )
                break
            data, load_error = _load_json(path)
            if load_error is not None:
                record["errors"].append(load_error)
                break
            payload = data
            if isinstance(data, dict) and isinstance(data.get("result"), dict):
                payload = data["result"]
                record["unwrapped_result"] = True
            if not isinstance(payload, dict):
                record["errors"].append("evidence JSON is not an object")
                break
            record["errors"] = validate_evidence(
                kind, payload, expected_task_id=task_id
            )
            break
        if record["present"]:
            present += 1
        else:
            missing.append(task_id)
        if record["errors"]:
            invalid_tasks.append(task_id)
        tasks[task_id] = record
    summary = {
        "expected_count": len(expected),
        "present_count": present,
        "missing": missing,
        "invalid_tasks": invalid_tasks,
        "all_present": not missing,
        "all_valid": not missing and not invalid_tasks,
        "tasks": tasks,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "postrun_validation.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    summary_path = out_dir / "run_summary.json"
    if summary_path.is_file():
        try:
            data = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data["postrun_validation"] = summary
                summary_path.write_text(
                    json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        except (OSError, json.JSONDecodeError):
            pass
    return summary
