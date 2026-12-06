"""Message use cases: publish, query, delete, cleanup, compact.

Each operation takes an :class:`OperationContext`, a required
:class:`Principal`, and a request DTO. It applies the channel and ACL
rules, calls the Bus, and returns a small outcome or raises
:class:`OperationError`. An adapter maps the outcome to the wire and the
error to a status; it performs no policy itself.
"""

from __future__ import annotations

import fnmatch
import sqlite3
import threading
import time
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING

from mansio_core.contracts import (
    AdminCleanupRequest,
    AdminCleanupResult,
    AdminCompactRequest,
    AdminCompactResult,
    PublishRequest,
    QueryRequest,
)
from mansio_core.types import Message, split_namespace_stream

from mansio._vendor.structlog import get_logger
from mansio.authz import DM_NAME_EXPECTED, dm_participants, dm_target_session
from mansio.authz import user_involved as _user_involved
from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_operations
from mansio.operations.validation import (
    invalid_dm_name,
    validate_channel_name,
    validate_control_metadata,
)
from mansio.principal import Principal

if TYPE_CHECKING:
    from mansio.token_store import TokenStore


@dataclass(frozen=True, slots=True)
class PublishOutcome:
    """Result of :func:`publish`."""

    message_id: str
    warning: str | None = None


@dataclass(frozen=True, slots=True)
class QueryOutcome:
    """Result of :func:`query`; the adapter derives ``count`` and ``has_more``."""

    messages: list[Message]
    total: int


@dataclass(frozen=True, slots=True)
class DeleteMessageRequest:
    """Arguments of ``DELETE /v1/messages/<id>``."""

    message_id: str


@dataclass(frozen=True, slots=True)
class DeleteMessageOutcome:
    """Result of :func:`delete_message`."""

    message_id: str


def require_privileged(principal: Principal) -> None:
    """Raise ``forbidden`` unless *principal* is not bound to one user."""
    if not principal.is_privileged:
        raise OperationError("forbidden", "Admin endpoints require a supertoken")


def _dm_unregistered_warning(bus: Bus, channel: str, sender: str) -> str | None:
    """Return a warning string if a DM targets an unregistered agent."""
    participants = dm_participants(channel)
    if participants is None:
        return None
    other = participants[0] if participants[1] == sender else participants[1]
    # The fourth segment is a session of the second participant only. It
    # describes the target when the first participant sends, not the peer a
    # target-session reply is addressed back to.
    target_session = dm_target_session(channel) if sender == participants[0] else None
    try:
        if target_session is None:
            status = bus.user_status(other)
        else:
            status = bus.user_status(other, session_id=target_session)
    except NotImplementedError:
        return None
    if status is None:
        if target_session is None:
            return f"target agent '{other}' is not registered; message stored but may never be read"
        return (
            f"target session '{target_session}' of agent '{other}' is not registered; "
            "message stored but may never be read"
        )
    return None


def _match_channels(channels: list[str], pattern: str) -> list[str]:
    """Match channel names against a glob-like pattern (``*`` is a wildcard)."""
    return [channel for channel in channels if fnmatch.fnmatch(channel, pattern)]


logger = get_logger(__name__)

_PUBLISH_LOCK = threading.Lock()
_PUBLISH_WINDOWS: weakref.WeakKeyDictionary[TokenStore, dict[str, tuple[int, int]]] = (
    weakref.WeakKeyDictionary()
)
MAX_PUBLISH_WINDOWS = 1024
PUBLISH_WINDOW_PRUNE_INTERVAL = 60.0
_next_publish_prune = 0.0
_next_shared_prune = 0.0


def _publish_limit(ctx: OperationContext, principal: Principal, channel: str) -> int | None:
    """Return the account's per-minute publish limit, or None when none applies."""
    store = ctx.token_store
    if store is None or principal.account_id is None or channel.startswith("_system:"):
        return None
    account = store.get_account(principal.account_id)
    return None if account is None else account["max_publish_per_minute"]


def _publish_window_key(ctx: OperationContext, principal: Principal) -> tuple[TokenStore, str]:
    """Key a counter by store object and account, not by runtime session."""
    store = ctx.token_store
    account_id = principal.account_id
    assert store is not None and account_id is not None
    return store, account_id


def _prune_publish_windows_locked(minute: int) -> None:
    """Drop old minutes and cap maps; callers hold ``_PUBLISH_LOCK``."""
    for store, windows in tuple(_PUBLISH_WINDOWS.items()):
        for account, (window, _) in tuple(windows.items()):
            if window != minute:
                del windows[account]
        if not windows:
            _PUBLISH_WINDOWS.pop(store, None)
    total = sum(len(windows) for windows in _PUBLISH_WINDOWS.values())
    while total > MAX_PUBLISH_WINDOWS:
        for _store, windows in tuple(_PUBLISH_WINDOWS.items()):
            account = next(iter(windows))
            del windows[account]
            total -= 1
            break
        else:
            break


_QUOTA = "max_publish_per_minute"


_SHARED_WINDOW_METHODS = ("reserve_quota_window", "release_quota_window", "prune_quota_windows")
SHARED_WARNING_INTERVAL = 60.0
_next_shared_warning = 0.0


def _shared_window_store(ctx: OperationContext) -> TokenStore | None:
    """Return the token store only when it has the whole shared-window capability.

    Reserve, release and prune are one capability: a store that offers only
    some of them (an older or partial implementation) uses the per-process
    counter instead of failing halfway through a publish.
    """
    store = ctx.token_store
    if store is not None and all(hasattr(store, name) for name in _SHARED_WINDOW_METHODS):
        return store
    return None


def _warn_shared_unavailable(message: str) -> None:
    """Log a shared-window problem at most once per interval.

    A stuck database would otherwise log on every publish.
    """
    global _next_shared_warning
    now = time.monotonic()
    with _PUBLISH_LOCK:
        if now < _next_shared_warning:
            return
        _next_shared_warning = now + SHARED_WARNING_INTERVAL
    logger.warning(message)


def _reserve_publish_slot(
    ctx: OperationContext, principal: Principal, limit: int, now: float
) -> tuple[bool, int, bool]:
    """Reserve one slot in the current fixed window, or return retry seconds.

    Returns ``(allowed, retry_after, shared)``; ``shared`` says which counter
    holds the slot, so a failed publish releases the same one.

    The counter lives in the token store's database (``quota_windows``), so
    server processes sharing it enforce one limit. A token store without the
    full shared-window capability (reserve, release and prune), or a database
    error, falls back to this process's own counter: the limit then degrades
    to per process instead of failing publishes.
    """
    minute = int(now // 60)
    shared = _shared_window_store(ctx)
    if shared is not None:
        account_id = principal.account_id
        assert account_id is not None
        _prune_shared_windows(shared, minute)
        try:
            allowed = shared.reserve_quota_window(account_id, _QUOTA, minute, limit)
        except sqlite3.Error:
            _warn_shared_unavailable(
                "shared publish window unavailable; using the per-process counter"
            )
        else:
            return allowed, 0 if allowed else max(1, 60 - int(now % 60)), True
    allowed, retry_after = _reserve_local_publish_slot(ctx, principal, limit, now)
    return allowed, retry_after, False


def _prune_shared_windows(store: TokenStore, minute: int) -> None:
    """Drop old windows from the shared table, at most once per prune interval.

    Best effort: a failed prune must not turn into a fallback or an error for
    the publish that happened to trigger it.
    """
    global _next_shared_prune
    monotonic = time.monotonic()
    with _PUBLISH_LOCK:
        if monotonic < _next_shared_prune:
            return
        _next_shared_prune = monotonic + PUBLISH_WINDOW_PRUNE_INTERVAL
    try:
        store.prune_quota_windows(_QUOTA, minute)
    except sqlite3.Error:
        _warn_shared_unavailable("shared publish window prune failed")


def _reserve_local_publish_slot(
    ctx: OperationContext, principal: Principal, limit: int, now: float
) -> tuple[bool, int]:
    """Reserve a slot in this process's fixed window."""
    global _next_publish_prune
    store, account_id = _publish_window_key(ctx, principal)
    minute = int(now // 60)
    with _PUBLISH_LOCK:
        monotonic = time.monotonic()
        if monotonic >= _next_publish_prune:
            _prune_publish_windows_locked(minute)
            _next_publish_prune = monotonic + PUBLISH_WINDOW_PRUNE_INTERVAL
        windows = _PUBLISH_WINDOWS.setdefault(store, {})
        window, count = windows.get(account_id, (minute, 0))
        if window != minute:
            count = 0
        if count >= limit:
            return False, max(1, 60 - int(now % 60))
        windows[account_id] = (minute, count + 1)
        return True, 0


def _release_publish_slot(
    ctx: OperationContext, principal: Principal, now: float, *, shared: bool
) -> None:
    """Release a reservation when the publish itself fails."""
    store = _shared_window_store(ctx)
    if shared and store is not None and principal.account_id is not None:
        try:
            store.release_quota_window(principal.account_id, _QUOTA, int(now // 60))
        except sqlite3.Error:
            _warn_shared_unavailable("shared publish window release failed")
        return
    _release_local_publish_slot(ctx, principal, now)


def _release_local_publish_slot(ctx: OperationContext, principal: Principal, now: float) -> None:
    """Release this process's counter slot, if one was taken."""
    store, account_id = _publish_window_key(ctx, principal)
    minute = int(now // 60)
    with _PUBLISH_LOCK:
        windows = _PUBLISH_WINDOWS.get(store)
        if windows is None:
            return
        window, count = windows.get(account_id, (minute, 0))
        if window == minute and count > 0:
            windows[account_id] = (minute, count - 1)


def publish(ctx: OperationContext, principal: Principal, dto: PublishRequest) -> PublishOutcome:
    """Validate the channel, metadata, and sender, publish, and compute the DM warning."""
    validate_channel_name(dto.channel, token_store=ctx.token_store)
    validate_control_metadata(dto.metadata, principal=principal, sender=dto.sender)

    if split_namespace_stream(dto.channel) is not None:
        try:
            meta = ctx.bus.get_channel_meta(dto.channel)
        except NotImplementedError:
            meta = None
        if meta is None:
            raise OperationError("not_found", f"Stream '{dto.channel}' not found")

    user_id = principal.user_id
    if user_id is not None:
        if dto.sender != user_id:
            raise OperationError(
                "forbidden", f"Token bound to '{user_id}', cannot publish as '{dto.sender}'"
            )
        denial = ctx.authz.publish_denial(
            user_id, dto.channel, dto.msg_type, session_id=ctx.session_id
        )
        if denial:
            raise OperationError("forbidden", denial)

    limit = _publish_limit(ctx, principal, dto.channel)
    reserved = False
    shared_slot = False
    now = time.time()
    if limit is not None:
        allowed, retry_after, shared_slot = _reserve_publish_slot(ctx, principal, limit, now)
        if not allowed:
            account_id = principal.account_id
            assert account_id is not None
            account_operations.audit_quota_denial(
                ctx,
                principal,
                account_id,
                "max_publish_per_minute",
                {
                    "quota": "max_publish_per_minute",
                    "limit": limit,
                    "current": limit,
                    "operation": "publish",
                },
            )
            raise OperationError(
                "rate_limited",
                f"max_publish_per_minute quota exceeded for account '{account_id}': "
                f"{limit}/{limit}",
                retry_after=retry_after,
            )
        reserved = True

    try:
        message_id = ctx.bus.publish(
            channel=dto.channel,
            sender=dto.sender,
            msg_type=dto.msg_type,
            payload=dto.payload,
            metadata=dto.metadata,
            queue=True if dto.queue else None,
            parent_id=dto.parent_id,
            intent=dto.intent,
        )
    except BaseException as exc:
        if reserved:
            _release_publish_slot(ctx, principal, now, shared=shared_slot)
        if not isinstance(exc, ValueError):
            raise
        message = str(exc)
        kind = "not_found" if "not found" in message else "bad_request"
        raise OperationError(kind, message) from exc

    return PublishOutcome(
        message_id=message_id,
        warning=_dm_unregistered_warning(ctx.bus, dto.channel, dto.sender),
    )


def query(ctx: OperationContext, principal: Principal, dto: QueryRequest) -> QueryOutcome:
    """Check read access, query the channel, and filter to visible messages."""
    if invalid_dm_name(dto.channel):
        raise OperationError("bad_request", DM_NAME_EXPECTED)

    user_id = principal.user_id
    if user_id is not None and not ctx.authz.can_read(
        user_id, dto.channel, session_id=ctx.session_id
    ):
        raise OperationError(
            "forbidden", f"Token for '{user_id}' cannot query channel '{dto.channel}'"
        )

    messages = ctx.bus.query(
        dto.channel,
        after=dto.after,
        limit=dto.limit,
        msg_type=dto.msg_type,
        order=dto.order,
        thread_id=dto.thread_id,
        intent=dto.intent,
        offset=dto.offset,
        kind=dto.kind,
        project=dto.project,
        task=dto.task,
        assignee=dto.assignee,
        reviewer=dto.reviewer,
        schema_version=dto.schema_version,
    )
    if user_id is not None:
        messages = [
            m
            for m in messages
            if _user_involved(user_id, m.channel, m.sender, session_id=ctx.session_id)
        ]

    return QueryOutcome(messages=messages, total=ctx.bus.message_count(dto.channel))


def delete_message(
    ctx: OperationContext, principal: Principal, dto: DeleteMessageRequest
) -> DeleteMessageOutcome:
    """Delete one message, enforcing the scoped-token ownership rule."""
    user_id = principal.user_id
    if user_id is not None:
        found = ctx.bus.get_message(dto.message_id)
        if found is None:
            raise OperationError("not_found", f"Message '{dto.message_id}' not found")
        if not ctx.authz.can_delete_message(user_id, found):
            raise OperationError(
                "forbidden",
                f"Token for '{user_id}' cannot delete messages from sender '{found.sender}'",
            )

    if not ctx.bus.delete_message(dto.message_id):
        raise OperationError("not_found", f"Message '{dto.message_id}' not found")
    return DeleteMessageOutcome(message_id=dto.message_id)


def cleanup(
    ctx: OperationContext, principal: Principal, dto: AdminCleanupRequest
) -> AdminCleanupResult:
    """Delete every non-system channel matching *dto.pattern*."""
    require_privileged(principal)

    matched = _match_channels(ctx.bus.channels(detail=False), dto.pattern)
    # Protect system channels from bulk deletion.
    matched = [channel for channel in matched if not channel.startswith("_system:")]

    if dto.older_than:
        try:
            detail_list = ctx.bus.channels_detail()
        except NotImplementedError:
            detail_list = []
        detail_map = {detail["name"]: detail for detail in detail_list}
        matched = [
            channel
            for channel in matched
            if channel in detail_map
            and detail_map[channel].get("last_activity", "") < dto.older_than
        ]

    total_deleted = 0
    channels_deleted: list[str] = []
    for channel in matched:
        total_deleted += ctx.bus.delete_channel(channel)
        channels_deleted.append(channel)

    return AdminCleanupResult(
        channels_deleted=len(channels_deleted),
        messages_deleted=total_deleted,
        channels=channels_deleted,
    )


def compact(
    ctx: OperationContext, principal: Principal, dto: AdminCompactRequest
) -> AdminCompactResult:
    """Compact one channel."""
    require_privileged(principal)
    removed = ctx.bus.compact(
        dto.channel,
        max_messages=dto.max_messages,
        keep_latest_per_sender=dto.keep_latest_per_sender,
    )
    return AdminCompactResult(channel=dto.channel, messages_removed=removed)
