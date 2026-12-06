"""Poll-cursor use cases.

A cursor map is ``channel -> message id`` for the caller's ``(user, session)``.
A scoped caller reads and writes only its own map; a privileged caller names
the owner. The session comes from the request context.

Phase 3 of the deprecation window. On a backend with a ``CursorStore`` table
the table is the only store: ``import_legacy_cursors`` folds every legacy
``_system:cursors:<user>[:<session>]`` snapshot into it once at startup
(per-channel max, so it is idempotent and never lowers a position), reads no
longer consult the legacy channels, and authorization refuses new scoped
writes to them. Stored legacy channels and messages are left in place.
Backends without a table keep the legacy channel as the only store and
always read and write it.

The ``legacy_cursor_mirror`` setting (default off) still publishes the
post-merge map to the legacy channel for a rollback to phase 2; reads ignore
it.
"""

from __future__ import annotations

import json

from mansio_core.contracts import CursorGetRequest, CursorPutRequest
from mansio_core.types import is_valid_session_id, is_valid_user_id

from mansio.bus import Bus
from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind

_SNAPSHOT_TYPE = "cursor_snapshot"
_LEGACY_PREFIX = "_system:cursors:"
_CURSOR_PRIVILEGED_KINDS = (PrincipalKind.SUPERTOKEN, PrincipalKind.ADMIN, PrincipalKind.NO_AUTH)
# Cursor snapshots are cumulative and normally compacted. Read a bounded
# window and merge per channel so a backend that cannot honor
# ``order="newest"`` still returns the latest positions instead of the
# oldest snapshot.
_SNAPSHOT_SCAN_LIMIT = 100


def _owner(ctx: OperationContext, principal: Principal, requested: str | None) -> str:
    """Resolve whose cursors are addressed.

    A scoped caller addresses only itself. A privileged caller names the owner;
    a ``NO_AUTH`` caller counts as privileged only where the composition root
    allowed unauthenticated access, as in ``operations.admin.require_admin``.
    """
    if principal.user_id is None and principal.kind not in _CURSOR_PRIVILEGED_KINDS:
        # Fail closed: only the kinds below may name another user. A kind added
        # later (account key, account login) must be granted cursor access here.
        raise OperationError("forbidden", "Cursor endpoints are not available to this credential")
    bound = principal.user_id
    if bound is not None:
        if requested is not None and requested != bound:
            raise OperationError(
                "forbidden", f"Token bound to '{bound}', cannot address cursors of '{requested}'"
            )
        return bound
    if principal.kind is PrincipalKind.NO_AUTH and not ctx.allow_unauthenticated:
        raise OperationError("forbidden", "Cursor endpoints require authentication")
    if not requested:
        raise OperationError("bad_request", "Missing 'user_id'")
    if not is_valid_user_id(requested):
        raise OperationError("bad_request", f"Invalid user_id {requested!r}")
    return requested


def _legacy_channel(user_id: str, session_id: str) -> str:
    channel = f"_system:cursors:{user_id}"
    return f"{channel}:{session_id}" if session_id else channel


def _merge(a: dict[str, str], b: dict[str, str]) -> dict[str, str]:
    """Combine two maps, keeping the larger (later) message id per channel."""
    merged = dict(a)
    for channel, cursor in b.items():
        current = merged.get(channel)
        if current is None or cursor > current:
            merged[channel] = cursor
    return merged


def _read_legacy(ctx: OperationContext, user_id: str, session_id: str) -> dict[str, str]:
    """Return the merged legacy snapshot map, ignoring entries of the wrong shape."""
    return _snapshot_of(ctx.bus, _legacy_channel(user_id, session_id))


def _snapshot_of(bus: Bus, channel: str) -> dict[str, str]:
    """Return the merged snapshot map on *channel*, ignoring entries of the wrong shape.

    A backend that honors ``order="newest"`` needs only the latest snapshot.
    Otherwise reads a bounded window and takes the larger id per channel, so
    the result does not depend on ordering. The query also filters on the
    snapshot type, so a stray message of another type on the cursor channel
    cannot hide the valid snapshots.
    """
    # A backend that honors newest only needs the latest snapshot. The
    # bounded window exists solely for backends that return oldest-first.
    supports_newest = getattr(bus, "supports_newest_order", True)
    messages = bus.query(
        channel,
        limit=1 if supports_newest else _SNAPSHOT_SCAN_LIMIT,
        order="newest",
        msg_type=_SNAPSHOT_TYPE,
    )
    merged: dict[str, str] = {}
    for message in messages:
        try:
            data = json.loads(message.payload)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        for key, value in data.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            current = merged.get(key)
            if current is None or value > current:
                merged[key] = value
    return merged


def import_legacy_cursors(bus: Bus) -> int:
    """Fold every legacy cursor snapshot into the table; return channels folded.

    The count is legacy channels with a readable snapshot, not table rows.

    Per-channel max through ``put_cursors``, so running it again, or after new
    advances, never lowers a stored position. Channels whose name does not
    parse as ``_system:cursors:<user>[:<session>]`` and unreadable snapshots are
    skipped. Does nothing on a backend without a table. Legacy channels and
    messages are not touched.
    """
    if not bus.cursors_supported:
        return 0
    imported = 0
    for channel in bus.channels():
        if not channel.startswith(_LEGACY_PREFIX):
            continue
        user_id, sep, session_id = channel.removeprefix(_LEGACY_PREFIX).partition(":")
        if not is_valid_user_id(user_id):
            continue
        # ``<user>:`` with an empty session is malformed, not the user-level row.
        if sep and not is_valid_session_id(session_id):
            continue
        snapshot = _snapshot_of(bus, channel)
        if snapshot:
            bus.put_cursors(user_id, session_id, snapshot)
            imported += 1
    return imported


def _stored(ctx: OperationContext, user_id: str, session_id: str) -> dict[str, str]:
    """One row's map: the table, or the legacy snapshot on a backend without one."""
    if ctx.bus.cursors_supported:
        return ctx.bus.get_cursors(user_id, session_id)
    return _read_legacy(ctx, user_id, session_id)


def _view(ctx: OperationContext, user_id: str, session_id: str) -> dict[str, str]:
    """The effective map: the session row, filled from the user-level row."""
    effective = _stored(ctx, user_id, session_id)
    if session_id:
        for channel, cursor in _stored(ctx, user_id, "").items():
            effective.setdefault(channel, cursor)
    return effective


def get(ctx: OperationContext, principal: Principal, dto: CursorGetRequest) -> dict[str, str]:
    """Return the caller's effective cursor map."""
    return _view(ctx, _owner(ctx, principal, dto.user_id), ctx.session_id or "")


def put(ctx: OperationContext, principal: Principal, dto: CursorPutRequest) -> dict[str, str]:
    """Merge the posted positions and return the merged map for the caller to adopt.

    The table merge is atomic. The legacy mirror is a best-effort
    read-modify-write like the clients that still write it, so only the table
    guarantees that two writers cannot lose an advance.
    """
    user_id = _owner(ctx, principal, dto.user_id)
    session_id = ctx.session_id or ""

    if ctx.bus.cursors_supported:
        ctx.bus.put_cursors(user_id, session_id, dto.cursors)
        merged = _view(ctx, user_id, session_id)
    else:
        merged = _merge(_view(ctx, user_id, session_id), dto.cursors)

    mirror = not ctx.bus.cursors_supported or (
        ctx.settings is not None and ctx.settings.legacy_cursor_mirror
    )
    if mirror and merged != _read_legacy(ctx, user_id, session_id):
        ctx.bus.publish(
            _legacy_channel(user_id, session_id), user_id, _SNAPSHOT_TYPE, json.dumps(merged)
        )
    return merged
