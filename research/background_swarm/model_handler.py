"""Real Claude Code CLI model handler for the bounded background swarm.

The handler turns an objective into a bounded model-authored decomposition
(harness-prescribed 4 literature + 1 synthesis topology; the model chooses
repositories, task IDs, prompts), lets workers claim ready tasks from a shared
Mansio board, emits messages and LocalCas artifacts through the adapter, and
aggregates dependency artifacts for a synthesis task.  Every model call is a real ``claude -p``
subprocess; raw stdout/stderr, usage, reported model, and wall time are saved
under ``calls_dir``.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from .handlers import HandlerOutcome, MessageDraft, Subtask, SwarmRequest

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")

OBJECTIVE_PROMPT = """\
You are a worker agent in a Mansio v1 durable-coordination experiment. You
claimed one bounded literature and open-source repository research objective
from a shared board. Produce a bounded model-authored decomposition: the
harness prescribes 4 independent literature deep-dive tasks that OTHER workers
can claim, plus one synthesis task whose dependencies include every literature
task; you choose the repositories, task IDs, titles, and prompts.

Objective:
{objective}

Rules:
- Return ONLY one JSON object (no markdown fence, no prose) with this shape:
  {{"summary":"short decomposition summary",
    "subtasks":[
      {{"task_id":"lowercase-slug","kind":"literature","title":"...",
        "prompt":"self-contained deep-dive prompt naming real open-source GitHub repositories, required verified commit/tag/code paths/URLs and comparison dimensions","dependencies":[]}},
      {{"task_id":"synthesis","kind":"synthesis","title":"...",
        "prompt":"aggregate all acked dependency evidence into a cited review with comparison matrix, citations, design lessons, Related Work notes, and gaps","dependencies":["all literature task ids"]}}
    ],
    "messages":[{{"recipient":"collector","text":"decomposition note"}}]}}
- Use 4 literature tasks (task_id lowercase [a-z0-9-], unique, not
  "objective") and exactly one synthesis task. The synthesis dependencies must
  list every literature task_id and nothing else. Each literature prompt must
  tell its worker to fetch and verify real GitHub repositories/code/docs with
  Bash curl/git, pin a verified commit SHA or tag, cite specific code paths and
  URLs, never fabricate citations, and compare execution model, durable state,
  claim/lease/ack, agent membership, delegation, dependency graph, recovery,
  topology, and communication. Keep prompts and expected calls bounded.
- Do not add extra keys that change this workflow. Return valid JSON only.
"""

LITERATURE_PROMPT = """\
You are {agent_id}, a worker in a Mansio durable-coordination literature and
open-source architecture study. You claimed task `{task_id}` from the shared
board. Use Bash (curl/git allowed; no web-search tool) to fetch and verify
primary sources yourself. Do not cite a URL, commit, tag, or code path unless
you fetched it during this call. Access date is {access_date}.

Root objective:
{root_objective}

Task specification:
{task_objective}

Return ONLY one JSON object (no markdown fence, no prose):
{{
  "task_id": "{task_id}",
  "kind": "literature",
  "summary": "one-paragraph synthesis for this task",
  "findings": [
    {{"source_title": "...", "url": "https://github.com/... or raw.githubusercontent.com/... or docs URL",
      "date_text": "date/tag/commit or undated",
      "claim": "precise claim supported by the fetched source/code path",
      "relevance": "why it matters for durable coordination / Mansio",
      "accessed": "{access_date}"}}
  ],
  "repositories": [
    {{"repo": "owner/name", "url": "https://github.com/owner/name",
      "commit": "verified full commit SHA or 'unverified'", "ref": "tag/branch if verified",
      "source_paths": ["path/to/file:lines"],
      "execution_model": "...", "durable_state": "...", "claim_lease_ack": "...",
      "agent_membership": "...", "dynamic_delegation": "...", "dependency_graph": "...",
      "crash_recovery": "...", "multi_host_topology": "...", "agent_communication": "...",
      "gaps": ["..."]}}
  ],
  "notes_markdown": "markdown notes with citations and caveats",
  "subtasks": [],
  "messages": [{{"recipient": "collector", "text": "evidence summary"}}]
}}
Include at least 1 verified finding (prefer 2-3) with a real fetched GitHub
source URL and at least 1 repository entry per named repo. Do not add subtasks.
"""

SYNTHESIS_PROMPT = """\
You are {agent_id}, a worker in a Mansio durable-coordination literature and
open-source architecture study. You claimed synthesis task `{task_id}` after all
its dependency tasks were acknowledged. Aggregate the dependency evidence below
into a complete, honest literature/repository review. Use only citations present
in the supplied evidence; do not invent sources, commits, paths, or dates; flag
uncertainty and gaps. Access date is {access_date}.

Root objective:
{root_objective}

Task specification:
{task_objective}

Dependency evidence:
{evidence}

Return ONLY one JSON object (no markdown fence, no prose):
{{
  "task_id": "{task_id}",
  "kind": "synthesis",
  "summary": "short executive summary",
  "report_markdown": "# ... full markdown review with a comparison matrix, a citation table (URL, date/commit, precise claim, relevance), design lessons, Related Work notes, and gaps/caveats ...",
  "messages": [{{"recipient": "collector", "text": "synthesis complete"}}]
}}
"""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _extract_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = re.sub(r"^```(?:json)?\s*", "", stripped)
        stripped = re.sub(r"\s*```$", "", stripped)
    decoder = json.JSONDecoder()
    for index, char in enumerate(stripped):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(stripped[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _tokens_from_usage(usage: Any) -> int:
    if not isinstance(usage, dict):
        return 0
    return sum(
        int(usage.get(key, 0) or 0)
        for key in (
            "input_tokens",
            "output_tokens",
            "cache_creation_input_tokens",
            "cache_read_input_tokens",
        )
        if isinstance(usage.get(key, 0), int)
    )


class ClaudeCliRunner:
    """Call Claude Code headless CLI and save raw evidence for each call."""

    def __init__(
        self,
        *,
        claude_bin: str,
        model: str,
        max_turns: int,
        max_budget_usd: float,
        call_timeout_s: float,
        calls_dir: Path,
        work_root: Path,
    ) -> None:
        self.claude_bin = claude_bin
        self.model = model
        self.max_turns = max_turns
        self.max_budget_usd = max_budget_usd
        self.call_timeout_s = call_timeout_s
        self.calls_dir = calls_dir
        self.work_root = work_root
        self.calls_dir.mkdir(parents=True, exist_ok=True)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.call_index = 0

    def call(self, prompt: str, *, agent_id: str, task_id: str, attempt: int) -> dict[str, Any]:
        self.call_index += 1
        call_id = f"{self.call_index:02d}-{_safe_name(agent_id)}-{_safe_name(task_id)}-a{attempt}"
        work_dir = self.work_root / call_id
        work_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            self.claude_bin,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--max-turns",
            str(self.max_turns),
            "--tools",
            "Bash",
            "--allowedTools",
            "Bash",
            "--permission-mode",
            "dontAsk",
            "--safe-mode",
            "--strict-mcp-config",
            "--model",
            self.model,
            "--max-budget-usd",
            str(self.max_budget_usd),
            "--no-session-persistence",
        ]
        started = time.monotonic()
        timed_out = False
        stdout = ""
        stderr = ""
        returncode: int | None = None
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(work_dir),
                capture_output=True,
                text=True,
                timeout=self.call_timeout_s,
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
        wall_ms = round((time.monotonic() - started) * 1000, 3)
        parsed: dict[str, Any] = {}
        try:
            candidate = json.loads(stdout)
            if isinstance(candidate, dict):
                parsed = candidate
        except json.JSONDecodeError:
            parsed = {}
        usage = parsed.get("usage") if isinstance(parsed.get("usage"), dict) else {}
        reported_models = sorted((parsed.get("modelUsage") or {}).keys())
        result_text = parsed.get("result")
        if not isinstance(result_text, str):
            result_text = stdout
        raw_record = {
            "call_id": call_id,
            "agent_id": agent_id,
            "task_id": task_id,
            "attempt": attempt,
            "requested_model": self.model,
            "reported_models": reported_models,
            "command_prefix": [
                part if part != prompt else "<PROMPT>" for part in cmd
            ],
            "prompt": prompt,
            "prompt_sha256": _sha256_text(prompt),
            "cwd": str(work_dir),
            "returncode": returncode,
            "timed_out": timed_out,
            "wall_ms": wall_ms,
            "stdout_text": stdout,
            "stderr_text": stderr,
            "is_error": parsed.get("is_error"),
            "subtype": parsed.get("subtype"),
            "session_id": parsed.get("session_id"),
            "num_turns": parsed.get("num_turns"),
            "usage": usage,
            "tokens_total": _tokens_from_usage(usage),
            "cost_usd": parsed.get("total_cost_usd"),
            "permission_denials": parsed.get("permission_denials"),
            "result_text": result_text,
        }
        raw_path = self.calls_dir / f"{call_id}.json"
        raw_path.write_text(
            json.dumps(raw_record, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )
        return {
            "raw_path": str(raw_path),
            "raw_file": raw_path.name,
            "result_text": result_text,
            "tokens": int(raw_record["tokens_total"] or 0),
            "cost_usd": float(parsed.get("total_cost_usd") or 0.0),
            "wall_ms": int(wall_ms),
            "reported_models": reported_models,
            "is_error": bool(parsed.get("is_error")),
            "returncode": returncode,
            "timed_out": timed_out,
            "parsed": parsed,
            "subtype": parsed.get("subtype"),
            "num_turns": parsed.get("num_turns"),
        }


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", value)[:80]


class ModelHandler:
    """Real-model handler implementing objective, literature, synthesis roles."""

    def __init__(
        self,
        *,
        agent_id: str,
        collector_id: str,
        peers: list[str],
        mode: str,
        board_id: str | None = None,
        claude_bin: str = "claude",
        model: str = "sonnet",
        calls_dir: str | None = None,
        max_turns: int = 18,
        max_budget_usd: float = 1.2,
        call_timeout_s: float = 300.0,
        parse_retries: int = 2,
        access_date: str = "2026-12-21",
    ) -> None:
        if not calls_dir:
            raise ValueError("model handler requires --calls-dir")
        self.agent_id = agent_id
        self.collector_id = collector_id
        self.peers = list(peers)
        self.mode = mode
        self.board_id = board_id
        self.access_date = access_date
        self.parse_retries = max(1, int(parse_retries))
        self.runner = ClaudeCliRunner(
            claude_bin=claude_bin,
            model=model,
            max_turns=max_turns,
            max_budget_usd=max_budget_usd,
            call_timeout_s=call_timeout_s,
            calls_dir=Path(calls_dir),
            work_root=Path(calls_dir).parent / "call_work",
        )

    def _call_validated(
        self,
        prompt: str,
        *,
        task_id: str,
        validator: Callable[[dict[str, Any]], str | None],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        aggregate = {
            "tokens": 0,
            "cost_usd": 0.0,
            "wall_ms": 0,
            "calls": [],
            "reported_models": set(),
        }
        working_prompt = prompt
        errors: list[str] = []
        for attempt in range(1, self.parse_retries + 1):
            call = self.runner.call(
                working_prompt,
                agent_id=self.agent_id,
                task_id=task_id,
                attempt=attempt,
            )
            aggregate["tokens"] += call["tokens"]
            aggregate["cost_usd"] += call["cost_usd"]
            aggregate["wall_ms"] += call["wall_ms"]
            aggregate["calls"].append(
                {
                    "raw_file": call["raw_file"],
                    "returncode": call["returncode"],
                    "tokens": call["tokens"],
                    "cost_usd": call["cost_usd"],
                    "wall_ms": call["wall_ms"],
                    "num_turns": call["num_turns"],
                    "reported_models": call["reported_models"],
                    "subtype": call["subtype"],
                }
            )
            aggregate["reported_models"].update(call["reported_models"])
            if call["timed_out"] or call["returncode"] != 0 or call["is_error"]:
                error = (
                    f"claude call failed rc={call['returncode']} "
                    f"timed_out={call['timed_out']} is_error={call['is_error']}"
                )
                errors.append(error)
                working_prompt = prompt + f"\n\nPrevious attempt failed: {error}. Return valid JSON only."
                continue
            obj = _extract_json_object(call["result_text"])
            if obj is None:
                error = "response did not contain a JSON object"
            else:
                error = validator(obj)
            if error is None and obj is not None:
                aggregate["reported_models"] = sorted(aggregate["reported_models"])
                return obj, aggregate
            errors.append(error or "validation failed")
            working_prompt = (
                prompt
                + "\n\nYour previous response was invalid: "
                + (error or "validation failed")
                + "\nReturn ONLY one corrected JSON object."
            )
        raise RuntimeError(
            f"model task {task_id} failed validation after {self.parse_retries} "
            f"attempt(s): {errors}; raw calls {[c['raw_file'] for c in aggregate['calls']]}"
        )

    @staticmethod
    def _model_name(aggregate: dict[str, Any], requested: str) -> str:
        reported = aggregate.get("reported_models") or []
        if isinstance(reported, (list, tuple)) and reported:
            return ",".join(str(item) for item in reported)
        return requested

    def _artifact_bytes(self, value: dict[str, Any]) -> bytes:
        return (
            json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        ).encode("utf-8")

    def _draft_messages(
        self, raw_messages: Any, *, task_id: str, attach_artifact: bool
    ) -> tuple[MessageDraft, ...]:
        drafts: list[MessageDraft] = []
        if not isinstance(raw_messages, list):
            return ()
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            # Route worker updates to the configured collector; keep the
            # model's original recipient in payload for audit.
            drafts.append(
                MessageDraft(
                    recipient=self.collector_id,
                    text=text.strip(),
                    task_id=task_id,
                    payload={"intended_recipient": item.get("recipient") or self.collector_id},
                    attach_artifact=attach_artifact,
                )
            )
        return tuple(drafts)

    def _validate_decomposition(self, obj: dict[str, Any]) -> str | None:
        if not isinstance(obj.get("subtasks"), list):
            return "subtasks must be a list"
        subtasks = obj["subtasks"]
        if len(subtasks) < 3 or len(subtasks) > 7:
            return "need 3-7 subtasks (literature plus synthesis)"
        seen: set[str] = set()
        literature_ids: list[str] = []
        synthesis_ids: list[str] = []
        for index, item in enumerate(subtasks):
            if not isinstance(item, dict):
                return f"subtask {index} is not an object"
            tid = item.get("task_id")
            if not isinstance(tid, str) or not TASK_ID_RE.fullmatch(tid) or tid == "objective":
                return f"subtask {index} has invalid task_id {tid!r}"
            if tid in seen:
                return f"duplicate subtask id {tid!r}"
            seen.add(tid)
            kind = item.get("kind")
            if kind not in ("literature", "synthesis"):
                return f"subtask {tid} has invalid kind {kind!r}"
            if not isinstance(item.get("title"), str) or not item["title"].strip():
                return f"subtask {tid} missing title"
            if not isinstance(item.get("prompt"), str) or len(item["prompt"].strip()) < 20:
                return f"subtask {tid} missing prompt"
            deps = item.get("dependencies", [])
            if not isinstance(deps, list) or any(not isinstance(d, str) for d in deps):
                return f"subtask {tid} dependencies must be a list of strings"
            if kind == "literature":
                literature_ids.append(tid)
            else:
                synthesis_ids.append((tid, deps))
        if len(literature_ids) != 4:
            return f"need exactly 4 literature subtasks, got {len(literature_ids)}"
        if len(synthesis_ids) != 1:
            return "need exactly one synthesis subtask"
        synth_id, synth_deps = synthesis_ids[0]
        if synth_id in literature_ids:
            return "synthesis id collides with literature id"
        if sorted(synth_deps) != sorted(literature_ids):
            return (
                "synthesis dependencies must equal all literature task ids: "
                f"got {synth_deps}, expected {literature_ids}"
            )
        for item in subtasks:
            if item["kind"] == "literature":
                deps = item.get("dependencies", [])
                if any(dep not in literature_ids or dep == item["task_id"] for dep in deps):
                    return f"literature task {item['task_id']} has invalid dependency {deps}"
        return None

    def _objective(self, request: SwarmRequest) -> HandlerOutcome:
        prompt = OBJECTIVE_PROMPT.format(objective=request.objective)
        obj, aggregate = self._call_validated(
            prompt, task_id=request.task_id, validator=self._validate_decomposition
        )
        shared_recipient = self.board_id or request.recipient
        subtasks: list[Subtask] = []
        for item in obj["subtasks"]:
            subtasks.append(
                Subtask(
                    task_id=item["task_id"],
                    recipient=shared_recipient,
                    objective=f"{item['title']}\n\n{item['prompt']}",
                    dependencies=tuple(item.get("dependencies") or ()),
                    payload={
                        "task_kind": item["kind"],
                        "title": item["title"],
                        "root_objective": request.objective,
                    },
                )
            )
        messages = self._draft_messages(
            obj.get("messages"), task_id=request.task_id, attach_artifact=True
        )
        artifact_obj = {
            "kind": "decomposition",
            "task_id": request.task_id,
            "objective": request.objective,
            "summary": obj.get("summary"),
            "subtasks": obj["subtasks"],
            "messages": obj.get("messages") or [],
            "raw_calls": aggregate["calls"],
            "requested_model": self.runner.model,
            "reported_models": aggregate["reported_models"],
        }
        return HandlerOutcome(
            report_text=str(obj.get("summary") or "objective decomposed"),
            artifact=self._artifact_bytes(artifact_obj),
            subtasks=tuple(subtasks),
            messages=messages,
            model=self._model_name(aggregate, self.runner.model),
            tokens=aggregate["tokens"],
            cost_usd=round(aggregate["cost_usd"], 6),
            wall_ms=aggregate["wall_ms"],
            outcome="decomposed",
        )

    @staticmethod
    def _validate_literature(obj: dict[str, Any]) -> str | None:
        findings = obj.get("findings")
        if not isinstance(findings, list) or not findings:
            return "findings must be a non-empty list"
        github_url_found = False
        for index, finding in enumerate(findings):
            if not isinstance(finding, dict):
                return f"finding {index} is not an object"
            url = finding.get("url")
            if not isinstance(url, str) or not url.startswith(("http://", "https://")):
                return f"finding {index} has invalid url"
            if any(host in url for host in ("github.com", "api.github.com", "githubusercontent.com")):
                github_url_found = True
            for key in ("source_title", "claim", "date_text", "relevance"):
                if not isinstance(finding.get(key), str) or not finding[key].strip():
                    return f"finding {index} missing {key}"
        if not github_url_found:
            return "at least one finding must cite a GitHub URL"
        repositories = obj.get("repositories")
        if not isinstance(repositories, list) or not repositories:
            return "repositories must be a non-empty list"
        for index, repo in enumerate(repositories):
            if not isinstance(repo, dict):
                return f"repository {index} is not an object"
            if not isinstance(repo.get("repo"), str) or not repo["repo"].strip():
                return f"repository {index} missing repo"
            if not isinstance(repo.get("commit"), str) or not repo["commit"].strip():
                return f"repository {index} missing commit"
            if not isinstance(repo.get("source_paths"), list):
                return f"repository {index} source_paths must be a list"
        if not isinstance(obj.get("summary"), str) or not obj["summary"].strip():
            return "summary is required"
        if not isinstance(obj.get("notes_markdown"), str):
            return "notes_markdown must be a string"
        return None

    def _literature(self, request: SwarmRequest) -> HandlerOutcome:
        root_objective = str(
            request.payload.get("root_objective") or request.objective
        )
        prompt = LITERATURE_PROMPT.format(
            agent_id=self.agent_id,
            task_id=request.task_id,
            access_date=self.access_date,
            root_objective=root_objective,
            task_objective=request.objective,
        )
        obj, aggregate = self._call_validated(
            prompt, task_id=request.task_id, validator=self._validate_literature
        )
        obj.setdefault("task_id", request.task_id)
        obj.setdefault("kind", "literature")
        obj.setdefault("messages", [])
        obj["requested_model"] = self.runner.model
        obj["reported_models"] = aggregate["reported_models"]
        obj["raw_calls"] = aggregate["calls"]
        messages = self._draft_messages(
            obj.get("messages"), task_id=request.task_id, attach_artifact=True
        )
        return HandlerOutcome(
            report_text=str(obj.get("summary") or "literature task complete"),
            artifact=self._artifact_bytes(obj),
            messages=messages,
            model=self._model_name(aggregate, self.runner.model),
            tokens=aggregate["tokens"],
            cost_usd=round(aggregate["cost_usd"], 6),
            wall_ms=aggregate["wall_ms"],
            outcome="completed",
        )

    @staticmethod
    def _validate_synthesis(obj: dict[str, Any]) -> str | None:
        report = obj.get("report_markdown")
        if not isinstance(report, str) or len(report.strip()) < 300:
            return "report_markdown must be a markdown string of at least 300 chars"
        if not isinstance(obj.get("summary"), str) or not obj["summary"].strip():
            return "summary is required"
        return None

    def _evidence_text(self, request: SwarmRequest) -> str:
        chunks: list[str] = []
        for item in request.dependency_results:
            dep_id = str(item.get("dependency") or item.get("task_id") or "dependency")
            task_id = item.get("task_id")
            chunks.append(f"### {dep_id} (task {task_id})")
            report_text = item.get("report_text")
            if isinstance(report_text, str) and report_text.strip():
                chunks.append(f"Summary: {report_text.strip()}")
            content = item.get("artifact_content")
            if isinstance(content, (bytes, bytearray)):
                try:
                    content_text = bytes(content).decode("utf-8")
                except UnicodeDecodeError:
                    content_text = repr(content)
                if content_text:
                    try:
                        parsed = json.loads(content_text)
                        content_text = json.dumps(parsed, indent=2, sort_keys=True)
                    except ValueError:
                        pass
                    chunks.append("Artifact:\n" + content_text[:12000])
            else:
                result = item.get("result")
                if isinstance(result, dict):
                    chunks.append("Result:\n" + json.dumps(result, indent=2, sort_keys=True)[:4000])
        return "\n\n".join(chunks)

    def _synthesis(self, request: SwarmRequest) -> HandlerOutcome:
        root_objective = str(
            request.payload.get("root_objective") or request.objective
        )
        evidence = self._evidence_text(request)
        if not evidence.strip():
            raise ValueError("synthesis task has no dependency evidence")
        prompt = SYNTHESIS_PROMPT.format(
            agent_id=self.agent_id,
            task_id=request.task_id,
            access_date=self.access_date,
            root_objective=root_objective,
            task_objective=request.objective,
            evidence=evidence,
        )
        obj, aggregate = self._call_validated(
            prompt, task_id=request.task_id, validator=self._validate_synthesis
        )
        report_markdown = str(obj["report_markdown"])
        messages = self._draft_messages(
            obj.get("messages"), task_id=request.task_id, attach_artifact=True
        )
        return HandlerOutcome(
            report_text=str(obj.get("summary") or "synthesis complete"),
            artifact=report_markdown.encode("utf-8"),
            artifact_media_type="text/markdown",
            messages=messages,
            model=self._model_name(aggregate, self.runner.model),
            tokens=aggregate["tokens"],
            cost_usd=round(aggregate["cost_usd"], 6),
            wall_ms=aggregate["wall_ms"],
            outcome="synthesized",
        )

    def __call__(self, request: SwarmRequest) -> HandlerOutcome:
        if request.kind == "message":
            return HandlerOutcome(outcome="message", emit_report=False)
        if request.kind == "report":
            return HandlerOutcome(outcome="report", emit_report=False)
        task_kind = str(
            request.payload.get("task_kind")
            or ("synthesis" if request.task_id == "synthesis" else "literature")
        )
        if task_kind == "objective":
            return self._objective(request)
        if task_kind == "synthesis":
            return self._synthesis(request)
        if task_kind == "literature":
            return self._literature(request)
        raise ValueError(f"unknown model task_kind {task_kind!r}")


def make_handler(
    *,
    agent_id: str,
    collector_id: str,
    peers: list[str],
    mode: str,
    board_id: str | None = None,
    claude_bin: str = "claude",
    model: str = "sonnet",
    calls_dir: str | None = None,
    max_turns: int = 18,
    max_budget_usd: float = 1.2,
    call_timeout_s: float = 300.0,
    parse_retries: int = 2,
    access_date: str = "2026-12-21",
    **_ignored: Any,
) -> ModelHandler:
    return ModelHandler(
        agent_id=agent_id,
        collector_id=collector_id,
        peers=peers,
        mode=mode,
        board_id=board_id,
        claude_bin=claude_bin,
        model=model,
        calls_dir=calls_dir,
        max_turns=max_turns,
        max_budget_usd=max_budget_usd,
        call_timeout_s=call_timeout_s,
        parse_retries=parse_retries,
        access_date=access_date,
    )
