"""Presence use cases.

A scoped caller may only report its own presence. The roster and the
single-agent lookup have no extra filter today; a missing agent is a 404.
A request with ``X-Mansio-Session`` writes and reads a session-scoped row;
without it the user-level row is used (and a lookup falls back to the
newest session row, so an admin query still answers).
"""

from __future__ import annotations

from mansio_core.contracts import PresenceHeartbeatRequest, PresenceListRequest
from mansio_core.types import UserPresence

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal


def _effective_timeout(ctx: OperationContext, dto: PresenceListRequest) -> int:
    """Resolve an omitted request timeout through runtime settings."""
    if dto.timeout is not None:
        return dto.timeout
    return ctx.settings.presence_timeout if ctx.settings is not None else 120


def touch(ctx: OperationContext, principal: Principal, dto: PresenceHeartbeatRequest) -> None:
    """Record a heartbeat for *dto.user_id*."""
    bound_user = principal.user_id
    if bound_user is not None and dto.user_id != bound_user:
        raise OperationError(
            "forbidden",
            f"Token bound to '{bound_user}', cannot heartbeat as '{dto.user_id}'",
        )
    ctx.bus.heartbeat(dto.user_id, dto.metadata, session_id=ctx.session_id or "")


def touch_activity(ctx: OperationContext, principal: Principal, user_id: str) -> None:
    """Record request activity for *user_id* without clearing its presence metadata."""
    bound_user = principal.user_id
    if bound_user is not None and user_id != bound_user:
        raise OperationError(
            "forbidden",
            f"Token bound to '{bound_user}', cannot heartbeat as '{user_id}'",
        )
    ctx.bus.touch_presence(user_id, session_id=ctx.session_id or "")


def list_presence(
    ctx: OperationContext, principal: Principal, dto: PresenceListRequest
) -> list[UserPresence]:
    """Return every known agent with its computed status."""
    return ctx.bus.users(_effective_timeout(ctx, dto))


def get(
    ctx: OperationContext, principal: Principal, user_id: str, dto: PresenceListRequest
) -> UserPresence:
    """Return one agent's presence, or the 404 the API has always sent.

    The request session selects a session row only when the caller looks up
    itself: another agent's session is not the caller's to name, and a
    bystander lookup keeps the user-level/newest-row fallback.
    """
    session_id = ctx.session_id if principal.user_id == user_id else None
    result = ctx.bus.user_status(user_id, _effective_timeout(ctx, dto), session_id=session_id)
    if result is None:
        raise OperationError("not_found", "agent not found")
    return result
