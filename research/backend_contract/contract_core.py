"""Backend-neutral storage contract for Mansio L1 coordination primitives.

This defines the smallest contract observed by callers; it does not prescribe
SQLite, SQL, a file format, or a deployment topology. Reference implementations
live in sqlite_backend.py (SQLite WAL reference) and pg_backend.py (PostgreSQL
shared-database experiment).
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Iterable, Protocol


class ContractError(Exception):
    """Base contract error."""


class ContractConflict(ContractError):
    """Same message id reused with different recipient/sender/body."""


class ContractStale(ContractError):
    """Claim receipt is stale (fence/owner mismatch or expired lease)."""


class ContractInvalid(ContractError):
    """Operation is invalid for the current state."""


class ContractNotFound(ContractError):
    """Named message does not exist."""


@dataclass(frozen=True, slots=True)
class LeaseClaim:
    message_id: str
    recipient: str
    owner: str
    fence: int
    revision: int
    attempt: int
    lease_until_ms: int
    raw: object = None


@dataclass(frozen=True, slots=True)
class OutgoingMessage:
    """Deterministic successor message to enqueue atomically with an ACK."""

    recipient: str
    body: str
    message_id: str
    sender: str = ""


class Backend(Protocol):
    name: str

    def enqueue(self, message_id: str, recipient: str, body: str, *, sender: str = "") -> None: ...
    def claim(self, recipient: str, owner: str, *, lease_ms: int) -> LeaseClaim | None: ...
    def claim_specific(
        self, message_id: str, recipient: str, owner: str, *, lease_ms: int
    ) -> LeaseClaim | None: ...
    def renew(self, claim: LeaseClaim, *, lease_ms: int) -> LeaseClaim: ...
    def supersede(
        self, message_id: str, body: str, *, expected_revision: int
    ) -> None: ...
    def ack(self, claim: LeaseClaim, *, result: str = "") -> None: ...
    def release(self, claim: LeaseClaim) -> None: ...
    def ack_with_messages(
        self,
        claim: LeaseClaim,
        *,
        result: str = "",
        next_messages: Iterable[OutgoingMessage] = (),
    ) -> None: ...
    def fenced_transaction(self, claim: LeaseClaim) -> AbstractContextManager[Any]: ...
    def get(self, message_id: str) -> dict | None: ...
    def status(self, message_id: str) -> str | None: ...
    def close(self) -> None: ...
