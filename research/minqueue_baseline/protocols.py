"""Adapters that run the identical DAG workload over A, B, and Mansio Mailbox.

A and Mansio use application-level successor release after ack (standard
dispatcher pattern, since neither has a dependency column); B enforces
dependencies inside its claim transaction. Every protocol sees the same tasks,
payloads, work duration, lease duration, polling interval, and fault points.
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mansio_v1.mailbox import IdConflict, InvalidTransition, Mailbox, RevisionConflict, StaleFence  # noqa: E402
from research.minqueue_baseline.baseline_queue import (  # noqa: E402
    IdempotencyConflict,
    MinimalQueueA,
    MinimalQueueB,
    StaleClaim,
)
from research.minqueue_baseline.workload import Task  # noqa: E402


@dataclass
class ClaimHandle:
    task_id: str
    owner: str
    fence: int
    raw: object
    project: str


class ProtocolError(Exception):
    pass


def _project_recipient(project: str) -> str:
    return f"proj:{project}"


def list_protocols() -> tuple[str, ...]:
    return ("A_min_queue", "B_min_dep_project_queue", "mansio_mailbox")


def setup_database(db_path: str, protocol: str, tasks: Sequence[Task]) -> None:
    """Create schema and enqueue initial tasks.

    A/Mansio enqueue only root tasks; successors are enqueued idempotently by
    the completing worker once all dependencies are acked. B enqueues every
    task immediately with its dependency list.
    """
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        p = Path(db_path + suffix)
        if p.exists():
            p.unlink()
    if protocol == "A_min_queue":
        q = MinimalQueueA(db_path)
        try:
            for t in tasks:
                if not t.deps:
                    q.enqueue(t.id, t.payload, idempotency_key=t.id)
        finally:
            q.close()
    elif protocol == "B_min_dep_project_queue":
        q = MinimalQueueB(db_path)
        try:
            for t in tasks:
                q.enqueue(t.id, t.project, t.payload, idempotency_key=t.id, deps=t.deps)
        finally:
            q.close()
    elif protocol == "mansio_mailbox":
        m = Mailbox(db_path)
        try:
            for t in tasks:
                if not t.deps:
                    m.enqueue(_project_recipient(t.project), t.payload, sender="dispatcher", message_id=t.id)
        finally:
            m.close()
    else:
        raise ProtocolError(f"unknown protocol {protocol!r}")


class WorkerHandle:
    def __init__(
        self,
        protocol: str,
        db_path: str,
        worker_id: str,
        allowed_projects: Sequence[str],
        lease_ms: int,
        tasks: Sequence[Task],
    ) -> None:
        self.protocol = protocol
        self.worker_id = worker_id
        self.owner = worker_id
        self.allowed_projects = list(allowed_projects)
        self.lease_ms = lease_ms
        self.tasks = {t.id: t for t in tasks}
        self.dependents: dict[str, list[str]] = {}
        for t in tasks:
            for dep in t.deps:
                self.dependents.setdefault(dep, []).append(t.id)
        self._rotation = 0
        if protocol == "A_min_queue":
            self.q = MinimalQueueA(db_path)
            self.m = None
        elif protocol == "B_min_dep_project_queue":
            self.q = MinimalQueueB(db_path)
            self.m = None
        elif protocol == "mansio_mailbox":
            self.q = None
            self.m = Mailbox(db_path)
        else:
            raise ProtocolError(f"unknown protocol {protocol!r}")

    def close(self) -> None:
        if self.q is not None:
            self.q.close()
        if self.m is not None:
            self.m.close()

    def _status(self, task_id: str) -> str | None:
        if self.q is not None:
            row = self.q.get(task_id)
            return None if row is None else str(row["status"])
        msg = self.m.get(task_id)
        return None if msg is None else str(msg.status)

    def claim(self) -> ClaimHandle | None:
        if self.protocol == "A_min_queue":
            c = self.q.claim(self.owner, lease_ms=self.lease_ms)
            if c is None:
                return None
            project = self.tasks[c.task_id].project
            return ClaimHandle(c.task_id, c.owner, c.fence, c, project)
        if self.protocol == "B_min_dep_project_queue":
            c = self.q.claim(self.owner, lease_ms=self.lease_ms, projects=self.allowed_projects)
            if c is None:
                return None
            project = self.tasks[c.task_id].project
            return ClaimHandle(c.task_id, c.owner, c.fence, c, project)
        # Mansio mailbox: one recipient per allowed project; rotate to avoid fixed order bias.
        n = len(self.allowed_projects)
        if n == 0:
            return None
        for i in range(n):
            project = self.allowed_projects[(self._rotation + i) % n]
            c = self.m.claim(_project_recipient(project), self.owner, lease_ms=self.lease_ms)
            if c is not None:
                self._rotation = (self._rotation + i + 1) % n
                return ClaimHandle(c.message_id, c.owner, c.fence, c, project)
        return None

    def _release_successors(self, completed_id: str) -> None:
        for succ_id in self.dependents.get(completed_id, []):
            succ = self.tasks[succ_id]
            if all(self._status(d) == "acked" for d in succ.deps):
                self._enqueue_task(succ)

    def _enqueue_task(self, t: Task) -> None:
        if self.protocol == "A_min_queue":
            self.q.enqueue(t.id, t.payload, idempotency_key=t.id)
        elif self.protocol == "mansio_mailbox":
            try:
                self.m.enqueue(
                    _project_recipient(t.project), t.payload, sender="dispatcher", message_id=t.id
                )
            except IdConflict:
                # Identical replay is idempotent in Mailbox; a different body would be a bug.
                raise

    def complete(self, claim: ClaimHandle, result: str) -> str:
        """Ack a claim. Returns 'acked' or 'replay'. Raises StaleClaim on stale fence."""
        if self.protocol == "A_min_queue":
            applied = self.q.ack(claim.raw, result)
            self._release_successors(claim.task_id)
            return "acked" if applied else "replay"
        if self.protocol == "B_min_dep_project_queue":
            applied = self.q.ack(claim.raw, result)
            return "acked" if applied else "replay"
        # Mansio
        before = self.m.get(claim.task_id)
        try:
            msg = self.m.ack(claim.raw, result=result)
        except (StaleFence, RevisionConflict) as exc:
            raise StaleClaim(claim.task_id) from exc
        # Distinguish replay from a real transition without an extra write.
        applied = before is not None and before.status == "claimed"
        self._release_successors(claim.task_id)
        return "acked" if applied else "replay"

    def release(self, claim: ClaimHandle, reason: str = "") -> None:
        if self.protocol == "A_min_queue":
            self.q.release(claim.raw, reason)
            return
        if self.protocol == "B_min_dep_project_queue":
            self.q.release(claim.raw, reason)
            return
        # Mailbox has no atomic release primitive. Re-validate owner/fence/
        # revision/unexpired lease at the adapter first, then supersede to
        # reopen. This pre-check is not atomic with supersede; a concurrent
        # reclaim between check and supersede could still race. A/B validate
        # atomically inside their own transaction.
        now_ms = time.time_ns() // 1_000_000
        before = self.m.get(claim.task_id)
        if (
            before is None
            or before.status != "claimed"
            or before.claim_owner != claim.owner
            or before.fence != claim.fence
            or before.revision != claim.raw.revision
            or before.lease_until_ms is None
            or now_ms >= before.lease_until_ms
        ):
            raise StaleClaim(claim.task_id)
        try:
            self.m.supersede(claim.task_id, claim.raw.body, expected_revision=claim.raw.revision)
        except (InvalidTransition, RevisionConflict, StaleFence) as exc:
            raise StaleClaim(claim.task_id) from exc
