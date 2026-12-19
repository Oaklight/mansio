"""Presence heartbeat and listing contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from mansio_core.contracts.base import WireResult
from mansio_core.types import UserPresence


@dataclass(frozen=True, slots=True)
class PresenceHeartbeatRequest:
    """Body of ``POST /v1/presence/heartbeat``."""

    user_id: str
    metadata: dict | None = None


@dataclass(frozen=True, slots=True)
class PresenceHeartbeatResult(WireResult):
    """Response of ``POST /v1/presence/heartbeat``."""

    ok: bool = True


@dataclass(frozen=True, slots=True)
class PresenceListRequest:
    """Query parameters of ``GET /v1/presence`` and ``/v1/presence/<user>``.

    ``timeout`` is optional: when omitted, the server resolves the runtime
    settings value instead of applying a fixed wire default.
    """

    timeout: int | None = None


@dataclass(frozen=True, slots=True)
class PresenceResult(WireResult):
    """Response of ``GET /v1/presence``."""

    agents: list[UserPresence]


@dataclass(frozen=True, slots=True)
class PresenceAgentResult(WireResult):
    """Response of ``GET /v1/presence/<user_id>``.

    ``session_id`` is present only when the lookup selected a session row
    (the request carried ``X-Mansio-Session``); a user-level lookup omits it.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"session_id"})

    user_id: str
    status: str
    last_seen: str
    metadata: dict | None = None
    session_id: str | None = None
