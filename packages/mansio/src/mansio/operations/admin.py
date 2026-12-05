"""Admin read use cases and the admin session gate.

Every operation requires an :class:`OperationContext` and a
:class:`Principal`, and calls :func:`require_admin` first.  Admin sessions
are the only wire identity for these routes; ``NO_AUTH`` is accepted only
when the composition root allows unauthenticated access.

The functions return store values or small frozen rows.  Response document
assembly stays in the admin view; this module does not import
``mansio``.
"""

from __future__ import annotations

from dataclasses import dataclass

from mansio_core.contracts.admin import AdminConfigUpdate, AdminMessagesQuery
from mansio_core.types import Message, UserPresence

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind
from mansio.settings import ConfigSnapshot, SettingsUpdateError


@dataclass(frozen=True, slots=True)
class ChannelSummary:
    """One row of the admin channel list."""

    name: str
    message_count: int
    sender_count: int
    subscription_count: int
    last_message_time: str | None


@dataclass(frozen=True, slots=True)
class ChannelDetail:
    """Admin detail for one channel with at least one message."""

    name: str
    message_count: int
    senders: list[str]
    msg_types: list[dict]
    last_message_time: str


def require_admin(ctx: OperationContext, principal: Principal) -> None:
    """Raise ``forbidden`` unless *principal* may call an admin endpoint."""
    if principal.kind is PrincipalKind.ADMIN:
        return
    if principal.kind is PrincipalKind.NO_AUTH and ctx.allow_unauthenticated:
        return
    raise OperationError("forbidden", "Admin endpoints require an admin session")


def stats(ctx: OperationContext, principal: Principal) -> dict:
    """Return backend stats plus the number of active subscriptions."""
    require_admin(ctx, principal)
    result = dict(ctx.bus.stats())
    result["active_subscriptions"] = sum(len(ids) for ids in ctx.bus.subscription_counts().values())
    return result


def throughput(ctx: OperationContext, principal: Principal, window_seconds: int = 60) -> list:
    """Return the throughput buckets for *window_seconds*."""
    require_admin(ctx, principal)
    return ctx.bus.metrics.get_throughput(window_seconds)


def channels(
    ctx: OperationContext, principal: Principal, include_system: bool = False
) -> list[ChannelSummary]:
    """Summarize channels from their latest 1000 messages; ``_system:*`` only on request."""
    require_admin(ctx, principal)
    subscriptions = ctx.bus.subscription_counts()
    summaries: list[ChannelSummary] = []
    for name in ctx.bus.channels():
        if not include_system and name.startswith("_system:"):
            continue
        messages = ctx.bus.query(name, limit=1000)
        summaries.append(
            ChannelSummary(
                name=name,
                message_count=len(messages),
                sender_count=len({message.sender for message in messages}),
                subscription_count=len(subscriptions.get(name, [])),
                last_message_time=messages[-1].timestamp if messages else None,
            )
        )
    return summaries


def channel_detail(ctx: OperationContext, principal: Principal, name: str) -> ChannelDetail | None:
    """Return the admin detail for *name*, or ``None`` when it has no messages."""
    require_admin(ctx, principal)
    messages = ctx.bus.query(name, limit=1000)
    if not messages:
        return None
    type_counts: dict[str, int] = {}
    for message in messages:
        type_counts[message.msg_type] = type_counts.get(message.msg_type, 0) + 1
    return ChannelDetail(
        name=name,
        message_count=len(messages),
        senders=sorted({message.sender for message in messages}),
        msg_types=[
            {"msg_type": msg_type, "count": count} for msg_type, count in type_counts.items()
        ],
        last_message_time=messages[-1].timestamp,
    )


def search_messages(
    ctx: OperationContext, principal: Principal, query: AdminMessagesQuery
) -> list[Message]:
    """Return messages matching the admin filter."""
    require_admin(ctx, principal)
    return ctx.bus.search(
        channel=query.channel,
        sender=query.sender,
        msg_type=query.msg_type,
        limit=query.limit,
    )


def subscriptions(ctx: OperationContext, principal: Principal) -> dict[str, list[str]]:
    """Return subscription ids grouped by channel."""
    require_admin(ctx, principal)
    return ctx.bus.subscription_counts()


def backend_info(ctx: OperationContext, principal: Principal) -> dict:
    """Return backend information for the system screen."""
    require_admin(ctx, principal)
    return ctx.bus.info()


def config_snapshot(ctx: OperationContext, principal: Principal) -> ConfigSnapshot:
    """Return the effective configuration assembled at the composition root.

    A composition root without live settings still has an empty snapshot, so
    the admin UI can render the card without special-casing the response.
    """
    require_admin(ctx, principal)
    if ctx.settings is None:
        return ConfigSnapshot(fields=[], audit=[], settings_file="")
    return ctx.settings.snapshot()


def update_config(
    ctx: OperationContext, principal: Principal, dto: AdminConfigUpdate
) -> ConfigSnapshot:
    """Apply an allowlisted live settings patch and return the refreshed view.

    Principal gate: admin session only (or ``NO_AUTH`` when the composition
    root allows it). Unknown and CLI-locked keys are rejected here, not in
    the route.
    """
    require_admin(ctx, principal)
    if ctx.settings is None:
        raise OperationError("not_found", "Live settings are not configured")
    try:
        return ctx.settings.update(dto.values, ctx.session_id or "admin-session")
    except SettingsUpdateError as err:
        raise OperationError(err.kind, err.message) from err


def _presence_rank(presence: UserPresence) -> tuple[bool, str]:
    """Rank one presence row: online first, then the newest ``last_seen``."""
    return presence.status == "online", presence.last_seen


def _effective_timeout(ctx: OperationContext, timeout: int | None) -> int:
    """Resolve an omitted timeout through runtime settings."""
    if timeout is not None:
        return timeout
    return ctx.settings.presence_timeout if ctx.settings is not None else 120


def presence_map(
    ctx: OperationContext, principal: Principal, timeout_seconds: int | None = None
) -> dict[str, UserPresence]:
    """Return presence by user id; backends without presence report none.

    The store keeps one row per ``(user, session)``; the admin view needs
    one answer per user, so the best row wins (online, then newest).
    """
    require_admin(ctx, principal)
    try:
        users = ctx.bus.users(timeout_seconds=_effective_timeout(ctx, timeout_seconds))
    except NotImplementedError:
        return {}
    best: dict[str, UserPresence] = {}
    for user in users:
        current = best.get(user.user_id)
        if current is None or _presence_rank(user) > _presence_rank(current):
            best[user.user_id] = user
    return best


def user_status(ctx: OperationContext, principal: Principal, user_id: str) -> UserPresence | None:
    """Return one user's presence, or ``None`` when the agent is unknown."""
    require_admin(ctx, principal)
    try:
        return ctx.bus.user_status(user_id)
    except NotImplementedError:
        return None
