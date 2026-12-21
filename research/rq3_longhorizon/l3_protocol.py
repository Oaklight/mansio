"""L3 protocol runner: real AgentWorker + Envelope + LocalCas + effect journal."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Mailbox
from mansio_v1.worker import AgentWorker

from research.rq3_longhorizon.common import MeasuringAdapter, SimulatedCrash, TrialOutcome
from research.rq3_longhorizon.workload import (
    AGENTS,
    STEPS,
    initial_envelope_body,
    verify_normalized_messages,
)


class CrashAfterAckWorker(AgentWorker):
    """AgentWorker test-seam subclass that crashes once per marked project."""

    def __init__(self, *args: Any, crash_state: dict[str, Any], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._crash_state = crash_state

    def _on_stage(self, stage: str, **info: Any) -> None:
        if stage != "after_ack" or self.agent_id != "bob":
            return
        claim = info.get("claim")
        if claim is None:
            return
        env = Envelope.from_body(claim.body)
        if env.revises is None or not env.revises.startswith("task-"):
            return
        project = env.revises.removeprefix("task-")
        crashed = self._crash_state["projects"]
        if project in crashed:
            return
        crashed.add(project)
        self._crash_state["events"] += 1
        self._crash_state["message_ids"].append(claim.message_id)
        raise SimulatedCrash(f"after_ack:{project}:{claim.message_id}")


def normalized_messages(box: Mailbox) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for msg in box.list_messages():
        if msg.sender not in AGENTS:
            continue
        env = Envelope.from_body(msg.body)
        records.append(
            {
                "id": msg.id,
                "sender": msg.sender,
                "recipient": msg.recipient,
                "text": env.text,
                "artifact": env.artifact.to_dict() if env.artifact is not None else None,
                "hop": env.hop,
                "revises": env.revises,
                "retracts": env.retracts,
                "status": msg.status,
            }
        )
    return records


def run_l3_trial(
    *,
    base_adapter: Any,
    seed: int,
    projects: tuple[str, ...],
    workdir: Path,
    lease_ms: int,
) -> TrialOutcome:
    outcome = TrialOutcome(protocol="mansio_l3", seed=seed, projects=projects)
    workdir.mkdir(parents=True, exist_ok=True)
    db = workdir / "mansio.db"
    cas = LocalCas(workdir / "cas", db_path=db)
    box = Mailbox(db)
    calls: list[dict[str, Any]] = []
    wrappers = {
        agent: MeasuringAdapter(base_adapter, role=agent, calls=calls) for agent in AGENTS
    }
    crash_state: dict[str, Any] = {"projects": set(), "events": 0, "message_ids": []}
    workers: dict[str, AgentWorker] = {}

    def make_worker(agent: str) -> AgentWorker:
        return CrashAfterAckWorker(
            agent,
            box,
            wrappers[agent],
            db_path=db,
            cas=cas,
            lease_ms=lease_ms,
            max_hop=STEPS + 2,
            crash_state=crash_state,
        )

    try:
        for agent in AGENTS:
            workers[agent] = make_worker(agent)
        for project in projects:
            box.enqueue(
                "alice",
                initial_envelope_body(project),
                sender="user",
                message_id=f"task-{project}",
            )
        started = time.perf_counter()
        target = STEPS * len(projects)
        rounds = 0
        while rounds < 300:
            # Every model turn corresponds to one acked task message
            # (initial user tasks + agent-triggered stage messages).
            acked_tasks = box.list_messages(status="acked")
            if len(acked_tasks) >= target:
                break
            progress = False
            for agent in AGENTS:
                worker = workers.get(agent)
                if worker is None:
                    continue
                try:
                    result = worker.poll_once()
                    if result.status == "acked":
                        progress = True
                    elif result.status not in ("idle", "budget_exhausted"):
                        outcome.errors.append(f"{agent}:{result.status}:{result.detail}")
                except SimulatedCrash:
                    progress = True
                    worker.close()
                    workers[agent] = make_worker(agent)
                    resumed = workers[agent].poll_once()
                    if resumed.status not in ("idle", "acked"):
                        outcome.errors.append(f"{agent}:resume:{resumed.status}:{resumed.detail}")
            rounds += 1
            if not progress:
                time.sleep(0.01)
        outcome.wall_ms = round((time.perf_counter() - started) * 1000.0, 3)
        outcome.crash_events = int(crash_state["events"])
        produced = normalized_messages(box)
        if len(produced) != target:
            outcome.errors.append(f"expected {target} produced messages, got {len(produced)}")
        for rec in produced:
            if rec["recipient"] == "user":
                if rec["status"] != "pending":
                    outcome.errors.append(f"final user message {rec['id']} status={rec['status']}")
            elif rec["status"] != "acked":
                outcome.errors.append(f"produced message {rec['id']} status={rec['status']}")
        if outcome.crash_events != len(projects):
            outcome.errors.append(
                f"expected {len(projects)} crash events, got {outcome.crash_events}"
            )
        outcome.oracle = verify_normalized_messages(produced, cas, projects)
        outcome.final_values = {
            p: int(info["final_value"]) for p, info in outcome.oracle["projects"].items()
        }
        # Verify final user-facing messages exist and are pending for the external user.
        for project in projects:
            final_id = outcome.oracle["projects"][project]["final_message_id"]
            final_msg = box.get(final_id)
            if final_msg is None or final_msg.recipient != "user" or final_msg.status != "pending":
                outcome.errors.append(f"{project}: final user message missing or unexpected state: {final_id}")
        outcome.ok = not outcome.errors
    except Exception as exc:  # noqa: BLE001
        outcome.errors.append(f"{type(exc).__name__}: {exc}")
        outcome.ok = False
    finally:
        for worker in workers.values():
            try:
                worker.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            cas.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            box.close()
        except Exception:  # noqa: BLE001
            pass
    outcome.calls = calls
    outcome.model_calls = len(calls)
    if outcome.model_calls != STEPS * len(projects):
        outcome.errors.append(
            f"expected {STEPS * len(projects)} model calls, got {outcome.model_calls}"
        )
        outcome.ok = False
    return outcome
