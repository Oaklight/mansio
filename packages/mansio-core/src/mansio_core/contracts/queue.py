"""Work-queue claim, ack, and status contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from mansio_core.contracts.base import WireResult
from mansio_core.types import ClaimResult


@dataclass(frozen=True, slots=True)
class QueueClaimRequest:
    """Body of ``POST /v1/queue/claim``.

    ``message_id`` claims only that message; ``assignee`` restricts the claim
    to ``metadata.kind == "task"`` rows whose ``metadata.assignee`` matches.
    Both narrow the default oldest-first claim and combine with AND.

    Ownership: a scoped token may only claim messages that are unassigned or
    assigned to itself. It may name only itself as ``assignee`` (403 for
    anyone else), and the default and ``message_id`` claims skip or refuse a
    message assigned to another user as if it did not exist. A privileged
    token may dispatch for any assignee and claim any message.
    """

    channel: str
    claimed_by: str | None = None
    lease_seconds: int = 300
    message_id: str | None = None
    assignee: str | None = None


@dataclass(frozen=True, slots=True)
class QueueClaimResult(WireResult):
    """Response of ``POST /v1/queue/claim``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"result"})

    claimed: bool
    result: ClaimResult | None = None


@dataclass(frozen=True, slots=True)
class QueueAckRequest:
    """Body of ``POST /v1/queue/ack``."""

    message_id: str
    claimed_by: str | None = None


@dataclass(frozen=True, slots=True)
class QueueAckResult(WireResult):
    """Response of ``POST /v1/queue/ack``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"result"})

    acked: bool
    result: ClaimResult | None = None


@dataclass(frozen=True, slots=True)
class QueueStatusRequest:
    """Query parameters of ``GET /v1/queue/status``."""

    message_id: str


@dataclass(frozen=True, slots=True)
class QueueStatusResult(WireResult):
    """Response of ``GET /v1/queue/status``.

    ``status`` always carries every key (``claimed_by``, ``claimed_at``,
    ``lease_until``, ``acked_at``), with ``null`` for a value that is not set
    yet. A claim or ack result (``ClaimResult``) instead omits ``lease_until``
    and ``acked_at`` while they are unset.
    """

    found: bool
    status: dict[str, Any] | None = None
