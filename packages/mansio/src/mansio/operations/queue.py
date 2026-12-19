"""Queue use cases.

The scoped caller is always the claimer; a privileged caller must name one
in the body. Status and ack hide a message the caller may not read behind
the same answer a message without state gets.
"""

from __future__ import annotations

from mansio_core.contracts import QueueAckRequest, QueueClaimRequest, QueueStatusRequest
from mansio_core.types import ClaimResult

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal


def _claimed_by(principal: Principal, from_body: str | None) -> str:
    """Resolve the claimer: the scoped caller, or an explicit body value."""
    user_id = principal.user_id
    if user_id is not None:
        return user_id
    if not from_body:
        raise OperationError("bad_request", "Missing 'claimed_by'")
    return from_body


def claim(
    ctx: OperationContext, principal: Principal, dto: QueueClaimRequest
) -> ClaimResult | None:
    """Claim the oldest unclaimed or lease-expired message.

    ``dto.message_id`` / ``dto.assignee`` narrow which message is eligible.
    The channel check runs first, and a message in another channel is never
    matched, so a selector cannot reach into a channel the caller cannot claim.

    A task routed to a user is claimed only by that user. For a scoped caller:
    ``assignee`` may only name itself (403 otherwise), and every claim, the
    default oldest-first one and ``message_id`` alike, skips or refuses a
    message whose ``metadata.assignee`` is someone else's, as if it did not
    exist (nothing about it is revealed). Unassigned messages stay open to
    everyone. A privileged caller may dispatch for any assignee and may claim
    any message.
    """
    claimed_by = _claimed_by(principal, dto.claimed_by)

    user_id = principal.user_id
    if user_id is not None:
        denial = ctx.authz.claim_denial(user_id, dto.channel)
        if denial:
            raise OperationError("forbidden", denial)
        if dto.assignee is not None and dto.assignee != user_id:
            raise OperationError(
                "forbidden", f"Token for '{user_id}' cannot claim tasks assigned to another user"
            )

    try:
        meta = ctx.bus.get_channel_meta(dto.channel)
    except NotImplementedError:
        meta = None
    if meta is not None and meta.type != "queue":
        raise OperationError(
            "bad_request",
            f"Channel '{dto.channel}' is a {meta.type} stream; only queue streams can be claimed",
        )

    try:
        return ctx.bus.queue_claim(
            dto.channel,
            claimed_by,
            lease_seconds=dto.lease_seconds,
            message_id=dto.message_id,
            assignee=dto.assignee,
            owner=user_id,
        )
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc


def ack(ctx: OperationContext, principal: Principal, dto: QueueAckRequest) -> ClaimResult | None:
    """Acknowledge a claimed message; ``None`` means not acknowledged."""
    claimed_by = _claimed_by(principal, dto.claimed_by)

    user_id = principal.user_id
    if user_id is not None:
        message = ctx.bus.get_message(dto.message_id)
        if message is not None and not ctx.authz.can_read(user_id, message.channel):
            # Same answer as "not claimed by you": an unauthorized caller
            # learns nothing about the message's existence.
            return None

    return ctx.bus.queue_ack(dto.message_id, claimed_by)


def status(ctx: OperationContext, principal: Principal, dto: QueueStatusRequest) -> dict | None:
    """Queue state of one message; ``None`` hides denial and absence alike."""
    user_id = principal.user_id
    if user_id is not None:
        message = ctx.bus.get_message(dto.message_id)
        if message is not None and not ctx.authz.can_read(user_id, message.channel):
            # Same body as a message without queue state, so the answer does
            # not confirm that a private message exists.
            return None

    return ctx.bus.queue_status(dto.message_id)
