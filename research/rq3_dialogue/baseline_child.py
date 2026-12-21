"""Fair baseline child: MinimalQueueA + explicit dialogue application protocol.

The queue provides enqueue/claim/lease/fence/ACK/release only. This file
implements envelope validation, causal reply links, CAS artifact publication,
deterministic reply ids, and an outbox written before ACK for SIGKILL recovery.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.runtime import SafePoint, TurnResult

from research.minqueue_baseline.baseline_queue import MinimalQueueA
from research.rq3_dialogue.adapters import (
    BudgetedMeasuringAdapter,
    make_base_adapter,
)
from research.rq3_dialogue.child_common import (
    mark_initialized,
    sleep_for_sigkill,
    write_marker,
    write_status,
)
from research.rq3_dialogue.workload import (
    AGENTS,
    TURNS_PER_PROJECT,
    initial_envelope_dict,
    make_turn_request,
)

_ENVELOPE_KEYS = frozenset(
    {"schema_version", "text", "artifact", "hop", "revises", "retracts"}
)
_PAYLOAD_KEYS = frozenset({"envelope", "project", "turn", "sender"})


def validate_envelope_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value.keys()) != _ENVELOPE_KEYS:
        raise ValueError("baseline envelope has unexpected keys")
    if value["schema_version"] != 1:
        raise ValueError("unsupported baseline envelope schema_version")
    if not isinstance(value["text"], str) or not value["text"]:
        raise ValueError("baseline envelope text must be non-empty str")
    if value["artifact"] is not None:
        ArtifactRef.from_dict(value["artifact"])
    if not isinstance(value["hop"], int) or isinstance(value["hop"], bool) or value["hop"] < 0:
        raise ValueError("baseline envelope hop must be non-negative int")
    if value["revises"] is not None and (
        not isinstance(value["revises"], str) or not value["revises"]
    ):
        raise ValueError("baseline envelope revises must be non-empty str or None")
    if not isinstance(value["retracts"], bool):
        raise ValueError("baseline envelope retracts must be bool")
    if value["retracts"] and value["revises"] is None:
        raise ValueError("baseline retraction requires revises")
    return value


def _connect_outbox(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_outbox ("
        "task_id TEXT PRIMARY KEY, result TEXT NOT NULL, dispatched INTEGER NOT NULL DEFAULT 0)"
    )
    return conn


def run_baseline_child(args: Any) -> None:
    workdir = args.workdir
    projects = tuple(p.strip() for p in args.projects.split(",") if p.strip())
    queues = {agent: MinimalQueueA(str(workdir / f"queue-{agent}.db")) for agent in AGENTS}
    cas = LocalCas(workdir / "cas", db_path=workdir / "cas.db")
    outbox = _connect_outbox(workdir / "outbox.db")
    calls_path = workdir / "calls.jsonl"
    wrappers = {
        agent: BudgetedMeasuringAdapter(
            make_base_adapter(
                adapter_kind=args.adapter,
                fake_mode=args.fake_mode,
                model=args.model,
                host=args.host,
                connect_to=args.connect_to,
                request_timeout=args.request_timeout,
                max_call_tokens=args.max_call_tokens,
                temperature=args.temperature,
                safe_point_verified=args.safe_point_verified,
            ),
            role=agent,
            calls_path=calls_path,
            max_calls=args.max_calls,
            max_tokens=args.max_tokens,
        )
        for agent in AGENTS
    }
    target = len(projects) * TURNS_PER_PROJECT

    def put_outbox(task_id: str, result_obj: dict[str, Any]) -> None:
        result_json = json.dumps(result_obj, sort_keys=True, separators=(",", ":"))
        outbox.execute(
            "INSERT OR REPLACE INTO app_outbox (task_id, result, dispatched) VALUES (?, ?, 0)",
            (task_id, result_json),
        )

    def dispatch_outbox(task_id: str, result_json: str) -> None:
        result = json.loads(result_json)
        project = str(result["project"])
        turn = int(result["turn"])
        recipient = str(result["recipient"])
        message_id = str(result["message_id"])
        if recipient != "user":
            queue = queues[recipient]
            if queue.get(message_id) is None:
                payload = json.dumps(
                    {
                        "envelope": result["envelope"],
                        "project": project,
                        "turn": turn + 1,
                        "sender": result["sender"],
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                queue.enqueue(message_id, payload, idempotency_key=message_id)
        outbox.execute(
            "UPDATE app_outbox SET dispatched = 1 WHERE task_id = ?", (task_id,)
        )

    def resume_pending() -> bool:
        rows = outbox.execute(
            "SELECT task_id, result FROM app_outbox WHERE dispatched = 0 ORDER BY rowid"
        ).fetchall()
        for row in rows:
            dispatch_outbox(row["task_id"], row["result"])
        return bool(rows)

    try:
        initialized = workdir / "initialized.json"
        if not initialized.exists():
            for project in projects:
                payload = json.dumps(
                    {
                        "envelope": initial_envelope_dict(project),
                        "project": project,
                        "turn": 0,
                        "sender": "user",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                )
                queues["alice"].enqueue(
                    f"task-{project}", payload, idempotency_key=f"task-{project}"
                )
            mark_initialized(initialized, projects)
        rounds = 0
        while rounds < 10_000:
            rows = outbox.execute(
                "SELECT COUNT(*) AS n, "
                "SUM(CASE WHEN dispatched=0 THEN 1 ELSE 0 END) AS pending "
                "FROM app_outbox"
            ).fetchone()
            if int(rows["n"]) >= target and int(rows["pending"] or 0) == 0:
                break
            progress = resume_pending()
            for agent in AGENTS:
                claim = queues[agent].claim(owner=agent, lease_ms=args.lease_ms)
                if claim is None:
                    continue
                payload = json.loads(claim.payload)
                if set(payload.keys()) != _PAYLOAD_KEYS:
                    raise ValueError("baseline payload has unexpected keys")
                project = str(payload["project"])
                turn = int(payload["turn"])
                envelope = validate_envelope_dict(payload["envelope"])
                artifact_ref = (
                    ArtifactRef.from_dict(envelope["artifact"])
                    if envelope["artifact"] is not None
                    else None
                )
                artifact_content = (
                    cas.resolve(artifact_ref, agent) if artifact_ref is not None else None
                )
                request = make_turn_request(
                    message_id=claim.task_id,
                    sender=str(payload["sender"]),
                    recipient=agent,
                    text=str(envelope["text"]),
                    artifact=artifact_ref,
                    artifact_content=artifact_content,
                    hop=int(envelope["hop"]),
                    revises=envelope["revises"],
                    retracts=bool(envelope["retracts"]),
                    fence=claim.fence,
                    revision=claim.fence,
                )
                turn_result = wrappers[agent].invoke(request, SafePoint.IDLE)
                if not isinstance(turn_result, TurnResult):
                    raise ValueError("adapter did not return TurnResult")
                reply_ref = None
                if turn_result.artifact is not None:
                    readers = sorted(
                        {
                            reader
                            for reader in (turn_result.reply_to, request.sender)
                            if reader and reader != agent
                        }
                    )
                    reply_ref = cas.publish(
                        turn_result.artifact.content,
                        media_type=turn_result.artifact.media_type,
                        producer=agent,
                        task=claim.task_id,
                        base_revision=str(claim.fence),
                        readers=readers,
                    )
                reply_env = {
                    "schema_version": 1,
                    "text": turn_result.text,
                    "artifact": reply_ref.to_dict() if reply_ref is not None else None,
                    "hop": int(envelope["hop"]) + 1,
                    "revises": (
                        turn_result.revises
                        if turn_result.revises is not None
                        else claim.task_id
                    ),
                    "retracts": turn_result.retracts,
                }
                validate_envelope_dict(reply_env)
                message_id = f"{project}-s{turn}"
                result_obj = {
                    "message_id": message_id,
                    "project": project,
                    "turn": turn,
                    "sender": agent,
                    "recipient": turn_result.reply_to,
                    "envelope": reply_env,
                }
                result_json = json.dumps(
                    result_obj, sort_keys=True, separators=(",", ":")
                )
                put_outbox(claim.task_id, result_obj)
                queues[agent].ack(claim, result_json)
                if agent == "bob" and turn == 1:
                    if write_marker(
                        workdir,
                        project=project,
                        agent=agent,
                        message_id=claim.task_id,
                        turn=turn,
                    ):
                        sleep_for_sigkill()
                dispatch_outbox(claim.task_id, result_json)
                progress = True
            rounds += 1
            if not progress:
                raise RuntimeError("baseline stalled with no pending tasks")
        else:
            raise RuntimeError("baseline dialogue round limit exceeded")
        write_status(workdir, {"ok": True, "rows": target})
    finally:
        for queue in queues.values():
            try:
                queue.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            cas.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            outbox.close()
        except Exception:  # noqa: BLE001
            pass
