"""Stream subscription use cases.

The subscribe-time checks, the per-message visibility filter, and the
replay query live here so every streaming adapter applies the same rule.
Event formatting and backpressure stay in the adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from mansio.authz import DM_NAME_EXPECTED, is_private_channel
from mansio.authz import user_involved as _user_involved
from mansio.operations import OperationContext, OperationError
from mansio.operations.validation import invalid_dm_name
from mansio.principal import Principal

if TYPE_CHECKING:
    from collections.abc import Callable

    from mansio_core.types import Message

# Cursor and presence channels; unregistered, so visibility metadata alone
# would not keep them off a bridge.
_SYSTEM_PREFIX = "_system:"


@dataclass(frozen=True, slots=True)
class StreamRequest:
    """Channels and filters of one subscription."""

    channels: list[str]
    exclude_own: bool = False


def validate(ctx: OperationContext, principal: Principal, dto: StreamRequest) -> None:
    """Raise the subscribe-time errors: a bad DM name, then a read denial."""
    for channel in dto.channels:
        if invalid_dm_name(channel):
            raise OperationError("bad_request", f"{DM_NAME_EXPECTED} (got '{channel}')")

    user_id = principal.user_id
    if user_id is not None:
        forbidden = [
            channel
            for channel in dto.channels
            if not ctx.authz.can_read(user_id, channel, session_id=ctx.session_id)
        ]
        if forbidden:
            raise OperationError(
                "forbidden",
                f"Token for '{user_id}' cannot subscribe to: {', '.join(forbidden)}",
            )


def revalidate(
    ctx: OperationContext,
    principal: Principal,
    token_id: str | None,
    token_hash: str | None,
) -> None:
    """Recheck a live subscription's token and account state.

    Authentication normally happens once per request, but an SSE connection
    outlives that request. The adapter calls this before delivering a live or
    replayed event and on each keepalive tick, using the token id and stored
    hash captured at authentication rather than the plaintext token. A missing
    token means it was revoked (including deprovision); a changed hash means
    the token was rotated; a present token still applies its owning account's
    current state. ``last_used_at`` is not refreshed.

    No-op for an adapter without a token store (``--no-auth``) or for a
    connection that predates the token-id state.

    Raises:
        OperationError: ``unauthorized`` if the token was revoked, rotated or
            now identifies another principal, or ``forbidden`` if its account
            is disabled.
    """
    if ctx.token_store is None or token_id is None:
        return

    validation = ctx.token_store.validate_token_id(token_id, token_hash)
    if validation.kind == "disabled":
        raise OperationError("forbidden", "This account is disabled")
    if validation.kind == "invalid":
        raise OperationError("unauthorized", "Token is no longer valid")

    user_id = principal.user_id
    if user_id is None:
        if validation.kind != "supertoken":
            raise OperationError("unauthorized", "Token identity changed")
        return
    if (
        validation.kind != "user"
        or validation.user_id != user_id
        or validation.account_id != principal.account_id
    ):
        raise OperationError("unauthorized", "Token identity changed")


def allows(
    principal: Principal,
    channel: str,
    sender: str,
    exclude_own: bool,
    *,
    session_id: str | None = None,
) -> bool:
    """Whether one message belongs on the subscription.

    *session_id* narrows a directed DM to its target session; without it
    the user-level rule applies.
    """
    user_id = principal.user_id
    if user_id is not None and not _user_involved(user_id, channel, sender, session_id=session_id):
        return False
    return not (exclude_own and sender == user_id)


def subscribe(
    ctx: OperationContext,
    principal: Principal,
    dto: StreamRequest,
    on_message: Callable[[str, Message], None],
) -> list[str]:
    """Validate the request and subscribe every channel.

    *on_message* receives the target channel and the message after the
    visibility filter, from the publisher's thread.
    """
    validate(ctx, principal, dto)

    sub_ids: list[str] = []
    for channel in dto.channels:

        def _callback(message: Message, target: str = channel) -> None:
            if allows(
                principal,
                message.channel,
                message.sender,
                dto.exclude_own,
                session_id=ctx.session_id,
            ):
                on_message(target, message)

        sub_ids.append(ctx.bus.subscribe(channel, _callback))
    return sub_ids


def bridgeable(ctx: OperationContext, channel: str) -> bool:
    """Whether a channel may be bridged to a shared transport such as IRC.

    A bridge writes to a broadcast medium: its members change at any time and
    nobody can filter by recipient. Private-prefix channels (DMs, notebooks,
    memory) and the ``_system:`` namespace are therefore never bridgeable.
    Among the rest only a public channel is: an unregistered one counts as
    public, while a registered private one stays closed no matter who may
    read it, because the transport also holds people this server does not know.

    A backend without a channel store has no visibility record, so every
    channel is treated as public.
    """
    if is_private_channel(channel) or channel.startswith(_SYSTEM_PREFIX):
        return False

    try:
        meta = ctx.bus.get_channel_meta(channel)
    except NotImplementedError:
        # Bus._require_channel_store raises this when the backend has no
        # ChannelStore, and access_allowed(owner=None) then treats every
        # channel as public.
        return True

    return meta is None or meta.visibility == "public"


def subscribe_bridged(
    ctx: OperationContext,
    channels: list[str],
    on_message: Callable[[str, Message], None],
) -> tuple[dict[str, str], list[str]]:
    """Subscribe the channels that :func:`bridgeable` accepts.

    Returns ``(handles, skipped)``, where *handles* maps each bridged channel
    to its subscription id and *skipped* lists the refused channels. There is
    no per-message filter: once a channel is bridged, every message on it
    reaches the transport. No :class:`Principal` is involved, so a privileged
    caller cannot bypass the visibility rule.

    If a subscribe fails partway, the handles built so far are released
    before the error propagates: a caller that never received them could not
    release them, and a reconnect would otherwise duplicate delivery.
    """
    handles: dict[str, str] = {}
    skipped: list[str] = []
    try:
        for channel in dict.fromkeys(channels):
            if not bridgeable(ctx, channel):
                skipped.append(channel)
                continue

            def _callback(message: Message, target: str = channel) -> None:
                on_message(target, message)

            handles[channel] = ctx.bus.subscribe(channel, _callback)
    except Exception:
        unsubscribe(ctx, list(handles.values()))
        raise
    return handles, skipped


def unsubscribe(ctx: OperationContext, sub_ids: list[str]) -> None:
    """Drop every subscription in *sub_ids*."""
    for sub_id in sub_ids:
        ctx.bus.unsubscribe(sub_id)


def replay(
    ctx: OperationContext,
    principal: Principal,
    dto: StreamRequest,
    last_event_id: str,
    limit: int,
) -> list[tuple[str, list[Message], bool]]:
    """Return ``(channel, visible messages, truncated)`` per channel.

    *truncated* is true when the raw query filled *limit*, whether or not
    more rows exist; the caller emits the warning before the channel's
    events, as before.
    """
    result: list[tuple[str, list[Message], bool]] = []
    for channel in dto.channels:
        missed = ctx.bus.query(channel, after=last_event_id, limit=limit)
        truncated = len(missed) >= limit
        visible = [
            m
            for m in missed
            if allows(
                principal,
                m.channel,
                m.sender,
                dto.exclude_own,
                session_id=ctx.session_id,
            )
        ]
        result.append((channel, visible, truncated))
    return result
