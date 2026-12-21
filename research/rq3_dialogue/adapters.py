"""Budgeted process-logging adapter wrappers and deterministic fake adapter."""

from __future__ import annotations

import copy
import json
import os
import time
from pathlib import Path
from typing import Any

from mansio_v1.runtime import RuntimeCapabilities, SafePoint

from research.rq3_dialogue.workload import (
    AGENTS,
    OPS,
    PROJECTS,
    _INITIAL_RE,
    apply_op,
    prompt_builder,
    response_builder,
)


class BudgetExceeded(RuntimeError):
    """Raised before/after a model call would exceed matched trial budgets."""


def load_calls(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    calls: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            calls.append(json.loads(line))
    return calls


def append_call(path: Path, record: dict[str, Any]) -> None:
    line = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def _tokens_in(calls: list[dict[str, Any]]) -> int:
    total = 0
    for call in calls:
        meta = call.get("metadata") or {}
        usage = meta.get("usage") or {}
        total += int(usage.get("total_tokens") or 0)
    return total


class BudgetedMeasuringAdapter:
    """Persist one call record per model invocation and enforce budgets."""

    def __init__(
        self,
        base: Any,
        *,
        role: str,
        calls_path: Path,
        max_calls: int,
        max_tokens: int,
    ) -> None:
        self.base = base
        self.role = role
        self.calls_path = calls_path
        self.max_calls = max_calls
        self.max_tokens = max_tokens

    @property
    def name(self) -> str:
        return str(getattr(self.base, "name", "wrapped"))

    def capabilities(self) -> Any:
        return self.base.capabilities()

    @property
    def invoke_timeout_ms(self) -> int:
        return int(getattr(self.base, "invoke_timeout_ms"))

    def probe(self) -> Any:
        return self.base.probe()

    def safe_point(self) -> Any:
        return self.base.safe_point()

    def invoke(self, request: Any, safe_point: Any) -> Any:
        existing = load_calls(self.calls_path)
        tokens_before = _tokens_in(existing)
        if len(existing) >= self.max_calls:
            raise BudgetExceeded(
                f"model_call_budget_exceeded: {len(existing)} >= {self.max_calls}"
            )
        if tokens_before >= self.max_tokens:
            raise BudgetExceeded(
                f"token_budget_exceeded: {tokens_before} >= {self.max_tokens}"
            )
        record: dict[str, Any] = {
            "call_number": len(existing) + 1,
            "pid": os.getpid(),
            "role": self.role,
            "message_id": getattr(request, "message_id", None),
            "sender": getattr(request, "sender", None),
            "recipient": getattr(request, "recipient", None),
            "hop": getattr(request, "hop", None),
        }
        started = time.perf_counter()
        try:
            result = self.base.invoke(request, safe_point)
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            record.update(
                {
                    "duration_ms": round(elapsed, 3),
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "metadata": copy.deepcopy(
                        getattr(self.base, "last_response_metadata", None)
                    ),
                }
            )
            append_call(self.calls_path, record)
            raise
        elapsed = (time.perf_counter() - started) * 1000.0
        meta = copy.deepcopy(getattr(self.base, "last_response_metadata", None))
        record.update({"duration_ms": round(elapsed, 3), "ok": True, "error": None, "metadata": meta})
        append_call(self.calls_path, record)
        tokens_after = _tokens_in([*existing, record])
        if tokens_after > self.max_tokens:
            raise BudgetExceeded(
                f"token_budget_exceeded_after_call: {tokens_after} > {self.max_tokens}"
            )
        return result


def verified_rosetta_capabilities() -> RuntimeCapabilities:
    """Capabilities after a parent process has run a live probe successfully."""
    return RuntimeCapabilities(
        runtime="rosetta-chat",
        transport="https-connect-to",
        idle="verified",
        safe_point="verified",
        queue_next_turn="unsupported",
        cancel="unsupported",
        resume="unsupported",
        spawn="unsupported",
        events="unsupported",
        hooks="unsupported",
    )


class FakeDialogueAdapter:
    """Deterministic in-process/child model double for harness tests."""

    def __init__(
        self,
        *,
        mode: str = "correct",
        name: str = "fake-dialogue",
        model: str = "fake-model",
    ) -> None:
        self.mode = mode
        self._name = name
        self.model = model
        self.invoke_timeout_ms = 5000
        self.last_response_metadata: dict[str, Any] | None = None
        self._caps = RuntimeCapabilities(
            runtime="fake",
            transport="in-process",
            idle="verified",
            safe_point="verified",
            queue_next_turn="unsupported",
            cancel="unsupported",
            resume="unsupported",
            spawn="unsupported",
            events="unsupported",
            hooks="unsupported",
        )

    @property
    def name(self) -> str:
        return self._name

    def capabilities(self) -> RuntimeCapabilities:
        return self._caps

    def probe(self) -> RuntimeCapabilities:
        return self._caps

    def safe_point(self) -> SafePoint:
        return SafePoint.IDLE

    def invoke(self, request: Any, safe_point: Any) -> Any:
        if safe_point is not SafePoint.IDLE:
            raise ValueError("fake dialogue adapter only supports idle safe point")
        if request.artifact_content is None:
            match = _INITIAL_RE.match(request.text.strip())
            if not match:
                raise ValueError(f"bad initial text {request.text!r}")
            project = match.group(1)
            turn = 0
            value = int(PROJECTS[project]["base"])
            previous_author = "user"
        else:
            prev = json.loads(request.artifact_content.decode("utf-8"))
            turn = int(prev["turn"]) + 1
            value = apply_op(int(prev["value"]), turn)
            previous_author = str(prev["author"])
        if self.mode == "wrong_value":
            value += 1
        if self.mode == "bad_review":
            review = "plain review without the required address"
        else:
            review = f"@{previous_author}: reviewed turn {turn} with value {value}"
        prompt = prompt_builder(request)
        self.last_response_metadata = {
            "model": self.model,
            "usage": {
                "prompt_tokens": max(1, len(prompt.split())),
                "completion_tokens": max(1, len(review.split()) + 1),
                "reasoning_tokens": 0,
                "total_tokens": max(1, len(prompt.split()))
                + max(1, len(review.split()) + 1),
            },
        }
        return response_builder(request, f"{value}\n{review}")


def make_base_adapter(
    *,
    adapter_kind: str,
    fake_mode: str,
    model: str,
    host: str,
    connect_to: str,
    request_timeout: float,
    max_call_tokens: int,
    temperature: float,
    safe_point_verified: bool,
) -> Any:
    if adapter_kind == "fake":
        return FakeDialogueAdapter(mode=fake_mode, model=model)
    if adapter_kind != "rosetta":
        raise ValueError(f"unknown adapter kind {adapter_kind!r}")
    from mansio_v1.rosetta import RosettaChatAdapter

    if not safe_point_verified:
        raise ValueError("rosetta child requires a successful parent probe")
    return RosettaChatAdapter(
        model=model,
        host=host,
        connect_to=connect_to,
        max_tokens=max_call_tokens,
        temperature=temperature,
        timeout=request_timeout,
        prompt_builder=prompt_builder,
        response_builder=response_builder,
        capabilities=verified_rosetta_capabilities(),
    )


__all__ = [
    "AGENTS",
    "OPS",
    "BudgetExceeded",
    "BudgetedMeasuringAdapter",
    "FakeDialogueAdapter",
    "append_call",
    "load_calls",
    "make_base_adapter",
    "verified_rosetta_capabilities",
]
