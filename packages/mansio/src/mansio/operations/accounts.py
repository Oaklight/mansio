"""Account use cases: read, disable and enable, with an audit event.

Admin only (:func:`mansio.operations.admin.require_admin`).  An account is
``disabled`` in the token store, which then refuses every token of that
account (``TokenStore.validate_detailed``); nothing else is touched, so
enabling restores access with no other change.  State changes first and the
audit event second: if the audit write fails, the change stays applied and
the report says so (``audit_error``), and the account row's
``state_changed_at/by`` is the durable record.

Audit events go to ``_system:audit`` with ``msg_type`` equal to the event name,
a JSON payload ``{event, account_id, actor, at, detail}`` and
``metadata = {audit_version: 1, account_id, event}``.  ``schema_version`` is not
set: it would opt the message into v1 tag validation, and an audit event is
not a tagged task message.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from mansio_core.contracts.admin import AccountStateRequest
from mansio_core.types import is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.operations.admin import require_admin
from mansio.principal import Principal

AUDIT_CHANNEL = "_system:audit"
AUDIT_VERSION = 1


@dataclass(frozen=True, slots=True)
class AccountStateReport:
    """Outcome (or dry-run plan) of a disable or enable."""

    account: dict[str, Any]
    previous_state: str
    changed: bool
    dry_run: bool = False
    tokens_affected: int = 0
    audit_event_id: str | None = None
    audit_error: str | None = None


def _store(ctx: OperationContext):
    store = ctx.token_store
    if store is None:
        raise OperationError("not_found", "Token store is not configured")
    return store


def _check_id(account_id: str) -> None:
    if not is_valid_user_id(account_id):
        raise OperationError(
            "bad_request",
            "account_id must be 3-64 chars, lowercase alphanumeric + hyphens",
        )


def account_list(ctx: OperationContext, principal: Principal) -> list[dict[str, Any]]:
    """Return every account, including ones only tokens reference."""
    require_admin(ctx, principal)
    return _store(ctx).list_accounts()


def account_get(ctx: OperationContext, principal: Principal, account_id: str) -> dict[str, Any]:
    """Return one account or raise ``not_found``."""
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(account_id)
    account = store.get_account(account_id)
    if account is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    return account


def account_disable(
    ctx: OperationContext, principal: Principal, dto: AccountStateRequest
) -> AccountStateReport:
    """Disable an account; a repeat call is a no-op that keeps the first reason."""
    return _set_state(ctx, principal, dto, "disabled", "account_disabled")


def account_enable(
    ctx: OperationContext, principal: Principal, dto: AccountStateRequest
) -> AccountStateReport:
    """Enable an account; a repeat call is a no-op."""
    return _set_state(ctx, principal, dto, "active", "account_enabled")


def _actor(principal: Principal) -> str:
    return principal.user_id or principal.kind.value


def _set_state(
    ctx: OperationContext,
    principal: Principal,
    dto: AccountStateRequest,
    state: str,
    event: str,
) -> AccountStateReport:
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(dto.account_id)
    current = store.get_account(dto.account_id)
    if current is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    previous = current["state"]
    changed = previous != state
    if dto.dry_run or not changed:
        return AccountStateReport(
            account=current,
            previous_state=previous,
            changed=changed,
            dry_run=dto.dry_run,
            tokens_affected=current["token_count"],
        )

    outcome = store.set_account_state(
        dto.account_id,
        state,
        reason=dto.reason,
        actor=_actor(principal),  # type: ignore[arg-type]
    )
    if outcome is None:  # the account vanished between the read and the write
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    account, applied = outcome
    if not applied:
        # Another writer already set this state between our read and write;
        # its reason stays and it wrote the audit event.
        return AccountStateReport(
            account=account,
            previous_state=account["state"],
            changed=False,
            tokens_affected=account["token_count"],
        )
    report = AccountStateReport(
        account=account,
        previous_state=previous,
        changed=True,
        tokens_affected=account["token_count"],
    )
    try:
        event_id = _write_audit(
            ctx,
            principal,
            event,
            dto.account_id,
            {"reason": dto.reason, "previous": previous},
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


def _write_audit(
    ctx: OperationContext,
    principal: Principal,
    event: str,
    account_id: str,
    detail: dict[str, Any],
) -> str:
    """Append one account audit event to ``_system:audit``."""
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": principal.user_id,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
        },
        sort_keys=True,
    )
    return ctx.bus.publish(
        AUDIT_CHANNEL,
        "_system",
        event,
        payload,
        metadata={"audit_version": AUDIT_VERSION, "account_id": account_id, "event": event},
    )
