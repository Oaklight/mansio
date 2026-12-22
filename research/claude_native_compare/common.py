"""Shared helpers for the three-arm Claude-native/Mansio/hybrid comparison."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from research.claude_native_compare.workload import (
    ACCESS_DATE,
    OBJECTIVE,
    OUTPUT_SCHEMA,
    PROJECTS,
    TASK_ORDER,
    TASKS,
)

ROOT = Path(__file__).resolve().parents[2]
RESULTS = Path(__file__).resolve().parent / "results"
RESULTS_ITERATION2 = Path(__file__).resolve().parent / "results_iteration2"
PROJECT_ROOT_PYTHONPATH = f"{ROOT / 'src'}:{ROOT}"


def task_table() -> str:
    parts: list[str] = []
    for tid in TASK_ORDER:
        t = TASKS[tid]
        deps = ", ".join(t["dependencies"]) or "none"
        parts.append(
            f"- {tid} | project {t['project']} ({PROJECTS[t['project']]}) | "
            f"dependencies: {deps} | {t['title']}\n  {t['prompt']}"
        )
    return "\n".join(parts)


def common_rules(*, recovery: bool = False) -> str:
    if recovery:
        budget = (
            "one research worker/teammate plus one lead context; wall <= 300s; "
            "total budget <= 20 API turns, <= 150,000 tokens, <= $2.00 "
            "gateway-reported cost, <= 4 CLI invocations"
        )
    else:
        budget = (
            "at most 3 concurrent research workers/teammates; wall <= 900s; "
            "total budget <= 80 API turns, <= 750,000 tokens, <= $8.00 "
            "gateway-reported cost, <= 12 CLI invocations"
        )
    return (
        "Matched constraints for this arm: requested model `sonnet`; context has "
        "no CLAUDE.md/skills/MCP (`--safe-mode --strict-mcp-config`); research "
        f"tool is Bash (use curl/git to fetch and verify primary sources; no "
        f"web-search tool); {budget}; stop and summarize if near a cap. "
        f"Access date is {ACCESS_DATE}. Never fabricate URLs, commits, paths, "
        "dates, or claims. Repository `commit` values must be a verified full "
        "40-char lowercase hex SHA or the exact string `unverified`; placeholder-"
        "shaped strings, short prefixes, non-hex text, and free text are rejected "
        "by validation, and 40-hex commits are existence-checked by the post-run "
        "citation audit. "
        "Return `subtasks: []` (fixed matched workload). Run the shared evidence "
        "validator before marking a task complete or publishing; fix all errors. "
        "Work only inside the assigned run directory; do not edit repository "
        "files or other worktrees. Fetch actual GitHub source/docs; do not rely "
        "on memory for pinned commits/code paths."
    )


def output_rules() -> str:
    return (
        "Evidence JSON schema (single shared contract for all arms):\n"
        + OUTPUT_SCHEMA
        + "\nEach literature evidence JSON must contain task_id, kind, project, "
        "summary, >=1 finding with real fetched GitHub/docs URL and required "
        "fields, >=1 repository entry with repo/url/full-40-hex-commit-or-"
        "unverified/ref/source_paths/comparison fields/gaps, notes_markdown, "
        "messages (allowed recipients), and subtasks: []. Synthesis output must "
        "contain task_id, kind, project, summary, report_markdown (>=200 chars), "
        "messages, and subtasks: []. Run the shared validate_evidence.py on each "
        "file and fix all errors before completion."
    )


def native_team_prompt(arm: str, run_dir: Path, *, hybrid: bool = False) -> str:
    run_dir = run_dir.resolve()
    lines = [
        f"You are the team lead in matched experiment Arm {arm} "
        + ("(hybrid: Claude native intra-team messages + Mansio durable "
           "cross-project state)." if hybrid else
           "(Claude-native Agent Teams/Task tools/SendMessage coordination)."),
        "",
        "OBJECTIVE:",
        OBJECTIVE,
        "",
        "FIXED MATCHED WORKLOAD TASKS (same work in arms A/B/C; decomposition "
        "is predeclared, coordination differs):",
        task_table(),
        "",
        common_rules(),
        "",
        "REQUIRED TEAM BEHAVIOR:",
        "- Spawn exactly three named teammates using the Agent tool with the "
        "`name` field: `alpha`, `beta`, and `gamma` (subagent_type "
        "general-purpose). Do not spawn more than three teammates.",
        "- Use the native Task tools: TaskCreate for all T1..T8 (include task "
        "id, project, prompt and dependencies in description/metadata), "
        "TaskUpdate addBlockedBy to encode T8 depending on T1..T7, and "
        "TaskUpdate owner/status for assignment/claims/reassignment. Use "
        "TaskList/TaskGet to inspect. Use SendMessage for intra-team "
        "coordination, questions, evidence summaries, and reassignment.",
        "- Ensure teammates work across both projects P1 and P2 (multi-project "
        "overlap); track project tags in task descriptions/evidence.",
        "- Do not perform repository/literature research yourself except the "
        "synthesis task; delegate T1..T7 to alpha/beta/gamma. If a teammate "
        "is unavailable/stuck, reassign its task via TaskUpdate/message; never "
        "fabricate fallback evidence and never write or overwrite T1..T7 "
        "evidence files yourself (teammates own those files).",
        "- Teammates must fetch/verify sources with Bash curl/git and return "
        "the evidence JSON schema below; ask each teammate to write its full "
        "evidence JSON to `<run_dir>/evidence/<task_id>.json` using Bash "
        "(e.g. python3 -c) and send a concise summary via SendMessage.",
        f"- Before reporting a task complete, every teammate MUST run: "
        f"`python3 {run_dir / 'validate_evidence.py'} "
        f"{run_dir / 'evidence'}/<task_id>.json --task <task_id>` and fix all "
        "reported errors. Do not use placeholder/short commit strings; use a "
        "verified full 40-char hex SHA or exact `unverified`.",
        f"- Before starting T8 synthesis, the lead MUST run "
        f"`python3 {run_dir / 'validate_evidence.py'} {run_dir / 'evidence'}/<task_id>.json "
        f"--task <task_id>` for all T1..T7 and confirm all pass; do not "
        "synthesize from invalid/missing evidence.",
        "- After T1..T7 are complete, create/claim/complete T8 synthesis from "
        "their evidence and write the complete final markdown review to "
        "`<run_dir>/report.md` using Bash. Include a comparison matrix, "
        "verified citations, design lessons, Related Work notes, and gaps; "
        "state verification status accurately (do not claim URLs/paths/commits "
        "were verified unless they passed validation/fetch).",
        "- Finish with a short final message listing completed task IDs, "
        "teammates/ownership, and paths written. Do not end early while any "
        "T1..T8 task is unfinished.",
        "",
        output_rules(),
        "",
        f"Run directory: {run_dir}",
        f"Evidence directory: {run_dir / 'evidence'}",
        f"Final report path: {run_dir / 'report.md'}",
        f"Evidence validator: python3 {run_dir / 'validate_evidence.py'}",
    ]
    if hybrid:
        db = run_dir / "hybrid.db"
        cas = run_dir / "hybrid_cas"
        events = run_dir / "hybrid_events.jsonl"
        claims = run_dir / "hybrid_claims"
        cli = (
            f"bash {run_dir / 'hybrid_cli.sh'} "
            f"--db {db} --cas {cas} --events {events} --claims-dir {claims}"
        )
        lines.extend(
            [
                "",
                "HYBRID DURABLE CROSS-PROJECT STATE (Mansio v1; one native team, "
                "cross-team not tested):",
                "Native Task tools/messages are for intra-team coordination "
                "only; durable task ownership, leases, fences, ACKs, dependency "
                "gating, and evidence artifacts MUST be recorded through the "
                "Mansio CLI below (each agent uses its own --agent id and "
                "runs these commands with Bash). Dependencies are enforced by "
                "the CLI: `next` only returns a ready task whose dependencies "
                "are ACKed. Save evidence JSON to a file, then publish it:",
                f"  {cli} status",
                f"  {cli} next --agent <alpha|beta|gamma>",
                f"  {cli} publish --agent <name> --task <task_id> --content-file <file>",
                f"  {cli} release --agent <name> --task <task_id>",
                f"  {cli} next --agent lead --task T8_synthesis",
                f"  {cli} publish --agent lead --task T8_synthesis "
                "--content-file <synthesis.json>",
                "T1..T7 are claimed only by alpha/beta/gamma; the lead must "
                "not claim T1..T7. For T8 synthesis, the lead must use "
                "`next --agent lead --task T8_synthesis` (dependencies T1..T7 "
                "must already be ACKed) and then `publish --agent lead --task "
                "T8_synthesis --content-file <synthesis.json>`; save a JSON "
                "object with the synthesis schema (`report_markdown` field) "
                "to that file. The CLI validates the schema and publishes the "
                "markdown report_markdown. Claim/ACK failures are logged; "
                "retry `next`/publish or tell the lead. After T1..T8 are ACKed "
                "in Mansio, write `<run_dir>/report.md` as well and return "
                "the final summary.",
            ]
        )
    return "\n".join(lines) + "\n"


def recovery_prompt(arm: str, run_dir: Path, *, hybrid: bool = False) -> str:
    from research.claude_native_compare.workload import RECOVERY_TASK

    run_dir = run_dir.resolve()
    base = [
        f"You are the team lead in the bounded recovery probe for Arm {arm}.",
        "Workload (one short task):",
        json.dumps(RECOVERY_TASK, indent=2, ensure_ascii=False),
        common_rules(recovery=True),
        "Coordination requirements:",
        "- Arm A: create one native shared task R1_recovery_probe (TaskCreate), "
        "spawn exactly one named teammate `alpha` via Agent with name field, "
        "assign/let alpha claim it with TaskUpdate, and have alpha fetch/verify "
        "the repo with Bash and write evidence JSON to "
        f"`{run_dir}/evidence/R1_recovery_probe.json` and final report to "
        f"`{run_dir}/report.md`. Wait for alpha and finish.",
        "- Arm C hybrid: create one native shared task R1_recovery_probe, spawn "
        "one named teammate `alpha`, and have alpha claim/publish via the "
        "hybrid CLI (same `--agent alpha`, same db/cas/events/claims dirs under "
        f"{run_dir}) plus native SendMessage. Write report.md at the end.",
        f"Before reporting completion, run `python3 {run_dir / 'validate_evidence.py'} "
        f"{run_dir / 'evidence'}/R1_recovery_probe.json --task R1_recovery_probe` "
        "and fix all errors; repository commit must be full 40-hex or exact unverified.",
        output_rules(),
        f"Run directory: {run_dir}",
    ]
    if hybrid:
        db = run_dir / "hybrid.db"
        cas = run_dir / "hybrid_cas"
        events = run_dir / "hybrid_events.jsonl"
        claims = run_dir / "hybrid_claims"
        cli = (
            f"bash {run_dir / 'hybrid_cli.sh'} "
            f"--db {db} --cas {cas} --events {events} --claims-dir {claims} "
            "--lease-ms 10000"
        )
        base.extend(
            [
                "Hybrid CLI:",
                f"  {cli} next --agent alpha --task R1_recovery_probe",
                f"  {cli} publish --agent alpha --task R1_recovery_probe --content-file <file>",
                f"  {cli} status",
            ]
        )
    return "\n".join(base) + "\n"


def recovery_resume_prompt(arm: str, run_dir: Path, *, hybrid: bool = False) -> str:
    run_dir = run_dir.resolve()
    lines = [
        f"You are resuming the interrupted Arm {arm} recovery probe after a "
        "simulated process/session restart (SIGKILL). Inspect native TaskList "
        "and any surviving teammate state; in-process teammates may have "
        "stopped. Reassign/respawn a named teammate if needed and complete "
        "R1_recovery_probe (verify openai/swarm repo/commit via Bash curl/git, "
        "write evidence JSON and report).",
        f"Run directory: {run_dir}",
        "Do not perform unrelated work; finish R1_recovery_probe and report.",
    ]
    lines.extend(
        [
            f"Evidence validator: python3 {run_dir / 'validate_evidence.py'} "
            f"{run_dir / 'evidence'}/R1_recovery_probe.json --task "
            "R1_recovery_probe (fix all errors before reporting completion).",
        ]
    )
    if hybrid:
        cli = (
            f"bash {run_dir / 'hybrid_cli.sh'} "
            f"--db {run_dir / 'hybrid.db'} --cas {run_dir / 'hybrid_cas'} "
            f"--events {run_dir / 'hybrid_events.jsonl'} "
            f"--claims-dir {run_dir / 'hybrid_claims'} --lease-ms 10000"
        )
        lines.extend(
            [
                "Arm C hybrid durable state: inspect Mansio with "
                f"`{cli} status`. If R1_recovery_probe is still claimed by a "
                "dead owner, wait/reclaim via `next --agent <alpha|beta|gamma> "
                "--task R1_recovery_probe` after lease expiry (or have another "
                "agent claim); have the claiming agent publish evidence JSON "
                "via `publish --agent <alpha|beta|gamma> --task "
                "R1_recovery_probe --content-file <file>` and confirm status "
                "acked.",
            ]
        )
    return "\n".join(lines) + "\n"


def install_run_helpers(run_dir: Path, *, hybrid: bool = True) -> dict[str, str]:
    """Install the shared evidence validator and hybrid CLI wrapper into run_dir.

    The wrapper hides harness/home paths from generated prompts so raw and
    sanitized prompt hashes match, and sets the strict evidence-contract gate.
    """
    run_dir = run_dir.resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    validator_src = Path(__file__).resolve().parent / "evidence_contract.py"
    validator_dst = run_dir / "validate_evidence.py"
    shutil.copy2(validator_src, validator_dst)
    paths = {"validator": str(validator_dst)}
    wrapper = run_dir / "hybrid_cli.sh"
    script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"export PYTHONPATH={shlex.quote(PROJECT_ROOT_PYTHONPATH)}\n"
        "export MANSIO_EVIDENCE_CONTRACT_V2=1\n"
        'exec python3 -m research.claude_native_compare.hybrid_cli "$@"\n'
    )
    wrapper.write_text(script, encoding="utf-8")
    wrapper.chmod(0o755)
    paths["hybrid_cli"] = str(wrapper)
    return paths


def slug_for_workdir(work_dir: Path) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", str(work_dir.resolve()))


def transcript_path(work_dir: Path, session_id: str) -> Path:
    return Path.home() / ".claude" / "projects" / slug_for_workdir(work_dir) / f"{session_id}.jsonl"


def _iter_messages(path: Path):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            yield json.loads(line)
        except json.JSONDecodeError:
            continue


def collect_native_metrics(work_dir: Path, session_id: str) -> dict[str, Any]:
    """Parse native lead + teammate transcripts without modifying them."""
    base = transcript_path(work_dir, session_id)
    lead_dir = base.with_suffix("")
    subagent_files = sorted((lead_dir / "subagents").glob("agent-*.jsonl"))
    files = [base] + subagent_files
    models: set[str] = set()
    usage_totals: dict[str, int] = {}
    tool_calls: dict[str, int] = {}
    assistant_turns = 0
    duplicate_assistant_events = 0
    synthetic_assistant_events = 0
    total_cost_usd: float | None = None
    unknown_cost: bool | None = None
    last_assistant_text = ""
    send_messages: list[dict[str, Any]] = []
    task_ops: list[dict[str, Any]] = []
    per_file: dict[str, Any] = {}
    for path in files:
        if not path.is_file():
            continue
        file_stats = {"assistant_turns": 0, "tools": {}, "tokens": 0}
        seen_message_ids: set[str] = set()
        for event in _iter_messages(path):
            if event.get("type") == "cost-state":
                if isinstance(event.get("totalCostUSD"), (int, float)):
                    total_cost_usd = float(event["totalCostUSD"])
                if isinstance(event.get("hasUnknownModelCost"), bool):
                    unknown_cost = event["hasUnknownModelCost"]
            if event.get("type") != "assistant":
                continue
            message = event.get("message") or {}
            if isinstance(message, dict) and message.get("model") == "<synthetic>":
                synthetic_assistant_events += 1
                continue
            message_key = message.get("id") if isinstance(message, dict) else None
            if not isinstance(message_key, str) or not message_key:
                message_key = str(event.get("uuid") or "")
            already_counted = bool(message_key and message_key in seen_message_ids)
            if already_counted:
                # One API response is logged as separate thinking/text/tool_use
                # transcript events sharing message.id and usage. Count the API
                # turn and tokens once; still scan every content fragment.
                duplicate_assistant_events += 1
            else:
                if message_key:
                    seen_message_ids.add(message_key)
                assistant_turns += 1
                file_stats["assistant_turns"] += 1
                if isinstance(message.get("model"), str):
                    models.add(message["model"])
                usage = message.get("usage") or {}
                tokens = 0
                if isinstance(usage, dict):
                    for key, value in usage.items():
                        if isinstance(value, int):
                            usage_totals[key] = usage_totals.get(key, 0) + value
                            if key in (
                                "input_tokens",
                                "output_tokens",
                                "cache_creation_input_tokens",
                                "cache_read_input_tokens",
                            ):
                                tokens += value
                file_stats["tokens"] += tokens
            content = message.get("content")
            if isinstance(content, list):
                texts = []
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "text" and isinstance(block.get("text"), str):
                        texts.append(block["text"])
                    if block.get("type") == "tool_use":
                        name = str(block.get("name") or "")
                        tool_calls[name] = tool_calls.get(name, 0) + 1
                        file_stats["tools"][name] = file_stats["tools"].get(name, 0) + 1
                        inp = block.get("input") or {}
                        if name == "SendMessage" and isinstance(inp, dict):
                            send_messages.append(
                                {
                                    "to": inp.get("to"),
                                    "summary": inp.get("summary"),
                                    "message_chars": len(str(inp.get("message") or "")),
                                    "file": path.name,
                                }
                            )
                        if name in (
                            "TaskCreate",
                            "TaskUpdate",
                            "TaskList",
                            "TaskGet",
                        ) and isinstance(inp, dict):
                            task_ops.append(
                                {
                                    "tool": name,
                                    "taskId": inp.get("taskId"),
                                    "subject": inp.get("subject"),
                                    "status": inp.get("status"),
                                    "owner": inp.get("owner"),
                                    "file": path.name,
                                }
                            )
                if texts:
                    last_assistant_text = "\n".join(texts)
        per_file[path.name] = file_stats
    tokens_total = sum(
        usage_totals.get(k, 0)
        for k in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        )
    )
    return {
        "transcript_exists": base.is_file(),
        "lead_transcript": str(base),
        "subagent_transcript_count": len(subagent_files),
        "assistant_turns": assistant_turns,
        "duplicate_assistant_events": duplicate_assistant_events,
        "synthetic_assistant_events_skipped": synthetic_assistant_events,
        "models": sorted(models),
        "usage": usage_totals,
        "tokens_total": tokens_total,
        "gateway_cost_usd": total_cost_usd,
        "has_unknown_model_cost": unknown_cost,
        "tool_calls": tool_calls,
        "send_messages": send_messages,
        "task_ops": task_ops,
        "last_assistant_text": last_assistant_text,
        "per_file": per_file,
    }


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def env_with_pythonpath() -> dict[str, str]:
    env = os.environ.copy()
    parts = [str(ROOT / "src"), str(ROOT)]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def safe_extract_json(text: str) -> dict[str, Any] | None:
    from research.background.swarm import parse_json_object

    return parse_json_object(text)


__all__ = [
    "ACCESS_DATE",
    "OBJECTIVE",
    "PROJECTS",
    "RESULTS",
    "RESULTS_ITERATION2",
    "ROOT",
    "TASKS",
    "TASK_ORDER",
    "collect_native_metrics",
    "common_rules",
    "env_with_pythonpath",
    "install_run_helpers",
    "native_team_prompt",
    "output_rules",
    "recovery_prompt",
    "recovery_resume_prompt",
    "safe_extract_json",
    "save_json",
    "slug_for_workdir",
    "task_table",
    "transcript_path",
]
