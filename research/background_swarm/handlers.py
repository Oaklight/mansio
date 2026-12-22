"""Handler types and deterministic handlers for the bounded swarm adapter."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol


@dataclass(frozen=True, slots=True)
class Subtask:
    task_id: str
    recipient: str
    objective: str
    dependencies: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)
    depth: int | None = None
    attach_artifact: bool = False


@dataclass(frozen=True, slots=True)
class MessageDraft:
    recipient: str
    text: str
    task_id: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    attach_artifact: bool = False


@dataclass(frozen=True, slots=True)
class HandlerOutcome:
    report_text: str = ""
    artifact: bytes | None = None
    artifact_media_type: str = "application/json"
    subtasks: tuple[Subtask, ...] = ()
    messages: tuple[MessageDraft, ...] = ()
    model: str | None = None
    tokens: int | None = None
    cost_usd: float | None = None
    wall_ms: int | None = None
    outcome: str = "completed"
    emit_report: bool = True


class SwarmHandler(Protocol):
    def __call__(self, request: "SwarmRequest") -> HandlerOutcome: ...


@dataclass(frozen=True, slots=True)
class SwarmRequest:
    message_id: str
    kind: str
    task_id: str
    parent_task_id: str | None
    dependencies: tuple[str, ...]
    objective: str
    payload: dict[str, Any]
    depth: int
    sender: str
    recipient: str
    agent_id: str
    mode: str
    artifact_digest: str | None
    artifact_content: bytes | None
    dependency_results: tuple[dict[str, Any], ...] = ()
    envelope_hop: int = 0


def _json_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _leaf_value(request: SwarmRequest, index: int = 0) -> int:
    work = request.payload.get("work")
    if isinstance(work, int) and not isinstance(work, bool):
        return work + index
    # Deterministic fallback value from task ID length/hash-free suffix.
    return sum(ord(ch) for ch in request.task_id) + index


def _dependency_leaf_values(request: SwarmRequest) -> list[tuple[str, int]]:
    values: list[tuple[str, int]] = []
    for item in request.dependency_results:
        dep_name = str(item.get("dependency") or item.get("task_id") or "")
        value: int | None = None
        content = item.get("artifact_content")
        if isinstance(content, (bytes, bytearray)):
            try:
                parsed = json.loads(bytes(content).decode("utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("value"), int):
                    value = parsed["value"]
            except (ValueError, UnicodeDecodeError):
                pass
        if value is None:
            result = item.get("result")
            if isinstance(result, dict):
                report = result.get("report_text")
                if isinstance(report, str) and ":" in report:
                    tail = report.rsplit(":", 1)[-1]
                    if tail.lstrip("-").isdigit():
                        value = int(tail)
        values.append((dep_name, value if value is not None else 0))
    return values


class StaticHandler:
    """Manual/static baseline handler: complete pre-assigned tasks only."""

    def __call__(self, request: SwarmRequest) -> HandlerOutcome:
        if request.kind == "message":
            return HandlerOutcome(outcome="message", emit_report=False)
        if request.kind == "report":
            return HandlerOutcome(outcome="report", emit_report=False)
        if request.payload.get("synthesize"):
            pairs = _dependency_leaf_values(request)
            total = sum(value for _, value in pairs)
            payload = {
                "task_id": request.task_id,
                "kind": "synthesis",
                "sum": total,
                "leaf_values": [{"task_id": key, "value": value} for key, value in pairs],
            }
            return HandlerOutcome(
                report_text=f"synthesis:{request.task_id}:{total}",
                artifact=_json_bytes(payload),
                outcome="synthesized",
            )
        value = _leaf_value(request)
        payload = {"task_id": request.task_id, "kind": "leaf", "value": value}
        return HandlerOutcome(
            report_text=f"leaf:{request.task_id}:{value}",
            artifact=_json_bytes(payload),
            outcome="completed",
        )


class SelfOrganizingHandler:
    """Deterministic self-organizing handler.

    A task with ``payload["decompose"]`` emits bounded leaf subtasks plus a
    synthesis task whose dependencies are those leaves.  Dependencies are
    enforced by the worker before the synthesis task can be claimed.
    """

    def __init__(
        self,
        peers: Iterable[str],
        *,
        max_depth: int = 1,
        fanout: int = 2,
    ) -> None:
        self.peers = tuple(dict.fromkeys(str(peer) for peer in peers if peer))
        if max_depth < 0:
            raise ValueError("max_depth must be non-negative")
        if fanout < 1:
            raise ValueError("fanout must be at least 1")
        self.max_depth = max_depth
        self.fanout = fanout

    def _leaf_recipients(self, agent_id: str, count: int) -> list[str]:
        candidates = [peer for peer in self.peers if peer != agent_id]
        if not candidates:
            candidates = [agent_id]
        return [candidates[index % len(candidates)] for index in range(count)]

    def __call__(self, request: SwarmRequest) -> HandlerOutcome:
        if request.kind == "message":
            return HandlerOutcome(outcome="message", emit_report=False)
        if request.kind == "report":
            return HandlerOutcome(outcome="report", emit_report=False)
        max_depth = request.payload.get("max_depth", self.max_depth)
        fanout = request.payload.get("fanout", self.fanout)
        if not isinstance(max_depth, int) or isinstance(max_depth, bool):
            max_depth = self.max_depth
        if not isinstance(fanout, int) or isinstance(fanout, bool) or fanout < 1:
            fanout = self.fanout
        if request.payload.get("synthesize"):
            pairs = _dependency_leaf_values(request)
            total = sum(value for _, value in pairs)
            payload = {
                "task_id": request.task_id,
                "kind": "synthesis",
                "sum": total,
                "leaf_values": [{"task_id": key, "value": value} for key, value in pairs],
            }
            return HandlerOutcome(
                report_text=f"synthesis:{request.task_id}:{total}",
                artifact=_json_bytes(payload),
                outcome="synthesized",
            )
        if request.payload.get("decompose") and request.depth < max_depth:
            base_work = request.payload.get("work", 0)
            if not isinstance(base_work, int) or isinstance(base_work, bool):
                base_work = 0
            recipients = self._leaf_recipients(request.agent_id, fanout)
            subtasks: list[Subtask] = []
            leaf_ids: list[str] = []
            child_depth = request.depth + 1
            for index in range(fanout):
                leaf_id = f"{request.task_id}.leaf{index}"
                leaf_ids.append(leaf_id)
                subtasks.append(
                    Subtask(
                        task_id=leaf_id,
                        recipient=recipients[index],
                        objective=f"Complete leaf {index} of {request.objective}",
                        payload={
                            "decompose": False,
                            "work": base_work + index,
                            "max_depth": max_depth,
                            "fanout": fanout,
                        },
                        depth=child_depth,
                    )
                )
            synthesis_id = f"{request.task_id}.synth"
            subtasks.append(
                Subtask(
                    task_id=synthesis_id,
                    recipient=request.agent_id,
                    objective=f"Synthesize leaves for {request.objective}",
                    dependencies=tuple(leaf_ids),
                    payload={"synthesize": True},
                    depth=child_depth,
                )
            )
            message = MessageDraft(
                recipient=recipients[0],
                text=f"coordination:{request.task_id}: queued {len(leaf_ids)} leaves",
                task_id=request.task_id,
                payload={"parent_task_id": request.task_id},
            )
            payload = {
                "task_id": request.task_id,
                "kind": "decomposition",
                "subtasks": [
                    {
                        "task_id": task.task_id,
                        "recipient": task.recipient,
                        "dependencies": list(task.dependencies),
                    }
                    for task in subtasks
                ],
            }
            return HandlerOutcome(
                report_text=f"decomposed:{request.task_id}",
                artifact=_json_bytes(payload),
                subtasks=tuple(subtasks),
                messages=(message,),
                outcome="decomposed",
            )
        value = _leaf_value(request)
        payload = {"task_id": request.task_id, "kind": "leaf", "value": value}
        return HandlerOutcome(
            report_text=f"leaf:{request.task_id}:{value}",
            artifact=_json_bytes(payload),
            outcome="completed",
        )


__all__ = [
    "HandlerOutcome",
    "MessageDraft",
    "SelfOrganizingHandler",
    "StaticHandler",
    "Subtask",
    "SwarmHandler",
    "SwarmRequest",
]
