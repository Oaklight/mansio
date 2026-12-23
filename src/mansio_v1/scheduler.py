"""Agent×Project bipartite scheduler over the public L1 Mailbox API.

Layer 2 (delivery/scheduling): dependency-aware claiming, project routing,
per-agent round-robin fairness, single-flight scheduler threads, and a thin
``MailboxQueue`` adapter. All durable state transitions go through public
``Mailbox`` methods; this module never issues SQL or contains file+flock code.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mansio_v1.groupcommit import GroupCommitConfig, GroupCommitter
from mansio_v1.mailbox import Claim, InvalidTransition, Mailbox, RevisionConflict, StaleFence


@dataclass
class Task:
    id: str
    project_id: str
    title: str
    fence: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    requires: list[str] = field(default_factory=list)
    claim: Claim | None = field(default=None, repr=False, compare=False)


class MailboxQueue:
    """TaskQueue adapter backed by ``mansio_v1.mailbox.Mailbox``.

    One Mailbox connection is kept per thread because SQLite connections are
    thread-affine. Claim receipts (``Task.claim``) are the authority for
    completion/release fencing; there is no in-memory lease table.
    """

    def __init__(
        self,
        db_path: Path,
        lease_ms: int = 120000,
        *,
        group_commit: GroupCommitConfig | None = None,
    ) -> None:
        if lease_ms < 1000:
            raise ValueError("lease_ms must be >= 1000")
        self.db_path = Path(db_path)
        self.lease_ms = lease_ms
        self._local = threading.local()
        # Optional: claim_specific / ack / renew share one batched commit.
        # Off by default; every other operation keeps its own connection.
        self._gc_config = group_commit
        self._gc_pid = os.getpid()
        self._gc_ref: GroupCommitter | None = None
        if group_commit is not None:
            self._mbox()  # create the schema before the committer opens
            self._gc_ref = self._new_committer(group_commit)

    def _new_committer(self, config: GroupCommitConfig) -> GroupCommitter:
        return GroupCommitter(
            self.db_path, config=config, max_attempts=self._mbox()._max_attempts
        )

    @property
    def _gc(self) -> GroupCommitter | None:
        # A forked child inherits a committer without its thread; start its own.
        if self._gc_config is not None and self._gc_pid != os.getpid():
            self._local = threading.local()
            self._gc_pid = os.getpid()
            self._gc_ref = self._new_committer(self._gc_config)
        return self._gc_ref

    def close(self) -> None:
        if self._gc_ref is not None and self._gc_pid == os.getpid():
            self._gc_ref.close()

    def _mbox(self) -> Mailbox:
        if not hasattr(self._local, "mbox"):
            self._local.mbox = Mailbox(str(self.db_path))
        return self._local.mbox  # type: ignore[no-any-return]

    def add(self, task: Task) -> str:
        body = json.dumps({"title": task.title, "payload": task.payload, "requires": task.requires})
        self._mbox().enqueue(task.project_id, body, sender=task.project_id, message_id=task.id)
        return task.id

    #: Pending rows fetched per read-only page while looking for a ready task.
    _PAGE = 64
    #: Rows parsed and dependency-checked together within a page.
    _CHUNK = 8
    #: Ready candidates offered to one claim transaction.
    _MAX_RACES = 8
    #: Candidate groups (one chunk each) tried per poll when other agents win every race;
    #: base tried up to 8 lost candidates, so this keeps the same lost-race budget.
    _MAX_GROUPS = 8

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        """Claim the oldest dependency-ready pending task of ``project_id``.

        Selection is read-only and bounded per page: no write lock is taken
        unless there is an expired claim to recover or a ready candidate to
        claim, so idle polls never contend with writers. Readiness looks up
        only the dependencies of the rows scanned (primary-key lookups), never
        the acked history. Up to ``_MAX_RACES`` ready candidates go to one write
        transaction (``claim_first_of``) that claims the oldest still pending.
        Order is unchanged: oldest ready pending first.
        """
        if not project_id:
            raise ValueError("project_id is required for MailboxQueue.claim")
        pid = project_id
        mbox = self._mbox()
        if mbox.has_expired_claims(recipient=pid):
            # Requeue expired claims in L1 without consuming a new attempt.
            mbox.recover_expired(recipient=pid)
        groups = self._ready_groups(mbox, pid)
        for lost, group in enumerate(groups, start=1):
            ids = [ref.id for ref in group]
            # One write transaction claims the oldest still-pending candidate;
            # candidates lost to other agents cost no write lock.
            if self._gc is not None:
                claim = self._gc.claim_first_of(
                    ids, pid, agent_id, lease_ms=self.lease_ms
                )
            else:
                claim = mbox.claim_first_of(
                    ids, pid, agent_id, lease_ms=self.lease_ms
                )
            if claim is not None:
                body = json.loads(claim.body)
                return Task(
                    id=claim.message_id,
                    project_id=pid,
                    title=body["title"],
                    payload=body["payload"],
                    requires=body["requires"],
                    fence=claim.fence,
                    claim=claim,
                )
            if lost >= self._MAX_GROUPS:
                return None
        return None

    def _ready_groups(self, mbox: Mailbox, pid: str) -> Iterator[list[Any]]:
        """Yield groups of dependency-ready pending rows of ``pid``, oldest first.

        A group is the ready rows of one ``_CHUNK`` (at most ``_MAX_RACES``),
        so the scan stops one chunk after the first ready row: a deep blocked
        tail is never read to build a candidate group. Read-only and lazy;
        readiness looks up only the dependencies of the rows scanned.
        """
        after = 0
        while True:
            page = mbox.peek_pending(pid, limit=self._PAGE, after_rowid=after)
            if not page:
                return
            for lo in range(0, len(page), self._CHUNK):
                parsed = [
                    (ref, json.loads(ref.body).get("requires", []))
                    for ref in page[lo : lo + self._CHUNK]
                ]
                wanted = {dep for _, deps in parsed for dep in deps}
                acked = mbox.acked_ids(wanted) if wanted else set()
                group = [ref for ref, deps in parsed if all(dep in acked for dep in deps)]
                if group:
                    yield group[: self._MAX_RACES]
            if len(page) < self._PAGE:
                return
            after = page[-1].rowid

    @staticmethod
    def _check_receipt(
        claim: Claim | None, agent_id: str, task_id: str, fence: int | None
    ) -> Claim:
        if claim is None:
            raise TypeError("claim receipt is required for strict fencing")
        if not isinstance(claim, Claim):
            raise TypeError("claim must be a mansio_v1.mailbox.Claim")
        if claim.owner != agent_id or claim.message_id != task_id:
            raise PermissionError(
                f"stale claim: {task_id} owned by {claim.owner!r} not {agent_id!r}"
            )
        if fence is not None and claim.fence != fence:
            raise PermissionError(
                f"stale fence: {task_id} receipt fence {claim.fence} != {fence}"
            )
        return claim

    def done(
        self,
        agent_id: str,
        task_id: str,
        outcome: str,
        *,
        fence: int | None = None,
        claim: Claim | None = None,
    ) -> None:
        receipt = self._check_receipt(claim, agent_id, task_id, fence)
        try:
            if self._gc is not None:
                self._gc.ack(receipt, result=outcome)
            else:
                self._mbox().ack(receipt, result=outcome)
        except (StaleFence, RevisionConflict, InvalidTransition) as exc:
            raise PermissionError(str(exc)) from exc

    def renew(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Claim | None = None,
    ) -> Claim:
        """Extend the lease of a live claim; returns the new receipt."""
        receipt = self._check_receipt(claim, agent_id, task_id, fence)
        try:
            if self._gc is not None:
                return self._gc.renew(receipt, lease_ms=self.lease_ms)
            return self._mbox().renew(receipt, lease_ms=self.lease_ms)
        except (StaleFence, RevisionConflict, InvalidTransition) as exc:
            raise PermissionError(str(exc)) from exc

    def release(
        self,
        agent_id: str,
        task_id: str,
        *,
        fence: int | None = None,
        claim: Claim | None = None,
    ) -> None:
        receipt = self._check_receipt(claim, agent_id, task_id, fence)
        try:
            self._mbox().release(receipt)
        except (StaleFence, RevisionConflict, InvalidTransition) as exc:
            raise PermissionError(str(exc)) from exc


@dataclass
class AgentSpec:
    id: str
    projects: list[str]
    fn: Any


@dataclass
class RunResult:
    project_id: str
    task_id: str
    agent_id: str
    outcome: str
    wall_ms: int
    ts: float


class BipartiteScheduler:
    """Agents as threads, round-robin across projects, single-flight per agent.

    ``run`` stops early once every worker has been idle continuously for
    ``drain_idle_s`` (bounded by ``timeout_s``), avoiding a full timeout sleep
    after the queue drains. Duplicate agent ids are rejected so single-flight
    is enforced at agent identity level.
    """

    def __init__(self, queue: Any, agents: list[AgentSpec]) -> None:
        ids = [a.id for a in agents]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate AgentSpec ids are not allowed (single-flight per agent)")
        projects = {project for agent in agents for project in agent.projects}
        if len(agents) < len(projects):
            raise ValueError(
                "workers >= projects is required "
                f"(got {len(agents)} workers for {len(projects)} projects)"
            )
        self.q = queue
        self.agents = agents
        self.results: list[RunResult] = []
        self._lock = threading.Lock()

    def run(self, timeout_s: float = 10, drain_idle_s: float = 0.2) -> list[RunResult]:
        stop = threading.Event()
        idle_flags = {spec.id: False for spec in self.agents}
        all_idle_since: float | None = None
        state_lock = threading.Lock()
        deadline = time.monotonic() + timeout_s

        def _check_idle(spec_id: str, claimed: bool) -> None:
            nonlocal all_idle_since
            now = time.monotonic()
            with state_lock:
                idle_flags[spec_id] = not claimed
                if all(idle_flags.values()):
                    if all_idle_since is None:
                        all_idle_since = now
                    elif now - all_idle_since >= drain_idle_s:
                        stop.set()
                else:
                    all_idle_since = None

        def worker(spec: AgentSpec) -> None:
            rotation = 0
            projects = list(spec.projects)
            while not stop.is_set() and time.monotonic() < deadline:
                claimed = False
                n = len(projects)
                for k in range(n):
                    proj = projects[(rotation + k) % n]
                    task = self.q.claim(spec.id, proj)
                    if task:
                        claimed = True
                        # Mark the worker busy immediately so a long task cannot
                        # be mistaken for idle while all peers are drained.
                        _check_idle(spec.id, True)
                        rotation = (rotation + k + 1) % n
                        start = time.monotonic()
                        try:
                            outcome = spec.fn(task)
                        except Exception as exc:  # noqa: BLE001
                            outcome = f"error:{exc}"
                        wall = int((time.monotonic() - start) * 1000)
                        self.q.done(spec.id, task.id, outcome, claim=task.claim)
                        with self._lock:
                            self.results.append(
                                RunResult(
                                    task.project_id,
                                    task.id,
                                    spec.id,
                                    outcome,
                                    wall,
                                    time.time(),
                                )
                            )
                        break
                _check_idle(spec.id, claimed)
                if not claimed:
                    time.sleep(0.02)

        threads = [threading.Thread(target=worker, args=(s,), daemon=True) for s in self.agents]
        for th in threads:
            th.start()
        while time.monotonic() < deadline and not stop.is_set():
            time.sleep(0.02)
        stop.set()
        for th in threads:
            th.join(timeout=2)
        return self.results
