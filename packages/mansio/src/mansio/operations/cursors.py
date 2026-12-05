"""Poll-cursor use cases.

A cursor map is ``channel -> message id`` for the caller's ``(user, session)``.
A scoped caller reads and writes only its own map; a privileged caller names
the owner. The session comes from the request context.

Two stores can hold a map while clients upgrade: the ``CursorStore`` table
(when the backend has one) and the legacy ``_system:cursors:<user>[:<session>]``
snapshot channel. Reads merge both per channel (the larger message id wins,
ids are time-ordered), then let the user-level map fill channels a session map
lacks, so the first session after an upgrade resumes the old position. A
write updates the table atomically. Backends without a table keep the legacy
channel as the only store and always write it.

Phase 2 of the deprecation window: with a table, the post-merge map is
mirrored to the legacy channel only when the ``legacy_cursor_mirror`` setting
is on (default off, a rollback switch for clients that still read only the
channel). Reads always merge the legacy snapshot, so nothing already written
is lost.
"""

from __future__ import annotations

import json

from mansio_core.contracts import CursorGetRequest, CursorPutRequest
from mansio_core.types import is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind

_SNAPSHOT_TYPE = "cursor_snapshot"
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
    """Return the merged legacy snapshot map, ignoring entries of the wrong shape.

    A backend that honors ``order="newest"`` needs only the latest snapshot.
    Otherwise reads a bounded window and takes the larger id per channel, so
    the result does not depend on ordering. The query also filters on the
    snapshot type, so a stray message of another type on the cursor channel
    cannot hide the valid snapshots.
    """
    # A backend that honors newest only needs the latest snapshot. The
    # bounded window exists solely for backends that return oldest-first.
    supports_newest = getattr(ctx.bus, "supports_newest_order", True)
    messages = ctx.bus.query(
        _legacy_channel(user_id, session_id),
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


def _stored(ctx: OperationContext, user_id: str, session_id: str) -> dict[str, str]:
    """One row's map: the table (when present) merged with the legacy snapshot."""
    legacy = _read_legacy(ctx, user_id, session_id)
    if ctx.bus.cursors_supported:
        return _merge(ctx.bus.get_cursors(user_id, session_id), legacy)
    return legacy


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
