#!/usr/bin/env python3
"""Executable Mansio-backed background literature research swarm.

Coordination uses real Mansio v1 SQLite WAL Mailbox rows, typed Envelope
bodies, fenced leases/renewals/ACKs, atomic ACK+successor enqueue, and
LocalCas artifacts.  Each worker is a separate slow worker process; CLI model
calls are made by ``claude -p`` (Claude Code headless) and every model call's
stdout/usage/cost is saved in raw call files.

This script does not pretend to be a production deployment.  The initial
objective is published by the harness/user; decomposition, claiming, research,
evidence publication, messaging, and synthesis are performed by workers.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Claim, Mailbox, OutgoingMessage, StaleFence

BOARD = "board"
COORDINATOR = "coordinator"
AUDITOR = "auditor"
AGENTS = ("worker-1", "worker-2", "worker-3")
OBJECTIVE_ID = "objective"
INBOX_PREFIX = "agents/"
MAX_SUBTASKS = 12

OBJECTIVE_PROMPT = """\
You are the first worker claiming a single open-ended background literature
and open-source repository research objective in a Mansio durable-coordination
experiment.  Decompose the objective below into durable research tasks that
OTHER worker agents can claim.  The workers have a restricted Bash tool that
may run curl/git commands; they have no web-search tool and must fetch and
verify sources themselves.

Objective:
{objective}

Required coverage (investigate actual open-source GitHub repositories, not only
papers or product docs; verify repository names/tags/commits and inspect actual
architecture/source/docs):
- durable execution / workflow systems: temporalio/temporal, Cadence
- message brokers: nats-io/nats-server (JetStream), rabbitmq/rabbitmq-server
- distributed actor systems: ray-project/ray, akka/akka
- multi-agent coordination frameworks: microsoft/autogen, langchain-ai/langgraph,
  OpenAI Swarm (verify availability), plus GitHub searches for direct comparators
  such as crewAIInc/crewAI
- shared-queue / minimalist agent-swarm systems: discover and verify relevant
  open-source comparators via GitHub search (e.g. crewAIInc/crewAI and other
  minimal swarms; verify names and availability)
- agent protocols: modelcontextprotocol/specification (MCP), google-a2a/A2A
  (A2A; verify canonical repo name/org)

Return ONLY one JSON object (no markdown fence, no prose) with this exact shape:
{{
  "summary": "short decomposition summary",
  "subtasks": [
    {{"task_id": "lowercase-slug", "kind": "literature", "title": "...",
      "prompt": "specific repository+literature research question, repos to inspect, required code-path/commit evidence and deliverables",
      "dependencies": []}},
    {{"task_id": "synthesis", "kind": "synthesis", "title": "...",
      "prompt": "aggregate all evidence artifacts into a cited review with comparison matrix and design lessons",
      "dependencies": ["all literature task ids"]}}
  ],
  "messages": [{{"recipient": "coordinator", "text": "decomposition note"}}]
}}

Rules:
- Create 6-8 high-value deep-dive literature tasks (prioritize depth over a
  broad superficial list; group closely related systems), plus one `synthesis`
  task whose dependencies list every literature task id.
- Each literature task prompt must instruct the worker to pin each inspected
  GitHub repo to a verified commit SHA and/or tag; record code paths and
  evidence URLs; and compare execution model, durable state, claim/lease/ack,
  agent membership, dynamic delegation, dependency graph, crash recovery,
  multi-host topology, and agent-to-agent communication; and identify gaps.
- Literature task prompts must tell workers to fetch and verify primary GitHub
  source/docs and 2-4 primary sources via curl/git, to include URL + date or
  commit + precise claim + relevance, and never to fabricate citations.
- Keep prompts concise and bounded (the worker has a small call budget).
"""

LITERATURE_PROMPT = """\
You are {agent_id}, a worker in a Mansio durable-coordination literature and
open-source architecture study.  You claimed task `{task_id}`.  Fetch and
verify primary sources yourself: your Bash tool may run curl/git commands (for
example `curl -L --max-time 20 -sS <url>` or `git ls-remote <repo-url>`; you
may pipe curl output to simple filters).  Do not cite a URL, commit, tag, or
code path unless you fetched it during this turn.  Inspect actual GitHub
repositories and source/docs, not only marketing pages.  For every repository
you deep-dive, pin the verified commit SHA and/or tag, quote the code path or
README/doc path, and record evidence URLs (prefer commit-pinned GitHub or
raw.githubusercontent URLs).  Record publication/update dates only when the
page supports them, otherwise "undated".  Access date is {access_date}.

Task specification:
{task_json}

Original objective:
{objective}

Peer/inbox notes:
{inbox}

Return ONLY one JSON object (no markdown fence, no prose):
{{
  "task_id": "{task_id}",
  "kind": "literature",
  "project": "{project}",
  "summary": "one-paragraph synthesis for this task",
  "findings": [
    {{"source_title": "...", "url": "https://github.com/... or docs URL",
      "date_text": "date/tag/commit or undated",
      "claim": "precise claim supported by the fetched source/code path",
      "relevance": "why it matters for Mansio / durable coordination",
      "accessed": "{access_date}"}}
  ],
  "repositories": [
    {{"repo": "owner/name", "url": "https://github.com/owner/name",
      "commit": "verified full 40-char lowercase hex SHA or exact 'unverified'",
      "ref": "tag/branch if verified",
      "source_paths": ["path/to/file:lines"],
      "execution_model": "...", "durable_state": "...",
      "claim_lease_ack": "...", "agent_membership": "...",
      "dynamic_delegation": "...", "dependency_graph": "...",
      "crash_recovery": "...", "multi_host_topology": "...",
      "agent_communication": "...", "gaps": ["..."]
    }}
  ],
  "notes_markdown": "markdown notes with citations, comparison observations and caveats",
  "subtasks": [],
  "messages": [{{"recipient": "coordinator", "text": "evidence summary"}}]
}}
Include 2-4 verified findings and at least one verified repository deep-dive
when your task names GitHub repos.  This is a fixed matched workload: do not
create follow-up subtasks; return `"subtasks": []` and put remaining
verification gaps in the repository `gaps` field and `notes_markdown`.
"""

SYNTHESIS_PROMPT = """\
You are {agent_id}, a worker in a Mansio durable-coordination literature and
open-source architecture study.  You claimed synthesis task `{task_id}`.  All
dependency evidence artifacts are included below.  Aggregate them into a
complete, honest literature and repository review draft with real citations
only from the supplied evidence.  Do not invent sources, commits, paths, or
dates; flag uncertainty or missing coverage.  Access date is {access_date}.

Task specification:
{task_json}

Original objective:
{objective}

Peer/inbox notes:
{inbox}

Dependency evidence:
{evidence}

Return ONLY one JSON object (no markdown fence, no prose):
{{
  "task_id": "{task_id}",
  "kind": "synthesis",
  "project": "BOTH",
  "summary": "short executive summary",
  "report_markdown": "# ... full markdown review with sections, repository comparison matrix (repo, pinned commit/tag, execution model, durable state, claim/lease/ack, membership, delegation, dependency graph, crash recovery, multi-host topology, agent communication, gaps), citation table (URL, date/commit, precise claim, relevance), design lessons for Mansio, Related Work notes for mansio-paper, gaps and caveats ...",
  "messages": [{{"recipient": "coordinator", "text": "synthesis complete"}}],
  "subtasks": []
}}
"""


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def log_event(path: Path, event: dict[str, Any]) -> None:
    """Append one JSONL event using an advisory file lock across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "ts_ms": now_ms(),
        "host": socket.gethostname(),
        "pid": os.getpid(),
        **event,
    }
    line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def task_body(spec: dict[str, Any]) -> str:
    return Envelope(text=json.dumps(spec, sort_keys=True, ensure_ascii=False)).to_body()


def parse_task_message(message_body: str) -> dict[str, Any]:
    envelope = Envelope.from_body(message_body)
    spec = json.loads(envelope.text)
    if not isinstance(spec, dict) or not spec.get("task_id"):
        raise ValueError("task envelope text is not a task JSON object")
    return spec


def parse_json_object(text: str) -> dict[str, Any] | None:
    """Extract the first valid JSON object from model text."""
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and len(obj) > 1:
            return obj
    return None


_TASK_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")


def validate_subtask_entries(
    subtasks: object, *, allowed_kinds: tuple[str, ...]
) -> list[str]:
    errors: list[str] = []
    if not isinstance(subtasks, list):
        return ["subtasks must be a list"]
    if len(subtasks) > MAX_SUBTASKS:
        errors.append("too many subtasks")
    seen: set[str] = set()
    for entry in subtasks:
        if not isinstance(entry, dict):
            errors.append("subtask entry must be an object")
            continue
        tid = entry.get("task_id")
        if not isinstance(tid, str) or not _TASK_ID_RE.fullmatch(tid):
            errors.append(f"invalid subtask id {tid!r}")
            continue
        if tid in seen or tid == OBJECTIVE_ID:
            errors.append(f"duplicate/reserved subtask id {tid!r}")
        seen.add(tid)
        if entry.get("kind") not in allowed_kinds:
            errors.append(f"invalid subtask kind for {tid!r}")
        if not isinstance(entry.get("title"), str) or not entry["title"].strip():
            errors.append(f"missing title for {tid!r}")
        if not isinstance(entry.get("prompt"), str) or len(entry["prompt"].strip()) < 20:
            errors.append(f"missing prompt for {tid!r}")
        if not isinstance(entry.get("dependencies"), list):
            errors.append(f"missing dependencies list for {tid!r}")
    return errors


def validate_result(
    kind: str,
    result: dict[str, Any],
    *,
    expected_task_id: str | None = None,
    strict_contract: bool | None = None,
) -> list[str]:
    if strict_contract is None:
        strict_contract = os.environ.get("MANSIO_EVIDENCE_CONTRACT_V2", "") in (
            "1",
            "true",
            "TRUE",
            "yes",
        )
    if strict_contract and kind in ("literature", "synthesis"):
        from research.claude_native_compare.evidence_contract import (
            validate_evidence,
        )

        return validate_evidence(kind, result, expected_task_id=expected_task_id)
    errors: list[str] = []
    if kind == "objective":
        subtasks = result.get("subtasks")
        if not isinstance(subtasks, list) or len(subtasks) < 3:
            errors.append("objective requires a non-empty subtasks list")
        else:
            seen: set[str] = set()
            kinds: list[str] = []
            ids: set[str] = set()
            for entry in subtasks:
                if not isinstance(entry, dict):
                    errors.append("subtask entry must be an object")
                    continue
                tid = entry.get("task_id")
                if not isinstance(tid, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", tid):
                    errors.append(f"invalid subtask id {tid!r}")
                    continue
                if tid in seen or tid == OBJECTIVE_ID:
                    errors.append(f"duplicate/reserved subtask id {tid!r}")
                seen.add(tid)
                ids.add(tid)
                if entry.get("kind") not in ("literature", "synthesis"):
                    errors.append(f"invalid subtask kind for {tid!r}")
                if not isinstance(entry.get("title"), str) or not entry["title"].strip():
                    errors.append(f"missing title for {tid!r}")
                if not isinstance(entry.get("prompt"), str) or len(entry["prompt"].strip()) < 20:
                    errors.append(f"missing prompt for {tid!r}")
                if not isinstance(entry.get("dependencies"), list):
                    errors.append(f"missing dependencies list for {tid!r}")
                kinds.append(str(entry.get("kind")))
            if len(subtasks) > MAX_SUBTASKS:
                errors.append("too many subtasks")
            if "synthesis" not in kinds:
                errors.append("objective must include a synthesis task")
            lit_ids = {
                e.get("task_id") for e in subtasks
                if isinstance(e, dict) and e.get("kind") == "literature"
            }
            synth = next(
                (e for e in subtasks if isinstance(e, dict) and e.get("kind") == "synthesis"),
                None,
            )
            if isinstance(synth, dict) and lit_ids:
                deps = synth.get("dependencies") or []
                missing = sorted(lit_ids - set(deps))
                if missing:
                    errors.append(f"synthesis misses literature deps: {missing}")
    elif kind == "literature":
        findings = result.get("findings")
        if not isinstance(findings, list) or not findings:
            errors.append("literature requires at least one finding")
        else:
            github_url_found = False
            for index, finding in enumerate(findings):
                if not isinstance(finding, dict):
                    errors.append(f"finding {index} is not an object")
                    continue
                url = finding.get("url")
                if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                    errors.append(f"finding {index} has invalid URL")
                elif any(
                    host in url
                    for host in ("github.com", "api.github.com", "githubusercontent.com")
                ):
                    github_url_found = True
                for key in ("source_title", "claim", "date_text", "relevance"):
                    if not isinstance(finding.get(key), str) or not finding[key].strip():
                        errors.append(f"finding {index} missing {key}")
            if not github_url_found:
                errors.append("literature requires at least one fetched GitHub evidence URL")
        repositories = result.get("repositories")
        if repositories is not None and not isinstance(repositories, list):
            errors.append("repositories must be a list when present")
        if result.get("subtasks") is not None:
            errors.extend(
                validate_subtask_entries(
                    result.get("subtasks"), allowed_kinds=("literature",)
                )
            )
    elif kind == "synthesis":
        report = result.get("report_markdown")
        if not isinstance(report, str) or len(report.strip()) < 200:
            errors.append("synthesis requires report_markdown text")
    else:
        errors.append(f"unknown task kind {kind!r}")
    messages = result.get("messages")
    if messages is not None:
        if not isinstance(messages, list):
            errors.append("messages must be a list")
        else:
            for index, item in enumerate(messages):
                if not isinstance(item, dict):
                    errors.append(f"message {index} is not an object")
                    continue
                if item.get("recipient") not in (COORDINATOR, *AGENTS, AUDITOR):
                    errors.append(f"message {index} has unsupported recipient")
                if not isinstance(item.get("text"), str) or not item["text"].strip():
                    errors.append(f"message {index} missing text")
    return errors


def dependencies_satisfied(mailbox: Mailbox, dependencies: list[str]) -> bool:
    for dep_id in dependencies:
        message = mailbox.get(str(dep_id))
        if message is None or message.status != "acked":
            return False
    return True


def claimable_tasks(mailbox: Mailbox) -> list[tuple[Any, dict[str, Any]]]:
    result: list[tuple[Any, dict[str, Any]]] = []
    for message in mailbox.list_messages(recipient=BOARD, status="pending"):
        try:
            spec = parse_task_message(message.body)
        except (ValueError, json.JSONDecodeError):
            continue
        deps = spec.get("dependencies") or []
        if isinstance(deps, list) and dependencies_satisfied(mailbox, [str(d) for d in deps]):
            result.append((message, spec))
    return result


def inbox_text(mailbox: Mailbox, agent_id: str) -> str:
    notes: list[str] = []
    for message in mailbox.list_messages(recipient=f"{INBOX_PREFIX}{agent_id}")[-6:]:
        try:
            envelope = Envelope.from_body(message.body)
            text = envelope.text
        except ValueError:
            text = message.body
        notes.append(f"- from {message.sender} (msg {message.id}): {text[:800]}")
    return "\n".join(notes) if notes else "(none)"


def load_objective_prompt(mailbox: Mailbox) -> str:
    objective_message = mailbox.get(OBJECTIVE_ID)
    if objective_message is not None:
        try:
            spec = parse_task_message(objective_message.body)
            return str(spec.get("prompt") or spec.get("objective") or "")
        except (ValueError, json.JSONDecodeError):
            pass
    return "See task specification."


def dependency_evidence(
    mailbox: Mailbox, cas: LocalCas, agent_id: str, dependencies: list[str]
) -> str:
    chunks: list[str] = []
    for dep_id in dependencies:
        message = mailbox.get(str(dep_id))
        if message is None or not message.result:
            chunks.append(f"### {dep_id}\n(missing result)\n")
            continue
        try:
            result = json.loads(message.result)
            ref = ArtifactRef.from_json(result["artifact"])
            raw = cas.resolve(ref, caller=agent_id)
            content = raw.decode("utf-8", errors="replace")
        except Exception as exc:  # noqa: BLE001
            chunks.append(f"### {dep_id}\n(could not resolve artifact: {exc})\n")
            continue
        if len(content) > 24_000:
            content = content[:24_000] + "\n...[truncated]\n"
        chunks.append(f"### {dep_id} (sha256 {ref.digest})\n{content}\n")
    return "\n".join(chunks)


def build_prompt(
    *,
    agent_id: str,
    spec: dict[str, Any],
    mailbox: Mailbox,
    cas: LocalCas,
    access_date: str,
    constraints: str = "",
) -> str:
    kind = str(spec.get("kind"))
    task_id = str(spec.get("task_id"))
    objective = load_objective_prompt(mailbox)
    inbox = inbox_text(mailbox, agent_id)
    if kind == "objective":
        prompt = OBJECTIVE_PROMPT.format(objective=str(spec.get("prompt", "")))
    else:
        task_json = json.dumps(spec, sort_keys=True, ensure_ascii=False, indent=2)
        if kind == "synthesis":
            evidence = dependency_evidence(
                mailbox, cas, agent_id, [str(d) for d in spec.get("dependencies") or []]
            )
            prompt = SYNTHESIS_PROMPT.format(
                agent_id=agent_id,
                task_id=task_id,
                task_json=task_json,
                objective=objective,
                inbox=inbox,
                evidence=evidence,
                access_date=access_date,
            )
        else:
            prompt = LITERATURE_PROMPT.format(
                agent_id=agent_id,
                task_id=task_id,
                task_json=task_json,
                objective=objective,
                inbox=inbox,
                access_date=access_date,
                project=str(spec.get("project") or ""),
            )
    extra = constraints or os.environ.get("MANSIO_B_CONSTRAINTS", "")
    if extra.strip():
        prompt = prompt.rstrip() + "\n\nAdditional matched constraints:\n" + extra.strip() + "\n"
    return prompt


def _session_transcript_path(work_dir: Path, session_id: str) -> Path:
    slug = re.sub(r"[^A-Za-z0-9]", "-", str(work_dir.resolve()))
    return Path.home() / ".claude" / "projects" / slug / f"{session_id}.jsonl"


def _transcript_message_models(work_dir: Path, session_id: str) -> dict[str, Any]:
    """Read authoritative message.model values from a persisted CLI transcript."""
    path = _session_transcript_path(work_dir, session_id)
    if not path.is_file():
        return {
            "transcript_path": str(path),
            "transcript_exists": False,
            "message_models": [],
        }
    models: set[str] = set()
    seen: set[str] = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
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
        if message.get("model") == "<synthetic>":
            continue
        key = (
            message.get("id")
            if isinstance(message.get("id"), str)
            else str(event.get("uuid") or "")
        )
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        if isinstance(message.get("model"), str):
            models.add(message["model"])
    return {
        "transcript_path": str(path),
        "transcript_exists": True,
        "transcript_sha256": sha256_bytes(path.read_bytes()),
        "message_models": sorted(models),
    }


def real_claude_call(
    prompt: str,
    *,
    agent_id: str,
    task_id: str,
    args: argparse.Namespace,
    attempt: int,
    calls_dir: Path,
    events_path: Path,
    persist_session: bool | None = None,
) -> dict[str, Any]:
    """Run one Claude Code CLI turn and save raw stdout/stderr and prompt."""
    calls_dir.mkdir(parents=True, exist_ok=True)
    if persist_session is None:
        persist_session = os.environ.get("MANSIO_PERSIST_SESSION", "") in (
            "1",
            "true",
            "TRUE",
            "yes",
        )
    session_id: str | None = None
    session_mode = "none"
    if persist_session:
        work_dir = calls_dir / f"{agent_id}-session"
        work_dir.mkdir(parents=True, exist_ok=True)
        session_file = calls_dir / f"{agent_id}.session_id"
        existing_id = (
            session_file.read_text(encoding="utf-8").strip()
            if session_file.is_file()
            else ""
        )
        transcript = (
            _session_transcript_path(work_dir, existing_id) if existing_id else None
        )
        if existing_id and transcript is not None and transcript.is_file():
            session_id = existing_id
            session_mode = "resume"
        else:
            session_id = str(uuid.uuid4())
            session_mode = "new"
            session_file.write_text(session_id + "\n", encoding="utf-8")
    else:
        work_dir = calls_dir / f"{agent_id}-{task_id}-{attempt}"
        work_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        args.claude_bin,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--max-turns",
        str(args.max_turns),
        "--tools",
        "Bash",
        "--allowedTools",
        "Bash",
        "--permission-mode",
        "dontAsk",
        "--safe-mode",
        "--strict-mcp-config",
        "--model",
        args.model,
        "--max-budget-usd",
        str(args.max_budget_usd),
    ]
    if session_id is not None:
        if session_mode == "resume":
            cmd.extend(["--resume", session_id])
        else:
            cmd.extend(["--session-id", session_id])
    else:
        cmd.append("--no-session-persistence")
    cost_state_path = calls_dir / f"{agent_id}.cost_state.json"
    previous_cumulative_cost: float | None = None
    if cost_state_path.is_file():
        try:
            state = json.loads(cost_state_path.read_text(encoding="utf-8"))
            value = state.get("cumulative_cost_usd")
            if (
                state.get("session_id") == session_id
                and isinstance(value, (int, float))
            ):
                previous_cumulative_cost = float(value)
        except (OSError, json.JSONDecodeError):
            previous_cumulative_cost = None
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=args.call_timeout_s,
            check=False,
        )
        returncode = proc.returncode
        stdout = proc.stdout
        stderr = proc.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        returncode = 124
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
    elapsed_ms = round((time.monotonic() - started) * 1000, 3)
    parsed: dict[str, Any] | None = None
    try:
        candidate = json.loads(stdout)
        if isinstance(candidate, dict):
            parsed = candidate
    except json.JSONDecodeError:
        parsed = None
    transcript_info = (
        _transcript_message_models(work_dir, session_id)
        if session_id is not None
        else {
            "transcript_path": None,
            "transcript_exists": False,
            "message_models": [],
        }
    )
    parsed_total_cost = parsed.get("total_cost_usd") if parsed else None
    if isinstance(parsed_total_cost, (int, float)):
        cumulative_cost: float | None = float(parsed_total_cost)
        prev_for_delta = previous_cumulative_cost or 0.0
        cost_delta: float | None = round(max(0.0, cumulative_cost - prev_for_delta), 8)
        cost_state_path.write_text(
            json.dumps(
                {
                    "agent_id": agent_id,
                    "session_id": session_id,
                    "cumulative_cost_usd": cumulative_cost,
                },
                sort_keys=True,
            ),
            encoding="utf-8",
        )
    else:
        cumulative_cost = previous_cumulative_cost
        cost_delta = None
    raw_record = {
        "agent_id": agent_id,
        "task_id": task_id,
        "attempt": attempt,
        "command": [part if part != prompt else prompt[:80] + "..." for part in cmd],
        "prompt": prompt,
        "cwd": str(work_dir),
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_ms": elapsed_ms,
        "stdout_text": stdout,
        "stderr_text": stderr,
        "session_id": session_id,
        "session_mode": session_mode,
        "previous_cumulative_cost_usd": previous_cumulative_cost,
        "cost_usd_cumulative": cumulative_cost,
        "cost_usd_delta": cost_delta,
        **transcript_info,
    }
    raw_path = (
        calls_dir
        / f"{agent_id}-{task_id}-attempt{attempt}-{uuid.uuid4().hex[:8]}.json"
    )
    raw_path.write_text(json.dumps(raw_record, indent=2, sort_keys=True), encoding="utf-8")
    usage = parsed.get("usage") if parsed else None
    model_usage = parsed.get("modelUsage") if parsed else None
    result_text = parsed.get("result") if parsed and isinstance(parsed.get("result"), str) else ""
    return {
        "raw_path": str(raw_path),
        "returncode": returncode,
        "timed_out": timed_out,
        "wall_ms": elapsed_ms,
        "parsed": parsed,
        "result_text": result_text,
        "usage": usage if isinstance(usage, dict) else {},
        "model_usage": model_usage if isinstance(model_usage, dict) else {},
        "cost_usd": cost_delta,
        "cost_usd_cumulative": cumulative_cost,
        "previous_cumulative_cost_usd": previous_cumulative_cost,
        "is_error": bool(parsed.get("is_error")) if parsed else True,
        "subtype": parsed.get("subtype") if parsed else "unparsed",
        "num_turns": parsed.get("num_turns") if parsed else None,
        "requested_model": args.model,
        "session_id": session_id,
        "session_mode": session_mode,
        **transcript_info,
    }


def _make_outgoing(
    *,
    agent_id: str,
    claim: Claim,
    result: dict[str, Any],
    kind: str,
    artifact: ArtifactRef,
    subtasks: list[dict[str, Any]],
    task_id: str,
) -> tuple[list[OutgoingMessage], list[str], list[str]]:
    outgoing: list[OutgoingMessage] = []
    subtask_ids: list[str] = []
    message_ids: list[str] = []
    for index, entry in enumerate(subtasks):
        if not isinstance(entry, dict):
            continue
        sub_id = str(entry["task_id"])
        if sub_id in (task_id, OBJECTIVE_ID) or not _TASK_ID_RE.fullmatch(sub_id):
            continue
        spec = {
            "task_id": sub_id,
            "kind": str(entry.get("kind") or "literature"),
            "title": str(entry.get("title") or sub_id),
            "prompt": str(entry.get("prompt") or ""),
            "dependencies": [str(d) for d in (entry.get("dependencies") or [])],
            "parent": task_id,
            "origin_agent": agent_id,
            "created_ms": now_ms(),
        }
        outgoing.append(
            OutgoingMessage(
                recipient=BOARD,
                sender=agent_id,
                message_id=sub_id,
                body=task_body(spec),
            )
        )
        subtask_ids.append(sub_id)
    messages = result.get("messages") or []
    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        recipient = str(message.get("recipient") or "")
        text = str(message.get("text") or "")
        from research.claude_native_compare.evidence_contract import (
            ALLOWED_RECIPIENTS,
        )

        if recipient not in ALLOWED_RECIPIENTS or not text:
            continue
        msg_id = f"{task_id}-msg-{index}"
        body = Envelope(text=text, artifact=artifact, hop=0).to_body()
        outgoing.append(
            OutgoingMessage(
                recipient=f"{INBOX_PREFIX}{recipient}",
                sender=agent_id,
                message_id=msg_id,
                body=body,
            )
        )
        message_ids.append(msg_id)
    return outgoing, subtask_ids, message_ids


def _start_lease_heartbeat(
    *,
    db_path: str,
    events_path: Path,
    claim: Claim,
    lease_ms: int,
) -> tuple[threading.Event, threading.Thread, dict[str, Any], threading.Lock]:
    """Renew a claim lease in the background while a model call is in flight."""
    stop = threading.Event()
    state: dict[str, Any] = {"claim": claim, "error": None}
    lock = threading.Lock()
    interval = max(1.0, min(lease_ms / 3000.0, 30.0))

    def loop() -> None:
        box = Mailbox(db_path)
        try:
            while not stop.wait(interval):
                with lock:
                    current = state["claim"]
                try:
                    renewed = box.renew(current, lease_ms=lease_ms)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        state["error"] = str(exc)
                    log_event(
                        events_path,
                        {
                            "op": "renew_heartbeat_error",
                            "owner": current.owner,
                            "task_id": current.message_id,
                            "fence": current.fence,
                            "revision": current.revision,
                            "error": str(exc),
                        },
                    )
                    break
                with lock:
                    state["claim"] = renewed
                log_event(
                    events_path,
                    {
                        "op": "renew_heartbeat",
                        "owner": renewed.owner,
                        "task_id": renewed.message_id,
                        "fence": renewed.fence,
                        "revision": renewed.revision,
                        "lease_until_ms": renewed.lease_until_ms,
                    },
                )
        finally:
            box.close()

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return stop, thread, state, lock


def run_worker(
    args: argparse.Namespace,
    *,
    claude_call: Callable[..., dict[str, Any]] | None = None,
) -> int:
    mailbox = Mailbox(args.db)
    cas = LocalCas(args.cas_root, db_path=args.db)
    events_path = Path(args.events)
    owner = f"{args.agent}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    access_date = dt.date.today().isoformat()
    log_event(
        events_path,
        {
            "op": "worker_start",
            "agent_id": args.agent,
            "owner": owner,
            "requested_model": args.model,
            "lease_ms": args.lease_ms,
        },
    )
    started = time.monotonic()
    claims_made = 0
    try:
        while time.monotonic() - started < args.worker_timeout_s:
            board_messages = mailbox.list_messages(recipient=BOARD)
            if board_messages and all(m.status == "acked" for m in board_messages):
                break
            if not any(m.status in ("pending", "claimed") for m in board_messages):
                break
            report = mailbox.recover_expired(recipient=BOARD)
            if report.requeued or report.dead:
                log_event(
                    events_path,
                    {
                        "op": "recover_expired",
                        "agent_id": args.agent,
                        "owner": owner,
                        "requeued": report.requeued,
                        "dead": report.dead,
                    },
                )
            candidates = claimable_tasks(mailbox)
            if not candidates:
                time.sleep(args.poll_s)
                continue
            candidate, spec = candidates[0]
            claim = mailbox.claim_specific(
                candidate.id, BOARD, owner, lease_ms=args.lease_ms
            )
            if claim is None:
                log_event(
                    events_path,
                    {
                        "op": "claim_race_lost",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": candidate.id,
                    },
                )
                time.sleep(args.poll_s)
                continue
            claims_made += 1
            kind = str(spec.get("kind") or "literature")
            dependencies = [str(d) for d in (spec.get("dependencies") or [])]
            log_event(
                events_path,
                {
                    "op": "claim",
                    "agent_id": args.agent,
                    "owner": owner,
                    "task_id": claim.message_id,
                    "message_id": claim.message_id,
                    "parent_task_id": spec.get("parent"),
                    "kind": kind,
                    "dependencies": dependencies,
                    "fence": claim.fence,
                    "revision": claim.revision,
                    "attempt": claim.attempt,
                    "lease_until_ms": claim.lease_until_ms,
                },
            )
            inbox_messages = mailbox.list_messages(recipient=f"{INBOX_PREFIX}{args.agent}")
            log_event(
                events_path,
                {
                    "op": "inbox_read",
                    "agent_id": args.agent,
                    "owner": owner,
                    "task_id": claim.message_id,
                    "messages": [m.id for m in inbox_messages],
                },
            )
            prompt = build_prompt(
                agent_id=args.agent,
                spec=spec,
                mailbox=mailbox,
                cas=cas,
                access_date=access_date,
            )
            result: dict[str, Any] | None = None
            validation_errors: list[str] = []
            working_prompt = prompt
            hb_stop, hb_thread, hb_state, hb_lock = _start_lease_heartbeat(
                db_path=args.db,
                events_path=events_path,
                claim=claim,
                lease_ms=args.lease_ms,
            )
            for attempt in range(1, args.parse_retries + 1):
                if claude_call is not None:
                    call = claude_call(
                        working_prompt,
                        agent_id=args.agent,
                        task_id=claim.message_id,
                        attempt=attempt,
                    )
                else:
                    call = real_claude_call(
                        working_prompt,
                        agent_id=args.agent,
                        task_id=claim.message_id,
                        args=args,
                        attempt=attempt,
                        calls_dir=Path(args.calls_dir),
                        events_path=events_path,
                    )
                usage = call.get("usage") or {}
                reported_models = sorted((call.get("model_usage") or {}).keys())
                log_event(
                    events_path,
                    {
                        "op": "model_call",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "kind": kind,
                        "attempt": attempt,
                        "model": args.model,
                        "reported_models": reported_models,
                        "message_models": call.get("message_models"),
                        "session_id": call.get("session_id"),
                        "transcript_path": call.get("transcript_path"),
                        "transcript_sha256": call.get("transcript_sha256"),
                        "num_turns": call.get("num_turns"),
                        "is_error": call.get("is_error"),
                        "subtype": call.get("subtype"),
                        "returncode": call.get("returncode"),
                        "timed_out": call.get("timed_out"),
                        "wall_ms": call.get("wall_ms"),
                        "usage": usage,
                        "tokens_total": (
                            int(usage.get("input_tokens", 0) or 0)
                            + int(usage.get("output_tokens", 0) or 0)
                            + int(usage.get("cache_creation_input_tokens", 0) or 0)
                            + int(usage.get("cache_read_input_tokens", 0) or 0)
                            if usage
                            else 0
                        ),
                        "cost_usd": call.get("cost_usd"),
                        "cost_usd_cumulative": call.get("cost_usd_cumulative"),
                        "previous_cumulative_cost_usd": call.get(
                            "previous_cumulative_cost_usd"
                        ),
                        "session_mode": call.get("session_mode"),
                        "raw_path": str(call.get("raw_path", "")),
                        "prompt_sha256": sha256_text(working_prompt),
                    },
                )
                text = call.get("result_text") or ""
                parsed = call.get("parsed")
                if not text and isinstance(parsed, dict) and isinstance(parsed.get("result"), str):
                    text = parsed["result"]
                candidate_result = parse_json_object(text) if text else None
                if candidate_result is None:
                    validation_errors = ["model result is not a JSON object"]
                else:
                    validation_errors = validate_result(
                        kind, candidate_result, expected_task_id=claim.message_id
                    )
                if not validation_errors and candidate_result is not None:
                    result = candidate_result
                    break
                log_event(
                    events_path,
                    {
                        "op": "validation_error",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "attempt": attempt,
                        "errors": validation_errors,
                    },
                )
                working_prompt += (
                    "\nYour previous response was invalid for these reasons: "
                    + "; ".join(validation_errors)
                    + "\nReturn ONLY the corrected JSON object."
                )
            hb_stop.set()
            hb_thread.join(timeout=5)
            if isinstance(hb_state.get("claim"), Claim):
                claim = hb_state["claim"]
            if result is None:
                error_result = {
                    "kind": kind,
                    "status": "error",
                    "errors": validation_errors,
                    "summary": "worker failed to produce valid JSON",
                }
                error_json = json.dumps(error_result, sort_keys=True)
                try:
                    claim = mailbox.renew(claim, lease_ms=args.lease_ms)
                    log_event(
                        events_path,
                        {
                            "op": "renew",
                            "agent_id": args.agent,
                            "owner": owner,
                            "task_id": claim.message_id,
                            "fence": claim.fence,
                            "revision": claim.revision,
                            "lease_until_ms": claim.lease_until_ms,
                        },
                    )
                    acked = mailbox.ack(claim, result=error_json)
                    log_event(
                        events_path,
                        {
                            "op": "ack",
                            "agent_id": args.agent,
                            "owner": owner,
                            "task_id": acked.id,
                            "status": acked.status,
                            "fence": claim.fence,
                            "revision": claim.revision,
                            "ack_revision": acked.revision,
                            "outcome": "error",
                            "errors": validation_errors,
                        },
                    )
                except Exception as exc:  # noqa: BLE001
                    log_event(
                        events_path,
                        {
                            "op": "stale_fence",
                            "agent_id": args.agent,
                            "owner": owner,
                            "task_id": claim.message_id,
                            "fence": claim.fence,
                            "revision": claim.revision,
                            "error": str(exc),
                        },
                    )
                continue

            try:
                claim = mailbox.renew(claim, lease_ms=args.lease_ms)
                log_event(
                    events_path,
                    {
                        "op": "renew",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "fence": claim.fence,
                        "revision": claim.revision,
                        "lease_until_ms": claim.lease_until_ms,
                    },
                )
            except (StaleFence, Exception) as exc:  # noqa: BLE001
                log_event(
                    events_path,
                    {
                        "op": "stale_fence",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "fence": claim.fence,
                        "revision": claim.revision,
                        "error": str(exc),
                    },
                )
                time.sleep(args.poll_s)
                continue

            if kind == "synthesis":
                report_markdown = str(result.get("report_markdown") or "")
                payload = report_markdown.encode("utf-8")
                media_type = "text/markdown"
            elif kind == "objective":
                payload = json.dumps(result, indent=2, sort_keys=True).encode("utf-8")
                media_type = "application/json"
            else:
                evidence_payload = {
                    "task_id": claim.message_id,
                    "agent_id": args.agent,
                    "spec": spec,
                    "result": result,
                }
                payload = json.dumps(evidence_payload, indent=2, sort_keys=True).encode("utf-8")
                media_type = "application/json"
            readers = [COORDINATOR, AUDITOR, *AGENTS, "lead"]
            artifact = cas.publish(
                payload,
                media_type=media_type,
                producer=args.agent,
                task=claim.message_id,
                base_revision=str(claim.revision),
                readers=readers,
            )
            log_event(
                events_path,
                {
                    "op": "artifact_publish",
                    "agent_id": args.agent,
                    "owner": owner,
                    "task_id": claim.message_id,
                    "artifact_digest": artifact.digest,
                    "artifact_uri": artifact.uri,
                    "artifact_size": artifact.size,
                    "media_type": media_type,
                    "base_revision": str(claim.revision),
                    "readers": readers,
                    "producer": artifact.producer,
                },
            )
            subtasks = result.get("subtasks") or []
            if not isinstance(subtasks, list):
                subtasks = []
            if kind == "synthesis":
                subtasks = []
            outgoing, subtask_ids, message_ids = _make_outgoing(
                agent_id=args.agent,
                claim=claim,
                result=result,
                kind=kind,
                artifact=artifact,
                subtasks=subtasks,
                task_id=claim.message_id,
            )
            findings = result.get("findings") if isinstance(result.get("findings"), list) else []
            ack_payload = {
                "status": "ok",
                "kind": kind,
                "summary": str(result.get("summary") or ""),
                "artifact": artifact.to_json(),
                "findings_count": len(findings),
                "subtasks": subtask_ids,
                "message_ids": message_ids,
            }
            try:
                acked = mailbox.ack_with_messages(
                    claim,
                    result=json.dumps(ack_payload, sort_keys=True),
                    next_messages=outgoing,
                )
            except Exception as exc:  # noqa: BLE001
                log_event(
                    events_path,
                    {
                        "op": "stale_fence",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "fence": claim.fence,
                        "revision": claim.revision,
                        "error": str(exc),
                    },
                )
                continue
            if subtask_ids:
                log_event(
                    events_path,
                    {
                        "op": "task_decompose",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "subtask_ids": subtask_ids,
                        "dependencies": {
                            sid: [
                                str(d)
                                for d in next(
                                    (
                                        e.get("dependencies") or []
                                        for e in subtasks
                                        if isinstance(e, dict)
                                        and str(e.get("task_id")) == sid
                                    ),
                                    [],
                                )
                            ]
                            for sid in subtask_ids
                        },
                        "fence": claim.fence,
                        "revision": claim.revision,
                    },
                )
            for msg_id in message_ids:
                log_event(
                    events_path,
                    {
                        "op": "message_send",
                        "agent_id": args.agent,
                        "owner": owner,
                        "task_id": claim.message_id,
                        "message_id": msg_id,
                        "artifact_digest": artifact.digest,
                    },
                )
            log_event(
                events_path,
                {
                    "op": "ack",
                    "agent_id": args.agent,
                    "owner": owner,
                    "task_id": acked.id,
                    "status": acked.status,
                    "fence": claim.fence,
                    "revision": claim.revision,
                    "ack_revision": acked.revision,
                    "ack_fence": acked.fence,
                    "outcome": "ok",
                    "artifact_digest": artifact.digest,
                },
            )
        log_event(
            events_path,
            {
                "op": "worker_exit",
                "agent_id": args.agent,
                "owner": owner,
                "claims_made": claims_made,
            },
        )
    finally:
        mailbox.close()
    return 0


def _git_info(root: Path) -> dict[str, Any]:
    def git(*args: str) -> str:
        try:
            return subprocess.check_output(
                ["git", "-C", str(root), *args], text=True, timeout=10
            ).strip()
        except Exception:  # noqa: BLE001
            return "unknown"

    status = git("status", "--porcelain")
    return {
        "head": git("rev-parse", "HEAD"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "dirty": bool(status),
    }


def _safe_filename(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", value)
    if not safe or safe in (".", ".."):
        return "task"
    return safe


def export_run(run_dir: Path, out_dir: Path) -> dict[str, Any]:
    # Capture source state before writing generated outputs into the worktree.
    source_info = _git_info(Path(__file__).resolve().parents[2])
    preserved_config: dict[str, Any] | None = None
    run_config_path = run_dir / "run_config.json"
    existing_summary_path = out_dir / "run_summary.json"
    if run_config_path.is_file():
        try:
            loaded = json.loads(run_config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                preserved_config = loaded
        except (OSError, json.JSONDecodeError):
            preserved_config = None
    if preserved_config is None and existing_summary_path.is_file():
        try:
            loaded_summary = json.loads(existing_summary_path.read_text(encoding="utf-8"))
            if isinstance(loaded_summary, dict) and isinstance(
                loaded_summary.get("config"), dict
            ):
                preserved_config = loaded_summary["config"]
        except (OSError, json.JSONDecodeError):
            preserved_config = None
    mailbox = Mailbox(run_dir / "swarm.db")
    cas = LocalCas(run_dir / "cas", db_path=run_dir / "swarm.db")
    out_dir.mkdir(parents=True, exist_ok=True)
    tasks: list[dict[str, Any]] = []
    artifact_dir = out_dir / "artifacts"
    artifact_dir.mkdir(exist_ok=True)
    for message in mailbox.list_messages(recipient=BOARD):
        try:
            spec = parse_task_message(message.body)
        except Exception:  # noqa: BLE001
            spec = {"task_id": message.id, "kind": "invalid"}
        parsed_result: dict[str, Any] | None = None
        if message.result:
            try:
                parsed_result = json.loads(message.result)
            except json.JSONDecodeError:
                parsed_result = {"raw": message.result}
        artifact_info: dict[str, Any] | None = None
        if isinstance(parsed_result, dict) and parsed_result.get("artifact"):
            try:
                ref = ArtifactRef.from_json(parsed_result["artifact"])
                raw = cas.resolve(ref, caller=AUDITOR)
                suffix = ".md" if ref.media_type == "text/markdown" else ".json"
                artifact_path = artifact_dir / f"{_safe_filename(message.id)}{suffix}"
                artifact_path.write_bytes(raw)
                artifact_info = {
                    "digest": ref.digest,
                    "uri": ref.uri,
                    "size": ref.size,
                    "media_type": ref.media_type,
                    "producer": ref.producer,
                    "task": ref.task,
                    "base_revision": ref.base_revision,
                    "export_path": str(artifact_path.relative_to(out_dir)),
                }
            except Exception as exc:  # noqa: BLE001
                artifact_info = {"error": str(exc)}
        tasks.append(
            {
                "task_id": message.id,
                "sender": message.sender,
                "recipient": message.recipient,
                "status": message.status,
                "attempt": message.attempt,
                "fence": message.fence,
                "revision": message.revision,
                "claim_owner": message.claim_owner,
                "claimed_at_ms": message.claimed_at_ms,
                "lease_until_ms": message.lease_until_ms,
                "acked_at_ms": message.acked_at_ms,
                "created_at_ms": message.created_at_ms,
                "updated_at_ms": message.updated_at_ms,
                "spec": spec,
                "result": parsed_result,
                "artifact": artifact_info,
            }
        )
    inbox: list[dict[str, Any]] = []
    for recipient in [COORDINATOR, AUDITOR, *AGENTS]:
        for message in mailbox.list_messages(recipient=f"{INBOX_PREFIX}{recipient}"):
            try:
                env = Envelope.from_body(message.body)
                text = env.text
                artifact = env.artifact.to_dict() if env.artifact else None
            except ValueError:
                text = message.body
                artifact = None
            inbox.append(
                {
                    "message_id": message.id,
                    "sender": message.sender,
                    "recipient": recipient,
                    "status": message.status,
                    "text": text,
                    "artifact": artifact,
                    "created_at_ms": message.created_at_ms,
                }
            )
    events: list[dict[str, Any]] = []
    events_src = run_dir / "events.jsonl"
    if events_src.is_file():
        for line in events_src.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    calls: list[dict[str, Any]] = []
    calls_src = run_dir / "calls"
    if calls_src.is_dir():
        for path in sorted(calls_src.glob("*-attempt*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            calls.append(
                {
                    "file": path.name,
                    "agent_id": data.get("agent_id"),
                    "task_id": data.get("task_id"),
                    "attempt": data.get("attempt"),
                    "returncode": data.get("returncode"),
                    "timed_out": data.get("timed_out"),
                    "wall_ms": data.get("wall_ms"),
                    "stdout_sha256": sha256_text(str(data.get("stdout_text", ""))),
                    "stderr_text": data.get("stderr_text", ""),
                    "prompt_sha256": sha256_text(str(data.get("prompt", ""))),
                }
            )
    # Copy raw call files and events for provenance without exposing secrets.
    raw_dir = out_dir / "raw_calls"
    raw_dir.mkdir(exist_ok=True)
    if calls_src.is_dir():
        for path in sorted(calls_src.glob("*-attempt*.json")):
            shutil.copy2(path, raw_dir / path.name)
    if events_src.is_file():
        shutil.copy2(events_src, out_dir / "events.jsonl")
    model_calls = [e for e in events if e.get("op") == "model_call"]
    total_cost = sum(float(e.get("cost_usd") or 0.0) for e in model_calls)
    total_tokens = sum(int(e.get("tokens_total") or 0) for e in model_calls)
    summary = {
        "schema_version": 1,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "host": socket.gethostname(),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "source": source_info,
        "task_count": len(tasks),
        "tasks": tasks,
        "inbox": inbox,
        "events": events,
        "model_calls": len(model_calls),
        "model_cost_usd": round(total_cost, 6),
        "model_tokens_total": total_tokens,
        "raw_calls": calls,
        "checks": {
            "all_tasks_acked": bool(tasks) and all(t["status"] == "acked" for t in tasks),
            "tasks_by_status": {
                status: sum(1 for t in tasks if t["status"] == status)
                for status in sorted({t["status"] for t in tasks})
            },
            "agents_claimed": sorted(
                {
                    e.get("agent_id")
                    for e in events
                    if e.get("op") == "claim" and e.get("agent_id")
                }
            ),
            "model_call_errors": sum(1 for e in model_calls if e.get("is_error")),
            "stale_fence_events": sum(1 for e in events if e.get("op") == "stale_fence"),
            "task_decompose_events": sum(
                1 for e in events if e.get("op") == "task_decompose"
            ),
            "message_send_events": sum(
                1 for e in events if e.get("op") == "message_send"
            ),
        },
    }
    if preserved_config is not None:
        summary["config"] = preserved_config
    (out_dir / "run_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    mailbox.close()
    return summary


def _build_worker_args(
    args: argparse.Namespace,
    *,
    agent: str,
    run_dir: Path,
) -> argparse.Namespace:
    return argparse.Namespace(
        agent=agent,
        db=str(run_dir / "swarm.db"),
        cas_root=str(run_dir / "cas"),
        events=str(run_dir / "events.jsonl"),
        calls_dir=str(run_dir / "calls"),
        lease_ms=args.lease_ms,
        model=args.model,
        claude_bin=args.claude_bin,
        max_turns=args.max_turns,
        max_budget_usd=args.max_budget_usd,
        call_timeout_s=args.call_timeout_s,
        worker_timeout_s=args.worker_timeout_s,
        poll_s=args.poll_s,
        parse_retries=args.parse_retries,
    )


def run_experiment(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    repo_root = Path(__file__).resolve().parents[2].resolve()
    if (
        run_dir in (Path("/").resolve(), Path.home().resolve(), repo_root)
        or repo_root in run_dir.parents
        or run_dir.is_symlink()
    ):
        raise ValueError(f"refusing unsafe run_dir: {run_dir}")
    if run_dir.exists():
        if not (run_dir / ".mansio-background-run").is_file():
            raise ValueError(f"refusing to remove unmarked existing run_dir: {run_dir}")
        shutil.rmtree(run_dir)
    run_dir.mkdir(parents=True)
    (run_dir / ".mansio-background-run").write_text(
        "managed by research.background.swarm\n", encoding="utf-8"
    )
    run_source = _git_info(repo_root)
    events_path = run_dir / "events.jsonl"
    db_path = run_dir / "swarm.db"
    mailbox = Mailbox(db_path)
    LocalCas(run_dir / "cas", db_path=db_path)
    objective_spec = {
        "task_id": OBJECTIVE_ID,
        "kind": "objective",
        "title": "Open-ended background literature research on coordination systems",
        "prompt": args.objective,
        "dependencies": [],
        "parent": None,
        "origin_agent": COORDINATOR,
        "created_ms": now_ms(),
    }
    mailbox.enqueue(
        BOARD,
        task_body(objective_spec),
        sender=COORDINATOR,
        message_id=OBJECTIVE_ID,
    )
    log_event(
        events_path,
        {
            "op": "enqueue",
            "agent_id": COORDINATOR,
            "owner": COORDINATOR,
            "task_id": OBJECTIVE_ID,
            "message_id": OBJECTIVE_ID,
            "kind": "objective",
            "dependencies": [],
            "prompt_sha256": sha256_text(args.objective),
            "scripted_initial_publication": True,
        },
    )
    mailbox.close()
    started = time.monotonic()
    proc_env = os.environ.copy()
    root = Path(__file__).resolve().parents[2]
    parts = [str(root), str(root / "src")]
    if proc_env.get("PYTHONPATH"):
        parts.append(proc_env["PYTHONPATH"])
    proc_env["PYTHONPATH"] = os.pathsep.join(parts)
    proc_env["PYTHONDONTWRITEBYTECODE"] = "1"
    processes: list[tuple[str, subprocess.Popen[str]]] = []
    for agent in args.agents:
        worker_args = _build_worker_args(args, agent=agent, run_dir=run_dir)
        cmd = [sys.executable, "-m", "research.background.swarm", "worker"]
        cmd.extend(
            [
                "--agent", worker_args.agent,
                "--db", worker_args.db,
                "--cas-root", worker_args.cas_root,
                "--events", worker_args.events,
                "--calls-dir", worker_args.calls_dir,
                "--lease-ms", str(worker_args.lease_ms),
                "--model", worker_args.model,
                "--claude-bin", worker_args.claude_bin,
                "--max-turns", str(worker_args.max_turns),
                "--max-budget-usd", str(worker_args.max_budget_usd),
                "--call-timeout-s", str(worker_args.call_timeout_s),
                "--worker-timeout-s", str(worker_args.worker_timeout_s),
                "--poll-s", str(worker_args.poll_s),
                "--parse-retries", str(worker_args.parse_retries),
            ]
        )
        log_file = (run_dir / f"{agent}.log").open("w", encoding="utf-8")
        proc = subprocess.Popen(
            cmd,
            env=proc_env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        processes.append((agent, proc))
        log_event(
            events_path,
            {
                "op": "worker_spawn",
                "agent_id": agent,
                "owner": f"{agent}-pid-{proc.pid}",
                "pid": proc.pid,
                "command": cmd,
            },
        )
    return_codes: dict[str, int] = {}
    for agent, proc in processes:
        try:
            return_codes[agent] = proc.wait(timeout=args.parent_timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()
            return_codes[agent] = proc.wait()
        log_event(
            events_path,
            {
                "op": "worker_reaped",
                "agent_id": agent,
                "returncode": return_codes[agent],
            },
        )
    elapsed_s = round(time.monotonic() - started, 3)
    summary = export_run(run_dir, out_dir)
    config = {
        "run_source": run_source,
        "agents": list(args.agents),
        "model": args.model,
        "lease_ms": args.lease_ms,
        "max_turns": args.max_turns,
        "max_budget_usd": args.max_budget_usd,
        "call_timeout_s": args.call_timeout_s,
        "parse_retries": args.parse_retries,
        "worker_timeout_s": args.worker_timeout_s,
        "parent_timeout_s": args.parent_timeout_s,
        "objective_sha256": sha256_text(args.objective),
        "worker_returncodes": return_codes,
        "wall_s": elapsed_s,
        "claude_bin": args.claude_bin,
        "claude_cli_version": _claude_version(args.claude_bin),
        "predeclared_scope": {
            "initial_publication": "scripted objective enqueue by coordinator",
            "decomposition": "autonomous worker JSON action",
            "workers": "3 separate OS processes using Claude Code headless CLI",
            "coordination": "Mansio Mailbox SQLite WAL + Envelope + LocalCas",
            "not_claimed": "production reliability, multi-host, statistical model comparison",
        },
    }
    summary["config"] = config
    (run_dir / "run_config.json").write_text(
        json.dumps(config, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out_dir / "run_summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "out_dir": str(out_dir),
                "wall_s": elapsed_s,
                "tasks": summary["task_count"],
                "all_tasks_acked": summary["checks"]["all_tasks_acked"],
                "model_calls": summary["model_calls"],
                "model_cost_usd": summary["model_cost_usd"],
                "model_tokens_total": summary["model_tokens_total"],
                "returncodes": return_codes,
            },
            sort_keys=True,
        )
    )
    return 0 if all(code == 0 for code in return_codes.values()) else 1


def _claude_version(binary: str) -> str:
    try:
        return subprocess.check_output(
            [binary, "--version"], text=True, timeout=10, stderr=subprocess.STDOUT
        ).strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    worker = sub.add_parser("worker")
    worker.add_argument("--agent", required=True)
    worker.add_argument("--db", required=True)
    worker.add_argument("--cas-root", required=True)
    worker.add_argument("--events", required=True)
    worker.add_argument("--calls-dir", required=True)
    worker.add_argument("--lease-ms", type=int, default=600_000)
    worker.add_argument("--model", default="sonnet")
    worker.add_argument("--claude-bin", default="claude")
    worker.add_argument("--max-turns", type=int, default=14)
    worker.add_argument("--max-budget-usd", type=float, default=0.80)
    worker.add_argument("--call-timeout-s", type=float, default=240.0)
    worker.add_argument("--worker-timeout-s", type=float, default=1200.0)
    worker.add_argument("--poll-s", type=float, default=0.2)
    worker.add_argument("--parse-retries", type=int, default=2)

    run = sub.add_parser("run")
    run.add_argument("--objective", required=True)
    run.add_argument("--run-dir", required=True)
    run.add_argument("--out-dir", required=True)
    run.add_argument("--agents", default=",".join(AGENTS))
    run.add_argument("--lease-ms", type=int, default=600_000)
    run.add_argument("--model", default="sonnet")
    run.add_argument("--claude-bin", default="claude")
    run.add_argument("--max-turns", type=int, default=14)
    run.add_argument("--max-budget-usd", type=float, default=0.80)
    run.add_argument("--call-timeout-s", type=float, default=240.0)
    run.add_argument("--worker-timeout-s", type=float, default=1200.0)
    run.add_argument("--parent-timeout-s", type=float, default=900.0)
    run.add_argument("--poll-s", type=float, default=0.2)
    run.add_argument("--parse-retries", type=int, default=2)

    args = parser.parse_args(argv)
    if args.command == "worker":
        return run_worker(args)
    args.agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    return run_experiment(args)


if __name__ == "__main__":
    raise SystemExit(main())
