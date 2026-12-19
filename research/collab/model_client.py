"""Bounded OpenAI-compatible model client, rate limiter, and retry accounting.

Used by the Mansio v1 dependent multi-agent collaboration experiments.
API keys are read from an environment variable or a key file in memory and are
never written to results, logs, exceptions, or reprs. The optional tunnel dials
a local loopback port while keeping the API hostname for SNI and certificate
verification (lambda10 reaches Rosetta through its existing TLS tunnel).
"""

from __future__ import annotations

import collections
import contextlib
import http.client
import json
import socket
import ssl
import threading
import time
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

RETRYABLE_HTTP = frozenset({408, 429, 500, 502, 503, 504, 521})


class BudgetExceeded(RuntimeError):
    """Raised when a run-level call, token, or wall-time budget is reached."""


def _redact(value: str) -> str:
    # Never include key-like material in recorded error strings.
    text = str(value)
    if "bearer" in text.lower():
        return "authorization error (redacted)"
    return text[:300]


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout_s: float,
        context: ssl.SSLContext,
        tunnel: tuple[str, int],
    ) -> None:
        super().__init__(host, port, timeout=timeout_s, context=context)
        self._tunnel = tunnel

    def connect(self) -> None:
        raw = socket.create_connection(self._tunnel, self.timeout)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class GatewayClient:
    """Minimal HTTPS client for Rosetta /health, /v1/models, chat completions."""

    def __init__(self, *, api_base: str, tunnel: str, api_key: str, default_timeout_s: float = 30.0) -> None:
        parsed = urlsplit(api_base.rstrip("/"))
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"unsupported api_base: {api_base!r}")
        self.host = parsed.hostname
        self.port = parsed.port or 443
        self.base_path = parsed.path.rstrip("/")
        self._api_key = api_key
        self.default_timeout_s = default_timeout_s
        self._tls = ssl.create_default_context()
        self._tunnel: tuple[str, int] | None = None
        if tunnel:
            host, sep, port_text = tunnel.partition(":")
            if not sep or not host or not port_text.isdigit():
                raise ValueError(f"invalid tunnel {tunnel!r}; expected host:port")
            self._tunnel = (host, int(port_text))

    def __repr__(self) -> str:  # pragma: no cover - safety repr
        return f"GatewayClient(host={self.host!r}, tunnel={self._tunnel!r})"

    def _connection(self, timeout_s: float) -> http.client.HTTPSConnection:
        if self._tunnel is None:
            return http.client.HTTPSConnection(
                self.host, self.port, timeout=timeout_s, context=self._tls
            )
        return _TunnelHTTPSConnection(
            self.host,
            self.port,
            timeout_s=timeout_s,
            context=self._tls,
            tunnel=self._tunnel,
        )

    def request_json(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        timeout = self.default_timeout_s if timeout_s is None else timeout_s
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        started = time.perf_counter_ns()
        retry_after_header = None
        try:
            conn = self._connection(timeout)
            try:
                conn.request(method, self.base_path + path, body=body, headers=headers)
                response = conn.getresponse()
                status = int(response.status)
                retry_after_header = response.getheader("Retry-After")
                raw = response.read()
            finally:
                conn.close()
        except Exception as exc:  # noqa: BLE001 - recorded as a failed attempt
            latency_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
            return {
                "ok": False,
                "http_status": None,
                "latency_ms": latency_ms,
                "error_type": type(exc).__name__,
                "error": _redact(f"{type(exc).__name__}: {exc}"),
                "parsed": None,
                "raw_head": "",
            }
        latency_ms = round((time.perf_counter_ns() - started) / 1_000_000.0, 4)
        text = raw.decode("utf-8", errors="replace")
        parsed: Any = None
        parse_error = None
        try:
            parsed = json.loads(text) if text else None
        except json.JSONDecodeError as exc:
            parse_error = _redact(f"invalid JSON response: {exc}")
        ok = 200 <= status < 300 and parse_error is None and isinstance(parsed, (dict, list))
        retry_after_s = None
        if retry_after_header is not None:
            try:
                retry_after_s = float(retry_after_header)
            except ValueError:
                retry_after_s = None
        return {
            "ok": ok,
            "http_status": status,
            "latency_ms": latency_ms,
            "error_type": None if ok else ("HTTPStatus" if not (200 <= status < 300) else "JSONError"),
            "error": None if ok else (parse_error or _redact(text)),
            "parsed": parsed,
            "raw_head": _redact(text[:300]),
            "retry_after_s": retry_after_s,
        }

    def health(self) -> dict[str, Any]:
        return self.request_json("GET", "/health", timeout_s=min(self.default_timeout_s, 10.0))

    def list_models(self) -> dict[str, Any]:
        return self.request_json("GET", "/v1/models", timeout_s=min(self.default_timeout_s, 15.0))

    def chat_completion(self, payload: dict[str, Any], *, timeout_s: float | None = None) -> dict[str, Any]:
        return self.request_json("POST", "/v1/chat/completions", payload, timeout_s=timeout_s)


class Admission:
    """Wait accounting for one admitted model request."""

    __slots__ = ("queue_wait_ms", "interval_wait_ms", "concurrency_wait_ms")

    def __init__(self, queue_wait_ms: float, interval_wait_ms: float) -> None:
        self.queue_wait_ms = round(queue_wait_ms, 3)
        self.interval_wait_ms = round(interval_wait_ms, 3)
        self.concurrency_wait_ms = round(max(0.0, queue_wait_ms - interval_wait_ms), 3)


class FairRateLimiter:
    """Fair FIFO admission with global/per-model caps and RPM/TPM windows."""

    def __init__(
        self,
        *,
        global_concurrency: int,
        per_model_concurrency: int,
        min_start_interval_s: float,
        max_requests_per_minute: int,
        max_tokens_per_minute: int,
    ) -> None:
        if global_concurrency < 1 or per_model_concurrency < 1:
            raise ValueError("concurrency caps must be >= 1")
        self.global_concurrency = global_concurrency
        self.per_model_concurrency = per_model_concurrency
        self.min_start_interval_s = max(0.0, min_start_interval_s)
        self.max_rpm = max(0, max_requests_per_minute)
        self.max_tpm = max(0, max_tokens_per_minute)
        self._cond = threading.Condition()
        self._next_ticket = 0
        self._tickets: collections.deque[int] = collections.deque()
        self._active = 0
        self._model_active: dict[str, int] = collections.defaultdict(int)
        self._next_start = 0.0
        self._starts: collections.deque[float] = collections.deque()
        self._token_events: collections.deque[tuple[float, int]] = collections.deque()

    def _prune(self, now: float) -> None:
        while self._starts and now - self._starts[0] >= 60.0:
            self._starts.popleft()
        while self._token_events and now - self._token_events[0][0] >= 60.0:
            self._token_events.popleft()

    def _rate_wait_until(self, now: float) -> float:
        wait_until = 0.0
        if now < self._next_start:
            wait_until = max(wait_until, self._next_start)
        if self.max_rpm and len(self._starts) >= self.max_rpm:
            wait_until = max(wait_until, self._starts[0] + 60.0)
        if self.max_tpm:
            total = sum(tok for _ts, tok in self._token_events)
            if total >= self.max_tpm and self._token_events:
                wait_until = max(wait_until, self._token_events[0][0] + 60.0)
        return wait_until

    @contextlib.contextmanager
    def slot(self, model: str) -> Iterator[Admission]:
        t_enqueue = time.perf_counter()
        rate_block_started: float | None = None
        with self._cond:
            ticket = self._next_ticket
            self._next_ticket += 1
            self._tickets.append(ticket)
            while True:
                now = time.monotonic()
                self._prune(now)
                head = bool(self._tickets) and self._tickets[0] == ticket
                capacity = (
                    head
                    and self._active < self.global_concurrency
                    and self._model_active[model] < self.per_model_concurrency
                )
                rate_until = self._rate_wait_until(now)
                if capacity and rate_until <= now:
                    self._tickets.popleft()
                    self._active += 1
                    self._model_active[model] += 1
                    self._next_start = now + self.min_start_interval_s
                    self._starts.append(now)
                    break
                if capacity:
                    if rate_block_started is None:
                        rate_block_started = time.perf_counter()
                else:
                    # Capacity wait interrupts any pending rate-only wait.
                    rate_block_started = None
                timeout = 0.05
                if rate_until > now:
                    timeout = min(timeout, max(0.001, rate_until - now))
                self._cond.wait(timeout=timeout)
            t_admit = time.perf_counter()
            queue_wait_ms = (t_admit - t_enqueue) * 1000.0
            interval_wait_ms = 0.0 if rate_block_started is None else (t_admit - rate_block_started) * 1000.0
            admission = Admission(queue_wait_ms, interval_wait_ms)
        try:
            yield admission
        finally:
            with self._cond:
                self._active -= 1
                self._model_active[model] -= 1
                self._cond.notify_all()

    def record_tokens(self, total_tokens: int) -> None:
        if total_tokens <= 0:
            return
        with self._cond:
            now = time.monotonic()
            self._prune(now)
            self._token_events.append((now, int(total_tokens)))
            self._cond.notify_all()


def _usage_from_response(data: dict[str, Any]) -> dict[str, int]:
    usage = data.get("usage") or {}
    details = usage.get("completion_tokens_details") or usage.get("output_tokens_details") or {}
    prompt = int(usage.get("prompt_tokens", usage.get("input_tokens", 0)) or 0)
    completion = int(usage.get("completion_tokens", usage.get("output_tokens", 0)) or 0)
    reasoning = int(details.get("reasoning_tokens", details.get("thinking_tokens", 0)) or 0)
    total = int(usage.get("total_tokens") or prompt + completion)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "reasoning_tokens": reasoning,
        "total_tokens": total,
    }


class ModelCaller:
    """Logical model calls over GatewayClient with retries and shared budgets."""

    def __init__(
        self,
        *,
        client: GatewayClient,
        limiter: FairRateLimiter,
        max_attempts: int = 3,
        retry_backoff_s: float = 0.5,
        max_total_calls: int = 2000,
        max_total_tokens: int = 500_000,
        total_budget_s: float = 900.0,
        started_monotonic: float | None = None,
        inject_521_calls: frozenset[int] = frozenset(),
        max_retry_after_s: float = 25.0,
        cancel_event: threading.Event | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self.client = client
        self.limiter = limiter
        self.max_attempts = max_attempts
        self.retry_backoff_s = max(0.0, retry_backoff_s)
        self.max_total_calls = max_total_calls
        self.max_total_tokens = max_total_tokens
        self.total_budget_s = total_budget_s
        self.started_monotonic = time.monotonic() if started_monotonic is None else started_monotonic
        self.inject_521_calls = set(inject_521_calls)
        self.max_retry_after_s = max(0.0, max_retry_after_s)
        self.cancel_event = cancel_event
        self._lock = threading.Lock()
        self._logical_calls = 0
        self.attempt_count = 0
        self.total_tokens = 0
        self.synthetic_521_attempts = 0
        self.observed_http_521 = 0
        self.retries = 0
        self.timeouts = 0

    def _check_budget(self) -> None:
        elapsed = time.monotonic() - self.started_monotonic
        if elapsed > self.total_budget_s:
            raise BudgetExceeded(f"total_budget_s {elapsed:.2f} > {self.total_budget_s}")
        if self.attempt_count >= self.max_total_calls:
            raise BudgetExceeded(f"max_total_calls {self.max_total_calls}")
        if self.total_tokens >= self.max_total_tokens:
            raise BudgetExceeded(f"max_total_tokens {self.max_total_tokens}")

    @staticmethod
    def _suggested_retry_after(error_text: str | None, response: dict[str, Any] | None) -> float | None:
        if response and response.get("retry_after_s") is not None:
            try:
                return float(response["retry_after_s"])
            except (TypeError, ValueError):
                pass
        if error_text:
            import re

            match = re.search(r"retry in (\d+(?:\.\d+)?) seconds", error_text, re.IGNORECASE)
            if match:
                try:
                    return float(match.group(1))
                except ValueError:
                    return None
        return None

    def _sleep_or_cancel(self, wait_s: float) -> bool:
        """Sleep up to wait_s; return False if cancellation was requested."""
        if wait_s <= 0:
            return not self._cancelled()
        if self.cancel_event is not None:
            return not self.cancel_event.wait(timeout=wait_s)
        time.sleep(wait_s)
        return True

    def _cancelled(self) -> bool:
        return self.cancel_event is not None and self.cancel_event.is_set()

    def generate(
        self,
        *,
        model: str,
        prompt: str,
        seed: int,
        max_tokens: int = 256,
        temperature: float = 0.0,
        reasoning_effort: str = "low",
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        with self._lock:
            logical_index = self._logical_calls
            self._logical_calls += 1
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "reasoning_effort": reasoning_effort,
            "seed": seed,
        }
        attempts: list[dict[str, Any]] = []
        usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0}
        last_error: str | None = None
        last_status: int | None = None
        for attempt_no in range(1, self.max_attempts + 1):
            if self._cancelled():
                last_error = "cancelled: trial timeout or budget abort"
                attempts.append(
                    {
                        "attempt": attempt_no,
                        "synthetic_fault": False,
                        "ok": False,
                        "http_status": None,
                        "error_type": "Cancelled",
                        "error": last_error,
                        "latency_ms": 0.0,
                        "queue_wait_ms": 0.0,
                        "interval_wait_ms": 0.0,
                        "concurrency_wait_ms": 0.0,
                        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0},
                    }
                )
                break
            inject = attempt_no == 1 and logical_index in self.inject_521_calls
            self._check_budget()
            with self._lock:
                self.attempt_count += 1
            if inject:
                with self._lock:
                    self.synthetic_521_attempts += 1
                attempt = {
                    "attempt": attempt_no,
                    "synthetic_fault": True,
                    "ok": False,
                    "http_status": 521,
                    "error_type": "SyntheticHTTP521",
                    "error": "synthetic gateway HTTP 521 injected for fault-recovery test",
                    "latency_ms": 0.0,
                    "queue_wait_ms": 0.0,
                    "interval_wait_ms": 0.0,
                    "concurrency_wait_ms": 0.0,
                    "usage": dict(usage_total_zero := {"prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0, "total_tokens": 0}),
                }
                del usage_total_zero
                last_error = "SyntheticHTTP521: synthetic gateway HTTP 521"
                last_status = 521
                if attempt_no < self.max_attempts:
                    wait_s = self.retry_backoff_s * attempt_no
                    attempt["retry_sleep_s"] = round(wait_s, 3)
                    attempts.append(attempt)
                    with self._lock:
                        self.retries += 1
                    if not self._sleep_or_cancel(wait_s):
                        break
                else:
                    attempts.append(attempt)
                continue
            with self.limiter.slot(model) as admission:
                response = self.client.chat_completion(payload, timeout_s=timeout_s)
            parsed = response.get("parsed")
            usage = _usage_from_response(parsed) if isinstance(parsed, dict) else {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "reasoning_tokens": 0,
                "total_tokens": 0,
            }
            for key in usage_total:
                usage_total[key] += usage[key]
            if usage["total_tokens"]:
                self.limiter.record_tokens(usage["total_tokens"])
                with self._lock:
                    self.total_tokens += usage["total_tokens"]
            attempt: dict[str, Any] = {
                "attempt": attempt_no,
                "synthetic_fault": False,
                "ok": bool(response.get("ok")),
                "http_status": response.get("http_status"),
                "latency_ms": response.get("latency_ms"),
                "queue_wait_ms": admission.queue_wait_ms,
                "interval_wait_ms": admission.interval_wait_ms,
                "concurrency_wait_ms": admission.concurrency_wait_ms,
                "usage": usage,
            }
            if response.get("error_type"):
                attempt["error_type"] = response.get("error_type")
                attempt["error"] = response.get("error")
            status = response.get("http_status")
            if status == 521:
                with self._lock:
                    self.observed_http_521 += 1
            last_status = status
            if response.get("ok") and isinstance(parsed, dict):
                choices = parsed.get("choices") or []
                if choices and isinstance(choices[0], dict):
                    first = choices[0]
                    message = first.get("message") or {}
                    content = message.get("content")
                    if isinstance(content, list):
                        content = "".join(
                            str(part.get("text", "")) if isinstance(part, dict) else str(part)
                            for part in content
                        )
                    content_text = content if isinstance(content, str) else ""
                    finish_reason = first.get("finish_reason")
                    attempt.update(
                        {
                            "content": content_text,
                            "finish_reason": finish_reason,
                            "response_model": parsed.get("model"),
                            "reasoning_content_present": bool(message.get("reasoning_content")),
                        }
                    )
                    if not content_text.strip() or finish_reason == "length":
                        # HTTP 200 without a usable answer (empty content or a
                        # completion-token truncation) is retried as a bounded
                        # generation failure, never as a semantic answer retry.
                        attempt["ok"] = False
                        attempt["error_type"] = (
                            "TruncatedResponse" if finish_reason == "length" else "EmptyContent"
                        )
                        attempt["error"] = (
                            f"finish_reason={finish_reason!r}, content_len={len(content_text)}"
                        )
                        last_error = f"{attempt['error_type']}: {attempt['error']}"
                        last_status = status
                        if attempt_no < self.max_attempts:
                            wait_s = self.retry_backoff_s * attempt_no
                            attempt["retry_sleep_s"] = round(wait_s, 3)
                            attempts.append(attempt)
                            with self._lock:
                                self.retries += 1
                            if not self._sleep_or_cancel(wait_s):
                                break
                            continue
                        attempts.append(attempt)
                        break
                    attempts.append(attempt)
                    return {
                        "ok": True,
                        "attempts": attempts,
                        "content": content_text,
                        "finish_reason": finish_reason,
                        "response_model": attempt.get("response_model"),
                        "usage": usage_total,
                        "retries": len(attempts) - 1,
                        "logical_index": logical_index,
                    }
                last_error = "chat response lacked a choices entry"
                attempt["error_type"] = "ResponseShapeError"
                attempt["error"] = last_error
                attempts.append(attempt)
            else:
                last_error = str(response.get("error") or "request failed")
                attempts.append(attempt)
            retryable = (
                status is None
                or status in RETRYABLE_HTTP
                or response.get("error_type") in ("JSONError", "ResponseShapeError", "TruncatedResponse", "EmptyContent")
                or ("timeout" in last_error.lower())
            )
            if attempt_no < self.max_attempts and retryable:
                with self._lock:
                    self.retries += 1
                if response.get("error_type") == "TimeoutError" or "timed out" in last_error.lower():
                    with self._lock:
                        self.timeouts += 1
                wait_s = self.retry_backoff_s * attempt_no
                suggested = self._suggested_retry_after(last_error, response)
                if suggested is not None:
                    wait_s = max(wait_s, min(suggested, self.max_retry_after_s))
                attempt["retry_sleep_s"] = round(wait_s, 3)
                if not self._sleep_or_cancel(wait_s):
                    break
                continue
            break
        if self._cancelled() and last_error is not None and not last_error.startswith("cancelled"):
            last_error = f"cancelled: {last_error}"
        return {
            "ok": False,
            "attempts": attempts,
            "content": None,
            "finish_reason": None,
            "response_model": None,
            "usage": usage_total,
            "retries": len(attempts) - 1,
            "logical_index": logical_index,
            "error": last_error or "model call failed",
            "http_status": last_status,
        }
