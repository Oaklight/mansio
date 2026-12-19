#!/usr/bin/env python3
"""Controlled multi-model coordination experiment for Mansio v1 research.

Runs the same deterministic verifiable task set across homogeneous and mixed
role pipelines (router / planner / worker / verifier) with identical prompts,
generation parameters, seed, tools (none), context budget, concurrency/rate
limits, retry rules, and oracle. Records every request and per-task outcome.

Secrets are read from --api-key-file and never written to results or stdout.
"""

from __future__ import annotations

import argparse
import collections
import concurrent.futures
import contextlib
import hashlib
import http.client
import json
import os
import platform
import re
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

TUNNEL_HOST = os.environ.get("MANSIO_ROSETTA_TUNNEL_HOST", "127.0.0.1")
TUNNEL_PORT = int(os.environ.get("MANSIO_ROSETTA_TUNNEL_PORT", "0"))
TUNNEL_SNI = os.environ.get("MANSIO_ROSETTA_TUNNEL_SNI", "rosetta-gateway.invalid")
CHAT_PATH = "/v1/chat/completions"
MODELS_PATH = "/v1/models"

API_MODELS = {
    "inkling": "inkling-2-small",
    "muse": "muse-spark-open",
    "ergo": "ergo",
    "flash": "nemochonk-flash",
    "nano": "nemochonk-nano",
}

REQUESTED_MODELS = [
    "inkling-2-small",
    "muse-spark-open",
    "ergo",
    "nemohonk-flash",
    "nemohonk-nano",
]
ID_MAPPING_NOTE = (
    "Requested IDs nemohonk-flash and nemohonk-nano are not configured in the "
    "Rosetta /v1/models API (404 Unknown model). The API exposes "
    "nemochonk-flash and nemochonk-nano; those exact API IDs are run and "
    "labeled separately, with no silent substitution under the requested name."
)

CATEGORIES = ["arith", "unit", "string", "json", "logic", "code"]

ROUTER_TEMPLATE = (
    "You are a router. Classify the task into exactly one category:\n"
    "- arith: arithmetic expression evaluation\n"
    "- unit: unit conversion\n"
    "- string: word or letter transformation\n"
    "- json: reading or transforming fields of a JSON object\n"
    "- logic: comparing variables\n"
    "- code: tracing a loop or code snippet\n"
    "If the task includes a JSON object, choose json. "
    "Reply with the category name only. Do not solve the task.\n\nTask: {task}"
)
PLANNER_TEMPLATE = (
    "You are a planner. Write one concise sentence describing the method to "
    "solve the task. Do not solve the task and do not state the final answer."
    "\n\nTask: {task}{hint}"
)
WORKER_TEMPLATE = (
    "You are a worker solving a task. Answer the task exactly as requested. "
    "Do not add explanations.\n\nTask: {task}{hint}{plan}"
)
VERIFIER_TEMPLATE = (
    "You are a verifier. Check the candidate answer against the task. If it is "
    'correct and in the requested format, reply exactly "PASS: <candidate>". '
    'Otherwise reply exactly "FIX: <corrected answer>". No other text.'
    "\n\nTask: {task}\nCandidate answer: {candidate}"
)

DEFAULT_GEN = {
    "temperature": 0,
    "frequency_penalty": 0.5,
    "seed": 20261219,
    "max_tokens": 1024,
    "reasoning_effort": "low",
    "tools": [],
    "context_budget_tokens": 2048,
}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_tasks(count: int, seed: int = 20261219) -> list[dict]:
    """Deterministic task set with easy/medium/hard levels per category.

    ``count`` must be a multiple of 6. Tasks 0..5 are easy, 6..11 medium,
    12..17 hard; the prefix is stable when counts change.
    """
    import random

    rng = random.Random(seed)
    words = [
        "maple", "river", "orbit", "candle", "quartz", "garden",
        "signal", "velvet", "harbor", "breeze", "copper", "pixel",
        "lantern", "meadow", "canyon", "pilot", "ember", "frost",
    ]
    vowels = set("aeiou")

    def next_word() -> str:
        return words[rng.randrange(len(words))]

    tasks = []
    for index in range(count):
        category = CATEGORIES[index % len(CATEGORIES)]
        level = index // len(CATEGORIES)
        level_name = ("easy", "medium", "hard")[min(level, 2)]
        if category == "arith":
            if level == 0:
                a, b = rng.randint(11, 29), rng.randint(11, 29)
                c, d = rng.randint(5, 40), rng.choice([7, 11, 13, 17, 19, 23, 29, 31])
                prompt = (
                    f"Compute (({a} * {b}) + {c}) % {d}. "
                    "Reply with the integer only."
                )
                expected = str((a * b + c) % d)
            elif level == 1:
                a, b = rng.randint(4, 19), rng.randint(4, 19)
                c, d = rng.randint(11, 35), rng.randint(5, 19)
                e = rng.choice([7, 11, 13, 17, 19, 23])
                prompt = (
                    f"Compute ((({a} + {b}) * {c}) - {d}) % {e}. "
                    "Reply with the integer only."
                )
                expected = str(((a + b) * c - d) % e)
            else:
                a, b = rng.randint(3, 17), rng.randint(3, 17)
                c, d = rng.randint(7, 29), rng.randint(3, 13)
                e, f = rng.randint(5, 25), rng.choice([11, 13, 17, 19, 23, 29])
                prompt = (
                    f"Compute (((({a} * {b}) - {c}) * {d}) + {e}) % {f}. "
                    "Reply with the integer only."
                )
                expected = str((((a * b) - c) * d + e) % f)
        elif category == "unit":
            if level == 0:
                x = rng.randint(3, 45)
                prompt = (
                    f"Convert {x} minutes to seconds. "
                    "Reply with the integer only."
                )
                expected = str(x * 60)
            elif level == 1:
                h, m = rng.randint(1, 9), rng.randint(1, 59)
                prompt = (
                    f"Convert {h} hours and {m} minutes to seconds. "
                    "Reply with the integer only."
                )
                expected = str(h * 3600 + m * 60)
            else:
                days = rng.randint(1, 6)
                h, m = rng.randint(0, 23), rng.randint(1, 59)
                prompt = (
                    f"Convert {days} days, {h} hours, and {m} minutes to seconds. "
                    "Reply with the integer only."
                )
                expected = str(days * 86400 + h * 3600 + m * 60)
        elif category == "string":
            word = next_word()
            if level == 0:
                prompt = (
                    f'Reverse the letters of the word "{word}" and convert them to '
                    "uppercase. Reply with the resulting letters only."
                )
                expected = word[::-1].upper()
            elif level == 1:
                prompt = (
                    f'Sort the letters of the word "{word}" in alphabetical order '
                    "and convert them to uppercase. Reply with the resulting "
                    "letters only."
                )
                expected = "".join(sorted(word.upper()))
            else:
                prompt = (
                    f'Remove all vowels (a, e, i, o, u) from the word "{word}", '
                    "reverse the remaining letters, and convert them to uppercase. "
                    "Reply with the resulting letters only."
                )
                kept = "".join(ch for ch in word if ch.lower() not in vowels)
                expected = kept[::-1].upper()
        elif category == "json":
            alpha = rng.randint(1, 99)
            beta = next_word()
            gx, gy = rng.randint(1, 20), rng.randint(1, 20)
            if level == 0:
                prompt = (
                    f'Given the JSON object {{"alpha": {alpha}, "beta": "{beta}", '
                    f'"gamma": [{gx}, {gy}]}}, return the value of the "beta" field. '
                    "Reply with only that value."
                )
                expected = beta
            elif level == 1:
                prompt = (
                    f'Given the JSON object {{"alpha": {alpha}, "beta": "{beta}", '
                    f'"gamma": [{gx}, {gy}]}}, return the sum of the two integers '
                    'in "gamma". Reply with the integer only.'
                )
                expected = str(gx + gy)
            else:
                prompt = (
                    f'Given the JSON object {{"alpha": {alpha}, "beta": "{beta}", '
                    f'"gamma": [{gx}, {gy}]}}, return the value of "beta" reversed '
                    "and converted to uppercase. Reply with only that value."
                )
                expected = beta[::-1].upper()
        elif category == "logic":
            if level == 0:
                a, b = rng.randint(1, 50), rng.randint(1, 50)
                while b == a:
                    b = rng.randint(1, 50)
                prompt = (
                    f"If a={a} and b={b}, which variable has the larger value? "
                    "Reply with a or b only."
                )
                expected = "a" if a > b else "b"
            elif level == 1:
                a, b, c = rng.sample(range(1, 80), 3)
                prompt = (
                    f"If a={a}, b={b}, and c={c}, which variable has the largest "
                    "value? Reply with the variable name only."
                )
                expected = max(("a", a), ("b", b), ("c", c), key=lambda t: t[1])[0]
            else:
                a, b, c = rng.sample(range(1, 80), 3)
                prompt = (
                    f"If a={a}, b={b}, and c={c}, which variable has the median "
                    "value? Reply with the variable name only."
                )
                ordered = sorted([("a", a), ("b", b), ("c", c)], key=lambda t: t[1])
                expected = ordered[1][0]
        else:  # code
            n = rng.randint(4, 12)
            if level == 0:
                prompt = (
                    f"What is the final value of x after this loop: x = 0; "
                    f"for i in range(1, {n + 1}): x += i? "
                    "Reply with the integer only."
                )
                expected = str(n * (n + 1) // 2)
            elif level == 1:
                x = 0
                for i in range(1, n + 1):
                    if i % 2 == 0:
                        x += i
                    else:
                        x -= 1
                prompt = (
                    f"What is the final value of x after this loop: x = 0; "
                    f"for i in range(1, {n + 1}): if i % 2 == 0: x += i "
                    "else: x -= 1 ? Reply with the integer only."
                )
                expected = str(x)
            else:
                x = 1
                for i in range(1, n + 1):
                    if i % 3 == 2:
                        x *= 2
                    else:
                        x += i
                prompt = (
                    f"What is the final value of x after this loop: x = 1; "
                    f"for i in range(1, {n + 1}): if i % 3 == 2: x *= 2 "
                    "else: x += i ? Reply with the integer only."
                )
                expected = str(x)
        tasks.append(
            {
                "task_id": f"t{index:02d}",
                "category": category,
                "difficulty": level_name,
                "prompt": prompt,
                "expected": expected,
            }
        )
    return tasks

def normalize_answer(text: str | None) -> str:
    value = (text or "").strip()
    while len(value) >= 2 and (
        (value[0] == "`" and value[-1] == "`")
        or (value[0] == '"' and value[-1] == '"')
        or (value[0] == "'" and value[-1] == "'")
    ):
        value = value[1:-1].strip()
    if value.endswith("."):
        value = value[:-1].strip()
    return value


def oracle_verify(task: dict, answer: str | None) -> bool:
    value = normalize_answer(answer)
    if task["category"] == "logic":
        return value.lower() == task["expected"].lower()
    return value == task["expected"]


def parse_router_category(text: str | None) -> tuple[str, bool]:
    raw = (text or "").strip()
    low = raw.lower()
    hits = [c for c in CATEGORIES if re.search(rf"\b{re.escape(c)}\b", low)]
    if len(hits) == 1:
        return hits[0], True
    cleaned = normalize_answer(low)
    if cleaned in CATEGORIES:
        return cleaned, True
    return cleaned[:40], False


def parse_verifier(text: str | None, candidate: str) -> tuple[str, str, bool]:
    raw = (text or "").strip()
    match = re.match(r"^\s*`?\s*(PASS|FIX)\s*:\s*(.*)$", raw, re.IGNORECASE | re.DOTALL)
    if match is None:
        return "PARSE_FAIL", candidate, False
    action = match.group(1).upper()
    captured = match.group(2).strip()
    if action == "PASS":
        return action, captured if captured else candidate, True
    if not captured:
        return "PARSE_FAIL", candidate, False
    return action, captured, True


class ModelLimiter:
    """Fair FIFO admission limiter with explicit wait instrumentation.

    Tickets are admitted strictly in arrival order; a ticket may be admitted
    only when it is at the head, an active slot is free, and the minimum
    inter-admission interval has elapsed. This prevents later tasks from
    stealing slots from queued waiters.
    """

    def __init__(self, per_model_concurrency: int, min_interval_s: float) -> None:
        self._cond = threading.Condition()
        self._max = per_model_concurrency
        self._active = 0
        self._tickets: collections.deque[int] = collections.deque()
        self._next_ticket = 0
        self._min_interval = min_interval_s
        self._next_start = 0.0
        self.queue_wait_ms: list[float] = []
        self.interval_wait_ms: list[float] = []
        self.concurrency_wait_ms: list[float] = []

    def stats(self) -> dict:
        return {
            "queue_wait_ms": _stats(self.queue_wait_ms),
            "interval_wait_ms": _stats(self.interval_wait_ms),
            "concurrency_wait_ms": _stats(self.concurrency_wait_ms),
        }

    @contextlib.contextmanager
    def slot(self):
        t_enqueue = time.perf_counter()
        interval_wait_started = None
        with self._cond:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._tickets.append(ticket)
            while True:
                now_mono = time.monotonic()
                head = bool(self._tickets) and self._tickets[0] == ticket
                if head and self._active < self._max:
                    if now_mono >= self._next_start:
                        self._tickets.popleft()
                        self._active += 1
                        self._next_start = now_mono + self._min_interval
                        break
                    if interval_wait_started is None:
                        interval_wait_started = time.perf_counter()
                    wait_for = max(0.0, self._next_start - now_mono)
                    self._cond.wait(timeout=min(0.05, wait_for))
                else:
                    self._cond.wait(timeout=0.05)
            t_admitted = time.perf_counter()
            queue_wait = (t_admitted - t_enqueue) * 1000.0
            interval_wait = (
                0.0
                if interval_wait_started is None
                else (t_admitted - interval_wait_started) * 1000.0
            )
            self.queue_wait_ms.append(queue_wait)
            self.interval_wait_ms.append(interval_wait)
            self.concurrency_wait_ms.append(max(0.0, queue_wait - interval_wait))
            self._cond.notify_all()
            info = {
                "queue_wait_ms": round(queue_wait, 3),
                "interval_wait_ms": round(interval_wait, 3),
                "concurrency_wait_ms": round(max(0.0, queue_wait - interval_wait), 3),
            }
        try:
            yield info
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()


class CallBudget:
    def __init__(self, max_calls: int) -> None:
        self._lock = threading.Lock()
        self._max = max_calls
        self.used = 0

    def take(self) -> int:
        with self._lock:
            if self.used >= self._max:
                raise RuntimeError(f"max_calls budget exhausted: {self._max}")
            self.used += 1
            return self.used


class RosettaClient:
    def __init__(self, key_file: str, timeout_s: float) -> None:
        self._key = Path(key_file).read_text(encoding="utf-8").strip()
        if not self._key:
            raise RuntimeError("empty api key file")
        self._timeout = timeout_s
        self._tls = ssl.create_default_context()

    class _Conn(http.client.HTTPSConnection):
        def __init__(self, timeout: float, tls: ssl.SSLContext) -> None:
            super().__init__(TUNNEL_SNI, 443, timeout=timeout, context=tls)

        def connect(self) -> None:
            raw = socket.create_connection((TUNNEL_HOST, TUNNEL_PORT), timeout=self.timeout)
            self.sock = self._context.wrap_socket(raw, server_hostname=TUNNEL_SNI)

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes]:
        conn = self._Conn(self._timeout, self._tls)
        headers = {"Authorization": "Bearer " + self._key}
        payload = None
        if body is not None:
            payload = json.dumps(body)
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, payload, headers)
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, data
        finally:
            conn.close()

    def fetch_models(self) -> tuple[int, dict]:
        status, raw = self._request("GET", MODELS_PATH)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            data = {"raw_head": raw[:200].decode("utf-8", "replace")}
        return status, data

    def fetch_health(self) -> dict:
        try:
            status, raw = self._request("GET", "/health")
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = {"raw_head": raw[:200].decode("utf-8", "replace")}
            return {"http_status": status, "data": data}
        except Exception as exc:  # noqa: BLE001
            return {"error": type(exc).__name__ + ": " + str(exc)[:120]}

    def chat(self, body: dict) -> tuple[int, bytes]:
        return self._request("POST", CHAT_PATH, body)

    def probe_model(self, model: str) -> dict:
        """Direct availability probe; accounted separately from matrix calls.

        Probes run before matrix arms and limiter/budget setup, so they are
        recorded explicitly in direct_probe_accounting and never folded into
        totals.calls/total_tokens.
        """
        body = {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            "max_tokens": 8,
            "temperature": 0,
        }
        result = {
            "model": model,
            "accounting_scope": "direct_probe_outside_matrix_totals",
            "request_params": {
                "max_tokens": 8,
                "temperature": 0,
                "tools": [],
                "max_attempts": 1,
            },
            "attempts": [],
            "success": False,
            "http_status": None,
            "error": None,
            "latency_ms": None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "total_tokens": 0,
            "usage_present": False,
        }
        t0 = time.perf_counter()
        try:
            status, raw = self.chat(body)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            head = raw[:200].decode("utf-8", "replace")
            result["http_status"] = status
            result["attempts"].append(
                {"attempt": 1, "http_status": status, "latency_ms": latency_ms}
            )
            result["latency_ms"] = latency_ms
            if status == 200:
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    result["error"] = "invalid_json:" + head[:160]
                    return result
                usage = data.get("usage") or {}
                details = usage.get("completion_tokens_details") or {}
                result.update(
                    {
                        "success": True,
                        "response_model": data.get("model"),
                        "usage_present": bool(usage),
                        "usage": usage,
                        "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                        "completion_tokens": int(usage.get("completion_tokens") or 0),
                        "reasoning_tokens": int(details.get("reasoning_tokens") or 0),
                        "total_tokens": int(usage.get("total_tokens") or 0),
                    }
                )
                choices = data.get("choices") or []
                if choices:
                    result["finish_reason"] = choices[0].get("finish_reason")
            else:
                result["body_head"] = head[:160]
                result["error"] = f"http_{status}:{head[:160]}"
            return result
        except Exception as exc:  # noqa: BLE001
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            result["latency_ms"] = latency_ms
            result["error"] = type(exc).__name__ + ": " + str(exc)[:160]
            result["attempts"].append(
                {"attempt": 1, "http_status": None, "latency_ms": latency_ms, "error": result["error"]}
            )
            return result

def _extract_content(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return ""


def call_model(
    client: RosettaClient,
    limiter: ModelLimiter,
    budget: CallBudget,
    *,
    model: str,
    prompt: str,
    args,
    meta: dict,
    activity: dict,
) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": args.max_tokens,
        "temperature": args.temperature,
        "frequency_penalty": args.frequency_penalty,
        "seed": args.seed,
        "reasoning_effort": args.reasoning_effort,
    }
    call = {
        **meta,
        "model": model,
        "prompt_sha256": _sha256_text(prompt),
        "prompt_chars": len(prompt),
        "request_params": {
            "max_tokens": args.max_tokens,
            "temperature": args.temperature,
            "frequency_penalty": args.frequency_penalty,
            "seed": args.seed,
            "reasoning_effort": args.reasoning_effort,
            "tools": [],
        },
        "attempts": [],
        "success": False,
        "status": None,
        "error": None,
        "http_status": None,
        "content": None,
        "empty_content": None,
        "truncated": False,
        "reasoning_chars": 0,
        "finish_reason": None,
        "response_model": None,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "reasoning_tokens": 0,
        "latency_ms": None,
        "queue_wait_ms": 0.0,
        "interval_wait_ms": 0.0,
        "concurrency_wait_ms": 0.0,
        "attempt_latencies_ms": [],
        "retries": 0,
        "timeouts": 0,
    }
    start_all = time.perf_counter()
    for attempt in range(1, args.max_attempts + 1):
        if attempt > 1:
            call["retries"] += 1
            time.sleep(args.retry_backoff)
        try:
            budget.take()
        except RuntimeError as exc:
            call["error"] = "budget:" + str(exc)
            break
        slot_info = {"queue_wait_ms": 0.0, "interval_wait_ms": 0.0, "concurrency_wait_ms": 0.0}
        with limiter.slot() as admitted:
            slot_info = admitted
            t0 = time.perf_counter()
            with activity["lock"]:
                activity["inflight"] += 1
                activity["peak_inflight"] = max(activity["peak_inflight"], activity["inflight"])
                per_model = activity["per_model"].setdefault(model, {"inflight": 0, "peak": 0})
                per_model["inflight"] += 1
                per_model["peak"] = max(per_model["peak"], per_model["inflight"])
            try:
                status, raw = client.chat(body)
                error_type = None
                error_msg = None
            except (TimeoutError, socket.timeout) as exc:
                status, raw = None, b""
                error_type = "timeout"
                error_msg = type(exc).__name__ + ": " + str(exc)[:120]
            except (OSError, http.client.HTTPException) as exc:
                status, raw = None, b""
                error_type = "network"
                error_msg = type(exc).__name__ + ": " + str(exc)[:120]
            except Exception as exc:  # noqa: BLE001
                status, raw = None, b""
                error_type = "exception"
                error_msg = type(exc).__name__ + ": " + str(exc)[:120]
            finally:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                with activity["lock"]:
                    activity["inflight"] -= 1
                    per_model["inflight"] -= 1
        call["queue_wait_ms"] = slot_info["queue_wait_ms"]
        call["interval_wait_ms"] = slot_info["interval_wait_ms"]
        call["concurrency_wait_ms"] = slot_info["concurrency_wait_ms"]
        attempt_rec = {
            "attempt": attempt,
            "latency_ms": round(elapsed_ms, 3),
            "queue_wait_ms": slot_info["queue_wait_ms"],
            "interval_wait_ms": slot_info["interval_wait_ms"],
            "concurrency_wait_ms": slot_info["concurrency_wait_ms"],
            "http_status": status,
            "error_type": error_type,
            "error": error_msg,
        }
        call["attempts"].append(attempt_rec)
        call["attempt_latencies_ms"].append(round(elapsed_ms, 3))
        if error_type is not None:
            if error_type == "timeout":
                call["timeouts"] += 1
            call["error"] = error_type + ":" + (error_msg or "")
            retryable = error_type in ("timeout", "network")
            if attempt < args.max_attempts and retryable:
                continue
            break
        if status != 200:
            head = raw[:200].decode("utf-8", "replace")
            call["http_status"] = status
            call["error"] = f"http_{status}:{head}"
            retryable = status == 429 or status >= 500
            if attempt < args.max_attempts and retryable:
                continue
            break
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            call["http_status"] = status
            call["error"] = "invalid_json:" + raw[:120].decode("utf-8", "replace")
            break
        choices = data.get("choices") or []
        if not choices:
            call["http_status"] = status
            call["error"] = "empty_choices:" + json.dumps(data)[:160]
            break
        choice = choices[0]
        message = choice.get("message") or {}
        content = _extract_content(message)
        reasoning = message.get("reasoning_content") or ""
        usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        call.update(
            {
                "success": True,
                "status": "ok",
                "http_status": status,
                "error": None,
                "content": content[:1000],
                "empty_content": not bool(content.strip()),
                "truncated": choice.get("finish_reason") == "length",
                "reasoning_chars": len(reasoning),
                "finish_reason": choice.get("finish_reason"),
                "response_model": data.get("model"),
                "prompt_tokens": int(usage.get("prompt_tokens") or 0),
                "completion_tokens": int(usage.get("completion_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "reasoning_tokens": int(details.get("reasoning_tokens") or 0),
            }
        )
        call["latency_ms"] = round((time.perf_counter() - start_all) * 1000.0, 3)
        return call
    call["latency_ms"] = round((time.perf_counter() - start_all) * 1000.0, 3)
    if call["http_status"] is None and call["attempts"]:
        call["http_status"] = call["attempts"][-1]["http_status"]
    return call


def _run_arm(
    arm_name: str,
    role_models: dict[str, str],
    tasks: list[dict],
    *,
    client: RosettaClient,
    limiters: dict[str, ModelLimiter],
    budget: CallBudget,
    args,
    activity: dict,
    all_calls: list[dict],
) -> dict:
    roles = [r for r in ("router", "planner", "worker", "verifier") if r in role_models]
    if "worker" not in role_models:
        raise ValueError(f"arm {arm_name} has no worker")
    arm_start = time.perf_counter()
    call_lock = threading.Lock()

    def run_task(task: dict) -> dict:
        task_start = time.perf_counter()
        task_calls: list[dict] = []
        role_status: dict[str, str] = {}
        failed_stage = None
        router_category = None
        router_parse_ok = None
        router_correct = None
        plan_text = None
        worker_raw = None
        worker_verified = None
        final_answer = None
        verifier_action = None
        verifier_parse_ok = None
        verifier_changed = None
        verifier_fix_correct = None
        verifier_fix_wrong = None
        verifier_broke_correct = None
        verifier_recovered = None

        def do_call(role: str, prompt: str) -> dict:
            model = role_models[role]
            call = call_model(
                client,
                limiters[model],
                budget,
                model=model,
                prompt=prompt,
                args=args,
                meta={"arm": arm_name, "task_id": task["task_id"], "role": role},
                activity=activity,
            )
            task_calls.append(call)
            with call_lock:
                all_calls.append(call)
            return call

        advisory_failures: list[str] = []
        hint = ""
        if "router" in roles:
            prompt = ROUTER_TEMPLATE.format(task=task["prompt"])
            call = do_call("router", prompt)
            if not call["success"]:
                advisory_failures.append("router_failed")
                role_status["router"] = "failed"
                router_parse_ok = False
            elif not (call["content"] or "").strip():
                advisory_failures.append("router_empty")
                role_status["router"] = "empty"
                router_parse_ok = False
            else:
                role_status["router"] = "ok"
                router_category, router_parse_ok = parse_router_category(call["content"])
                router_correct = router_parse_ok and router_category == task["category"]
                hint = f"\n\nCategory hint: {router_category}"

        plan_block = ""
        if "planner" in roles:
            prompt = PLANNER_TEMPLATE.format(task=task["prompt"], hint=hint)
            call = do_call("planner", prompt)
            if not call["success"]:
                advisory_failures.append("planner_failed")
                role_status["planner"] = "failed"
                plan_text = ""
            elif not (call["content"] or "").strip():
                advisory_failures.append("planner_empty")
                role_status["planner"] = "empty"
                plan_text = ""
            else:
                role_status["planner"] = "ok"
                plan_text = (call["content"] or "").strip()
                plan_block = f"\n\nPlan: {plan_text[:600]}"

        prompt = WORKER_TEMPLATE.format(
            task=task["prompt"], hint=hint, plan=plan_block
        )
        call = do_call("worker", prompt)
        if not call["success"]:
            failed_stage = "worker"
            role_status["worker"] = "failed"
        elif not (call["content"] or "").strip():
            failed_stage = "worker_empty"
            role_status["worker"] = "empty"
        else:
            role_status["worker"] = "ok"
            worker_raw = call["content"] or ""
            worker_verified = oracle_verify(task, worker_raw)
            final_answer = worker_raw

        if failed_stage is None and "verifier" in roles:
            candidate = (worker_raw or "").strip()[:400]
            prompt = VERIFIER_TEMPLATE.format(task=task["prompt"], candidate=candidate)
            call = do_call("verifier", prompt)
            if not call["success"]:
                advisory_failures.append("verifier_failed")
                role_status["verifier"] = "failed"
                verifier_action = "FAILED"
                verifier_parse_ok = False
                verifier_changed = False
                final_answer = worker_raw
            elif not (call["content"] or "").strip():
                advisory_failures.append("verifier_empty")
                role_status["verifier"] = "empty"
                verifier_action = "EMPTY"
                verifier_parse_ok = False
                verifier_changed = False
                final_answer = worker_raw
            else:
                role_status["verifier"] = "ok"
                verifier_action, verified_answer, verifier_parse_ok = parse_verifier(
                    call["content"], worker_raw or ""
                )
                final_answer = verified_answer
                v_ok = oracle_verify(task, final_answer)
                verifier_changed = normalize_answer(final_answer) != normalize_answer(worker_raw)
                if verifier_action == "FIX":
                    verifier_fix_correct = bool(v_ok)
                    verifier_fix_wrong = not v_ok
                if worker_verified and not v_ok:
                    verifier_broke_correct = True
                if not worker_verified and v_ok:
                    verifier_recovered = True

        completed = failed_stage is None
        final_verified = bool(completed and oracle_verify(task, final_answer))
        if failed_stage is not None:
            final_answer = None
        task_tokens = sum(c["total_tokens"] for c in task_calls)
        task_wall_ms = round((time.perf_counter() - task_start) * 1000.0, 3)
        role_finish_reasons = {}
        for call in task_calls:
            role_finish_reasons[call["role"]] = call["finish_reason"]
        return {
            "arm": arm_name,
            "task_id": task["task_id"],
            "category": task["category"],
            "difficulty": task.get("difficulty"),
            "expected": task["expected"],
            "role_finish_reasons": role_finish_reasons,
            "completed": completed,
            "failed_stage": failed_stage,
            "advisory_failures": advisory_failures,
            "role_status": role_status,
            "final_answer": (final_answer or "")[:500] if final_answer is not None else None,
            "verified": final_verified,
            "worker_answer": (worker_raw or "")[:500] if worker_raw is not None else None,
            "worker_verified": worker_verified,
            "router_category": router_category,
            "router_parse_ok": router_parse_ok,
            "router_correct": router_correct,
            "planner_nonempty": bool(plan_text) if plan_text is not None else None,
            "plan_chars": len(plan_text) if plan_text is not None else None,
            "verifier_action": verifier_action,
            "verifier_parse_ok": verifier_parse_ok,
            "verifier_changed": verifier_changed,
            "verifier_fix_correct": verifier_fix_correct,
            "verifier_fix_wrong": verifier_fix_wrong,
            "verifier_broke_correct": verifier_broke_correct,
            "verifier_recovered": verifier_recovered,
            "calls": len(task_calls),
            "tokens_total": task_tokens,
            "task_wall_ms": task_wall_ms,
            "call_latencies_ms": [
                round(c["latency_ms"], 3) for c in task_calls if c["latency_ms"] is not None
            ],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        task_results = list(pool.map(run_task, tasks))
    arm_wall_ms = round((time.perf_counter() - arm_start) * 1000.0, 3)
    task_results.sort(key=lambda r: r["task_id"])
    arm_calls = [c for c in all_calls if c["arm"] == arm_name]
    aggregate = _aggregate_arm(
        arm_name, role_models, roles, tasks, task_results, arm_calls, arm_wall_ms, args
    )
    return {
        "arm": arm_name,
        "roles": roles,
        "role_models": role_models,
        "single_model": len(set(role_models.values())) == 1,
        "heterogeneous": len(set(role_models.values())) > 1,
        "aggregate": aggregate,
        "tasks": task_results,
    }


def _stats(values: list[float]) -> dict:
    if not values:
        return {"count": 0, "p50": None, "p95": None, "min": None, "max": None, "mean": None}
    ordered = sorted(values)

    def pct(p: float) -> float:
        rank = max(1, int((p / 100.0) * len(ordered) + 0.999999))
        return round(ordered[min(rank, len(ordered)) - 1], 3)

    return {
        "count": len(values),
        "min": round(ordered[0], 3),
        "p50": pct(50),
        "p95": pct(95),
        "max": round(ordered[-1], 3),
        "mean": round(sum(ordered) / len(ordered), 3),
    }


def _count_failed_stages(task_results: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in task_results:
        stage = result.get("failed_stage")
        if stage:
            counts[stage] = counts.get(stage, 0) + 1
    return counts


def _count_advisory_failures(task_results: list[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in task_results:
        for item in result.get("advisory_failures", []):
            counts[item] = counts.get(item, 0) + 1
    return counts


def _aggregate_arm(
    arm_name: str,
    role_models: dict[str, str],
    roles: list[str],
    tasks: list[dict],
    task_results: list[dict],
    arm_calls: list[dict],
    arm_wall_ms: float,
    args,
) -> dict:
    task_count = len(tasks)
    completed = sum(1 for r in task_results if r["completed"])
    verified = sum(1 for r in task_results if r["verified"])
    worker_verified = sum(1 for r in task_results if r["worker_verified"])
    calls_ok = sum(1 for c in arm_calls if c["success"])
    call_failures = len(arm_calls) - calls_ok
    empty_responses = sum(1 for c in arm_calls if c.get("empty_content"))
    truncated_responses = sum(1 for c in arm_calls if c.get("truncated"))
    retries = sum(c["retries"] for c in arm_calls)
    timeouts = sum(c["timeouts"] for c in arm_calls)
    latencies = [c["latency_ms"] for c in arm_calls if c["latency_ms"] is not None]
    success_latencies = [
        c["latency_ms"] for c in arm_calls if c["success"] and c["latency_ms"] is not None
    ]
    task_walls = [r["task_wall_ms"] for r in task_results]
    prompt_tokens = sum(c["prompt_tokens"] for c in arm_calls)
    completion_tokens = sum(c["completion_tokens"] for c in arm_calls)
    reasoning_tokens = sum(c["reasoning_tokens"] for c in arm_calls)
    total_tokens = sum(c["total_tokens"] for c in arm_calls)

    by_role: dict[str, dict] = {}
    for role in roles:
        rcalls = [c for c in arm_calls if c["role"] == role]
        rlat = [c["latency_ms"] for c in rcalls if c["latency_ms"] is not None]
        by_role[role] = {
            "calls": len(rcalls),
            "successes": sum(1 for c in rcalls if c["success"]),
            "failures": sum(1 for c in rcalls if not c["success"]),
            "latency_ms": _stats(rlat),
            "tokens_total": sum(c["total_tokens"] for c in rcalls),
            "timeouts": sum(c["timeouts"] for c in rcalls),
            "retries": sum(c["retries"] for c in rcalls),
            "empty_responses": sum(1 for c in rcalls if c.get("empty_content")),
            "truncated_responses": sum(1 for c in rcalls if c.get("truncated")),
        }

    router_tasks = [r for r in task_results if "router" in roles]
    verifier_tasks = [r for r in task_results if "verifier" in roles]
    planner_tasks = [r for r in task_results if "planner" in roles]
    coordination = {
        "roles": roles,
        "role_allocation": role_models,
        "single_model": len(set(role_models.values())) == 1,
        "heterogeneous": len(set(role_models.values())) > 1,
        "router_accuracy": (
            round(
                sum(1 for r in router_tasks if r["router_correct"]) / len(router_tasks),
                4,
            )
            if router_tasks
            else None
        ),
        "router_parse_failures": sum(
            1 for r in router_tasks if r["router_parse_ok"] is False
        ),
        "router_failures": sum(
            1
            for r in router_tasks
            if any(f.startswith("router_") for f in r.get("advisory_failures", []))
        ),
        "planner_failures": sum(
            1
            for r in planner_tasks
            if any(f.startswith("planner_") for f in r.get("advisory_failures", []))
        ),
        "verifier_failures": sum(
            1
            for r in verifier_tasks
            if any(f.startswith("verifier_") for f in r.get("advisory_failures", []))
        ),
        "planner_nonempty_rate": (
            round(
                sum(1 for r in planner_tasks if r["planner_nonempty"]) / len(planner_tasks),
                4,
            )
            if planner_tasks
            else None
        ),
        "verifier_pass": sum(1 for r in verifier_tasks if r["verifier_action"] == "PASS"),
        "verifier_fix": sum(1 for r in verifier_tasks if r["verifier_action"] == "FIX"),
        "verifier_parse_failures": sum(
            1 for r in verifier_tasks if r["verifier_action"] == "PARSE_FAIL"
        ),
        "verifier_fix_correct": sum(
            1 for r in verifier_tasks if r["verifier_fix_correct"] is True
        ),
        "verifier_fix_wrong": sum(
            1 for r in verifier_tasks if r["verifier_fix_wrong"] is True
        ),
        "verifier_broke_correct": sum(
            1 for r in verifier_tasks if r["verifier_broke_correct"] is True
        ),
        "verifier_recovered": sum(
            1 for r in verifier_tasks if r["verifier_recovered"] is True
        ),
        "verifier_changed_answers": sum(
            1 for r in verifier_tasks if r["verifier_changed"] is True
        ),
        "worker_verified_yield": round(worker_verified / task_count, 4) if task_count else None,
        "final_verified_yield": round(verified / task_count, 4) if task_count else None,
    }
    return {
        "tasks": task_count,
        "completed_tasks": completed,
        "completion_rate": round(completed / task_count, 4) if task_count else None,
        "verified_tasks": verified,
        "verified_yield": round(verified / task_count, 4) if task_count else None,
        "worker_verified_tasks": worker_verified,
        "worker_verified_yield": (
            round(worker_verified / task_count, 4) if task_count else None
        ),
        "failed_tasks": task_count - completed,
        "calls": len(arm_calls),
        "call_successes": calls_ok,
        "call_failures": call_failures,
        "call_success_rate": round(calls_ok / len(arm_calls), 4) if arm_calls else None,
        "empty_responses": empty_responses,
        "truncated_responses": truncated_responses,
        "failed_stage_counts": _count_failed_stages(task_results),
        "advisory_failure_counts": _count_advisory_failures(task_results),
        "retries": retries,
        "timeouts": timeouts,
        "latency_ms": _stats(latencies),
        "success_latency_ms": _stats(success_latencies),
        "task_wall_ms": _stats(task_walls),
        "arm_wall_ms": arm_wall_ms,
        "throughput_tasks_per_s": (
            round(task_count / (arm_wall_ms / 1000.0), 4) if arm_wall_ms > 0 else None
        ),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
        "tokens_per_verified_result": (
            round(total_tokens / verified, 3) if verified > 0 else None
        ),
        "usd_cost": None,
        "usd_cost_per_verified_result": None,
        "cost_status": "not_available: Rosetta models API exposes no price/cost field",
        "by_role": by_role,
        "coordination": coordination,
    }


def build_arms(group: str, args) -> list[tuple[str, dict[str, str]]]:
    arms: list[tuple[str, dict[str, str]]] = []
    if group in ("all", "worker_only"):
        for code, model in API_MODELS.items():
            arms.append((f"worker_only_{code}", {"worker": model}))
    if group in ("all", "team4"):
        for code, model in API_MODELS.items():
            arms.append(
                (
                    f"team4_{code}",
                    {
                        "router": model,
                        "planner": model,
                        "worker": model,
                        "verifier": model,
                    },
                )
            )
    if group in ("all", "ablation"):
        ink = API_MODELS["inkling"]
        muse = API_MODELS["muse"]
        ergo = API_MODELS["ergo"]
        nano = API_MODELS["nano"]
        arms.extend(
            [
                (
                    "planner_muse__worker_inkling",
                    {"planner": muse, "worker": ink},
                ),
                (
                    "planner_inkling__worker_inkling",
                    {"planner": ink, "worker": ink},
                ),
                (
                    "worker_inkling__verifier_ergo",
                    {"worker": ink, "verifier": ergo},
                ),
                (
                    "worker_inkling__verifier_inkling",
                    {"worker": ink, "verifier": ink},
                ),
                (
                    "router_nano__worker_inkling",
                    {"router": nano, "worker": ink},
                ),
                (
                    "router_inkling__worker_inkling",
                    {"router": ink, "worker": ink},
                ),
                (
                    "mixed_full_nano_muse_inkling_ergo",
                    {
                        "router": nano,
                        "planner": muse,
                        "worker": ink,
                        "verifier": ergo,
                    },
                ),
            ]
        )
    return arms


def _git_head_for_repo() -> str:
    root = Path(__file__).resolve().parents[2]
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        ).strip() or "unknown"
    except Exception:
        return "unknown"


def _fs_type(path: Path) -> str:
    try:
        out = subprocess.check_output(
            ["findmnt", "-no", "FSTYPE", "-T", str(path)],
            text=True,
            timeout=10,
            stderr=subprocess.DEVNULL,
        ).strip()
        return out.splitlines()[0] if out else "unknown"
    except Exception:
        return "unknown"


def build_models_audit(client: RosettaClient, run_models: list[str]) -> dict:
    status, data = client.fetch_models()
    ids = []
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        ids = sorted(
            m.get("id") for m in data["data"] if isinstance(m, dict) and m.get("id")
        )
    by_id = {}
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        for m in data["data"]:
            if isinstance(m, dict) and m.get("id") in set(REQUESTED_MODELS) | set(run_models):
                by_id[m["id"]] = {
                    k: m.get(k)
                    for k in (
                        "id",
                        "owned_by",
                        "api_standard",
                        "capabilities",
                        "providers",
                        "contextWindow",
                        "max_output_tokens",
                    )
                    if k in m
                }
    available = set(ids)
    return {
        "http_status": status,
        "total_models": len(ids),
        "requested_models": REQUESTED_MODELS,
        "requested_presence": {m: m in available for m in REQUESTED_MODELS},
        "missing_requested_models": [m for m in REQUESTED_MODELS if m not in available],
        "run_models": run_models,
        "run_models_presence": {m: m in available for m in run_models},
        "missing_run_models": [m for m in run_models if m not in available],
        "id_mapping_note": ID_MAPPING_NOTE,
        "metadata_subset": by_id,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-key-file", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--host-label", default="lambda10")
    parser.add_argument("--repo-commit", default="")
    parser.add_argument("--tasks", type=int, default=18)
    parser.add_argument("--seed", type=int, default=DEFAULT_GEN["seed"])
    parser.add_argument("--temperature", type=float, default=DEFAULT_GEN["temperature"])
    parser.add_argument(
        "--frequency-penalty", type=float, default=DEFAULT_GEN["frequency_penalty"]
    )
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_GEN["max_tokens"])
    parser.add_argument(
        "--reasoning-effort", default=DEFAULT_GEN["reasoning_effort"]
    )
    parser.add_argument(
        "--context-budget-tokens", type=int, default=DEFAULT_GEN["context_budget_tokens"]
    )
    parser.add_argument("--timeout", type=float, default=45.0)
    parser.add_argument("--max-attempts", type=int, default=2)
    parser.add_argument("--retry-backoff", type=float, default=1.0)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--per-model-concurrency", type=int, default=2)
    parser.add_argument("--min-interval", type=float, default=0.1)
    parser.add_argument("--max-calls", type=int, default=1500)
    parser.add_argument(
        "--arm-group",
        choices=["all", "worker_only", "team4", "ablation", "scale"],
        default="all",
    )
    parser.add_argument("--arm-names", default="")
    parser.add_argument("--scale-models", default="inkling-2-small,nemochonk-nano")
    parser.add_argument("--scale-concurrencies", default="1,4,8")
    args = parser.parse_args(argv)

    if args.tasks <= 0 or args.tasks % len(CATEGORIES) != 0:
        raise SystemExit("--tasks must be a positive multiple of 6")
    if args.max_attempts < 1 or args.concurrency < 1 or args.per_model_concurrency < 1:
        raise SystemExit("invalid retry/concurrency configuration")

    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tasks = build_tasks(args.tasks, args.seed)
    client = RosettaClient(args.api_key_file, args.timeout)

    run_models = sorted(set(API_MODELS.values()))
    if args.arm_group == "scale":
        run_models = sorted(
            set(m.strip() for m in args.scale_models.split(",") if m.strip())
        )
    health_start = client.fetch_health()
    health_data = health_start.get("data") or {}
    # /health returns "degraded" whenever ANY provider in the gateway is
    # critical, including providers this probe does not call.  Fail closed on
    # a missing/non-200 response or an unready gateway, but allow a ready
    # gateway that reports degraded and record the exact start/end state.
    if (
        health_start.get("http_status") != 200
        or health_data.get("ready") is not True
        or health_data.get("status") not in ("ok", "degraded")
    ):
        raise SystemExit(f"gateway not healthy at start: {health_start}")
    models_audit = build_models_audit(client, run_models)
    if models_audit["http_status"] != 200:
        raise SystemExit(f"models API failed: {models_audit['http_status']}")
    if models_audit["missing_run_models"]:
        raise SystemExit(
            f"run models missing from /v1/models: {models_audit['missing_run_models']}"
        )
    direct_probes = [client.probe_model(model) for model in REQUESTED_MODELS]
    models_audit["direct_probes"] = direct_probes
    direct_probe_accounting = {
        "scope": "outside_matrix_totals",
        "note": (
            "Direct /v1/chat/completions availability probes run once per "
            "requested model before matrix arms; their calls and tokens are "
            "listed here and are NOT included in totals.calls or totals token sums."
        ),
        "calls": len(direct_probes),
        "attempts": sum(len(p.get("attempts", [])) for p in direct_probes),
        "successful_calls": sum(1 for p in direct_probes if p.get("success")),
        "failed_calls": sum(1 for p in direct_probes if not p.get("success")),
        "retries": 0,
        "prompt_tokens": sum(int(p.get("prompt_tokens") or 0) for p in direct_probes),
        "completion_tokens": sum(
            int(p.get("completion_tokens") or 0) for p in direct_probes
        ),
        "reasoning_tokens": sum(
            int(p.get("reasoning_tokens") or 0) for p in direct_probes
        ),
        "total_tokens": sum(int(p.get("total_tokens") or 0) for p in direct_probes),
    }

    all_calls: list[dict] = []
    arm_outputs: list[dict] = []
    activity = {
        "lock": threading.Lock(),
        "inflight": 0,
        "peak_inflight": 0,
        "per_model": {},
    }
    limiters: dict[str, ModelLimiter] = {}
    budget = CallBudget(args.max_calls)
    scale_ladder_config = None
    if args.arm_group == "scale":
        scale_models = [
            m.strip() for m in args.scale_models.split(",") if m.strip()
        ]
        concurrencies = [
            int(x) for x in args.scale_concurrencies.split(",") if x.strip()
        ]
        scale_ladder_config = {
            "models": scale_models,
            "global_concurrency": concurrencies,
            "per_model_concurrency_cap": 4,
            "min_interval_s": args.min_interval,
            "note": "each cell sets per-model concurrency to min(global concurrency, 4)",
        }
        for conf in concurrencies:
            args.concurrency = conf
            args.per_model_concurrency = min(conf, 4)
            for model in scale_models:
                limiter = ModelLimiter(args.per_model_concurrency, args.min_interval)
                limiters = {m: limiter for m in run_models}
                activity = {
                    "lock": threading.Lock(),
                    "inflight": 0,
                    "peak_inflight": 0,
                    "per_model": {},
                }
                arm_name = f"scale_c{conf}__worker_only_{model}"
                before_calls = len(all_calls)
                out = _run_arm(
                    arm_name,
                    {"worker": model},
                    tasks,
                    client=client,
                    limiters=limiters,
                    budget=budget,
                    args=args,
                    activity=activity,
                    all_calls=all_calls,
                )
                out["scale_cell"] = {
                    "global_concurrency": conf,
                    "per_model_concurrency": args.per_model_concurrency,
                    "min_interval_s": args.min_interval,
                    "model": model,
                    "peak_inflight": activity["peak_inflight"],
                    "per_model_peak": activity["per_model"].get(model, {}).get("peak", 0),
                    "calls": len(all_calls) - before_calls,
                    "limiter_waits": limiter.stats(),
                }
                arm_outputs.append(out)
                print(
                    "ARM",
                    json.dumps(
                        {
                            "arm": arm_name,
                            "tasks": out["aggregate"]["tasks"],
                            "verified": out["aggregate"]["verified_tasks"],
                            "completion": out["aggregate"]["completion_rate"],
                            "call_failures": out["aggregate"]["call_failures"],
                            "wall_ms": out["aggregate"]["arm_wall_ms"],
                        }
                    ),
                    flush=True,
                )
    else:
        arms = build_arms(args.arm_group, args)
        if args.arm_names.strip():
            wanted = [name.strip() for name in args.arm_names.split(",") if name.strip()]
            arms = [(name, roles) for name, roles in arms if name in wanted]
            if not arms:
                raise SystemExit("--arm-names matched no arms")
        for model in run_models:
            limiters[model] = ModelLimiter(
                args.per_model_concurrency, args.min_interval
            )
        for arm_name, role_models in arms:
            activity = {
                "lock": threading.Lock(),
                "inflight": 0,
                "peak_inflight": 0,
                "per_model": {},
            }
            out = _run_arm(
                arm_name,
                role_models,
                tasks,
                client=client,
                limiters=limiters,
                budget=budget,
                args=args,
                activity=activity,
                all_calls=all_calls,
            )
            out["activity"] = {
                "peak_inflight": activity["peak_inflight"],
                "per_model_peak": {
                    m: v["peak"] for m, v in activity["per_model"].items()
                },
                "limiter_waits": {
                    m: lim.stats() for m, lim in limiters.items()
                },
            }
            arm_outputs.append(out)
            print(
                "ARM",
                json.dumps(
                    {
                        "arm": arm_name,
                        "tasks": out["aggregate"]["tasks"],
                        "verified": out["aggregate"]["verified_tasks"],
                        "completion": out["aggregate"]["completion_rate"],
                        "call_failures": out["aggregate"]["call_failures"],
                        "wall_ms": out["aggregate"]["arm_wall_ms"],
                    }
                ),
                flush=True,
            )

    health_end = client.fetch_health()
    payload = {
        "experiment": "multimodel_coordination_probe",
        "suite": args.arm_group,
        "host_label": args.host_label,
        "started_at": started_at,
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "python": sys.version.split()[0],
        "sqlite": __import__("sqlite3").sqlite_version,
        "script_sha256": _sha256_file(Path(__file__).resolve()),
        "repo_commit": args.repo_commit or _git_head_for_repo(),
        "system": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
            "platform": platform.platform(),
            "node": platform.node(),
        },
        "filesystems": {
            "script_dir": _fs_type(Path(__file__).resolve().parent),
            "output_parent": _fs_type(Path(args.out).resolve().parent),
        },
        "gateway_health": {"start": health_start, "end": health_end},
        "models_api": models_audit,
        "direct_probe_accounting": direct_probe_accounting,
        "config": {
            "tasks": args.tasks,
            "seed": args.seed,
            "temperature": args.temperature,
            "frequency_penalty": args.frequency_penalty,
            "max_tokens": args.max_tokens,
            "reasoning_effort": args.reasoning_effort,
            "context_budget_tokens": args.context_budget_tokens,
            "context_budget_definition": (
                "context_budget_tokens is the input+output allowance per request; "
                "allocated = prompt_tokens + max_tokens; actual = prompt_tokens + "
                "completion_tokens"
            ),
            "tools": [],
            "timeout_s": args.timeout,
            "max_attempts": args.max_attempts,
            "retry_backoff_s": args.retry_backoff,
            "retry_rule": (
                "retry only timeout/network and HTTP 429/5xx; same prompt/model/"
                "seed on retry; no content-based retry; max_attempts total"
            ),
            "concurrency": (
                args.concurrency if scale_ladder_config is None else "per-cell (see scale_cell)"
            ),
            "per_model_concurrency": (
                args.per_model_concurrency
                if scale_ladder_config is None
                else "per-cell (see scale_cell)"
            ),
            "min_interval_s": args.min_interval,
            "max_calls": args.max_calls,
            "api_key_source": "file (path omitted)",
            "scale_ladder": scale_ladder_config,
            "site_policy_note": (
                "bounded fixed-work trials only; no sustained load; shared-host "
                "policy/quota remains unconfirmed; run pinned to 1 CPU at nice 19 "
                "with ulimits outside this script"
            ),
        },
        "prompt_templates": {
            "router": ROUTER_TEMPLATE,
            "planner": PLANNER_TEMPLATE,
            "worker": WORKER_TEMPLATE,
            "verifier": VERIFIER_TEMPLATE,
        },
        "verification_oracle": (
            "exact normalized match against deterministic task expected value; "
            "normalization strips whitespace, surrounding matching quotes/backticks, "
            "and one trailing period; logic answers compared case-insensitively"
        ),
        "tasks": tasks,
        "arms": arm_outputs,
        "totals": {
            "arms": len(arm_outputs),
            "calls": len(all_calls),
            "successful_calls": sum(1 for c in all_calls if c["success"]),
            "failed_calls": sum(1 for c in all_calls if not c["success"]),
            "retries": sum(c["retries"] for c in all_calls),
            "timeouts": sum(c["timeouts"] for c in all_calls),
            "empty_responses": sum(1 for c in all_calls if c.get("empty_content")),
            "truncated_responses": sum(1 for c in all_calls if c.get("truncated")),
            "context_budget_violations_allocated": sum(
                1
                for c in all_calls
                if c["success"]
                and c["prompt_tokens"] + args.max_tokens
                > args.context_budget_tokens
            ),
            "context_budget_violations_actual": sum(
                1
                for c in all_calls
                if c["success"]
                and c["prompt_tokens"] + c["completion_tokens"]
                > args.context_budget_tokens
            ),
            "max_prompt_plus_max_tokens": max(
                (
                    c["prompt_tokens"] + args.max_tokens
                    for c in all_calls
                    if c["success"]
                ),
                default=0,
            ),
            "max_prompt_plus_completion_tokens": max(
                (
                    c["prompt_tokens"] + c["completion_tokens"]
                    for c in all_calls
                    if c["success"]
                ),
                default=0,
            ),
            "prompt_tokens": sum(c["prompt_tokens"] for c in all_calls),
            "completion_tokens": sum(c["completion_tokens"] for c in all_calls),
            "reasoning_tokens": sum(c["reasoning_tokens"] for c in all_calls),
            "total_tokens": sum(c["total_tokens"] for c in all_calls),
            "usd_cost": None,
            "cost_status": "not_available: Rosetta models API exposes no price/cost field",
        },
        "calls": all_calls,
        "pricing": {
            "usd": None,
            "status": "not_available",
            "note": (
                "Rosetta /v1/models lists no price/cost field and chat completions "
                "usage carries no cost; USD cost and USD per verified result are "
                "reported as null rather than invented."
            ),
        },
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, out)
    print(f"WROTE {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
