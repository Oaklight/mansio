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

import contextlib
import json
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from mansio_core.contracts.admin import (
    ACCOUNT_QUOTA_KEYS,
    AccountQuotaRequest,
    AccountStateRequest,
)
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


@dataclass(frozen=True, slots=True)
class AccountQuotaReport:
    """Outcome of an account quota update."""

    account: dict[str, Any]
    before: dict[str, Any]
    changed: bool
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


def account_set_quota(
    ctx: OperationContext, principal: Principal, dto: AccountQuotaRequest
) -> AccountQuotaReport:
    """Set only the supplied account quotas, then audit the change.

    Admin only. Lowering a quota below current usage denies later work and
    never deletes records. State change precedes the audit event.
    """
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(dto.account_id)
    current = store.get_account(dto.account_id)
    if current is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    before = {key: current[key] for key in ACCOUNT_QUOTA_KEYS}
    outcome = store.set_account_quotas(
        dto.account_id,
        dto.limits,
        actor=_actor(principal),  # type: ignore[arg-type]
    )
    if outcome is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    account, changed = outcome
    report = AccountQuotaReport(account=account, before=before, changed=changed)
    if not changed:
        return report
    after = {key: account[key] for key in ACCOUNT_QUOTA_KEYS}
    try:
        event_id = _write_audit(
            ctx,
            principal,
            "account_quota_set",
            dto.account_id,
            {"before": before, "after": after},
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


def _actor(principal: Principal) -> str:
    """Return the audit actor for *principal*."""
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


AUDIT_FLUSH_DELAY = 0.05


@dataclass(slots=True)
class _QuotaAuditState:
    """One minute's pending denials for an account and quota."""

    minute: int
    count: int = 0
    event_id: str | None = None
    ctx: OperationContext | None = None
    principal: Principal | None = None
    account_id: str = ""
    detail: dict[str, Any] = field(default_factory=dict)
    timer: threading.Timer | None = None


_QUOTA_AUDITS: dict[tuple[int, str, str], _QuotaAuditState] = {}
_QUOTA_AUDIT_LOCK = threading.Lock()


def _quota_audit_key(ctx: OperationContext, account_id: str, quota: str) -> tuple[int, str, str]:
    """Scope a denial counter to one bus, account and quota."""
    return id(ctx.bus), account_id, quota


def _flush_quota_audit_locked(key: tuple[int, str, str], state: _QuotaAuditState) -> None:
    """Publish one event for *state*, unless it was already published."""
    if state.event_id is not None or state.count == 0:
        return
    if state.ctx is None or state.principal is None:
        return
    detail = {**state.detail, "suppressed": state.count - 1}
    with contextlib.suppress(Exception):
        state.event_id = _write_audit(
            state.ctx,
            state.principal,
            "account_quota_denied",
            state.account_id,
            detail,
        )
    if state.timer is not None:
        state.timer.cancel()
        state.timer = None


def flush_quota_audits(keys: tuple[tuple[int, str, str], ...] | None = None) -> None:
    """Flush pending denial events; tests and timers call this explicitly."""
    with _QUOTA_AUDIT_LOCK:
        for key, state in tuple(_QUOTA_AUDITS.items()):
            if keys is not None and key not in keys:
                continue
            _flush_quota_audit_locked(key, state)


def audit_quota_denial(
    ctx: OperationContext,
    principal: Principal,
    account_id: str,
    quota: str,
    detail: dict[str, Any],
) -> None:
    """Count a denial and emit at most one ``account_quota_denied`` per minute.

    A burst is coalesced: the first event carries ``suppressed = N - 1`` for
    the *N* denials in its minute.  A short timer flushes a quiet burst, and
    the first denial of the next minute flushes any still-pending one.
    """
    key = _quota_audit_key(ctx, account_id, quota)
    minute = int(time.time() // 60)
    with _QUOTA_AUDIT_LOCK:
        state = _QUOTA_AUDITS.get(key)
        if state is not None and state.minute != minute:
            _flush_quota_audit_locked(key, state)
            state.minute = minute
            state.count = 0
            state.event_id = None
        if state is None:
            state = _QuotaAuditState(minute=minute, account_id=account_id)
            _QUOTA_AUDITS[key] = state
        state.count += 1
        state.ctx = ctx
        state.principal = principal
        state.detail = dict(detail)
        if state.event_id is None:
            if state.timer is not None:
                state.timer.cancel()
            timer = threading.Timer(AUDIT_FLUSH_DELAY, flush_quota_audits, args=((key,),))
            timer.daemon = True
            state.timer = timer
            timer.start()
