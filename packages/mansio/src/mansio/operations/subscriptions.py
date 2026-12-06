"""Stream-subscription use cases.

A subscription owns one stream, one delivery mode, one filter and one
cursor. A scoped caller addresses only its own subscriptions; a privileged
caller names the owner. The session comes from the request context.
"""

from __future__ import annotations

from mansio_core.contracts import (
    SubscriptionAdvanceRequest,
    SubscriptionCreateRequest,
    SubscriptionListRequest,
)
from mansio_core.types import Subscription, is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind

_SUBSCRIPTION_PRIVILEGED_KINDS = (
    PrincipalKind.SUPERTOKEN,
    PrincipalKind.ADMIN,
    PrincipalKind.NO_AUTH,
)


def _owner(ctx: OperationContext, principal: Principal, requested: str | None) -> str:
    """Resolve whose subscriptions are addressed.

    A scoped caller addresses only itself. A privileged caller names the
    owner; a ``NO_AUTH`` caller counts as privileged only where the
    composition root allowed unauthenticated access, as in
    ``operations.admin.require_admin``.
    """
    if principal.user_id is None and principal.kind not in _SUBSCRIPTION_PRIVILEGED_KINDS:
        # Fail closed: only the kinds above may name another user. A kind
        # added later must be granted subscription access here explicitly.
        raise OperationError(
            "forbidden", "Subscription endpoints are not available to this credential"
        )
    bound = principal.user_id
    if bound is not None:
        if requested is not None and requested != bound:
            raise OperationError(
                "forbidden",
                f"Token bound to '{bound}', cannot address subscriptions of '{requested}'",
            )
        return bound
    if principal.kind is PrincipalKind.NO_AUTH and not ctx.allow_unauthenticated:
        raise OperationError("forbidden", "Subscription endpoints require authentication")
    if not requested:
        raise OperationError("bad_request", "Missing 'user_id'")
    if not is_valid_user_id(requested):
        raise OperationError("bad_request", f"Invalid user_id {requested!r}")
    return requested


def _unsupported(exc: NotImplementedError) -> OperationError:
    """Map a backend without subscription storage to a wire error."""
    return OperationError(
        "unavailable",
        f"Subscription storage is not supported by this backend: {exc}",
    )


def create(
    ctx: OperationContext, principal: Principal, dto: SubscriptionCreateRequest
) -> Subscription:
    """Create or return the subscription for one stream/mode/filter tuple."""
    user_id = _owner(ctx, principal, dto.user_id)
    if not ctx.authz.can_read(user_id, dto.stream, session_id=ctx.session_id):
        raise OperationError(
            "forbidden",
            f"Token for '{user_id}' cannot subscribe to stream '{dto.stream}'",
        )
    try:
        return ctx.bus.create_or_get_subscription(
            user_id,
            ctx.session_id or "",
            dto.stream,
            dto.mode,
            dto.filter,
        )
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc


def list_subscriptions(
    ctx: OperationContext, principal: Principal, dto: SubscriptionListRequest
) -> list[Subscription]:
    """List the caller's subscriptions for its session (all sessions if none)."""
    user_id = _owner(ctx, principal, dto.user_id)
    try:
        return ctx.bus.list_subscriptions(user_id, ctx.session_id)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc


def get(ctx: OperationContext, principal: Principal, sub_id: str) -> Subscription:
    """Return one subscription owned by the caller."""
    user_id = _owner(ctx, principal, None)
    try:
        sub = ctx.bus.get_subscription(sub_id, user_id)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if sub is None:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return sub


def advance(
    ctx: OperationContext,
    principal: Principal,
    sub_id: str,
    dto: SubscriptionAdvanceRequest,
) -> Subscription:
    """Advance one subscription's cursor; a lower cursor is ignored."""
    user_id = _owner(ctx, principal, dto.user_id)
    try:
        sub = ctx.bus.advance_subscription(sub_id, user_id, dto.cursor)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if sub is None:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return sub


def delete(ctx: OperationContext, principal: Principal, sub_id: str) -> bool:
    """Delete one subscription owned by the caller."""
    user_id = _owner(ctx, principal, None)
    try:
        deleted = ctx.bus.delete_subscription(sub_id, user_id)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if not deleted:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return True
