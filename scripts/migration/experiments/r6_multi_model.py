#!/usr/bin/env python3
"""R6: controlled multi-model coordination trials on lambda10.

Verifies exact model IDs and availability through Rosetta's /v1/models API,
then runs matched multi-role pipelines (router, planner, worker, verifier)
across homogeneous models, single-role swaps, and mixed teams. Every model
call uses the same task set, seed, prompt templates, context/token budget,
tools policy (none), concurrency, deterministic verification oracle, and retry
rules. Live SQLite WAL databases stay under node-local ext4 active_root.
API keys come from the process environment and are never recorded.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import model_http  # noqa: E402
import scaling_runtime as rt  # noqa: E402

ROLE_NAMES = ("router", "planner", "worker", "verifier")
DEFAULT_REQUESTED = "inkling-2-small,muse-spark-open,ergo,nemohonk-flash,nemohonk-nano"

ROUTER_SYSTEM = (
    "You are the router in a controlled multi-role task pipeline. "
    "Use no tools. Reply with JSON only."
)
ROUTER_USER_TEMPLATE = (
    "Route every task id to one worker slot in 0..__MAX_SLOT__ to balance load.\n"
    "Task ids: __TASK_IDS__\n"
    "Return only a JSON object of the form "
    '{"routes": {"t-000": 0, "t-001": 1}} '
    "covering every task id exactly once."
)
PLANNER_SYSTEM = (
    "You are the planner in a controlled multi-role task pipeline. "
    "Use no tools. Reply with JSON only."
)
PLANNER_USER_TEMPLATE = (
    "Routing to worker slots:\n__ROUTING_LINES__\n"
    "Create an execution order per slot while preserving each task's routed slot. "
    "Return only a JSON object of the form "
    '{"plans": {"0": ["t-000", "t-002"], "1": ["t-001"]}} '
    "covering every task id exactly once."
)
WORKER_SYSTEM_TEMPLATE = (
    "You are worker slot __SLOT__ in a controlled multi-role task pipeline. "
    "Use no tools. Reply with JSON only."
)
WORKER_USER_TEMPLATE = (
    "Solve every task below and return only a JSON object of the form "
    '{"results": [{"task_id": "t-000", "answer": "<value>"}]} '
    "covering exactly these task ids in order.\nTasks:\n__TASK_LINES__"
)
VERIFIER_SYSTEM = (
    "You are the verifier in a controlled multi-role task pipeline. "
    "Use no tools. Reply with JSON only."
)
VERIFIER_USER_TEMPLATE = (
    "For each task decide whether the candidate answer is correct.\n"
    "Items:\n__ITEM_LINES__\n"
    "Return only a JSON object of the form "
    '{"verifications": [{"task_id": "t-000", "verified": true, '
    '"reason": "short reason"}]} covering every task id exactly once.'
)


class BudgetExceeded(Exception):
    """Raised when a run-level call, token, time, or host safety limit is hit."""


class TrialInfrastructureError(Exception):
    """Raised when mailbox setup or local execution fails unexpectedly."""


def _parse_int_list(text: str) -> list[int]:
    values = [int(item.strip()) for item in text.split(",") if item.strip()]
    if not values or any(value <= 0 for value in values):
        raise argparse.ArgumentTypeError(f"invalid positive integer list: {text}")
    return values


def _parse_aliases(values: list[str]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for item in values:
        if "=" not in item:
            raise argparse.ArgumentTypeError(f"invalid model alias: {item}")
        requested, actual = item.split("=", 1)
        requested, actual = requested.strip(), actual.strip()
        if not requested or not actual:
            raise argparse.ArgumentTypeError(f"invalid model alias: {item}")
        aliases[requested] = actual
    return aliases


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--active-root", required=True)
    parser.add_argument("--shared-root", required=True)
    parser.add_argument("--mailbox-src", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--label", default="")
    parser.add_argument("--api-base", default="https://rosetta.service.oaklight.top")
    parser.add_argument(
        "--connect-to", default=os.environ.get("MANSIO_R6_CONNECT_TO", "")
    )
    parser.add_argument("--api-key-env", default="MANSIO_ROSETTA_API_KEY")
    parser.add_argument("--requested-models", default=DEFAULT_REQUESTED)
    parser.add_argument("--model-alias", action="append", default=[])
    parser.add_argument(
        "--scales", type=_parse_int_list, default=_parse_int_list("4,8,16")
    )
    parser.add_argument("--worker-slots", type=int, default=2)
    parser.add_argument("--task-seed", type=int, default=20261219)
    parser.add_argument("--model-seed", type=int, default=20261219)
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--max-tokens", type=int, default=1024)
    parser.add_argument("--max-prompt-chars", type=int, default=4000)
    parser.add_argument("--max-retries", type=int, default=1)
    parser.add_argument("--model-timeout-s", type=float, default=30.0)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--max-requests-per-minute", type=float, default=60.0)
    parser.add_argument("--max-tokens-per-minute", type=float, default=30000.0)
    parser.add_argument("--max-total-calls", type=int, default=320)
    parser.add_argument("--max-total-tokens", type=int, default=250000)
    parser.add_argument("--total-budget-s", type=float, default=900.0)
    parser.add_argument("--max-load1", type=float, default=4.0)
    parser.add_argument("--min-avail-mb", type=float, default=32768.0)
    parser.add_argument("--max-total-rss-mb", type=float, default=2048.0)
    parser.add_argument("--limit-configs", type=int, default=0)
    parser.add_argument("--config-filter", default="")
    parser.add_argument("--skip-availability-probes", action="store_true")
    args = parser.parse_args()
    aliases = _parse_aliases(args.model_alias)
    args.model_aliases = aliases
    args.requested_models = [
        item.strip() for item in args.requested_models.split(",") if item.strip()
    ]
    if not args.requested_models:
        parser.error("--requested-models must not be empty")
    if args.concurrency != 1:
        parser.error("R6 enforces sequential model calls (--concurrency must be 1)")
    if args.worker_slots < 1:
        parser.error("--worker-slots must be >= 1")
    if args.max_retries < 0 or args.max_tokens < 1:
        parser.error("invalid retry or token budget")
    return args


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _prompt_template_hashes() -> dict[str, str]:
    return {
        "router_system": _sha256_text(ROUTER_SYSTEM),
        "router_user": _sha256_text(ROUTER_USER_TEMPLATE),
        "planner_system": _sha256_text(PLANNER_SYSTEM),
        "planner_user": _sha256_text(PLANNER_USER_TEMPLATE),
        "worker_system": _sha256_text(WORKER_SYSTEM_TEMPLATE),
        "worker_user": _sha256_text(WORKER_USER_TEMPLATE),
        "verifier_system": _sha256_text(VERIFIER_SYSTEM),
        "verifier_user": _sha256_text(VERIFIER_USER_TEMPLATE),
    }


# -- deterministic task set and oracle -------------------------------------


def generate_tasks(scale: int, seed: int) -> list[dict[str, Any]]:
    """Generate a deterministic, shared task set for one scale."""
    tasks: list[dict[str, Any]] = []
    for index in range(scale):
        rng = random.Random(seed * 1000 + index)
        a = rng.randint(10, 99)
        b = rng.randint(10, 99)
        c = rng.randint(2, 50)
        if rng.random() < 0.5:
            expression = f"({a} * {b}) + {c}"
            answer = a * b + c
        else:
            expression = f"({a} + {b}) * {c}"
            answer = (a + b) * c
        tasks.append(
            {
                "id": f"t-{index:03d}",
                "prompt": f"Compute {expression}. Return the integer result.",
                "expected": str(answer),
            }
        )
    return tasks


def _task_lines(tasks: list[dict[str, Any]]) -> str:
    return "\n".join(f"- {task['id']}: {task['prompt']}" for task in tasks)


def router_messages(tasks: list[dict[str, Any]], slots: int) -> tuple[str, str]:
    task_ids = ", ".join(task["id"] for task in tasks)
    user = ROUTER_USER_TEMPLATE.replace("__MAX_SLOT__", str(slots - 1)).replace(
        "__TASK_IDS__", task_ids
    )
    return ROUTER_SYSTEM, user


def planner_messages(
    routes: dict[str, int], tasks: list[dict[str, Any]], slots: int
) -> tuple[str, str]:
    lines = []
    for slot in range(slots):
        ids = [task["id"] for task in tasks if routes.get(task["id"]) == slot]
        lines.append(f"slot {slot}: {', '.join(ids) if ids else '(none)'}")
    user = PLANNER_USER_TEMPLATE.replace("__ROUTING_LINES__", "\n".join(lines))
    return PLANNER_SYSTEM, user


def worker_messages(slot: int, tasks: list[dict[str, Any]]) -> tuple[str, str]:
    system = WORKER_SYSTEM_TEMPLATE.replace("__SLOT__", str(slot))
    user = WORKER_USER_TEMPLATE.replace("__TASK_LINES__", _task_lines(tasks))
    return system, user


def verifier_messages(
    tasks: list[dict[str, Any]], candidates: dict[str, str | None]
) -> tuple[str, str]:
    items = []
    for task in tasks:
        candidate = candidates.get(task["id"])
        shown = "<missing>" if candidate is None else candidate
        items.append(f"- {task['id']}: {task['prompt']} | candidate: {shown}")
    user = VERIFIER_USER_TEMPLATE.replace("__ITEM_LINES__", "\n".join(items))
    return VERIFIER_SYSTEM, user


# -- parsers and deterministic oracle --------------------------------------


def _extract_json_object(content: str) -> tuple[dict | None, str | None]:
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None, "no JSON object in content"
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        return None, f"invalid JSON: {exc}"
    if not isinstance(parsed, dict):
        return None, "JSON root is not an object"
    return parsed, None


def parse_routes(
    content: str, task_ids: list[str], slots: int
) -> tuple[dict[str, int] | None, str | None]:
    data, error = _extract_json_object(content)
    if error:
        return None, error
    assert data is not None
    raw = data.get("routes")
    if not isinstance(raw, dict):
        return None, "missing routes object"
    routes: dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, bool):
            return None, f"route for {key} is bool"
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        if not isinstance(value, int):
            return None, f"route for {key} is not an integer slot"
        if value < 0 or value >= slots:
            return None, f"route for {key} out of range"
        routes[str(key)] = value
    if set(routes) != set(task_ids):
        return None, "routes do not cover task ids exactly once"
    return routes, None


def parse_plans(
    content: str, routes: dict[str, int], slots: int
) -> tuple[dict[int, list[str]] | None, str | None]:
    data, error = _extract_json_object(content)
    if error:
        return None, error
    assert data is not None
    raw = data.get("plans")
    if not isinstance(raw, dict):
        return None, "missing plans object"
    plans: dict[int, list[str]] = {slot: [] for slot in range(slots)}
    seen: list[str] = []
    for key, value in raw.items():
        try:
            slot = int(str(key).strip())
        except ValueError:
            return None, f"plan key {key!r} is not a slot"
        if slot < 0 or slot >= slots:
            return None, f"plan slot {slot} out of range"
        if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
            return None, f"plan for slot {slot} is not a list of task ids"
        plans[slot].extend(value)
        seen.extend(value)
    if len(seen) != len(set(seen)):
        return None, "plans contain duplicate task ids"
    if set(seen) != set(routes):
        return None, "plans do not cover task ids exactly once"
    for slot, ids in plans.items():
        for task_id in ids:
            if routes[task_id] != slot:
                return None, f"plan moved {task_id} away from routed slot {slot}"
    return plans, None


def parse_worker_results(
    content: str, task_ids: list[str]
) -> tuple[dict[str, str] | None, str | None]:
    data, error = _extract_json_object(content)
    if error:
        return None, error
    assert data is not None
    raw = data.get("results")
    if not isinstance(raw, list):
        return None, "missing results list"
    answers: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict):
            return None, "result item is not an object"
        task_id = item.get("task_id")
        if not isinstance(task_id, str) or "answer" not in item:
            return None, "result item lacks task_id or answer"
        answer = item.get("answer")
        if isinstance(answer, bool) or not isinstance(answer, (str, int, float)):
            return None, f"invalid answer type for {task_id}"
        if task_id in answers:
            return None, f"duplicate task_id {task_id} in results"
        answers[task_id] = str(answer).strip()
    if set(answers) != set(task_ids):
        return None, "worker results do not cover assigned task ids exactly once"
    return answers, None


def parse_verifications(
    content: str, task_ids: list[str]
) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    data, error = _extract_json_object(content)
    if error:
        return None, error
    assert data is not None
    raw = data.get("verifications")
    if not isinstance(raw, list):
        return None, "missing verifications list"
    decisions: dict[str, dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            return None, "verification item is not an object"
        task_id = item.get("task_id")
        verified = item.get("verified")
        if not isinstance(task_id, str) or not isinstance(verified, bool):
            return None, "verification item lacks string task_id or bool verified"
        if task_id in decisions:
            return None, f"duplicate task_id {task_id} in verifications"
        decisions[task_id] = {
            "verified": verified,
            "reason": str(item.get("reason", ""))[:200],
        }
    if set(decisions) != set(task_ids):
        return None, "verifications do not cover task ids exactly once"
    return decisions, None


# -- models, availability, configs -----------------------------------------


def _model_summary(item: dict) -> dict:
    return {
        key: item.get(key)
        for key in (
            "id",
            "owned_by",
            "api_standard",
            "capabilities",
            "contextWindow",
            "context_length",
            "max_input_tokens",
            "max_output_tokens",
            "maxTokens",
            "providers",
            "routing_strategy",
        )
        if key in item
    }


class ModelRunner:
    """Sequential, rate-limited model call runner with shared call budgets."""

    def __init__(
        self,
        client: model_http.ModelHTTPClient,
        args: argparse.Namespace,
        started_monotonic: float,
    ) -> None:
        self.client = client
        self.args = args
        self.started_monotonic = started_monotonic
        self.request_count = 0
        self.total_tokens = 0
        self.timeouts = 0
        self._last_request_start: float | None = None
        self._token_events: list[tuple[float, int]] = []
        self.rate_limit_wait_total_ms = 0.0

    def _check_budget(self) -> None:
        elapsed = time.monotonic() - self.started_monotonic
        if elapsed > self.args.total_budget_s:
            raise BudgetExceeded(
                f"total_budget_s {elapsed:.2f} > {self.args.total_budget_s}"
            )
        if self.request_count >= self.args.max_total_calls:
            raise BudgetExceeded(f"max_total_calls {self.args.max_total_calls}")
        if self.total_tokens >= self.args.max_total_tokens:
            raise BudgetExceeded(f"max_total_tokens {self.args.max_total_tokens}")

    def _rate_wait(self) -> float:
        started = time.monotonic()
        while True:
            self._check_budget()
            now = time.monotonic()
            wait = 0.0
            if (
                self.args.max_requests_per_minute > 0
                and self._last_request_start is not None
            ):
                wait = max(
                    wait,
                    self._last_request_start
                    + 60.0 / self.args.max_requests_per_minute
                    - now,
                )
            if self.args.max_tokens_per_minute > 0:
                recent = [
                    (ts, tok) for ts, tok in self._token_events if now - ts < 60.0
                ]
                if sum(tok for _ts, tok in recent) >= self.args.max_tokens_per_minute:
                    oldest = min(ts for ts, _tok in recent)
                    wait = max(wait, oldest + 60.0 - now + 0.01)
            if wait <= 0:
                return (time.monotonic() - started) * 1000.0
            time.sleep(min(wait, 1.0))

    def call(
        self,
        *,
        role: str,
        model: str,
        system: str,
        user: str,
        parser: Callable[[str], tuple[Any, str | None]],
        config_id: str,
        scale: int,
        slot: int | None = None,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        prompt_chars = len(system) + len(user)
        if prompt_chars > self.args.max_prompt_chars:
            return {
                "role": role,
                "slot": slot,
                "model": model,
                "config_id": config_id,
                "scale": scale,
                "ok": False,
                "parsed": None,
                "retries": 0,
                "tokens": {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                },
                "attempts": [
                    {
                        "attempt": 0,
                        "ok": False,
                        "error_type": "PromptBudgetExceeded",
                        "error": f"{prompt_chars} > {self.args.max_prompt_chars}",
                        "latency_ms": 0.0,
                    }
                ],
                "error": "prompt budget exceeded",
            }
        attempts: list[dict[str, Any]] = []
        parsed: Any = None
        ok = False
        last_error: str | None = None
        tokens = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
        }
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": self.args.max_tokens if max_tokens is None else max_tokens,
            "temperature": self.args.temperature,
            "seed": self.args.model_seed,
        }
        for attempt_index in range(self.args.max_retries + 1):
            wait_ms = self._rate_wait()
            self.rate_limit_wait_total_ms += wait_ms
            self._check_budget()
            self.request_count += 1
            self._last_request_start = time.monotonic()
            response = self.client.chat_completion(
                payload, timeout_s=self.args.model_timeout_s
            )
            attempt: dict[str, Any] = {
                "attempt": attempt_index + 1,
                "ok": False,
                "http_status": response.get("http_status"),
                "latency_ms": response.get("latency_ms"),
                "rate_limit_wait_ms": round(wait_ms, 3),
            }
            if not response.get("ok"):
                error = (
                    response.get("error")
                    or response.get("parse_error")
                    or "request failed"
                )
                etype = response.get("error_type") or "RequestError"
                timeout = (
                    etype.lower()
                    in (
                        "timeouterror",
                        "timeout",
                        "timeoutexpired",
                        "socket.timeout",
                    )
                    or "timed out" in str(error).lower()
                    or "timeout" in str(error).lower()
                )
                if timeout:
                    self.timeouts += 1
                    attempt["timeout"] = True
                attempt.update({"error_type": etype, "error": str(error)[:300]})
                attempts.append(attempt)
                last_error = f"{etype}: {error}"
                continue
            data = response.get("parsed")
            if not isinstance(data, dict):
                error = response.get("parse_error") or "response was not a JSON object"
                attempt.update({"error_type": "JSONError", "error": str(error)[:300]})
                attempts.append(attempt)
                last_error = str(error)
                continue
            usage_raw = data.get("usage") or {}
            details = (
                usage_raw.get("completion_tokens_details")
                or usage_raw.get("output_tokens_details")
                or {}
            )
            prompt_tokens = int(
                usage_raw.get("prompt_tokens", usage_raw.get("input_tokens", 0)) or 0
            )
            completion_tokens = int(
                usage_raw.get("completion_tokens", usage_raw.get("output_tokens", 0))
                or 0
            )
            reasoning_tokens = int(
                details.get("reasoning_tokens", details.get("thinking_tokens", 0)) or 0
            )
            total_tokens = int(
                usage_raw.get("total_tokens") or prompt_tokens + completion_tokens
            )
            tokens["prompt_tokens"] += prompt_tokens
            tokens["completion_tokens"] += completion_tokens
            tokens["reasoning_tokens"] += reasoning_tokens
            tokens["total_tokens"] += total_tokens
            self.total_tokens += total_tokens
            self._token_events.append((time.monotonic(), total_tokens))
            choices = data.get("choices") or []
            content = ""
            finish_reason = None
            if choices:
                first = choices[0] or {}
                finish_reason = first.get("finish_reason")
                message = first.get("message") or {}
                raw_content = message.get("content")
                if isinstance(raw_content, str):
                    content = raw_content
                elif isinstance(raw_content, list):
                    content = "".join(
                        str(part.get("text", ""))
                        for part in raw_content
                        if isinstance(part, dict)
                    )
                elif raw_content is not None:
                    content = str(raw_content)
            attempt.update(
                {
                    "usage": {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "reasoning_tokens": reasoning_tokens,
                        "total_tokens": total_tokens,
                    },
                    "finish_reason": finish_reason,
                    "request_id": data.get("id"),
                    "response_model": data.get("model"),
                    "prompt_chars": prompt_chars,
                    "content_sha256": _sha256_text(content),
                    "content_preview": content[:500],
                }
            )
            if finish_reason == "length":
                attempt["truncated"] = True
            if not content.strip():
                attempt.update(
                    {
                        "error_type": "EmptyContent",
                        "error": f"finish_reason={finish_reason!r}",
                    }
                )
                attempts.append(attempt)
                last_error = f"empty content (finish_reason={finish_reason!r})"
                continue
            parsed_result, parse_error = parser(content)
            if parse_error is None:
                attempt["ok"] = True
                attempts.append(attempt)
                parsed = parsed_result
                ok = True
                last_error = None
                break
            attempt.update({"error_type": "SchemaError", "error": parse_error})
            attempts.append(attempt)
            last_error = parse_error
        return {
            "role": role,
            "slot": slot,
            "model": model,
            "config_id": config_id,
            "scale": scale,
            "ok": ok,
            "parsed": parsed,
            "retries": max(0, len(attempts) - 1),
            "tokens": tokens,
            "attempts": attempts,
            "error": last_error,
        }


# -- trial execution --------------------------------------------------------


def _run_trial(
    *,
    config: dict[str, Any],
    scale: int,
    tasks: list[dict[str, Any]],
    mailbox_mod: Any,
    active_root: Path,
    work_root: Path,
    runner: ModelRunner,
    args: argparse.Namespace,
) -> dict[str, Any]:
    task_ids = [task["id"] for task in tasks]
    task_by_id = {task["id"]: task for task in tasks}
    slots = args.worker_slots
    trial_started = time.perf_counter()
    trial_wall_start = time.time()
    calls: list[dict[str, Any]] = []
    stage_failures: list[str] = []
    trial_dir = Path(
        tempfile.mkdtemp(
            prefix=f"r6-{config['id'].replace(':', '-')[:40]}-", dir=work_root
        )
    )
    os.chmod(trial_dir, 0o700)
    routes: dict[str, int] | None = None
    plans: dict[int, list[str]] | None = None
    answers: dict[str, str] = {}
    verifications: dict[str, dict[str, Any]] = {}
    mailbox_metrics: dict[str, Any] = {"created": False}
    plan_preserved = False
    task_outcomes: list[dict[str, Any]] = [
        {
            "task_id": task["id"],
            "completion": False,
            "candidate": None,
            "oracle_correct": False,
            "verifier_verified": False,
            "verified": False,
        }
        for task in tasks
    ]
    try:
        # Router
        r_sys, r_user = router_messages(tasks, slots)
        router_call = runner.call(
            role="router",
            model=config["roles"]["router"],
            system=r_sys,
            user=r_user,
            parser=lambda content: parse_routes(content, task_ids, slots),
            config_id=config["id"],
            scale=scale,
        )
        calls.append(router_call)
        if router_call["ok"]:
            routes = router_call["parsed"]
        else:
            stage_failures.append(f"router_failed: {router_call.get('error')}")

        # Planner
        if routes is not None:
            p_sys, p_user = planner_messages(routes, tasks, slots)
            planner_call = runner.call(
                role="planner",
                model=config["roles"]["planner"],
                system=p_sys,
                user=p_user,
                parser=lambda content: parse_plans(content, routes, slots),
                config_id=config["id"],
                scale=scale,
            )
            calls.append(planner_call)
            if planner_call["ok"]:
                plans = planner_call["parsed"]
            else:
                stage_failures.append(f"planner_failed: {planner_call.get('error')}")

        # Mailbox-coordinated worker execution
        worker_calls: list[dict[str, Any]] = []
        worker_slots_skipped = 0
        mailbox_errors: list[str] = []
        if plans is not None:
            db_path = trial_dir / "mailbox.db"
            box = None
            claimed_ids: list[str] = []
            claimed_by_slot: dict[int, list[str]] = {}
            acked_ids: list[str] = []
            try:
                box = mailbox_mod.Mailbox(db_path)
                for slot in range(slots):
                    for task_id in plans[slot]:
                        box.enqueue(
                            f"slot-{slot}",
                            task_by_id[task_id]["prompt"],
                            sender="planner",
                            message_id=task_id,
                        )
                for slot in range(slots):
                    slot_ids = plans[slot]
                    if not slot_ids:
                        worker_slots_skipped += 1
                        continue
                    claims = []
                    slot_claim_ids: list[str] = []
                    for _ in slot_ids:
                        claim = box.claim(
                            f"slot-{slot}",
                            f"worker-{slot}",
                            lease_ms=30_000,
                        )
                        if claim is None:
                            mailbox_errors.append(
                                f"claim_none_slot_{slot}_after_{len(claims)}"
                            )
                            break
                        claims.append(claim)
                        slot_claim_ids.append(claim.message_id)
                        claimed_ids.append(claim.message_id)
                    claimed_by_slot[slot] = slot_claim_ids
                    claimed_tasks = [task_by_id[mid] for mid in slot_claim_ids]
                    w_sys, w_user = worker_messages(slot, claimed_tasks)
                    worker_call = runner.call(
                        role="worker",
                        slot=slot,
                        model=config["roles"]["worker"],
                        system=w_sys,
                        user=w_user,
                        parser=lambda content, ids=slot_claim_ids: parse_worker_results(
                            content, ids
                        ),
                        config_id=config["id"],
                        scale=scale,
                    )
                    calls.append(worker_call)
                    worker_calls.append(worker_call)
                    if worker_call["ok"]:
                        slot_answers = worker_call["parsed"]
                        answers.update(slot_answers)
                    else:
                        stage_failures.append(
                            f"worker_failed_slot_{slot}: {worker_call.get('error')}"
                        )
                        slot_answers = {}
                    for claim in claims:
                        result_text = slot_answers.get(
                            claim.message_id, "__worker_unparsed__"
                        )
                        try:
                            box.ack(claim, result=result_text)
                            acked_ids.append(claim.message_id)
                        except Exception as exc:  # noqa: BLE001
                            mailbox_errors.append(
                                f"ack_error_{claim.message_id}: "
                                f"{type(exc).__name__}: {exc}"
                            )
                messages = box.list_messages()
                status_counts: dict[str, int] = {}
                for msg in messages:
                    status_counts[msg.status] = status_counts.get(msg.status, 0) + 1
                expected_slot_by_id = {
                    task_id: slot
                    for slot in range(slots)
                    for task_id in plans[slot]
                }
                message_ids = [msg.id for msg in messages]
                plan_preserved = bool(
                    len(messages) == len(expected_slot_by_id)
                    and set(message_ids) == set(expected_slot_by_id)
                    and all(
                        msg.recipient == f"slot-{expected_slot_by_id[msg.id]}"
                        for msg in messages
                    )
                    and all(msg.status == "acked" for msg in messages)
                    and all(
                        claimed_by_slot.get(slot, []) == plans[slot]
                        for slot in range(slots)
                    )
                    and len(acked_ids) == len(expected_slot_by_id)
                    and set(acked_ids) == set(expected_slot_by_id)
                    and all(
                        msg.result == answers.get(msg.id, "__worker_unparsed__")
                        for msg in messages
                    )
                )
                mailbox_metrics = {
                    "created": True,
                    "messages": len(messages),
                    "status_counts": status_counts,
                    "attempt_values": sorted({msg.attempt for msg in messages}),
                    "redelivered": sum(1 for msg in messages if msg.attempt > 1),
                    "duplicates": len(acked_ids) - len(set(acked_ids)),
                    "duplicate_claims": len(claimed_ids) - len(set(claimed_ids)),
                    "duplicate_messages": len(message_ids) - len(set(message_ids)),
                    "not_acked": sum(1 for msg in messages if msg.status != "acked"),
                    "errors": mailbox_errors,
                    "plan_preserved": plan_preserved,
                }
            except Exception as exc:  # noqa: BLE001
                stage_failures.append(f"mailbox_failed: {type(exc).__name__}: {exc}")
                mailbox_metrics = {
                    "created": True,
                    "errors": mailbox_errors + [f"{type(exc).__name__}: {exc}"],
                }
            finally:
                if box is not None:
                    try:
                        box.close()
                    except Exception:  # noqa: BLE001
                        pass

        # Verifier (called with all tasks, using missing markers when needed)
        candidates = {task["id"]: answers.get(task["id"]) for task in tasks}
        v_sys, v_user = verifier_messages(tasks, candidates)
        verifier_call = runner.call(
            role="verifier",
            model=config["roles"]["verifier"],
            system=v_sys,
            user=v_user,
            parser=lambda content: parse_verifications(content, task_ids),
            config_id=config["id"],
            scale=scale,
        )
        calls.append(verifier_call)
        verifier_valid = bool(verifier_call["ok"])
        if verifier_valid:
            verifications = verifier_call["parsed"]
        else:
            stage_failures.append(f"verifier_failed: {verifier_call.get('error')}")

        # Oracle scoring
        for outcome in task_outcomes:
            task_id = outcome["task_id"]
            candidate = answers.get(task_id)
            outcome["completion"] = candidate is not None
            outcome["candidate"] = candidate
            oracle_correct = (
                candidate is not None
                and candidate.strip() == task_by_id[task_id]["expected"]
            )
            outcome["oracle_correct"] = oracle_correct
            decision = verifications.get(task_id)
            outcome["verifier_verified"] = bool(decision and decision["verified"])
            outcome["verified"] = bool(oracle_correct and outcome["verifier_verified"])
    finally:
        shutil.rmtree(trial_dir, ignore_errors=True)

    completion_count = sum(1 for item in task_outcomes if item["completion"])
    oracle_correct_count = sum(1 for item in task_outcomes if item["oracle_correct"])
    verified_count = sum(1 for item in task_outcomes if item["verified"])
    false_accepts = sum(
        1
        for item in task_outcomes
        if (not item["oracle_correct"]) and item["verifier_verified"]
    )
    false_rejects = sum(
        1
        for item in task_outcomes
        if item["oracle_correct"] and not item["verifier_verified"]
    )
    verifier_decisions = sum(
        1 for item in task_outcomes if item["task_id"] in verifications
    )
    verifier_agreement = sum(
        1
        for item in task_outcomes
        if item["task_id"] in verifications
        and bool(verifications[item["task_id"]]["verified"])
        == bool(item["oracle_correct"])
    )
    routing_counts = None
    routing_gini = None
    if routes is not None:
        routing_counts = [
            sum(1 for value in routes.values() if value == slot)
            for slot in range(slots)
        ]
        routing_gini = rt.gini(routing_counts)

    attempts_flat = [attempt for call in calls for attempt in call.get("attempts", [])]
    call_latencies = [
        float(attempt["latency_ms"])
        for attempt in attempts_flat
        if isinstance(attempt.get("latency_ms"), (int, float))
    ]
    tokens = {
        "prompt_tokens": sum(int(call["tokens"]["prompt_tokens"]) for call in calls),
        "completion_tokens": sum(
            int(call["tokens"]["completion_tokens"]) for call in calls
        ),
        "reasoning_tokens": sum(
            int(call["tokens"]["reasoning_tokens"]) for call in calls
        ),
        "total_tokens": sum(int(call["tokens"]["total_tokens"]) for call in calls),
    }
    tokens_by_role: dict[str, dict[str, int]] = {}
    for role in ROLE_NAMES:
        role_calls = [call for call in calls if call["role"] == role]
        tokens_by_role[role] = {
            "calls": len(role_calls),
            "attempts": sum(len(call.get("attempts", [])) for call in role_calls),
            "prompt_tokens": sum(
                int(call["tokens"]["prompt_tokens"]) for call in role_calls
            ),
            "completion_tokens": sum(
                int(call["tokens"]["completion_tokens"]) for call in role_calls
            ),
            "reasoning_tokens": sum(
                int(call["tokens"]["reasoning_tokens"]) for call in role_calls
            ),
            "total_tokens": sum(
                int(call["tokens"]["total_tokens"]) for call in role_calls
            ),
        }
    latency_by_role = {
        role: rt.ms_stats(
            [
                float(attempt["latency_ms"])
                for call in calls
                if call["role"] == role
                for attempt in call.get("attempts", [])
                if isinstance(attempt.get("latency_ms"), (int, float))
            ]
        )
        for role in ROLE_NAMES
    }
    failure_events = []
    for call in calls:
        for attempt in call.get("attempts", []):
            if not attempt.get("ok"):
                failure_events.append(
                    {
                        "role": call["role"],
                        "slot": call.get("slot"),
                        "model": call["model"],
                        "attempt": attempt.get("attempt"),
                        "type": attempt.get("error_type", "Error"),
                        "error": str(attempt.get("error", ""))[:300],
                        "timeout": bool(attempt.get("timeout")),
                    }
                )
    wall_ms = round((time.perf_counter() - trial_started) * 1000.0, 3)
    return {
        "config_id": config["id"],
        "team_type": config["team_type"],
        "single_model": config["single_model"],
        "roles": config["roles"],
        "distinct_models": sorted(set(config["roles"].values())),
        "scale": scale,
        "tasks_total": scale,
        "completion_count": completion_count,
        "completion_rate": round(completion_count / scale, 6),
        "oracle_correct_count": oracle_correct_count,
        "oracle_correct_rate": round(oracle_correct_count / scale, 6),
        "verified_yield_count": verified_count,
        "verified_yield_rate": round(verified_count / scale, 6),
        "coordination": {
            "router_valid": routes is not None,
            "planner_valid": plans is not None,
            "plan_preserved": plan_preserved,
            "routing_counts": routing_counts,
            "routing_gini": routing_gini,
            "worker_calls_made": len(worker_calls),
            "worker_calls_ok": sum(1 for call in worker_calls if call["ok"]),
            "worker_slots_skipped": worker_slots_skipped,
            "verifier_valid": verifier_valid,
            "verifier_decisions": verifier_decisions,
            "verifier_agreement_count": verifier_agreement,
            "verifier_agreement_rate": round(verifier_agreement / scale, 6)
            if verifier_decisions == scale
            else None,
            "false_accepts": false_accepts,
            "false_rejects": false_rejects,
            "all_stages_parsed": (
                routes is not None and plans is not None and verifier_valid
            ),
            "stage_failures": stage_failures,
        },
        "mailbox": mailbox_metrics,
        "outputs": {
            "routes": routes,
            "plans": {str(slot): ids for slot, ids in plans.items()}
            if plans is not None
            else None,
            "answers": answers,
            "verifications": verifications,
        },
        "task_outcomes": task_outcomes,
        "calls": calls,
        "call_count": len(attempts_flat),
        "retry_count": sum(int(call.get("retries", 0)) for call in calls),
        "timeout_count": sum(1 for attempt in attempts_flat if attempt.get("timeout")),
        "failure_count": len(failure_events),
        "failure_events": failure_events,
        "tokens": tokens,
        "tokens_by_role": tokens_by_role,
        "latency_ms": {
            "all_attempts": rt.ms_stats(call_latencies),
            "by_role": latency_by_role,
        },
        "cost_usd": None,
        "cost_status": "unavailable",
        "cost_per_verified_result_usd": None,
        "tokens_per_verified_result": (
            round(tokens["total_tokens"] / verified_count, 4)
            if verified_count
            else None
        ),
        "wall_ms": wall_ms,
        "started_at": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(trial_wall_start)
        ),
        "finished_at": _now_iso(),
    }


def _aggregate_rows(
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    if not rows:
        return {"trials": 0}
    total_tasks = sum(int(row["tasks_total"]) for row in rows)
    completion = sum(int(row["completion_count"]) for row in rows)
    oracle_correct = sum(int(row["oracle_correct_count"]) for row in rows)
    verified = sum(int(row["verified_yield_count"]) for row in rows)
    attempts = [
        attempt
        for row in rows
        for call in row["calls"]
        for attempt in call.get("attempts", [])
    ]
    latencies = [
        float(attempt["latency_ms"])
        for attempt in attempts
        if isinstance(attempt.get("latency_ms"), (int, float))
    ]
    tokens = {
        key: sum(int(row["tokens"][key]) for row in rows)
        for key in (
            "prompt_tokens",
            "completion_tokens",
            "reasoning_tokens",
            "total_tokens",
        )
    }
    by_role: dict[str, dict[str, Any]] = {}
    for role in ROLE_NAMES:
        role_tokens = {
            key: sum(int(row["tokens_by_role"][role][key]) for row in rows)
            for key in (
                "prompt_tokens",
                "completion_tokens",
                "reasoning_tokens",
                "total_tokens",
            )
        }
        role_latencies = [
            float(attempt["latency_ms"])
            for row in rows
            for call in row["calls"]
            if call["role"] == role
            for attempt in call.get("attempts", [])
            if isinstance(attempt.get("latency_ms"), (int, float))
        ]
        by_role[role] = {
            "calls": sum(int(row["tokens_by_role"][role]["calls"]) for row in rows),
            "attempts": sum(
                int(row["tokens_by_role"][role]["attempts"]) for row in rows
            ),
            "tokens": role_tokens,
            "latency_ms": rt.ms_stats(role_latencies),
        }
    return {
        "trials": len(rows),
        "tasks_total": total_tasks,
        "completion_count": completion,
        "completion_rate": round(completion / total_tasks, 6) if total_tasks else 0.0,
        "oracle_correct_count": oracle_correct,
        "oracle_correct_rate": round(oracle_correct / total_tasks, 6)
        if total_tasks
        else 0.0,
        "verified_yield_count": verified,
        "verified_yield_rate": round(verified / total_tasks, 6) if total_tasks else 0.0,
        "router_valid_count": sum(
            1 for row in rows if row["coordination"]["router_valid"]
        ),
        "planner_valid_count": sum(
            1 for row in rows if row["coordination"]["planner_valid"]
        ),
        "plan_preserved_count": sum(
            1 for row in rows if row["coordination"]["plan_preserved"]
        ),
        "all_stages_parsed_count": sum(
            1 for row in rows if row["coordination"]["all_stages_parsed"]
        ),
        "verifier_agreement_count": sum(
            int(row["coordination"]["verifier_agreement_count"]) for row in rows
        ),
        "verifier_decisions": sum(
            int(row["coordination"]["verifier_decisions"]) for row in rows
        ),
        "false_accepts": sum(int(row["coordination"]["false_accepts"]) for row in rows),
        "false_rejects": sum(int(row["coordination"]["false_rejects"]) for row in rows),
        "routing_gini_values": [
            row["coordination"]["routing_gini"]
            for row in rows
            if row["coordination"]["routing_gini"] is not None
        ],
        "mailbox_duplicates": sum(
            int(row["mailbox"].get("duplicates", 0)) for row in rows
        ),
        "mailbox_duplicate_claims": sum(
            int(row["mailbox"].get("duplicate_claims", 0)) for row in rows
        ),
        "mailbox_redelivered": sum(
            int(row["mailbox"].get("redelivered", 0)) for row in rows
        ),
        "mailbox_errors": sum(len(row["mailbox"].get("errors", [])) for row in rows),
        "call_count": len(attempts),
        "retry_count": sum(int(row["retry_count"]) for row in rows),
        "timeout_count": sum(int(row["timeout_count"]) for row in rows),
        "failure_count": sum(int(row["failure_count"]) for row in rows),
        "tokens": tokens,
        "tokens_by_role": by_role,
        "latency_ms": {
            "all_attempts": rt.ms_stats(latencies),
            "by_role": {role: by_role[role]["latency_ms"] for role in ROLE_NAMES},
        },
        "cost_usd": None,
        "cost_status": "unavailable",
        "cost_per_verified_result_usd": None,
        "tokens_per_verified_result": (
            round(tokens["total_tokens"] / verified, 4) if verified else None
        ),
        "wall_ms": rt.ms_stats([float(row["wall_ms"]) for row in rows]),
    }


def _build_configs(resolved: dict[str, str]) -> list[dict[str, Any]]:
    models = []
    for requested in resolved:
        actual = resolved[requested]
        if actual not in models:
            models.append(actual)
    configs: list[dict[str, Any]] = []
    for model in models:
        configs.append(
            {
                "id": f"homogeneous:{model}",
                "team_type": "homogeneous",
                "single_model": True,
                "roles": {role: model for role in ROLE_NAMES},
            }
        )
    base = resolved.get("inkling-2-small", models[0])
    swap_alt = resolved.get("ergo", models[1] if len(models) > 1 else models[0])
    for role in ROLE_NAMES:
        roles = {name: base for name in ROLE_NAMES}
        roles[role] = swap_alt
        configs.append(
            {
                "id": f"role_swap:{role}={swap_alt}",
                "team_type": "role_swap",
                "single_model": False,
                "roles": roles,
            }
        )
    inkling = resolved.get("inkling-2-small", models[0])
    muse = resolved.get("muse-spark-open", swap_alt)
    ergo = resolved.get("ergo", models[0])
    flash = resolved.get("nemohonk-flash", resolved.get("nemochonk-flash", models[0]))
    nano = resolved.get("nemohonk-nano", resolved.get("nemochonk-nano", models[0]))
    mixed = [
        (
            "mixed:inkling_router_planner_flash_worker_ergo_verifier",
            {"router": inkling, "planner": inkling, "worker": flash, "verifier": ergo},
        ),
        (
            "mixed:inkling_router_muse_planner_nano_worker_flash_verifier",
            {"router": inkling, "planner": muse, "worker": nano, "verifier": flash},
        ),
        (
            "mixed:four_model_roles",
            {"router": inkling, "planner": muse, "worker": ergo, "verifier": flash},
        ),
    ]
    for config_id, roles in mixed:
        configs.append(
            {
                "id": config_id,
                "team_type": "mixed",
                "single_model": len(set(roles.values())) == 1,
                "roles": roles,
            }
        )
    return configs


def _base_context(
    *,
    args: argparse.Namespace,
    active_root: Path,
    shared_root: Path,
    mailbox_src: Path,
    shared_fs: str,
    active_fs: str,
    started_at: str,
    host: dict,
) -> dict[str, Any]:
    return {
        "experiment": "r6_multi_model",
        "label": args.label,
        "started_at": started_at,
        "parameters": {
            "requested_models": args.requested_models,
            "model_aliases": args.model_aliases,
            "scales": args.scales,
            "worker_slots": args.worker_slots,
            "task_seed": args.task_seed,
            "model_seed": args.model_seed,
            "temperature": args.temperature,
            "max_tokens": args.max_tokens,
            "max_prompt_chars": args.max_prompt_chars,
            "max_retries": args.max_retries,
            "model_timeout_s": args.model_timeout_s,
            "concurrency_requests": args.concurrency,
            "max_requests_per_minute": args.max_requests_per_minute,
            "max_tokens_per_minute": args.max_tokens_per_minute,
            "max_total_calls": args.max_total_calls,
            "max_total_tokens": args.max_total_tokens,
            "total_budget_s": args.total_budget_s,
            "api_base": args.api_base,
            "connect_to": args.connect_to,
            "api_key_env": args.api_key_env,
        },
        "controls": {
            "same_task_set_across_configs": True,
            "task_seed": args.task_seed,
            "model_seed": args.model_seed,
            "same_prompt_templates": True,
            "prompt_template_sha256": _prompt_template_hashes(),
            "tools_enabled": False,
            "tool_policy": "no tools; JSON text only",
            "context_budget": {
                "max_prompt_chars": args.max_prompt_chars,
                "max_tokens": args.max_tokens,
            },
            "concurrency_requests": 1,
            "verification_oracle": (
                "deterministic integer arithmetic oracle; verified yield = "
                "oracle-correct worker answer accepted by verifier"
            ),
            "retry_rules": (
                f"max_retries={args.max_retries} on transport/timeout/HTTP/"
                "invalid-JSON/schema errors; no semantic retry on wrong answers"
            ),
            "rate_limits": {
                "concurrency_requests": 1,
                "max_requests_per_minute": args.max_requests_per_minute,
                "max_tokens_per_minute": args.max_tokens_per_minute,
                "max_total_calls": args.max_total_calls,
                "max_total_tokens": args.max_total_tokens,
                "total_budget_s": args.total_budget_s,
            },
            "model_role": "roles router/planner/worker/verifier recorded per call and config",
            "team_type": "homogeneous, role_swap, mixed; single_model flag recorded",
            "cost": "unavailable: Rosetta /v1/models exposes no pricing metadata",
        },
        "user_authorization": {
            "basis": (
                "user requested this controlled multi-model R6 experiment "
                "(muse-spark-open, ergo, nemohonk-flash, nemohonk-nano alongside "
                "inkling-2-small) with explicit rate limits and site policy; "
                "earlier user message confirmed lambda10 + inkling-2-small for "
                "Mansio research within actual site policy and bounded resource safety"
            ),
            "scope": (
                "user-level approval only; not a site-owner ticket, quota "
                "confirmation, or local policy file"
            ),
            "models_requested": args.requested_models,
            "budgets": {
                "max_requests_per_minute": args.max_requests_per_minute,
                "max_tokens_per_minute": args.max_tokens_per_minute,
                "max_total_calls": args.max_total_calls,
                "max_total_tokens": args.max_total_tokens,
                "total_budget_s": args.total_budget_s,
            },
        },
        "policy": {
            "checked": True,
            "sources": rt.POLICY_SOURCES,
            "lambda10_classification": (
                "CELS managed compute environment (LAMBDA) listed under managed "
                "compute for the 240 data center; compute nodes permit CPU jobs"
            ),
            "site_owner_specific_approval": (
                "unconfirmed: no local permission/quota file or ticket found; "
                "user explicitly confirmed lambda10 + model runs for Mansio "
                "research within site policy and bounded resource safety"
            ),
            "decision": (
                "bounded sequential model-assisted trials with explicit rate "
                "limits, 1-CPU affinity, nice 19, ulimits, time/token/call "
                "budgets, and host contention/memory stop conditions"
            ),
        },
        "safety": {
            "cpu_affinity": host["cpu_affinity"],
            "nice": host["nice"],
            "max_load1": args.max_load1,
            "contention_stop_metric": "other_user_runnable_tasks",
            "max_other_user_runnable": args.max_load1,
            "min_avail_mb": args.min_avail_mb,
            "max_total_rss_mb": args.max_total_rss_mb,
            "outer_runner_ulimits": {
                "cpu_s": 120,
                "virtual_memory_kib": 2097152,
                "open_files": 256,
                "file_size_kib": 65536,
            },
        },
        "host_snapshot": host,
        "source_commits": common.source_commits(
            mailbox_src=mailbox_src, script_file=__file__
        ),
        "script_sha256": common.script_sha256(
            [
                __file__,
                Path(__file__).parent / "common.py",
                Path(__file__).parent / "model_http.py",
                Path(__file__).parent / "scaling_runtime.py",
            ]
        ),
        "paths": {
            "active_root": str(active_root),
            "shared_root": str(shared_root),
            "shared_fs": shared_fs,
            "active_fs": active_fs,
            "mailbox_src": str(mailbox_src),
        },
    }


def main() -> int:
    args = _parse_args()
    started_at = _now_iso()
    started_monotonic = time.monotonic()
    active_root = Path(args.active_root).resolve()
    shared_root = Path(args.shared_root).resolve()
    mailbox_src = Path(args.mailbox_src).resolve()
    out_path = Path(args.out)
    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        print(
            f"ERROR: missing API key environment variable {args.api_key_env}",
            file=sys.stderr,
        )
        return 1
    shared_fs = rt.fs_type(shared_root)
    active_fs = rt.fs_type(active_root)
    if shared_fs not in ("nfs", "nfs4"):
        print(
            f"ERROR: shared root {shared_root} is not NFS ({shared_fs})",
            file=sys.stderr,
        )
        return 1
    if active_fs != "ext4":
        print(
            f"ERROR: active root {active_root} is not ext4 ({active_fs})",
            file=sys.stderr,
        )
        return 1
    if not mailbox_src.joinpath("mansio_v1", "mailbox.py").is_file():
        print(f"ERROR: mailbox source missing under {mailbox_src}", file=sys.stderr)
        return 1
    if not active_root.is_dir():
        print(f"ERROR: active root missing: {active_root}", file=sys.stderr)
        return 1
    shared_sqlite = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite:
        print(
            f"ERROR: SQLite files under shared root before run: {shared_sqlite[:5]}",
            file=sys.stderr,
        )
        return 1
    host = rt.host_snapshot()
    context = _base_context(
        args=args,
        active_root=active_root,
        shared_root=shared_root,
        mailbox_src=mailbox_src,
        shared_fs=shared_fs,
        active_fs=active_fs,
        started_at=started_at,
        host=host,
    )
    client = model_http.ModelHTTPClient(
        api_base=args.api_base,
        connect_to=args.connect_to,
        api_key=api_key,
        default_timeout_s=args.model_timeout_s,
    )

    # Verify exact model IDs and availability through the models API first.
    availability: dict[str, Any] = {
        "endpoint": args.api_base.rstrip("/") + "/v1/models",
        "checked_at": _now_iso(),
        "requested": args.requested_models,
        "aliases": args.model_aliases,
        "resolved": {},
        "api_ids": [],
        "missing_requested": [],
    }
    models_response = client.list_models(timeout_s=args.model_timeout_s)
    if not models_response.get("ok") or not isinstance(
        models_response.get("parsed"), dict
    ):
        availability["error"] = (
            models_response.get("error")
            or models_response.get("parse_error")
            or "models_api_failed"
        )
        context["model_availability"] = availability
        context["status"] = "failed"
        context["finished_at"] = _now_iso()
        _write_json(out_path, context)
        print(
            f"ERROR: model availability check failed: {availability['error']}",
            file=sys.stderr,
        )
        return 1
    items = models_response["parsed"].get("data") or []
    if not isinstance(items, list):
        items = []
    by_id = {str(item.get("id")): item for item in items if isinstance(item, dict)}
    availability["api_ids"] = sorted(by_id)
    availability["api_model_count"] = len(by_id)
    resolved: dict[str, str] = {}
    for requested in args.requested_models:
        if requested in by_id:
            actual = requested
            present = True
            alias_used = False
        elif requested in args.model_aliases:
            actual = args.model_aliases[requested]
            present = actual in by_id
            alias_used = True
        else:
            actual = None
            present = False
            alias_used = False
        availability["resolved"][requested] = {
            "actual": actual,
            "present_in_api": present,
            "alias_used": alias_used,
        }
        if present and actual is not None:
            resolved[requested] = actual
        else:
            availability["missing_requested"].append(requested)
    availability["resolved_models"] = resolved
    availability["resolved_model_metadata"] = {
        actual: _model_summary(by_id[actual]) for actual in set(resolved.values())
    }
    context["model_availability"] = availability
    if availability["missing_requested"]:
        context["status"] = "failed"
        context["error"] = (
            "requested model id(s) unavailable without explicit alias: "
            + ", ".join(availability["missing_requested"])
        )
        context["finished_at"] = _now_iso()
        _write_json(out_path, context)
        print(f"ERROR: {context['error']}", file=sys.stderr)
        return 1
    # Explicit aliases must not collide with a silently different model.
    if args.model_aliases:
        context["model_alias_notes"] = {
            requested: {
                "requested": requested,
                "actual": actual,
                "note": (
                    "requested id was absent from /v1/models; explicit alias "
                    "provided by caller; recorded in result"
                    if requested not in by_id
                    else "requested id was present; alias not used"
                ),
            }
            for requested, actual in args.model_aliases.items()
        }

    runner = ModelRunner(client, args, started_monotonic)
    availability["probes"] = []
    availability["probe_calls_accounted_in_model_calls_total"] = True
    if not args.skip_availability_probes:
        try:
            for requested in args.requested_models:
                model = resolved[requested]
                probe_call = runner.call(
                    role="availability_probe",
                    model=model,
                    system="",
                    user="Reply with exactly: PONG",
                    parser=lambda content: (content, None),
                    config_id="availability_probe",
                    scale=0,
                    max_tokens=256,
                )
                last_attempt = (
                    probe_call["attempts"][-1] if probe_call["attempts"] else {}
                )
                content = probe_call["parsed"] or ""
                probe = {
                    "requested": requested,
                    "model": model,
                    "http_status": last_attempt.get("http_status"),
                    "latency_ms": last_attempt.get("latency_ms"),
                    "ok": bool(probe_call["ok"] and "PONG" in str(content)),
                    "error": probe_call.get("error"),
                    "usage": probe_call.get("tokens"),
                    "finish_reason": last_attempt.get("finish_reason"),
                    "content_preview": str(content)[:80],
                    "attempts": len(probe_call["attempts"]),
                }
                availability["probes"].append(probe)
                print(
                    f"AVAIL {requested}->{model}: ok={probe['ok']} "
                    f"http={probe['http_status']} latency={probe['latency_ms']}ms",
                    flush=True,
                )
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, BudgetExceeded):
                raise
            availability["probe_error"] = f"{type(exc).__name__}: {exc}"

    common.configure_sources(cas_src=None, mailbox_src=mailbox_src)
    mailbox_mod = common.import_mailbox()
    tasks_by_scale = {}
    for scale in args.scales:
        tasks = generate_tasks(scale, args.task_seed)
        tasks_by_scale[str(scale)] = {
            "tasks": tasks,
            "task_set_sha256": _sha256_text(
                json.dumps(tasks, sort_keys=True, separators=(",", ":"))
            ),
        }
    configs = _build_configs(resolved)
    if args.config_filter:
        configs = [config for config in configs if args.config_filter in config["id"]]
    if args.limit_configs > 0:
        configs = configs[: args.limit_configs]
    context["configs"] = configs
    context["tasks_by_scale"] = tasks_by_scale
    context["rate_limit_accounting"] = {
        "max_requests_per_minute": args.max_requests_per_minute,
        "max_tokens_per_minute": args.max_tokens_per_minute,
        "max_total_calls": args.max_total_calls,
        "max_total_tokens": args.max_total_tokens,
        "total_budget_s": args.total_budget_s,
    }
    print(
        f"R6 models={resolved} configs={len(configs)} scales={args.scales} "
        f"slots={args.worker_slots}",
        flush=True,
    )
    work_root = Path(tempfile.mkdtemp(prefix="r6-work-", dir=active_root))
    os.chmod(work_root, 0o700)
    trials: list[dict[str, Any]] = []
    aggregates: list[dict[str, Any]] = []
    stopped: dict[str, Any] | None = None
    status = "running"
    failures: list[dict[str, Any]] = []
    try:
        for config in configs:
            config_trials: list[dict[str, Any]] = []
            for scale in args.scales:
                reason = rt.check_safety(
                    max_load1=args.max_load1,
                    min_avail_mb=args.min_avail_mb,
                    total_budget_s=args.total_budget_s,
                    started_monotonic=started_monotonic,
                    where=f"{config['id']} scale={scale}",
                )
                if reason:
                    raise BudgetExceeded(reason)
                try:
                    trial = _run_trial(
                        config=config,
                        scale=scale,
                        tasks=tasks_by_scale[str(scale)]["tasks"],
                        mailbox_mod=mailbox_mod,
                        active_root=active_root,
                        work_root=work_root,
                        runner=runner,
                        args=args,
                    )
                except BudgetExceeded:
                    raise
                except Exception as exc:  # noqa: BLE001
                    failures.append(
                        {
                            "config_id": config["id"],
                            "scale": scale,
                            "error": f"{type(exc).__name__}: {exc}",
                        }
                    )
                    continue
                trials.append(trial)
                config_trials.append(trial)
                print(
                    f"TRIAL {config['id']} scale={scale}: "
                    f"completion={trial['completion_count']}/{scale} "
                    f"oracle={trial['oracle_correct_count']}/{scale} "
                    f"verified={trial['verified_yield_count']}/{scale} "
                    f"calls={trial['call_count']} retries={trial['retry_count']} "
                    f"fail={trial['failure_count']} timeout={trial['timeout_count']} "
                    f"tokens={trial['tokens']['total_tokens']} "
                    f"wall={trial['wall_ms']}ms",
                    flush=True,
                )
            aggregate = _aggregate_rows(config_trials)
            aggregate.update(
                {
                    "config_id": config["id"],
                    "team_type": config["team_type"],
                    "single_model": config["single_model"],
                    "roles": config["roles"],
                    "distinct_models": sorted(set(config["roles"].values())),
                    "by_scale": {
                        str(scale): _aggregate_rows(
                            [row for row in config_trials if row["scale"] == scale]
                        )
                        for scale in args.scales
                    },
                }
            )
            aggregates.append(aggregate)
        if status == "running":
            status = "complete"
    except BudgetExceeded as exc:
        stopped = {
            "reason": str(exc),
            "elapsed_s": round(time.monotonic() - started_monotonic, 3),
            "request_count": runner.request_count,
            "total_tokens": runner.total_tokens,
        }
        status = "stopped"
        print(f"STOP {exc}", flush=True)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)

    shared_sqlite_after = common.find_sqlite_artifacts_under(shared_root)
    if shared_sqlite_after:
        failures.append(
            {
                "config_id": "post_run",
                "scale": 0,
                "error": f"SQLite under shared root: {shared_sqlite_after[:10]}",
            }
        )
        status = "failed"
    if failures and status == "complete":
        status = "failed"
    context.update(
        {
            "status": status,
            "stopped": stopped,
            "failures": failures,
            "finished_at": _now_iso(),
            "elapsed_s": round(time.monotonic() - started_monotonic, 3),
            "configs_requested": len(configs),
            "trials_requested": len(configs) * len(args.scales),
            "trials_completed": len(trials),
            "model_calls_total": runner.request_count,
            "model_calls_definition": "includes availability probes and all task-role attempts",
            "availability_probe_calls": len(availability.get("probes", [])),
            "total_tokens_all_calls": runner.total_tokens,
            "model_timeouts_total": runner.timeouts,
            "rate_limit_wait_total_ms": round(runner.rate_limit_wait_total_ms, 3),
            "shared_sqlite_artifacts_after": shared_sqlite_after,
            "trials": trials,
            "aggregates": aggregates,
        }
    )
    _write_json(out_path, context)
    print(
        f"RESULT r6 status={status} configs={len(aggregates)}/{len(configs)} "
        f"trials={len(trials)}/{len(configs) * len(args.scales)} "
        f"calls={runner.request_count} tokens={runner.total_tokens}",
        flush=True,
    )
    if status == "complete":
        return 0
    if status == "stopped":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
