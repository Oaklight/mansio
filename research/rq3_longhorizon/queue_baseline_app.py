"""Fair baseline: minimal reliable queue (MinimalQueueA) + explicit app protocol.

The queue provides only enqueue/claim/lease/fence/ack/release over SQLite WAL.
This file explicitly implements the application-level protocol that full L3
gets from AgentWorker/Envelope/LocalCas/effect journal: typed envelope fields,
causal revises links, artifact publication/resolution, deterministic message
ids, and an outbox for crash-after-ACK reply recovery.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import ArtifactRef, LocalCas
from mansio_v1.runtime import SafePoint, TurnResult

from research.minqueue_baseline.baseline_queue import MinimalQueueA
from research.rq3_longhorizon.common import MeasuringAdapter, SimulatedCrash, TrialOutcome
from research.rq3_longhorizon.workload import (
    AGENTS,
    STEPS,
    initial_envelope_dict,
    make_turn_request,
    verify_normalized_messages,
)

_ENVELOPE_KEYS = frozenset(
    {"schema_version", "text", "artifact", "hop", "revises", "retracts"}
)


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
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    conn.execute(
        "CREATE TABLE IF NOT EXISTS app_outbox ("
        "task_id TEXT PRIMARY KEY, result TEXT NOT NULL, dispatched INTEGER NOT NULL DEFAULT 0)"
    )
    return conn


def run_baseline_trial(
    *,
    base_adapter: Any,
    seed: int,
    projects: tuple[str, ...],
    workdir: Path,
    lease_ms: int,
) -> TrialOutcome:
    outcome = TrialOutcome(protocol="queue_plus_app_protocol", seed=seed, projects=projects)
    workdir.mkdir(parents=True, exist_ok=True)
    queues = {agent: MinimalQueueA(str(workdir / f"queue-{agent}.db")) for agent in AGENTS}
    cas = LocalCas(workdir / "cas", db_path=workdir / "cas.db")
    outbox = _connect_outbox(workdir / "outbox.db")
    calls: list[dict[str, Any]] = []
    wrappers = {
        agent: MeasuringAdapter(base_adapter, role=agent, calls=calls) for agent in AGENTS
    }
    crashed_projects: set[str] = set()
    crashed_messages: list[str] = []
    crash_events = 0
    target = STEPS * len(projects)
    dispatch_cache: dict[str, Any] = {}

    def put_outbox(task_id: str, result_obj: dict[str, Any]) -> None:
        result_json = json.dumps(result_obj, sort_keys=True, separators=(",", ":"))
        outbox.execute(
            "INSERT OR REPLACE INTO app_outbox (task_id, result, dispatched) VALUES (?, ?, 0)",
            (task_id, result_json),
        )

    def dispatch_outbox(task_id: str, result_json: str) -> None:
        result = json.loads(result_json)
        project = str(result["project"])
        step = int(result["step"])
        recipient = str(result["recipient"])
        message_id = str(result["message_id"])
        dispatch_cache[task_id] = result
        if recipient != "user":
            queue = queues[recipient]
            if queue.get(message_id) is None:
                payload = json.dumps(
                    {
                        "envelope": result["envelope"],
                        "project": project,
                        "stage": step + 1,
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
        for project in projects:
            payload = json.dumps(
                {
                    "envelope": initial_envelope_dict(project),
                    "project": project,
                    "stage": 0,
                    "sender": "user",
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            queues["alice"].enqueue(f"task-{project}", payload, idempotency_key=f"task-{project}")
        started = time.perf_counter()
        rounds = 0
        while rounds < 300:
            rows = outbox.execute(
                "SELECT COUNT(*) AS n, SUM(CASE WHEN dispatched=0 THEN 1 ELSE 0 END) AS pending "
                "FROM app_outbox"
            ).fetchone()
            if int(rows["n"]) >= target and int(rows["pending"] or 0) == 0:
                break
            progress = resume_pending()
            crash_this_round = False
            for agent in AGENTS:
                if crash_this_round:
                    break
                claim = queues[agent].claim(owner=agent, lease_ms=lease_ms)
                if claim is None:
                    continue
                try:
                    payload = json.loads(claim.payload)
                    if set(payload.keys()) != {"envelope", "project", "stage", "sender"}:
                        raise ValueError("baseline payload has unexpected keys")
                    project = str(payload["project"])
                    stage = int(payload["stage"])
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
                    turn = wrappers[agent].invoke(request, SafePoint.IDLE)
                    if not isinstance(turn, TurnResult):
                        raise ValueError("adapter did not return TurnResult")
                    reply_ref = None
                    if turn.artifact is not None:
                        readers = sorted(
                            {
                                reader
                                for reader in (turn.reply_to, request.sender)
                                if reader and reader != agent
                            }
                        )
                        reply_ref = cas.publish(
                            turn.artifact.content,
                            media_type=turn.artifact.media_type,
                            producer=agent,
                            task=claim.task_id,
                            base_revision=str(claim.fence),
                            readers=readers,
                        )
                    reply_env = {
                        "schema_version": 1,
                        "text": turn.text,
                        "artifact": reply_ref.to_dict() if reply_ref is not None else None,
                        "hop": int(envelope["hop"]) + 1,
                        "revises": turn.revises if turn.revises is not None else claim.task_id,
                        "retracts": turn.retracts,
                    }
                    validate_envelope_dict(reply_env)
                    message_id = f"{project}-s{stage}"
                    result_obj = {
                        "message_id": message_id,
                        "project": project,
                        "step": stage,
                        "sender": agent,
                        "recipient": turn.reply_to,
                        "envelope": reply_env,
                    }
                    put_outbox(claim.task_id, result_obj)
                    queues[agent].ack(claim, json.dumps(result_obj, sort_keys=True, separators=(",", ":")))
                    if stage == 1 and project not in crashed_projects:
                        crashed_projects.add(project)
                        crashed_messages.append(claim.task_id)
                        crash_events += 1
                        raise SimulatedCrash(f"baseline_after_ack:{claim.task_id}")
                    dispatch_outbox(claim.task_id, json.dumps(result_obj, sort_keys=True, separators=(",", ":")))
                    progress = True
                except SimulatedCrash:
                    crash_this_round = True
                    progress = True
                    break
            rounds += 1
            if not progress:
                time.sleep(0.01)
        outcome.wall_ms = round((time.perf_counter() - started) * 1000.0, 3)
        outcome.crash_events = crash_events
        rows = outbox.execute(
            "SELECT task_id, result, dispatched FROM app_outbox ORDER BY rowid"
        ).fetchall()
        if len(rows) != target:
            outcome.errors.append(f"expected {target} outbox rows, got {len(rows)}")
        if any(int(row["dispatched"]) != 1 for row in rows):
            outcome.errors.append("undispatched outbox rows remain")
        if crash_events != len(projects):
            outcome.errors.append(f"expected {len(projects)} crash events, got {crash_events}")
        records: list[dict[str, Any]] = []
        finals = 0
        for row in rows:
            result = json.loads(row["result"])
            env = result["envelope"]
            if result["recipient"] == "user":
                finals += 1
            records.append(
                {
                    "id": result["message_id"],
                    "sender": result["sender"],
                    "recipient": result["recipient"],
                    "text": env["text"],
                    "artifact": env["artifact"],
                    "hop": env["hop"],
                    "revises": env["revises"],
                    "retracts": env["retracts"],
                }
            )
        if finals != len(projects):
            outcome.errors.append(f"expected {len(projects)} final messages, got {finals}")
        outcome.oracle = verify_normalized_messages(records, cas, projects)
        outcome.final_values = {
            p: int(info["final_value"]) for p, info in outcome.oracle["projects"].items()
        }
        outcome.ok = not outcome.errors
    except Exception as exc:  # noqa: BLE001
        outcome.errors.append(f"{type(exc).__name__}: {exc}")
        outcome.ok = False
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
    outcome.calls = calls
    outcome.model_calls = len(calls)
    if outcome.model_calls != target:
        outcome.errors.append(f"expected {target} model calls, got {outcome.model_calls}")
        outcome.ok = False
    return outcome
