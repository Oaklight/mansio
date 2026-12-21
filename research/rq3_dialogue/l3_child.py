"""L3 child process: AgentWorker + effect journal + LocalCas dialogue loop."""

from __future__ import annotations

import time
from typing import Any

from mansio_v1.artifacts import LocalCas
from mansio_v1.envelope import Envelope
from mansio_v1.mailbox import Mailbox
from mansio_v1.runtime import WakeBudget
from mansio_v1.worker import AgentWorker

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
    initial_envelope_body,
)


class DialogueCrashWorker(AgentWorker):
    """Real process crash seam: signal parent after ACK and block for SIGKILL."""

    def __init__(self, *args: Any, marker_dir: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._marker_dir = marker_dir

    def _on_stage(self, stage: str, **info: Any) -> None:
        if stage != "after_ack" or self.agent_id != "bob":
            return
        claim = info.get("claim")
        if claim is None:
            return
        env = Envelope.from_body(claim.body)
        if env.artifact is None:
            return
        task = env.artifact.task
        if not task.startswith("task-"):
            return
        project = task.removeprefix("task-")
        if write_marker(
            self._marker_dir,
            project=project,
            agent=self.agent_id,
            message_id=claim.message_id,
            turn=1,
        ):
            sleep_for_sigkill()


def run_l3_child(args: Any) -> None:
    workdir = args.workdir
    projects = tuple(p.strip() for p in args.projects.split(",") if p.strip())
    db = workdir / "mansio.db"
    cas = LocalCas(workdir / "cas", db_path=db)
    box = Mailbox(db)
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
    workers: dict[str, AgentWorker] = {}
    try:
        for agent in AGENTS:
            workers[agent] = DialogueCrashWorker(
                agent,
                box,
                wrappers[agent],
                db_path=db,
                cas=cas,
                lease_ms=args.lease_ms,
                max_hop=args.max_hop,
                budget=WakeBudget(
                    max_turns=args.worker_max_turns,
                    window_ms=600_000,
                    cooldown_ms=60_000,
                ),
                marker_dir=workdir,
            )
        initialized = workdir / "initialized.json"
        if not initialized.exists():
            for project in projects:
                box.enqueue(
                    "alice",
                    initial_envelope_body(project),
                    sender="user",
                    message_id=f"task-{project}",
                )
            mark_initialized(initialized, projects)
        target = len(projects) * TURNS_PER_PROJECT
        rounds = 0
        while rounds < 10_000:
            if len(box.list_messages(status="acked")) >= target:
                break
            progress = False
            for agent in AGENTS:
                result = workers[agent].poll_once()
                if result.status == "acked":
                    progress = True
                elif result.status in ("idle", "deferred_safe_point"):
                    pass
                else:
                    raise RuntimeError(
                        f"{agent}: {result.status}: {result.detail}"
                    )
            rounds += 1
            if not progress:
                time.sleep(0.01)
        else:
            raise RuntimeError("L3 dialogue round limit exceeded")
        write_status(workdir, {"ok": True, "acked": target})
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
