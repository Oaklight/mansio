"""Agent×Project bipartite scheduler + TaskQueue adapters.

Fixes per independent BLOCK: per-thread Mailbox, lease validation,
dependency requeue without ack, ruff-clean, provenance.
"""

from __future__ import annotations

import fcntl
import json
import threading
import time
from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any


@dataclass
class Task:
    id: str
    project_id: str
    title: str
    fence: int = 0
    payload: dict[str, Any] = field(default_factory=dict)
    requires: list[str] = field(default_factory=list)


class FlockQueue:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        for f in ("open.jsonl", "claimed.jsonl", "done.jsonl", "events.log"):
            (self.path / f).touch(exist_ok=True)
        self.lock = self.path / "lock"
        self.lock.touch(exist_ok=True)
        self._lk = open(self.lock, "a+")  # noqa: SIM115
        self._tlock = threading.Lock()

    def _atomic(self, fn: Any) -> Any:
        with self._tlock:
            fcntl.flock(self._lk, fcntl.LOCK_EX)
            try:
                return fn()
            finally:
                fcntl.flock(self._lk, fcntl.LOCK_UN)

    def add(self, task: Task) -> str:
        def _do() -> str:
            for line in open(self.path / "open.jsonl"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if r["project_id"] == task.project_id and r["title"].lower().strip() == task.title.lower().strip():
                        return str(r["id"])
                except (json.JSONDecodeError, KeyError):
                    continue
            for line in open(self.path / "claimed.jsonl"):
                if not line.strip():
                    continue
                try:
                    r = json.loads(line)
                    if r["project_id"] == task.project_id and r["title"].lower().strip() == task.title.lower().strip():
                        return str(r["id"])
                except (json.JSONDecodeError, KeyError):
                    continue
            rec = {"id": task.id, "project_id": task.project_id, "title": task.title, "payload": task.payload, "requires": task.requires}
            open(self.path / "open.jsonl", "a").write(json.dumps(rec) + "\n")
            open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "add", "id": task.id, "project": task.project_id}) + "\n")
            return task.id

        return self._atomic(_do)

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        def _do() -> Task | None:
            lines = list(open(self.path / "open.jsonl"))
            done_ids = {json.loads(line)["id"] for line in open(self.path / "done.jsonl") if line.strip()}
            for i, line in enumerate(lines):
                if not line.strip():
                    continue
                r = json.loads(line)
                if project_id and r["project_id"] != project_id:
                    continue
                if any(d not in done_ids for d in r.get("requires", [])):
                    continue
                held = sum(1 for ln in open(self.path / "claimed.jsonl") if ln.strip() and json.loads(ln.strip()).get("agent") == agent_id)
                if held >= 2:
                    return None
                rec = {**r, "agent": agent_id}
                open(self.path / "claimed.jsonl", "a").write(json.dumps(rec) + "\n")
                remain = [ln for j, ln in enumerate(lines) if j != i]
                open(self.path / "open.jsonl", "w").writelines(remain)
                open(self.path / "events.log", "a").write(
                    json.dumps({"ts": time.time(), "op": "claim", "id": r["id"], "agent": agent_id, "project": r["project_id"]}) + "\n"
                )
                return Task(id=r["id"], project_id=r["project_id"], title=r["title"], payload=r["payload"], requires=r["requires"], fence=0)
            return None

        return self._atomic(_do)

    def done(self, agent_id: str, task_id: str, outcome: str, fence: int | None = None) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            for ln in lines:
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r["id"] == task_id:
                    if r["agent"] != agent_id:
                        raise PermissionError("not holder")
                    remain = [x for x in lines if not x.strip() or json.loads(x.strip())["id"] != task_id]
                    open(self.path / "claimed.jsonl", "w").writelines(remain)
                    open(self.path / "done.jsonl", "a").write(json.dumps({**r, "outcome": outcome}) + "\n")
                    open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "done", "id": task_id, "agent": agent_id}) + "\n")
                    return
            lines2 = list(open(self.path / "open.jsonl"))
            for ln in lines2:
                if not ln.strip():
                    continue
                if json.loads(ln)["id"] == task_id:
                    open(self.path / "open.jsonl", "w").writelines([x for x in lines2 if not x.strip() or json.loads(x.strip())["id"] != task_id])
                    open(self.path / "done.jsonl", "a").write(json.dumps({"id": task_id, "project_id": json.loads(ln)["project_id"], "outcome": outcome, "agent": agent_id}) + "\n")
                    return
            raise KeyError(task_id)

        return self._atomic(_do)

    def release(self, agent_id: str, task_id: str, fence: int | None = None) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            for ln in lines:
                if not ln.strip():
                    continue
                r = json.loads(ln)
                if r["id"] == task_id and r["agent"] == agent_id:
                    open(self.path / "claimed.jsonl", "w").writelines([x for x in lines if not x.strip() or json.loads(x.strip())["id"] != task_id])
                    open(self.path / "open.jsonl", "a").write(json.dumps({k: v for k, v in r.items() if k != "agent"}) + "\n")
                    open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "release", "id": task_id, "agent": agent_id}) + "\n")
                    return
            raise KeyError(task_id)

        return self._atomic(_do)

    def crash_release(self, agent_id: str) -> None:
        def _do() -> None:
            lines = list(open(self.path / "claimed.jsonl"))
            held = [json.loads(ln) for ln in lines if ln.strip() and json.loads(ln)["agent"] == agent_id]
            open(self.path / "claimed.jsonl", "w").writelines([ln for ln in lines if not ln.strip() or json.loads(ln.strip())["agent"] != agent_id])
            for r in held:
                open(self.path / "open.jsonl", "a").write(json.dumps({k: v for k, v in r.items() if k != "agent"}) + "\n")
                open(self.path / "events.log", "a").write(json.dumps({"ts": time.time(), "op": "release", "id": r["id"], "agent": agent_id, "why": "crash"}) + "\n")

        return self._atomic(_do)


class MailboxQueue:
    """Mailbox-backed queue: per-thread connections, configurable lease, proper dependency handling."""

    def __init__(self, db_path: Path, lease_ms: int = 120000) -> None:
        if lease_ms < 1000:
            raise ValueError("lease_ms must be >= 1000")
        self.db_path = Path(db_path)
        self.lease_ms = lease_ms
        self._local = threading.local()
        self._local_main: Any = None
        self._leases: dict[str, Any] = {}
        self._leases_lock = threading.Lock()

    def _mbox(self) -> Any:
        if not hasattr(self._local, "mbox"):
            from mansio_v1.mailbox import Mailbox

            self._local.mbox = Mailbox(str(self.db_path))
        return self._local.mbox

    def _main(self) -> Any:
        # thread-local to avoid cross-thread ProgrammingError
        if not hasattr(self._local, 'main_mbox'):
            from mansio_v1.mailbox import Mailbox
            self._local.main_mbox = Mailbox(str(self.db_path))
        return self._local.main_mbox

    def add(self, task: Task) -> str:
        self._main().enqueue(task.project_id, json.dumps({"title": task.title, "payload": task.payload, "requires": task.requires}), sender=task.project_id, message_id=task.id)
        return task.id

    def _peek_pending(self, recipient: str) -> list[Any]:
        import sqlite3 as _sql3
        con = _sql3.connect(str(self.db_path))
        try:
            con.row_factory=__import__("sqlite3").Row
            return list(con.execute("SELECT id, body FROM mailbox_messages WHERE recipient=? AND status='pending' ORDER BY rowid", (recipient,)).fetchall())
        finally:
            con.close()

    def _done_ids(self, mbox: Any) -> set[str]:
        import sqlite3

        con = sqlite3.connect(str(self.db_path))
        try:
            return {r[0] for r in con.execute("SELECT id FROM mailbox_messages WHERE status='acked'")}
        except sqlite3.OperationalError:
            return set()
        finally:
            con.close()

    def _claim_specific(self, pid: str, agent_id: str, tid: str) -> Any:
        """Claim one pending message by id in a single transaction.

        Preserves mailbox invariants (attempt/fence/revision/timestamps) and
        never touches blocked messages. Used only after a satisfiable pending
        task has been identified by peeking.
        """
        import sqlite3 as _sql
        import time as _time

        con = _sql.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        con.row_factory = _sql.Row
        try:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT * FROM mailbox_messages WHERE id=? AND recipient=? AND status='pending'",
                (tid, pid),
            ).fetchone()
            if row is None:
                con.execute("ROLLBACK")
                return None
            now = int(_time.time() * 1000)
            cur = con.execute(
                "UPDATE mailbox_messages SET status='claimed', attempt=attempt+1, "
                "fence=fence+1, revision=revision+1, claim_owner=?, claimed_at_ms=?, "
                "lease_until_ms=?, updated_at_ms=? WHERE id=? AND status='pending'",
                (agent_id, now, now + self.lease_ms, now, tid),
            )
            if cur.rowcount != 1:
                con.execute("ROLLBACK")
                return None
            con.execute("COMMIT")
            r = con.execute("SELECT * FROM mailbox_messages WHERE id=?", (tid,)).fetchone()
            from mansio_v1.mailbox import Claim as _Claim

            return _Claim(
                message_id=r["id"],
                recipient=r["recipient"],
                sender=r["sender"],
                body=r["body"],
                owner=r["claim_owner"],
                fence=r["fence"],
                revision=r["revision"],
                attempt=r["attempt"],
                claimed_at_ms=r["claimed_at_ms"],
                lease_until_ms=r["lease_until_ms"],
            )
        except Exception:
            try:
                if con.in_transaction:
                    con.execute("ROLLBACK")
            except Exception:
                pass
            return None
        finally:
            con.close()

    def claim(self, agent_id: str, project_id: str | None = None) -> Task | None:
        projects = [project_id] if project_id else ["P1", "P2", "P3"]
        for pid in projects:
            mbox = self._mbox()
            # Requeue expired claims without consuming a delivery attempt.
            mbox.recover_expired(recipient=pid)
            done = self._done_ids(mbox)
            pending = self._peek_pending(pid)
            target_id = None
            for row in pending:
                body = json.loads(row["body"])
                if all(d in done for d in body.get("requires", [])):
                    target_id = row["id"]
                    break
            if target_id is None:
                # Every pending task is dependency-blocked: leave all rows
                # untouched (no claim, no attempt increment, no dead-letter).
                continue
            c = self._claim_specific(pid, agent_id, target_id)
            if c is None:
                continue
            body = json.loads(c.body)
            with self._leases_lock:
                self._leases[c.message_id] = c
            return Task(
                id=c.message_id,
                project_id=pid,
                title=body["title"],
                payload=body["payload"],
                requires=body["requires"],
                fence=c.fence,
            )
        return None

    def done(self, agent_id: str, task_id: str, outcome: str, fence: int) -> None:
        with self._leases_lock:
            c = self._leases.get(task_id)
            if not c:
                raise KeyError(task_id)
            # verify owner matches acking agent (fence via claim_owner check in mailbox)
            if c.owner != agent_id or c.message_id != task_id or c.fence != fence:
                raise PermissionError(f"stale fence: {task_id} owned by {c.owner!r} not {agent_id!r} fence {c.fence}!={fence}")
            self._leases.pop(task_id, None)
        mbox = self._mbox()
        mbox.ack(c, result=outcome)

    def release(self, agent_id: str, task_id: str, fence: int) -> None:
        with self._leases_lock:
            c = self._leases.get(task_id)
            if not c or c.owner != agent_id:
                return
            if c.fence != fence:
                return
            self._leases.pop(task_id, None)
        # only release if DB still holds our fence
        import sqlite3 as _sql2
        con = _sql2.connect(str(self.db_path))
        try:
            con.execute("UPDATE mailbox_messages SET status='pending', claim_owner=NULL WHERE id=? AND claim_owner=? AND fence=?", (c.message_id, agent_id, c.fence))
            con.commit()
        finally:
            con.close()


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
    """Agents as threads, round-robin across projects, single-flight per agent."""

    def __init__(self, queue: Any, agents: list[AgentSpec]) -> None:
        ids = [a.id for a in agents]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate AgentSpec ids are not allowed (single-flight per agent)")
        self.q = queue
        self.agents = agents
        self.results: list[RunResult] = []
        self._lock = threading.Lock()

    def run(self, timeout_s: float = 10) -> list[RunResult]:
        stop = threading.Event()

        def worker(spec: AgentSpec) -> None:
            rotation = 0
            projects = list(spec.projects)
            while not stop.is_set():
                claimed = False
                n = len(projects)
                for k in range(n):
                    proj = projects[(rotation + k) % n]
                    t = self.q.claim(spec.id, proj)
                    if t:
                        claimed = True
                        rotation = (rotation + k + 1) % n
                        start = time.monotonic()
                        try:
                            out = spec.fn(t)
                        except Exception as e:
                            out = f"error:{e}"
                        wall = int((time.monotonic() - start) * 1000)
                        self.q.done(spec.id, t.id, out, fence=t.fence)
                        with self._lock:
                            self.results.append(RunResult(t.project_id, t.id, spec.id, out, wall, time.time()))
                        break
                if not claimed:
                    time.sleep(0.02)

        threads = [threading.Thread(target=worker, args=(s,), daemon=True) for s in self.agents]
        for th in threads:
            th.start()
        time.sleep(timeout_s)
        stop.set()
        for th in threads:
            th.join(timeout=2)
        return self.results
