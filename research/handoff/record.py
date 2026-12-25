"""The durable task record transferred by references, never by worker sessions."""

from __future__ import annotations

import copy
import json
from typing import Any

SCHEMA_VERSION = 1
REQUIRED_STATE_FIELDS = (
    "task_id",
    "decisions",
    "open_questions",
    "dependencies",
    "attempts",
    "artifacts",
    "step",
)
TRANSCRIPT_KEY = "a_private_transcript"
TRANSCRIPT_MARKER = "synthetic-A-private-transcript-7f3a"


class RecordError(ValueError):
    """A task record is missing required state or has an invalid shape."""


class TranscriptDependenceError(RecordError):
    """The scripted worker was given a private transcript instead of a record."""


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def initial_record(task_id: str, seed: int) -> dict[str, Any]:
    """Create the complete input snapshot used by every matched arm."""
    return {
        "schema_version": SCHEMA_VERSION,
        "task_id": task_id,
        "seed": seed,
        "decisions": [
            {"id": "approve", "status": "decided", "value": "proceed"}
        ],
        "open_questions": [
            {"id": "q1", "status": "open", "text": "synthetic question"}
        ],
        "dependencies": [{"id": "d1", "status": "waiting"}],
        "attempts": [],
        "artifacts": [],
        "step": 0,
    }


def required_state_bits(record: dict[str, Any]) -> dict[str, bool]:
    """Return one auditable bit per required durable-state field."""
    bits = {
        "task_id": isinstance(record.get("task_id"), str)
        and bool(record.get("task_id")),
        "decisions": isinstance(record.get("decisions"), list),
        "open_questions": isinstance(record.get("open_questions"), list),
        "dependencies": isinstance(record.get("dependencies"), list),
        "attempts": isinstance(record.get("attempts"), list),
        "artifacts": isinstance(record.get("artifacts"), list),
        "step": isinstance(record.get("step"), int)
        and not isinstance(record.get("step"), bool)
        and record.get("step", -1) >= 0,
    }
    return bits


def state_completeness(record: dict[str, Any]) -> dict[str, int]:
    bits = required_state_bits(record)
    present = sum(bits.values())
    return {
        "required_state_bits": present,
        "required_state_total": len(REQUIRED_STATE_FIELDS),
        "lost_required_state_bits": len(REQUIRED_STATE_FIELDS) - present,
    }


def decode_record(content: bytes | None) -> dict[str, Any]:
    if content is None:
        raise RecordError("task record artifact is required")
    try:
        value = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RecordError("task record is not UTF-8 JSON") from exc
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        raise RecordError("unsupported task record schema")
    missing = [field for field, present in required_state_bits(value).items() if not present]
    if missing:
        raise RecordError("required task state missing: " + ", ".join(missing))
    return value


def find_transcript_channels(value: Any, path: str = "record") -> list[str]:
    """Find the synthetic private channel without inspecting real transcripts."""
    found: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if key == TRANSCRIPT_KEY:
                found.append(child_path)
            found.extend(find_transcript_channels(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(find_transcript_channels(child, f"{path}[{index}]"))
    return found


def advance_record(
    record: dict[str, Any],
    request: Any,
    *,
    adapter_kind: str,
    inject_transcript: bool = False,
    require_transcript: bool = False,
) -> dict[str, Any]:
    """Apply one deterministic step using only the supplied durable snapshot."""
    current = decode_record(canonical_bytes(record))
    channels = find_transcript_channels(current)
    if require_transcript and not channels:
        raise TranscriptDependenceError(
            "session worker was not given the private transcript channel"
        )
    updated = copy.deepcopy(current)
    step = int(updated["step"])
    if step > 1:
        raise RecordError("synthetic workload has at most two steps")
    updated["attempts"].append(
        {
            "step": step,
            "adapter": adapter_kind,
            "message_id": request.message_id,
            "fence": request.fence,
            "revision": request.revision,
            "status": "completed",
        }
    )
    updated["decisions"].append(
        {"id": f"decision-{step}", "status": "decided", "value": adapter_kind}
    )
    if step == 1:
        for question in updated["open_questions"]:
            question["status"] = "resolved"
        for dependency in updated["dependencies"]:
            dependency["status"] = "satisfied"
    if request.artifact is not None:
        ref = request.artifact.to_dict()
        if not any(
            item.get("digest") == ref["digest"] for item in updated["artifacts"]
        ):
            updated["artifacts"].append(ref)
    updated["step"] = step + 1
    if inject_transcript:
        updated[TRANSCRIPT_KEY] = TRANSCRIPT_MARKER
    return updated
