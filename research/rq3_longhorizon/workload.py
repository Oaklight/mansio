"""Shared deterministic workload, prompts, response mapping, and oracle.

Workload: 3 overlapping agents (alice, bob, carol), 2 projects (P1, P2),
6 causal turns per project (12 agent turns per trial). Each turn hands off a
verified artifact through the protocol; every reply revises its predecessor
message id; every artifact records the prior artifact digest.
"""

from __future__ import annotations

import json
import re
from typing import Any

from mansio_v1.artifacts import ArtifactError, ArtifactRef, compute_digest
from mansio_v1.runtime import ArtifactPayload, TurnRequest, TurnResult

AGENTS = ("alice", "bob", "carol")
PROJECTS = {
    "P1": {"expr": "6*7", "base": 42},
    "P2": {"expr": "8*9", "base": 72},
}
STEPS = 6
PRODUCER_BY_STEP = {0: "alice", 1: "bob", 2: "carol", 3: "alice", 4: "bob", 5: "carol"}
NEXT_RECIPIENT_BY_STEP = {0: "bob", 1: "carol", 2: "alice", 3: "bob", 4: "carol", 5: "user"}
# Operation applied to previous value to produce step k (k >= 1).
OPS = {1: ("+", 1), 2: ("*", 2), 3: ("-", 3), 4: ("+", 5), 5: ("+", 7)}
_INITIAL_RE = re.compile(r"^stage=0 project=(P\d+) expr=(\S+)$")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def initial_text(project: str) -> str:
    return f"stage=0 project={project} expr={PROJECTS[project]['expr']}"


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


def expected_value(project: str, step: int) -> int:
    value = PROJECTS[project]["base"]
    for k in range(1, step + 1):
        op, operand = OPS[k]
        if op == "+":
            value += operand
        elif op == "-":
            value -= operand
        else:
            value *= operand
    return value


def expected_artifact_dict(project: str, step: int, prev_digest: str | None) -> dict[str, Any]:
    return {
        "step": step,
        "project": project,
        "producer": PRODUCER_BY_STEP[step],
        "value": expected_value(project, step),
        "prev_digest": prev_digest,
        "final": step == STEPS - 1,
    }


def parse_int(content: str) -> int:
    text = content.strip()
    try:
        return int(text)
    except ValueError as exc:
        raise ValueError(f"model output is not an integer: {text!r}") from exc


def _parse_stage0_request(request: TurnRequest) -> tuple[str, int, str]:
    match = _INITIAL_RE.match(request.text.strip())
    if not match:
        raise ValueError(f"unexpected initial task text: {request.text!r}")
    project = match.group(1)
    if project not in PROJECTS:
        raise ValueError(f"unknown project {project!r}")
    return project, 0, request.message_id


def prompt_builder(request: TurnRequest) -> str:
    if request.artifact_content is None:
        project, _, _ = _parse_stage0_request(request)
        expr = PROJECTS[project]["expr"]
        return f"Compute {expr}. Reply with only the integer result."
    data = json.loads(request.artifact_content.decode("utf-8"))
    step = int(data["step"]) + 1
    if step not in OPS:
        raise ValueError(f"unexpected artifact step {data['step']} for request")
    op, operand = OPS[step]
    return (
        f"The current artifact value is {data['value']}. "
        f"Compute {data['value']} {op} {operand}. "
        "Reply with only the integer result."
    )


def response_builder(request: TurnRequest, content: str) -> TurnResult:
    value = parse_int(content)
    if request.artifact_content is None:
        project, step, _ = _parse_stage0_request(request)
        prev_digest = None
    else:
        prev = json.loads(request.artifact_content.decode("utf-8"))
        project = str(prev["project"])
        step = int(prev["step"]) + 1
        if step >= STEPS:
            raise ValueError(f"unexpected stage {step} for project {project}")
        prev_digest = request.artifact.digest if request.artifact is not None else None
    artifact_obj = {
        "step": step,
        "project": project,
        "producer": PRODUCER_BY_STEP[step],
        "value": value,
        "prev_digest": prev_digest,
        "final": step == STEPS - 1,
    }
    payload = ArtifactPayload(
        canonical_json(artifact_obj).encode("utf-8"), "application/json"
    )
    recipient = NEXT_RECIPIENT_BY_STEP[step]
    return TurnResult(text=str(value), artifact=payload, reply_to=recipient)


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


class OracleError(AssertionError):
    pass


def verify_normalized_messages(
    messages: list[dict[str, Any]], cas: Any, projects: tuple[str, ...] = tuple(PROJECTS)
) -> dict[str, Any]:
    """Verify both project chains from protocol-independent message records.

    Each record has: id, sender, recipient, text, artifact (dict|None),
    hop, revises, retracts. Artifact content is resolved through the shared
    LocalCas as the intended recipient and checked for integrity/access.
    """
    by_id = {m["id"]: m for m in messages}
    if len(by_id) != len(messages):
        raise OracleError("duplicate message ids in produced messages")
    report: dict[str, Any] = {"projects": {}, "duplicate_ids": 0}
    for project in projects:
        current = f"task-{project}"
        prev_digest: str | None = None
        steps_seen: list[int] = []
        for step in range(STEPS):
            if step == 0:
                prev_id = current
            candidates = [
                m
                for m in messages
                if m.get("revises") == prev_id and m.get("recipient") == NEXT_RECIPIENT_BY_STEP[step]
                and m.get("sender") == PRODUCER_BY_STEP[step]
            ]
            if len(candidates) != 1:
                raise OracleError(
                    f"{project} step {step}: expected 1 causal successor of {prev_id!r}, "
                    f"got {len(candidates)}"
                )
            msg = candidates[0]
            if msg.get("hop") != step + 1:
                raise OracleError(f"{project} step {step}: hop {msg.get('hop')} != {step + 1}")
            if msg.get("retracts"):
                raise OracleError(f"{project} step {step}: unexpected retraction")
            if msg.get("artifact") is None:
                raise OracleError(f"{project} step {step}: missing artifact handoff")
            ref = ArtifactRef.from_dict(msg["artifact"])
            try:
                content = cas.resolve(ref, msg["recipient"])
            except ArtifactError as exc:
                raise OracleError(f"{project} step {step}: artifact resolve failed: {exc}") from exc
            if compute_digest(content) != ref.digest:
                raise OracleError(f"{project} step {step}: digest mismatch")
            art = json.loads(content.decode("utf-8"))
            expected = expected_artifact_dict(project, step, prev_digest)
            if art != expected:
                raise OracleError(f"{project} step {step}: artifact {art} != expected {expected}")
            if msg.get("text") != str(expected["value"]):
                raise OracleError(
                    f"{project} step {step}: text {msg.get('text')!r} != {expected['value']}"
                )
            # Unauthorized reader must be rejected.
            try:
                cas.resolve(ref, "mallory")
                raise OracleError(f"{project} step {step}: unauthorized reader resolved artifact")
            except ArtifactError:
                pass
            steps_seen.append(step)
            prev_digest = ref.digest
            current = msg["id"]
            prev_id = msg["id"]
        report["projects"][project] = {
            "steps": steps_seen,
            "final_value": expected_value(project, STEPS - 1),
            "final_message_id": current,
            "final_recipient": NEXT_RECIPIENT_BY_STEP[STEPS - 1],
        }
    return report
