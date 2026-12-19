"""Coordination protocols for dependent multi-agent collaboration trials.

Protocols share a minimal work-queue interface:
  enqueue_initial(job_id, payload)
  claim(agent_id) -> WorkItem | None
  complete(item, agent_id, result_text, next_payload) -> next message id | None
  final_results() -> {job_id: answer}
  snapshot_stats() -> dict

``MansioProtocol`` uses the real ``mansio_v1.mailbox`` SQLite WAL mailbox from
the source tree supplied by ``--mailbox-src``. ``SqlitePollingProtocol`` is an
independent shared-SQLite-table polling baseline with leases and fences.
``SqlitePollingNaiveProtocol`` is an explicitly labeled ablation without lease
recovery or fencing, used only to expose failure-mode mechanisms.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class ProtocolError(Exception):
    """Base protocol error."""


class StaleCompletion(ProtocolError):
    """A completion arrived after lease expiry, takeover, or fencing."""


class ProtocolConflict(ProtocolError):
    """A deterministic next message id or final answer conflicted."""


@dataclass
class WorkItem:
    job: str
    stage: int
    message_id: str
    attempt: int
    fence: int
    payload: dict[str, Any]
    receipt: Any = None


_MAILBOX_MODULES: dict[str, Any] = {}


def _load_mailbox_module(mailbox_src: str | Path) -> Any:
    src_root = Path(mailbox_src).resolve()
    module_path = src_root / "mansio_v1" / "mailbox.py"
    if not module_path.is_file():
        raise FileNotFoundError(module_path)
    key = str(module_path)
    if key in _MAILBOX_MODULES:
        return _MAILBOX_MODULES[key]
    name = "collab_mailbox_under_test_" + str(abs(hash(key)) % 100000)
    spec = importlib.util.spec_from_file_location(name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    _MAILBOX_MODULES[key] = module
    return module


class MansioProtocol:
    name = "mansio_v1"

    def __init__(
        self,
        db_path: str | Path,
        *,
        mailbox_src: str | Path,
        lease_ms: int,
        max_attempts: int = 3,
        agent_id: str = "parent",
    ) -> None:
        self.db_path = str(db_path)
        self.mailbox_src = str(mailbox_src)
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self.agent_id = agent_id
        self.mb = _load_mailbox_module(mailbox_src)
        self.mailbox = self.mb.Mailbox(
            self.db_path, max_attempts=max_attempts, busy_timeout_ms=10_000
        )
        self.stale_completions = 0
        self.conflicts = 0
        self._lock = threading.Lock()

    def close(self) -> None:
        self.mailbox.close()

    def enqueue_initial(self, job_id: str, payload: dict[str, Any]) -> str:
        message_id = f"{job_id}-s{payload['stage']}"
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        self.mailbox.enqueue("work", body, sender="harness", message_id=message_id)
        return message_id

    def claim(self, agent_id: str) -> WorkItem | None:
        try:
            claim = self.mailbox.claim("work", agent_id, lease_ms=self.lease_ms)
        except self.mb.MailboxError as exc:
            raise ProtocolError(f"claim failed: {type(exc).__name__}: {exc}") from exc
        if claim is None:
            return None
        payload = json.loads(claim.body)
        return WorkItem(
            job=str(payload["job"]),
            stage=int(payload["stage"]),
            message_id=claim.message_id,
            attempt=int(claim.attempt),
            fence=int(claim.fence),
            payload=payload,
            receipt=claim,
        )

    def complete(
        self,
        item: WorkItem,
        agent_id: str,
        result_text: str,
        next_payload: dict[str, Any] | None,
    ) -> str | None:
        next_id = None
        claim = item.receipt
        try:
            if next_payload is not None:
                # Validate owner/fence/revision/lease before any side effect.
                # renew extends the lease so the subsequent enqueue and ack
                # stay inside a live claim window (still two Mailbox
                # transactions; a narrow expiry race remains possible).
                claim = self.mailbox.renew(claim, lease_ms=self.lease_ms)
                next_id = f"{item.job}-s{next_payload['stage']}"
                body = json.dumps(next_payload, sort_keys=True, separators=(",", ":"))
                try:
                    # Deterministic sender keeps replay by a different worker
                    # idempotent after a stale completion attempt.
                    self.mailbox.enqueue(
                        "work", body, sender="harness", message_id=next_id
                    )
                except self.mb.IdConflict as exc:
                    with self._lock:
                        self.conflicts += 1
                    raise ProtocolConflict(f"next message id conflict: {next_id}") from exc
            self.mailbox.ack(claim, result=result_text)
        except self.mb.StaleFence as exc:
            with self._lock:
                self.stale_completions += 1
            raise StaleCompletion(f"stale completion on {item.message_id}: {exc}") from exc
        except self.mb.MailboxError as exc:
            raise ProtocolError(f"complete failed: {type(exc).__name__}: {exc}") from exc
        return next_id

    def final_results(self) -> dict[str, str]:
        results: dict[str, str] = {}
        duplicates: list[str] = []
        for msg in self.mailbox.list_messages(recipient="work", status="acked"):
            try:
                payload = json.loads(msg.body)
            except json.JSONDecodeError:
                continue
            if int(payload.get("stage", -1)) == 2:
                job = str(payload["job"])
                answer = "" if msg.result is None else str(msg.result)
                if job in results:
                    duplicates.append(job)
                else:
                    results[job] = answer
        self._last_duplicate_finals = duplicates
        return results

    def snapshot_stats(self) -> dict[str, Any]:
        messages = self.mailbox.list_messages(recipient="work")
        statuses: dict[str, int] = {}
        attempts: dict[int, int] = {}
        max_attempt = 0
        for msg in messages:
            statuses[msg.status] = statuses.get(msg.status, 0) + 1
            attempts[msg.attempt] = attempts.get(msg.attempt, 0) + 1
            max_attempt = max(max_attempt, int(msg.attempt))
        return {
            "protocol": self.name,
            "message_count": len(messages),
            "status_counts": statuses,
            "attempt_counts": {str(k): v for k, v in sorted(attempts.items())},
            "max_attempt": max_attempt,
            "redelivered_items": sum(v for k, v in attempts.items() if k > 1),
            "stale_completions": self.stale_completions,
            "conflicts": self.conflicts,
            "duplicate_final_results": list(getattr(self, "_last_duplicate_finals", [])),
        }


class SqlitePollingProtocol:
    """Shared-SQLite table polling baseline with leases and fences."""

    name = "sqlite_polling"
    _lease_recovery = True
    _fence_check = True
    _ack_lease_check = True

    def __init__(
        self,
        db_path: str | Path,
        *,
        mailbox_src: str | Path | None = None,
        lease_ms: int,
        max_attempts: int = 3,
        agent_id: str = "parent",
        init_schema: bool = True,
    ) -> None:
        self.db_path = str(db_path)
        self.lease_ms = lease_ms
        self.max_attempts = max_attempts
        self.agent_id = agent_id
        self.stale_completions = 0
        self.conflicts = 0
        self.recoveries = 0
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
        self.conn.execute("PRAGMA busy_timeout = 10000")
        if init_schema:
            self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = FULL")
        if not init_schema:
            return
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collab_tasks (
                id TEXT PRIMARY KEY,
                job TEXT NOT NULL,
                stage INTEGER NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                owner TEXT,
                lease_until_ms INTEGER,
                attempt INTEGER NOT NULL DEFAULT 0,
                fence INTEGER NOT NULL DEFAULT 0,
                result TEXT,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_collab_tasks_ready "
            "ON collab_tasks(status, lease_until_ms)"
        )
        self.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS collab_finals (
                job TEXT PRIMARY KEY,
                answer TEXT NOT NULL,
                agent TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            )
            """
        )

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _now_ms() -> int:
        return time.time_ns() // 1_000_000

    def enqueue_initial(self, job_id: str, payload: dict[str, Any]) -> str:
        message_id = f"{job_id}-s{payload['stage']}"
        now = self._now_ms()
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        self.conn.execute(
            "INSERT INTO collab_tasks(id, job, stage, payload, status, created_at_ms, updated_at_ms) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
            (message_id, job_id, int(payload["stage"]), body, now, now),
        )
        return message_id

    def claim(self, agent_id: str) -> WorkItem | None:
        while True:
            now = self._now_ms()
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                if self._lease_recovery:
                    row = self.conn.execute(
                        "SELECT * FROM collab_tasks WHERE status = 'pending' OR "
                        "(status = 'claimed' AND lease_until_ms <= ?) ORDER BY rowid LIMIT 1",
                        (now,),
                    ).fetchone()
                else:
                    row = self.conn.execute(
                        "SELECT * FROM collab_tasks WHERE status = 'pending' ORDER BY rowid LIMIT 1"
                    ).fetchone()
                if row is None:
                    self.conn.execute("COMMIT")
                    return None
                cols = [d[0] for d in self.conn.execute("SELECT * FROM collab_tasks LIMIT 0").description]
                record = dict(zip(cols, row))
                if (
                    self._lease_recovery
                    and record["status"] == "claimed"
                    and record["lease_until_ms"] is not None
                    and record["lease_until_ms"] <= now
                    and int(record["attempt"]) >= self.max_attempts
                ):
                    self.conn.execute(
                        "UPDATE collab_tasks SET status = 'dead', updated_at_ms = ? WHERE id = ?",
                        (now, record["id"]),
                    )
                    self.conn.execute("COMMIT")
                    continue
                new_attempt = int(record["attempt"]) + 1
                new_fence = int(record["fence"]) + 1
                lease_until = now + self.lease_ms
                self.conn.execute(
                    "UPDATE collab_tasks SET status = 'claimed', owner = ?, lease_until_ms = ?, "
                    "attempt = ?, fence = ?, updated_at_ms = ? WHERE id = ?",
                    (agent_id, lease_until, new_attempt, new_fence, now, record["id"]),
                )
                self.conn.execute("COMMIT")
            except BaseException:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                raise
            if self._lease_recovery and record["status"] == "claimed" and int(record["attempt"]) >= 1:
                with self._lock:
                    self.recoveries += 1
            payload = json.loads(record["payload"])
            return WorkItem(
                job=str(payload["job"]),
                stage=int(payload["stage"]),
                message_id=record["id"],
                attempt=new_attempt,
                fence=new_fence,
                payload=payload,
            )

    def complete(
        self,
        item: WorkItem,
        agent_id: str,
        result_text: str,
        next_payload: dict[str, Any] | None,
    ) -> str | None:
        now = self._now_ms()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute(
                "SELECT * FROM collab_tasks WHERE id = ?", (item.message_id,)
            ).fetchone()
            cols = [d[0] for d in self.conn.execute("SELECT * FROM collab_tasks LIMIT 0").description]
            record = dict(zip(cols, row)) if row is not None else None
            stale_reason = None
            if record is None:
                stale_reason = "missing"
            elif record["status"] != "claimed":
                stale_reason = f"status={record['status']}"
            elif record["owner"] != agent_id:
                stale_reason = "owner_mismatch"
            elif self._fence_check and (
                int(record["fence"]) != item.fence or int(record["attempt"]) != item.attempt
            ):
                stale_reason = "fenced"
            elif self._ack_lease_check and (
                record["lease_until_ms"] is None or now >= int(record["lease_until_ms"])
            ):
                stale_reason = "lease_expired"
            if stale_reason is not None:
                self.conn.execute("ROLLBACK")
                with self._lock:
                    self.stale_completions += 1
                raise StaleCompletion(f"stale completion on {item.message_id}: {stale_reason}")
            self.conn.execute(
                "UPDATE collab_tasks SET status = 'done', result = ?, updated_at_ms = ? WHERE id = ?",
                (result_text, now, item.message_id),
            )
            next_id = None
            if next_payload is not None:
                next_id = f"{item.job}-s{next_payload['stage']}"
                body = json.dumps(next_payload, sort_keys=True, separators=(",", ":"))
                existing = self.conn.execute(
                    "SELECT payload FROM collab_tasks WHERE id = ?", (next_id,)
                ).fetchone()
                if existing is not None:
                    if existing[0] != body:
                        with self._lock:
                            self.conflicts += 1
                        self.conn.execute("ROLLBACK")
                        raise ProtocolConflict(f"next message id conflict: {next_id}")
                else:
                    self.conn.execute(
                        "INSERT INTO collab_tasks(id, job, stage, payload, status, created_at_ms, updated_at_ms) "
                        "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
                        (next_id, item.job, int(next_payload["stage"]), body, now, now),
                    )
            else:
                existing = self.conn.execute(
                    "SELECT answer FROM collab_finals WHERE job = ?", (item.job,)
                ).fetchone()
                if existing is not None and existing[0] != result_text:
                    with self._lock:
                        self.conflicts += 1
                    self.conn.execute("ROLLBACK")
                    raise ProtocolConflict(f"conflicting final answer for {item.job}")
                self.conn.execute(
                    "INSERT INTO collab_finals(job, answer, agent, updated_at_ms) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(job) DO NOTHING",
                    (item.job, result_text, agent_id, now),
                )
            self.conn.execute("COMMIT")
            return next_id
        except (StaleCompletion, ProtocolConflict):
            raise
        except BaseException:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def final_results(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT job, answer FROM collab_finals").fetchall()
        return {str(job): str(answer) for job, answer in rows}

    def snapshot_stats(self) -> dict[str, Any]:
        statuses: dict[str, int] = {}
        attempts: dict[int, int] = {}
        max_attempt = 0
        for status, attempt in self.conn.execute(
            "SELECT status, attempt FROM collab_tasks"
        ).fetchall():
            statuses[str(status)] = statuses.get(str(status), 0) + 1
            attempts[int(attempt)] = attempts.get(int(attempt), 0) + 1
            max_attempt = max(max_attempt, int(attempt))
        return {
            "protocol": self.name,
            "message_count": sum(statuses.values()),
            "status_counts": statuses,
            "attempt_counts": {str(k): v for k, v in sorted(attempts.items())},
            "max_attempt": max_attempt,
            "redelivered_items": sum(v for k, v in attempts.items() if k > 1),
            "lease_recoveries": self.recoveries,
            "stale_completions": self.stale_completions,
            "conflicts": self.conflicts,
            "duplicate_final_results": [],
        }


class SqlitePollingNaiveProtocol(SqlitePollingProtocol):
    """Ablation: shared SQLite polling with no lease recovery or fencing."""

    name = "sqlite_polling_naive"
    _lease_recovery = False
    _fence_check = False
    _ack_lease_check = False


PROTOCOL_CLASSES = {
    "mansio_v1": MansioProtocol,
    "sqlite_polling": SqlitePollingProtocol,
    "sqlite_polling_naive": SqlitePollingNaiveProtocol,
}


def make_protocol(
    name: str,
    db_path: str | Path,
    *,
    mailbox_src: str | Path,
    lease_ms: int,
    max_attempts: int = 3,
    agent_id: str = "parent",
    init_schema: bool = True,
) -> Any:
    cls = PROTOCOL_CLASSES[name]
    kwargs = {
        "mailbox_src": mailbox_src,
        "lease_ms": lease_ms,
        "max_attempts": max_attempts,
        "agent_id": agent_id,
    }
    if name != "mansio_v1":
        kwargs["init_schema"] = init_schema
    return cls(db_path, **kwargs)
