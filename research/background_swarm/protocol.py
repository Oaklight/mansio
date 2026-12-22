"""Wire protocol, deterministic IDs, and event-log helpers for the swarm adapter.

The adapter stays above Mansio's public L1/L3 APIs: mailbox bodies are typed
``Envelope`` values, task-specific fields live as JSON inside ``Envelope.text``,
and artifacts use ``LocalCas``.  The event schema matches the fields requested
by the background-swarm experiment runner.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

PROTOCOL = "mansio-swarm-v1"
KINDS = frozenset({"task", "message", "report"})

EVENT_FIELDS = (
    "ts_ms",
    "host",
    "pid",
    "agent_id",
    "owner",
    "op",
    "message_id",
    "task_id",
    "parent_task_id",
    "dependencies",
    "fence",
    "revision",
    "attempt",
    "lease_until_ms",
    "artifact_digest",
    "recipient",
    "model",
    "tokens",
    "cost_usd",
    "wall_ms",
    "outcome",
)


class ProtocolError(ValueError):
    """A mailbox message does not carry a valid swarm protocol payload."""


def now_ms() -> int:
    return int(time.time() * 1000)


def _digest_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def task_message_id(task_id: str) -> str:
    """Deterministic mailbox ID for a task ID."""
    if not isinstance(task_id, str) or not task_id:
        raise ProtocolError("task_id must be a non-empty string")
    return "task-" + _digest_text("task:" + task_id)[:24]


def report_message_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not task_id:
        raise ProtocolError("task_id must be a non-empty string")
    return "report-" + _digest_text("report:" + task_id)[:24]


def outgoing_message_id(
    source_message_id: str, index: int, recipient: str, kind: str, task_id: str, text: str
) -> str:
    material = "\x1f".join(
        (source_message_id, str(index), recipient, kind, task_id, text)
    )
    return f"{kind}-" + _digest_text(material)[:24]


def build_swarm_text(
    *,
    kind: str,
    task_id: str,
    objective: str = "",
    parent_task_id: str | None = None,
    dependencies: Iterable[str] = (),
    payload: dict[str, Any] | None = None,
    depth: int = 0,
    mode: str = "static",
    report_text: str = "",
    created_by: str = "",
    source_agent: str = "",
) -> str:
    if kind not in KINDS:
        raise ProtocolError(f"unknown swarm message kind: {kind!r}")
    if not isinstance(task_id, str) or not task_id:
        raise ProtocolError("task_id must be a non-empty string")
    dep_list = list(dependencies)
    if any(not isinstance(dep, str) or not dep for dep in dep_list):
        raise ProtocolError("dependencies must be non-empty strings")
    body = {
        "protocol": PROTOCOL,
        "kind": kind,
        "task_id": task_id,
        "parent_task_id": parent_task_id,
        "dependencies": dep_list,
        "objective": objective,
        "payload": dict(payload or {}),
        "depth": int(depth),
        "mode": mode,
        "report_text": report_text,
        "created_by": created_by,
        "source_agent": source_agent,
    }
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def parse_swarm_text(text: str) -> dict[str, Any]:
    if not isinstance(text, str):
        raise ProtocolError("envelope text must be a string")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ProtocolError("swarm envelope text is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ProtocolError("swarm envelope text must be a JSON object")
    if data.get("protocol") != PROTOCOL:
        raise ProtocolError("unsupported swarm protocol")
    kind = data.get("kind")
    if kind not in KINDS:
        raise ProtocolError(f"unknown swarm message kind: {kind!r}")
    task_id = data.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise ProtocolError("task_id must be a non-empty string")
    parent = data.get("parent_task_id")
    if parent is not None and (not isinstance(parent, str) or not parent):
        raise ProtocolError("parent_task_id must be null or a non-empty string")
    deps = data.get("dependencies")
    if not isinstance(deps, list) or any(
        not isinstance(dep, str) or not dep for dep in deps
    ):
        raise ProtocolError("dependencies must be a list of non-empty strings")
    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise ProtocolError("payload must be a JSON object")
    objective = data.get("objective", "")
    report_text = data.get("report_text", "")
    if not isinstance(objective, str) or not isinstance(report_text, str):
        raise ProtocolError("objective and report_text must be strings")
    depth = data.get("depth", 0)
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise ProtocolError("depth must be a non-negative integer")
    return {
        "protocol": PROTOCOL,
        "kind": kind,
        "task_id": task_id,
        "parent_task_id": parent,
        "dependencies": list(deps),
        "objective": objective,
        "payload": payload,
        "depth": depth,
        "mode": data.get("mode", "static"),
        "report_text": report_text,
        "created_by": data.get("created_by", ""),
        "source_agent": data.get("source_agent", ""),
    }


def event_record(op: str, **fields: Any) -> dict[str, Any]:
    base: dict[str, Any] = {name: None for name in EVENT_FIELDS}
    base.update(
        {
            "ts_ms": now_ms(),
            "host": socket.gethostname(),
            "pid": os.getpid(),
            "agent_id": None,
            "owner": None,
            "op": op,
            "dependencies": [],
        }
    )
    for key, value in fields.items():
        base[key] = value
    # Normalize dependencies to a JSON list for every event.
    if base.get("dependencies") is None:
        base["dependencies"] = []
    return base


def append_event(path: str | os.PathLike[str] | None, event: dict[str, Any]) -> None:
    """Append one JSON object to a shared JSONL event stream safely."""
    if path is None:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = (
        json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    ).encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_events(path: str | os.PathLike[str]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    with open(path, "r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                value = json.loads(line)
            except ValueError as exc:
                raise ProtocolError(
                    f"event log line {line_no} is not valid JSON"
                ) from exc
            if not isinstance(value, dict):
                raise ProtocolError(f"event log line {line_no} is not an object")
            events.append(value)
    return events


@dataclass(frozen=True, slots=True)
class TaskPlan:
    task_id: str
    recipient: str
    objective: str
    parent_task_id: str | None = None
    dependencies: tuple[str, ...] = ()
    payload: dict[str, Any] = field(default_factory=dict)
    depth: int = 0
