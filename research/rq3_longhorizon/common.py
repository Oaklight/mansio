"""Shared model-call accounting, crash helper, and code-size metrics."""

from __future__ import annotations

import ast
import copy
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class SimulatedCrash(RuntimeError):
    """Raised by the harness at a designated stage to simulate process death."""


class MeasuringAdapter:
    """RuntimeAdapter wrapper recording latency, model, and token usage."""

    def __init__(self, base: Any, *, role: str = "", calls: list[dict[str, Any]] | None = None) -> None:
        self.base = base
        self.role = role
        self.calls = calls if calls is not None else []
        self._safe_verified = True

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
        started = time.perf_counter()
        try:
            result = self.base.invoke(request, safe_point)
        except Exception as exc:
            elapsed = (time.perf_counter() - started) * 1000.0
            meta = copy.deepcopy(getattr(self.base, "last_response_metadata", None))
            self.calls.append(
                {
                    "role": self.role,
                    "message_id": getattr(request, "message_id", None),
                    "sender": getattr(request, "sender", None),
                    "recipient": getattr(request, "recipient", None),
                    "hop": getattr(request, "hop", None),
                    "duration_ms": round(elapsed, 3),
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "metadata": meta,
                }
            )
            raise
        elapsed = (time.perf_counter() - started) * 1000.0
        meta = copy.deepcopy(getattr(self.base, "last_response_metadata", None))
        self.calls.append(
            {
                "role": self.role,
                "message_id": getattr(request, "message_id", None),
                "sender": getattr(request, "sender", None),
                "recipient": getattr(request, "recipient", None),
                "hop": getattr(request, "hop", None),
                "duration_ms": round(elapsed, 3),
                "ok": True,
                "error": None,
                "metadata": meta,
            }
        )
        return result


def summarize_calls(calls: list[dict[str, Any]]) -> dict[str, Any]:
    total_prompt = 0
    total_completion = 0
    total_reasoning = 0
    total_tokens = 0
    models: set[str] = set()
    for call in calls:
        meta = call.get("metadata") or {}
        usage = meta.get("usage") or {}
        total_prompt += int(usage.get("prompt_tokens") or 0)
        total_completion += int(usage.get("completion_tokens") or 0)
        total_reasoning += int(usage.get("reasoning_tokens") or 0)
        total_tokens += int(usage.get("total_tokens") or 0)
        if meta.get("model"):
            models.add(str(meta["model"]))
    durations = sorted(float(c["duration_ms"]) for c in calls)
    return {
        "calls": len(calls),
        "ok_calls": sum(1 for c in calls if c.get("ok")),
        "failed_calls": sum(1 for c in calls if not c.get("ok")),
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
        "reasoning_tokens": total_reasoning,
        "total_tokens": total_tokens,
        "models": sorted(models),
        "call_duration_ms_p50": _pct(durations, 0.5),
        "call_duration_ms_p95": _pct(durations, 0.95),
        "cost_usd": None,
        "cost_status": "unavailable: gateway exposes no pricing fields",
    }


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    index = min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))
    return round(values[index], 3)


def code_lines(path: Path) -> int:
    """Count non-blank, non-docstring, non-comment source lines."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    doc_nodes: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                doc_nodes.add(id(body[0].value))
    count = 0
    for line in source.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        count += 1
    # Remove docstring lines by AST line span.
    lines = source.splitlines()
    excluded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and id(node.value) in doc_nodes:
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                excluded.add(ln)
    count = 0
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if idx in excluded or not stripped or stripped.startswith("#"):
            continue
        count += 1
    return count


def class_lines(path: Path, class_names: tuple[str, ...]) -> int:
    """Count non-docstring/comment lines inside selected classes plus helpers."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    tree = ast.parse(source)
    doc_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                for ln in range(body[0].value.lineno, (body[0].value.end_lineno or body[0].value.lineno) + 1):
                    doc_lines.add(ln)
    wanted: set[int] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in class_names:
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                wanted.add(ln)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("test_"):
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                wanted.add(ln)
        elif isinstance(node, ast.ClassDef) and node.name in {"QueueError", "StaleClaim", "IdempotencyConflict", "Claim"}:
            for ln in range(node.lineno, (node.end_lineno or node.lineno) + 1):
                wanted.add(ln)
    count = 0
    for idx, line in enumerate(lines, start=1):
        if idx not in wanted or idx in doc_lines:
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        count += 1
    return count


@dataclass
class TrialOutcome:
    protocol: str
    seed: int
    projects: tuple[str, ...]
    ok: bool = False
    wall_ms: float = 0.0
    model_calls: int = 0
    crash_events: int = 0
    errors: list[str] = field(default_factory=list)
    oracle: dict[str, Any] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    final_values: dict[str, int] = field(default_factory=dict)
