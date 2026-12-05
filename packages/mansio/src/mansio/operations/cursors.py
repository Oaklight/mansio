"""Poll-cursor use cases.

A cursor map is ``channel -> message id`` for the caller's ``(user, session)``.
A scoped caller reads and writes only its own map; a privileged caller names
the owner. The session comes from the request context.

Two stores can hold a map while clients upgrade: the ``CursorStore`` table
(when the backend has one) and the legacy ``_system:cursors:<user>[:<session>]``
snapshot channel. Reads merge both per channel (the larger message id wins,
ids are time-ordered), then let the user-level map fill channels a session map
lacks, so the first session after an upgrade resumes the old position. A
write updates the table atomically and mirrors the post-merge map to the legacy
channel so a client that still reads only the channel sees every advance.
Backends without a table keep the legacy channel as the only store.

The ``disable_legacy_cursor_mirror`` setting (default off) stops that mirror
once clients have upgraded. Reads still merge the legacy snapshot, so nothing
already written is lost. It applies only where a table exists: without one the
legacy channel is the only store, so skipping it would drop every write.
"""

from __future__ import annotations

import json

from mansio_core.contracts import CursorGetRequest, CursorPutRequest
from mansio_core.types import is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind

_SNAPSHOT_TYPE = "cursor_snapshot"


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
    """Return the newest legacy snapshot, ignoring entries of the wrong shape.

    The query filters on the snapshot type, so a stray message of another type
    on the cursor channel cannot hide the valid snapshot.
    """
    messages = ctx.bus.query(
        _legacy_channel(user_id, session_id), limit=1, order="newest", msg_type=_SNAPSHOT_TYPE
    )
    for message in messages:
        try:
            data = json.loads(message.payload)
        except json.JSONDecodeError:
            return {}
        if not isinstance(data, dict):
            return {}
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}
    return {}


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

    mirror_off = (
        ctx.bus.cursors_supported
        and ctx.settings is not None
        and ctx.settings.disable_legacy_cursor_mirror
    )
    if not mirror_off and merged != _read_legacy(ctx, user_id, session_id):
        ctx.bus.publish(
            _legacy_channel(user_id, session_id), user_id, _SNAPSHOT_TYPE, json.dumps(merged)
        )
    return merged
