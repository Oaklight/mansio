#!/usr/bin/env python3
"""Shared deterministic evidence contract for iteration 2 (all arms).

Self-contained (stdlib only) so a copy can be placed in each run directory and
invoked by agents through Bash.  One contract is used by:
- A/C prompt OUTPUT_SCHEMA (generated from these rules),
- B worker validation and C hybrid_cli publish validation,
- post-run validation for all arms.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

ALLOWED_RECIPIENTS = frozenset(
    {
        "coordinator",
        "lead",
        "peer",
        "alpha",
        "beta",
        "gamma",
        "worker-1",
        "worker-2",
        "worker-3",
        "auditor",
    }
)
TASK_META = {
    "T1_durable_workflows": ("P1", "literature"),
    "T2_message_brokers": ("P1", "literature"),
    "T3_distributed_actors": ("P1", "literature"),
    "T4_durability_primitives": ("P1", "literature"),
    "T5_multi_agent_frameworks": ("P2", "literature"),
    "T6_minimalist_swarms": ("P2", "literature"),
    "T7_agent_protocols": ("P2", "literature"),
    "T8_synthesis": ("BOTH", "synthesis"),
    "R1_recovery_probe": ("P2", "literature"),
}
REPO_FIELDS = (
    "execution_model",
    "durable_state",
    "claim_lease_ack",
    "agent_membership",
    "dynamic_delegation",
    "dependency_graph",
    "crash_recovery",
    "multi_host_topology",
    "agent_communication",
)
FINDING_FIELDS = ("source_title", "url", "date_text", "claim", "relevance", "accessed")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}\Z")


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_messages(result: dict[str, Any], errors: list[str]) -> None:
    if "messages" not in result:
        errors.append("missing messages list")
        return
    messages = result.get("messages")
    if not isinstance(messages, list):
        errors.append("messages must be a list")
        return
    for index, item in enumerate(messages):
        if not isinstance(item, dict):
            errors.append(f"message {index} is not an object")
            continue
        recipient = item.get("recipient")
        if not isinstance(recipient, str) or recipient not in ALLOWED_RECIPIENTS:
            errors.append(
                f"message {index} has unsupported recipient {recipient!r}; "
                f"allowed: {sorted(ALLOWED_RECIPIENTS)}"
            )
        if not _nonempty_text(item.get("text")):
            errors.append(f"message {index} missing text")


def _validate_subtasks(result: dict[str, Any], errors: list[str]) -> None:
    if "subtasks" not in result:
        errors.append("missing subtasks list (return subtasks: [])")
        return
    subtasks = result.get("subtasks")
    if not isinstance(subtasks, list):
        errors.append("subtasks must be a list")
    elif subtasks:
        errors.append(
            "fixed matched workload: subtasks must be empty (return subtasks: [])"
        )


def validate_evidence(
    kind: str,
    result: Any,
    *,
    expected_task_id: str | None = None,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(result, dict):
        return ["result must be a JSON object"]
    raw_kind = result.get("kind")
    if not _nonempty_text(raw_kind):
        errors.append("missing kind")
    elif raw_kind not in ("literature", "synthesis"):
        errors.append(f"invalid kind {raw_kind!r}")
    elif raw_kind != kind:
        errors.append(f"kind {raw_kind!r} does not match expected {kind!r}")
    task_id = result.get("task_id")
    task_id_known = isinstance(task_id, str) and task_id in TASK_META
    if not _nonempty_text(task_id):
        errors.append("missing task_id")
    elif not task_id_known:
        errors.append(f"unknown task_id {task_id!r}")
    elif expected_task_id is not None and task_id != expected_task_id:
        errors.append(f"task_id {task_id!r} does not match expected {expected_task_id!r}")
    if task_id_known:
        expected_kind = TASK_META[task_id][1]
        if kind != expected_kind:
            errors.append(f"task {task_id} requires kind {expected_kind!r}, got {kind!r}")
        expected_project = TASK_META[task_id][0]
        if result.get("project") != expected_project:
            errors.append(
                f"project {result.get('project')!r} does not match {expected_project!r}"
            )
    if not _nonempty_text(result.get("summary")):
        errors.append("missing summary")
    if task_id_known and result.get("project") not in ("P1", "P2", "BOTH"):
        errors.append("missing or invalid project")
    if kind == "literature":
        findings = result.get("findings")
        if not isinstance(findings, list) or not findings:
            errors.append("literature requires at least one finding")
        else:
            github_url_found = False
            for index, finding in enumerate(findings):
                if not isinstance(finding, dict):
                    errors.append(f"finding {index} is not an object")
                    continue
                for key in FINDING_FIELDS:
                    if not _nonempty_text(finding.get(key)):
                        errors.append(f"finding {index} missing {key}")
                url = finding.get("url")
                if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    errors.append(f"finding {index} has invalid URL")
                elif any(
                    host in url
                    for host in ("github.com", "api.github.com", "githubusercontent.com")
                ):
                    github_url_found = True
            if not github_url_found:
                errors.append(
                    "literature requires at least one fetched GitHub evidence URL"
                )
        repositories = result.get("repositories")
        if not isinstance(repositories, list) or not repositories:
            errors.append("literature requires at least one repository entry")
        else:
            for index, repo in enumerate(repositories):
                if not isinstance(repo, dict):
                    errors.append(f"repository {index} is not an object")
                    continue
                if not _nonempty_text(repo.get("repo")):
                    errors.append(f"repository {index} missing repo")
                repo_url = repo.get("url")
                if not _nonempty_text(repo_url) or not str(repo_url).startswith(
                    ("http://", "https://")
                ):
                    errors.append(f"repository {index} missing or invalid url")
                commit = repo.get("commit")
                if not isinstance(commit, str) or not commit.strip():
                    errors.append(f"repository {index} missing commit")
                elif commit.strip() == "unverified":
                    pass
                elif not COMMIT_RE.fullmatch(commit.strip()):
                    errors.append(
                        f"repository {index} commit {commit!r} must be a full 40-char "
                        "lowercase hex SHA or exact 'unverified'; placeholders/short "
                        "prefixes/free text are rejected"
                    )
                if not _nonempty_text(repo.get("ref")):
                    errors.append(f"repository {index} missing ref")
                paths = repo.get("source_paths")
                if (
                    not isinstance(paths, list)
                    or not paths
                    or not all(_nonempty_text(p) for p in paths)
                ):
                    errors.append(f"repository {index} missing non-empty source_paths")
                for field in REPO_FIELDS:
                    if not _nonempty_text(repo.get(field)):
                        errors.append(f"repository {index} missing {field}")
                gaps = repo.get("gaps")
                if not isinstance(gaps, list) or not all(
                    isinstance(g, str) and bool(g.strip()) for g in gaps
                ):
                    errors.append(
                        f"repository {index} gaps must be a list of strings (may be empty)"
                    )
        if not _nonempty_text(result.get("notes_markdown")):
            errors.append("missing notes_markdown")
    elif kind == "synthesis":
        if task_id is not None and task_id != "T8_synthesis":
            errors.append("synthesis task_id must be T8_synthesis")
        if not _nonempty_text(result.get("report_markdown")) or len(
            str(result.get("report_markdown")).strip()
        ) < 200:
            errors.append("synthesis requires report_markdown text (>=200 chars)")
    else:
        errors.append(f"unknown kind {kind!r}")
    _validate_messages(result, errors)
    _validate_subtasks(result, errors)
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file")
    parser.add_argument("--task", default=None)
    args = parser.parse_args(argv)
    path = Path(args.file)
    if not path.is_file():
        print(json.dumps({"ok": False, "errors": [f"file not found: {path}"]}))
        return 1
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "errors": [f"invalid JSON: {exc}"]}))
        return 1
    task_id = args.task or (data.get("task_id") if isinstance(data, dict) else None)
    kind = TASK_META.get(str(task_id), ("", ""))[1]
    if kind not in ("literature", "synthesis"):
        kind = (
            data.get("kind")
            if isinstance(data, dict) and data.get("kind") in ("literature", "synthesis")
            else "literature"
        )
    errors = validate_evidence(kind, data, expected_task_id=task_id)
    print(json.dumps({"ok": not errors, "task_id": task_id, "errors": errors}, sort_keys=True))
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
