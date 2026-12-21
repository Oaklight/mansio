"""Deterministic multi-round dialogue workload with causal artifact revisions.

Each project runs 3 rounds of 3 agents (9 turns). Every turn is a dialogue
message whose text is a review addressed to the previous speaker, and whose
artifact is a digest-chained revision ledger containing all prior dialogue
entries. The model returns two lines: an integer value and a review line
starting with ``@<previous-speaker>:``.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mansio_v1.artifacts import ArtifactError, ArtifactRef, compute_digest
from mansio_v1.runtime import ArtifactPayload, TurnRequest, TurnResult

AGENTS = ("alice", "bob", "carol")
ROUNDS = 3
TURNS_PER_PROJECT = ROUNDS * len(AGENTS)
PROJECTS = {
    "P1": {"expr": "6*7", "base": 42},
    "P2": {"expr": "8*9", "base": 72},
    "P3": {"expr": "9*11", "base": 99},
}
# Operation applied at turn k (k >= 1) to the previous value.
OPS: dict[int, tuple[str, int]] = {
    1: ("+", 1),
    2: ("*", 2),
    3: ("-", 3),
    4: ("+", 5),
    5: ("+", 7),
    6: ("*", 2),
    7: ("-", 4),
    8: ("+", 11),
}
MAX_REVIEW_CHARS = 1000
_INITIAL_RE = re.compile(r"^start project=(P\d+) expr=(\S+)$")
_ARTIFACT_KEYS = frozenset(
    {
        "project",
        "turn",
        "round",
        "author",
        "value",
        "prev_digest",
        "final",
        "history",
    }
)
_ENTRY_KEYS = frozenset({"turn", "author", "value", "review"})


class OracleError(AssertionError):
    pass


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def turn_author(turn: int) -> str:
    return AGENTS[turn % len(AGENTS)]


def turn_recipient(turn: int) -> str:
    if turn >= TURNS_PER_PROJECT - 1:
        return "user"
    return AGENTS[(turn + 1) % len(AGENTS)]


def round_of(turn: int) -> int:
    return turn // len(AGENTS)


def apply_op(value: int, turn: int) -> int:
    if turn == 0:
        return value
    op, operand = OPS[turn]
    if op == "+":
        return value + operand
    if op == "-":
        return value - operand
    return value * operand


def expected_value(project: str, turn: int) -> int:
    value = int(PROJECTS[project]["base"])
    for k in range(1, turn + 1):
        value = apply_op(value, k)
    return value


def initial_text(project: str) -> str:
    return f"start project={project} expr={PROJECTS[project]['expr']}"


def initial_envelope_dict(project: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "text": initial_text(project),
        "artifact": None,
        "hop": 0,
        "revises": None,
        "retracts": False,
    }


def initial_envelope_body(project: str) -> str:
    return canonical_json(initial_envelope_dict(project))


def _parse_stage0(request: TurnRequest) -> tuple[str, int]:
    match = _INITIAL_RE.match(request.text.strip())
    if not match:
        raise ValueError(f"unexpected initial task text: {request.text!r}")
    project = match.group(1)
    if project not in PROJECTS:
        raise ValueError(f"unknown project {project!r}")
    if request.recipient != turn_author(0):
        raise ValueError(f"turn 0 recipient {request.recipient!r} is not alice")
    return project, 0


def _parse_previous(request: TurnRequest) -> dict[str, Any]:
    if request.artifact_content is None:
        raise ValueError("missing previous artifact content")
    prev = json.loads(request.artifact_content.decode("utf-8"))
    if not isinstance(prev, dict) or "turn" not in prev or "project" not in prev:
        raise ValueError("previous artifact is not a dialogue ledger")
    project = str(prev["project"])
    if project not in PROJECTS:
        raise ValueError(f"unknown project {project!r}")
    next_turn = int(prev["turn"]) + 1
    if next_turn >= TURNS_PER_PROJECT:
        raise ValueError(f"unexpected turn {next_turn} for project {project}")
    if request.recipient != turn_author(next_turn):
        raise ValueError(
            f"turn {next_turn} recipient {request.recipient!r} != {turn_author(next_turn)!r}"
        )
    return prev


def prompt_builder(request: TurnRequest) -> str:
    if request.artifact_content is None:
        project, turn = _parse_stage0(request)
        author = turn_author(turn)
        expr = PROJECTS[project]["expr"]
        return (
            f"You are {author} speaking in round 0 for project {project}. "
            "The previous speaker is user.\n"
            f"Task: compute {expr}.\n"
            "Output exactly two lines and nothing else:\n"
            "Line 1: the integer result only.\n"
            'Line 2: start with "@user:" followed by a short acknowledgement '
            "of at least 3 characters."
        )
    prev = _parse_previous(request)
    project = str(prev["project"])
    next_turn = int(prev["turn"]) + 1
    author = turn_author(next_turn)
    previous_author = str(prev["author"])
    previous_review = str(prev["history"][-1]["review"]) if prev.get("history") else ""
    op, operand = OPS[next_turn]
    value = int(prev["value"])
    return (
        f"You are {author} speaking in round {round_of(next_turn)} for project {project}. "
        f"The previous speaker is {previous_author}, who wrote: {previous_review!r}.\n"
        f"The current artifact value is {value}. Apply the operation: {value} {op} {operand}.\n"
        "Output exactly two lines and nothing else:\n"
        "Line 1: the integer result only.\n"
        f'Line 2: start with "@{previous_author}:" followed by a short critique or '
        "acknowledgement of at least 3 characters."
    )


def parse_model_output(content: str, *, previous_author: str) -> tuple[int, str]:
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if len(lines) < 2:
        raise ValueError(f"model output must have two non-empty lines: {content!r}")
    first = lines[0].strip("` ")
    if first.endswith("."):
        first = first[:-1]
    try:
        value = int(first)
    except ValueError as exc:
        raise ValueError(f"model first line is not an integer: {lines[0]!r}") from exc
    review = " ".join(lines[1:]).strip()
    prefix = f"@{previous_author}:"
    if not review.startswith(prefix):
        raise ValueError(f"model review must start with {prefix!r}: {review!r}")
    if len(review[len(prefix) :].strip()) < 3:
        raise ValueError(f"model review is too short: {review!r}")
    if len(review) > MAX_REVIEW_CHARS:
        raise ValueError(f"model review exceeds {MAX_REVIEW_CHARS} characters")
    return value, review


def response_builder(request: TurnRequest, content: str) -> TurnResult:
    if request.artifact_content is None:
        project, turn = _parse_stage0(request)
        previous_author = "user"
        history: list[dict[str, Any]] = []
        prev_digest: str | None = None
    else:
        prev = _parse_previous(request)
        project = str(prev["project"])
        turn = int(prev["turn"]) + 1
        previous_author = str(prev["author"])
        history = list(prev["history"])
        prev_digest = request.artifact.digest if request.artifact is not None else None
    value, review = parse_model_output(content, previous_author=previous_author)
    entry = {
        "turn": turn,
        "author": turn_author(turn),
        "value": value,
        "review": review,
    }
    artifact = {
        "project": project,
        "turn": turn,
        "round": round_of(turn),
        "author": turn_author(turn),
        "value": value,
        "prev_digest": prev_digest,
        "final": turn == TURNS_PER_PROJECT - 1,
        "history": [*history, entry],
    }
    payload = ArtifactPayload(
        canonical_json(artifact).encode("utf-8"), "application/json"
    )
    return TurnResult(
        text=review,
        artifact=payload,
        reply_to=turn_recipient(turn),
    )


def make_turn_request(
    *,
    message_id: str,
    sender: str,
    recipient: str,
    text: str,
    artifact: ArtifactRef | None = None,
    artifact_content: bytes | None = None,
    hop: int,
    revises: str | None,
    retracts: bool,
    fence: int = 1,
    revision: int = 2,
) -> TurnRequest:
    return TurnRequest(
        message_id=message_id,
        sender=sender,
        recipient=recipient,
        text=text,
        artifact=artifact,
        artifact_content=artifact_content,
        hop=hop,
        revises=revises,
        retracts=retracts,
        fence=fence,
        revision=revision,
    )


def _check_review(review: Any, previous_author: str, label: str) -> None:
    if not isinstance(review, str):
        raise OracleError(f"{label}: review is not a string")
    prefix = f"@{previous_author}:"
    if not review.startswith(prefix):
        raise OracleError(f"{label}: review does not start with {prefix!r}: {review!r}")
    if len(review[len(prefix) :].strip()) < 3:
        raise OracleError(f"{label}: review suffix too short: {review!r}")
    if len(review) > MAX_REVIEW_CHARS:
        raise OracleError(f"{label}: review too long")


def verify_messages(
    messages: list[dict[str, Any]], cas: Any, projects: tuple[str, ...]
) -> dict[str, Any]:
    """Verify every causal dialogue chain, artifact ledger, and CAS access."""
    by_id = {m["id"]: m for m in messages}
    if len(by_id) != len(messages):
        raise OracleError("duplicate message ids in dialogue messages")
    report: dict[str, Any] = {"projects": {}, "duplicate_ids": 0}
    for project in projects:
        current = f"task-{project}"
        prev_digest: str | None = None
        turns_seen: list[int] = []
        for turn in range(TURNS_PER_PROJECT):
            candidates = [
                m
                for m in messages
                if m.get("revises") == current
                and m.get("sender") == turn_author(turn)
                and m.get("recipient") == turn_recipient(turn)
            ]
            if len(candidates) != 1:
                raise OracleError(
                    f"{project} turn {turn}: expected 1 causal successor of "
                    f"{current!r}, got {len(candidates)}"
                )
            msg = candidates[0]
            label = f"{project} turn {turn}"
            if msg.get("hop") != turn + 1:
                raise OracleError(f"{label}: hop {msg.get('hop')} != {turn + 1}")
            if msg.get("retracts"):
                raise OracleError(f"{label}: unexpected retraction")
            if msg.get("artifact") is None:
                raise OracleError(f"{label}: missing artifact handoff")
            ref = ArtifactRef.from_dict(msg["artifact"])
            try:
                content = cas.resolve(ref, msg["recipient"])
            except ArtifactError as exc:
                raise OracleError(f"{label}: artifact resolve failed: {exc}") from exc
            if compute_digest(content) != ref.digest:
                raise OracleError(f"{label}: digest mismatch")
            art = json.loads(content.decode("utf-8"))
            if not isinstance(art, dict) or set(art.keys()) != _ARTIFACT_KEYS:
                raise OracleError(f"{label}: artifact keys mismatch")
            expected_meta = {
                "project": project,
                "turn": turn,
                "round": round_of(turn),
                "author": turn_author(turn),
                "value": expected_value(project, turn),
                "prev_digest": prev_digest,
                "final": turn == TURNS_PER_PROJECT - 1,
            }
            for key, expected in expected_meta.items():
                if art.get(key) != expected:
                    raise OracleError(
                        f"{label}: artifact {key}={art.get(key)!r} != {expected!r}"
                    )
            history = art.get("history")
            if not isinstance(history, list) or len(history) != turn + 1:
                raise OracleError(f"{label}: history length is not {turn + 1}")
            for idx, entry in enumerate(history):
                if not isinstance(entry, dict) or set(entry.keys()) != _ENTRY_KEYS:
                    raise OracleError(f"{label}: history entry {idx} keys mismatch")
                expected_entry = {
                    "turn": idx,
                    "author": turn_author(idx),
                    "value": expected_value(project, idx),
                }
                for key, expected in expected_entry.items():
                    if entry.get(key) != expected:
                        raise OracleError(
                            f"{label}: history[{idx}].{key}={entry.get(key)!r} != {expected!r}"
                        )
                previous_author = "user" if idx == 0 else turn_author(idx - 1)
                _check_review(entry.get("review"), previous_author, f"{label} history[{idx}]")
            if msg.get("text") != history[-1]["review"]:
                raise OracleError(f"{label}: message text != last history review")
            try:
                cas.resolve(ref, "mallory")
                raise OracleError(f"{label}: unauthorized reader resolved artifact")
            except ArtifactError:
                pass
            turns_seen.append(turn)
            prev_digest = ref.digest
            current = msg["id"]
        report["projects"][project] = {
            "turns": turns_seen,
            "final_value": expected_value(project, TURNS_PER_PROJECT - 1),
            "final_message_id": current,
            "final_recipient": turn_recipient(TURNS_PER_PROJECT - 1),
        }
    return report
