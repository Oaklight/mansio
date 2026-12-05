"""Message publish, query, delete, cleanup, and compaction contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import ClassVar, Literal

from mansio_core.contracts.base import WireResult
from mansio_core.types import Message


@dataclass(frozen=True, slots=True)
class PublishRequest:
    """Body of ``POST /v1/publish``."""

    channel: str
    sender: str
    msg_type: str
    payload: str
    metadata: dict | None = None
    queue: bool = False
    parent_id: str | None = None
    intent: str | None = None


@dataclass(frozen=True, slots=True)
class PublishResult(WireResult):
    """Response of ``POST /v1/publish``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"warning"})

    message_id: str
    warning: str | None = None


@dataclass(frozen=True, slots=True)
class QueryRequest:
    """Query parameters of ``GET /v1/query``.

    The ``kind``, ``project``, ``task``, ``assignee``, ``reviewer`` and
    ``schema_version`` fields are optional equality filters over the routing
    tags in ``Message.metadata``. They compose with the existing
    ``msg_type``, ``thread_id`` and ``intent`` filters. A supplied
    ``schema_version`` must equal the server's supported tag schema version
    (currently 1).
    """

    channel: str
    after: str | None = None
    limit: int = 100
    order: Literal["oldest", "newest"] = "oldest"
    offset: int = 0
    msg_type: str | None = None
    thread_id: str | None = None
    intent: str | None = None
    kind: str | None = None
    project: str | None = None
    task: str | None = None
    assignee: str | None = None
    reviewer: str | None = None
    schema_version: int | None = None


@dataclass(frozen=True, slots=True)
class QueryResult(WireResult):
    """Response of ``GET /v1/query``."""

    messages: list[Message]
    count: int
    total: int
    offset: int
    has_more: bool


@dataclass(frozen=True, slots=True)
class DeleteMessageResult(WireResult):
    """Response of ``DELETE /v1/messages/<message_id>``."""

    deleted: bool
    message_id: str


@dataclass(frozen=True, slots=True)
class AdminCleanupRequest:
    """Body of ``POST /v1/admin/channels/cleanup``."""

    pattern: str
    older_than: str | None = None


@dataclass(frozen=True, slots=True)
class AdminCleanupResult(WireResult):
    """Response of ``POST /v1/admin/channels/cleanup``."""

    channels_deleted: int
    messages_deleted: int
    channels: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminCompactRequest:
    """Body of ``POST /v1/admin/compact``."""

    channel: str
    max_messages: int | None = None
    keep_latest_per_sender: bool = False


@dataclass(frozen=True, slots=True)
class AdminCompactResult(WireResult):
    """Response of ``POST /v1/admin/compact``."""

    channel: str
    messages_removed: int
