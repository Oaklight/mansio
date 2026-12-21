"""Non-durable alternative backend implementing the L1 coordination contract.

Used only for the backend-portability study: it proves claim/lease/fence/ACK
and dependency-facing semantics are not inherently tied to SQLite, while
explicitly not providing durability or multi-host deployment.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Callable

from mansio_v1.mailbox import (
    Claim,
    IdConflict,
    InvalidTransition,
    Message,
    NotFound,
    RecoveryReport,
    RevisionConflict,
    StaleFence,
)


def _now_ms() -> int:
    import time

    return time.time_ns() // 1_000_000


@dataclass
class _Row:
    id: str
    recipient: str
    sender: str
    body: str
    status: str = "pending"
    revision: int = 1
    attempt: int = 0
    fence: int = 0
    claim_owner: str | None = None
    claimed_at_ms: int | None = None
    lease_until_ms: int | None = None
    acked_at_ms: int | None = None
    result: str | None = None
    created_at_ms: int = 0
    updated_at_ms: int = 0

    def message(self) -> Message:
        return Message(
            id=self.id,
            recipient=self.recipient,
            sender=self.sender,
            body=self.body,
            status=self.status,
            revision=self.revision,
            attempt=self.attempt,
            fence=self.fence,
            claim_owner=self.claim_owner,
            claimed_at_ms=self.claimed_at_ms,
            lease_until_ms=self.lease_until_ms,
            acked_at_ms=self.acked_at_ms,
            result=self.result,
            created_at_ms=self.created_at_ms,
            updated_at_ms=self.updated_at_ms,
        )

    def claim(self) -> Claim:
        assert self.claim_owner is not None
        assert self.claimed_at_ms is not None
        assert self.lease_until_ms is not None
        return Claim(
            message_id=self.id,
            recipient=self.recipient,
            sender=self.sender,
            body=self.body,
            owner=self.claim_owner,
            fence=self.fence,
            revision=self.revision,
            attempt=self.attempt,
            claimed_at_ms=self.claimed_at_ms,
            lease_until_ms=self.lease_until_ms,
        )


class MemoryMailbox:
    """In-process lock+dict backend with the same scheduling contract."""

    def __init__(
        self,
        path: object = ":memory:",
        *,
        clock: Callable[[], int] | None = None,
        max_attempts: int = 3,
    ) -> None:
        import threading

        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        self._clock = clock or _now_ms
        self._max_attempts = max_attempts
        self._rows: dict[str, _Row] = {}
        self._order: list[str] = []
        self._lock = threading.Lock()
        self._path = str(path)

    def _now(self) -> int:
        return int(self._clock())

    def _recover_locked(self, now: int, recipient: str | None = None) -> RecoveryReport:
        requeued = 0
        dead = 0
        for row in self._rows.values():
            if row.status != "claimed" or row.lease_until_ms is None:
                continue
            if recipient is not None and row.recipient != recipient:
                continue
            if row.lease_until_ms > now:
                continue
            row.status = "dead" if row.attempt >= self._max_attempts else "pending"
            row.revision += 1
            row.claim_owner = None
            row.claimed_at_ms = None
            row.lease_until_ms = None
            row.updated_at_ms = now
            if row.status == "dead":
                dead += 1
            else:
                requeued += 1
        return RecoveryReport(requeued=requeued, dead=dead)

    def enqueue(
        self, recipient: str, body: str, *, sender: str = "", message_id: str | None = None
    ) -> Message:
        if not isinstance(recipient, str) or not recipient:
            raise ValueError("recipient must be non-empty")
        if not isinstance(body, str):
            raise TypeError("body must be str")
        if not isinstance(sender, str):
            raise TypeError("sender must be str")
        with self._lock:
            mid = message_id or uuid.uuid4().hex
            existing = self._rows.get(mid)
            if existing is not None:
                if (
                    existing.recipient == recipient
                    and existing.sender == sender
                    and existing.body == body
                ):
                    return existing.message()
                raise IdConflict(mid)
            now = self._now()
            row = _Row(
                id=mid,
                recipient=recipient,
                sender=sender,
                body=body,
                created_at_ms=now,
                updated_at_ms=now,
            )
            self._rows[mid] = row
            self._order.append(mid)
            return row.message()

    def _claim_row(self, row: _Row, owner: str, lease_ms: int, now: int) -> Claim:
        row.status = "claimed"
        row.attempt += 1
        row.fence += 1
        row.revision += 1
        row.claim_owner = owner
        row.claimed_at_ms = now
        row.lease_until_ms = now + lease_ms
        row.updated_at_ms = now
        return row.claim()

    def claim(self, recipient: str, owner: str, *, lease_ms: int) -> Claim | None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._lock:
            now = self._now()
            self._recover_locked(now, recipient)
            for mid in self._order:
                row = self._rows[mid]
                if row.recipient == recipient and row.status == "pending":
                    return self._claim_row(row, owner, lease_ms, now)
            return None

    def claim_specific(
        self, message_id: str, recipient: str, owner: str, *, lease_ms: int
    ) -> Claim | None:
        if lease_ms <= 0:
            raise ValueError("lease_ms must be positive")
        with self._lock:
            now = self._now()
            self._recover_locked(now, recipient)
            row = self._rows.get(message_id)
            if row is None or row.recipient != recipient or row.status != "pending":
                return None
            return self._claim_row(row, owner, lease_ms, now)

    def _validate_live(self, claim: Claim, now: int, operation: str) -> _Row:
        row = self._rows.get(claim.message_id)
        if row is None:
            raise NotFound(claim.message_id)
        if row.status == "claimed" and row.lease_until_ms is not None and now >= row.lease_until_ms:
            raise StaleFence(claim.message_id, "lease_expired")
        if row.fence != claim.fence or row.claim_owner != claim.owner:
            raise StaleFence(claim.message_id, "fenced")
        if row.status != "claimed":
            raise InvalidTransition(claim.message_id, row.status, operation)
        if row.revision != claim.revision:
            raise RevisionConflict(claim.message_id, claim.revision, row.revision)
        return row

    def ack(self, claim: Claim, *, result: str | None = None) -> Message:
        with self._lock:
            now = self._now()
            row = self._rows.get(claim.message_id)
            if row is None:
                raise NotFound(claim.message_id)
            if (
                row.status == "acked"
                and row.fence == claim.fence
                and row.claim_owner == claim.owner
            ):
                return row.message()
            row = self._validate_live(claim, now, "ack")
            row.status = "acked"
            row.revision += 1
            row.acked_at_ms = now
            row.updated_at_ms = now
            row.result = result
            return row.message()

    def release(self, claim: Claim) -> Message:
        with self._lock:
            now = self._now()
            row = self._validate_live(claim, now, "release")
            row.status = "pending"
            row.revision += 1
            row.fence += 1
            row.claim_owner = None
            row.claimed_at_ms = None
            row.lease_until_ms = None
            row.updated_at_ms = now
            return row.message()

    def recover_expired(self, *, recipient: str | None = None) -> RecoveryReport:
        with self._lock:
            return self._recover_locked(self._now(), recipient)

    def get(self, message_id: str) -> Message | None:
        with self._lock:
            row = self._rows.get(message_id)
            return row.message() if row is not None else None

    def list_messages(
        self, *, recipient: str | None = None, status: str | None = None
    ) -> list[Message]:
        with self._lock:
            out: list[Message] = []
            for mid in self._order:
                row = self._rows[mid]
                if recipient is not None and row.recipient != recipient:
                    continue
                if status is not None and row.status != status:
                    continue
                out.append(row.message())
            return out

    def close(self) -> None:
        pass
