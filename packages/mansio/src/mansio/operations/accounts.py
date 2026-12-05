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
import weakref
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from mansio_core.contracts.admin import (
    ACCOUNT_QUOTA_KEYS,
    AccountQuotaRequest,
    AccountStateRequest,
)
from mansio_core.types import is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.operations.admin import require_admin
from mansio.principal import Principal

if TYPE_CHECKING:
    from mansio.bus import Bus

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
    try:
        outcome = store.set_account_quotas(
            dto.account_id,
            dto.limits,
            actor=_actor(principal),  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc
    if outcome is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    account, changed = outcome
    report = AccountQuotaReport(account=account, before=before, changed=changed)
    if not changed:
        return report
    after = {key: account[key] for key in ACCOUNT_QUOTA_KEYS}
    try:
        event_id = _write_audit(
            ctx.bus,
            principal.user_id,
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
            ctx.bus,
            principal.user_id,
            event,
            dto.account_id,
            {"reason": dto.reason, "previous": previous},
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


def _write_audit(
    bus: Bus,
    actor: str | None,
    event: str,
    account_id: str,
    detail: dict[str, Any],
) -> str:
    """Append one account audit event to ``_system:audit``."""
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": actor,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
        },
        sort_keys=True,
    )
    return bus.publish(
        AUDIT_CHANNEL,
        "_system",
        event,
        payload,
        metadata={"audit_version": AUDIT_VERSION, "account_id": account_id, "event": event},
    )


AUDIT_FLUSH_DELAY = 0.05
MAX_PENDING_QUOTA_AUDITS = 1024
QUOTA_AUDIT_TTL = 300.0
_NO_DEADLINE = float("inf")


def _next_minute_deadline() -> float:
    """Monotonic time of the next wall-clock minute boundary."""
    return time.monotonic() + (60.0 - time.time() % 60.0)


@dataclass(frozen=True, slots=True)
class _PendingQuotaAudit:
    """One reserved burst; ``previous_reported`` is restored on write failure."""

    bus_ref: weakref.ReferenceType[Bus]
    state: _QuotaAuditState
    count: int
    previous_reported: int
    detail: dict[str, Any]


@dataclass(slots=True)
class _QuotaAuditState:
    """One minute's denials for an account and quota.

    The bus is held weakly: a state must never keep an OperationContext,
    Principal or Bus alive. ``reported`` covers denials already published or
    reserved for publication; ``count - reported`` is carried to the next
    minute so a denial arriving during an in-flight flush is not lost.
    """

    minute: int
    account_id: str
    actor: str | None
    bus_ref: weakref.ReferenceType[Bus]
    touched: float
    due: float = _NO_DEADLINE
    count: int = 0
    reported: int = 0
    event_id: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)
    in_flight: bool = False


_QUOTA_AUDITS: weakref.WeakKeyDictionary[Bus, dict[tuple[str, str], _QuotaAuditState]] = (
    weakref.WeakKeyDictionary()
)
_QUOTA_AUDIT_LOCK = threading.Lock()
_QUOTA_AUDIT_WAKE = threading.Event()
_QUOTA_AUDIT_WORKER: threading.Thread | None = None


def _start_quota_audit_worker_locked() -> None:
    """Start the one daemon flusher; callers hold ``_QUOTA_AUDIT_LOCK``."""
    global _QUOTA_AUDIT_WORKER
    if _QUOTA_AUDIT_WORKER is None:
        worker = threading.Thread(
            target=_quota_audit_worker_loop,
            name="mansio-quota-audit",
            daemon=True,
        )
        _QUOTA_AUDIT_WORKER = worker
        worker.start()


def _prune_quota_audits_locked(now: float) -> None:
    """Drop expired or excess states; callers hold ``_QUOTA_AUDIT_LOCK``."""
    total = 0
    for bus, states in tuple(_QUOTA_AUDITS.items()):
        for key, state in tuple(states.items()):
            if state.in_flight or state.count > state.reported:
                total += 1
                continue
            if now - state.touched > QUOTA_AUDIT_TTL:
                states.pop(key, None)
            else:
                total += 1
        if not states:
            _QUOTA_AUDITS.pop(bus, None)
    while total > MAX_PENDING_QUOTA_AUDITS:
        candidates = [
            (state.touched, bus, key)
            for bus, states in _QUOTA_AUDITS.items()
            for key, state in states.items()
            if not state.in_flight and state.count == state.reported
        ]
        if not candidates:
            break
        _, bus, key = min(candidates, key=lambda candidate: candidate[0])
        _QUOTA_AUDITS[bus].pop(key)
        total -= 1


def _pending_quota_audit_locked(state: _QuotaAuditState) -> _PendingQuotaAudit | None:
    """Reserve one burst for publishing; callers hold the lock."""
    if state.in_flight or state.event_id is not None or state.count <= state.reported:
        return None
    state.in_flight = True
    previous_reported = state.reported
    state.reported = state.count
    return _PendingQuotaAudit(
        bus_ref=state.bus_ref,
        state=state,
        count=state.count,
        previous_reported=previous_reported,
        detail={**state.detail, "suppressed": state.count - 1},
    )


def _publish_quota_audit(pending: _PendingQuotaAudit) -> None:
    """Publish a reserved burst outside the lock, then clear its in-flight flag."""
    bus = pending.bus_ref()
    event_id = None
    if bus is not None:
        with contextlib.suppress(Exception):
            event_id = _write_audit(
                bus,
                pending.state.actor,
                "account_quota_denied",
                pending.state.account_id,
                pending.detail,
            )
    with _QUOTA_AUDIT_LOCK:
        state = pending.state
        state.in_flight = False
        if event_id is not None:
            state.event_id = event_id
            if state.count > state.reported:
                # Denials arrived during the publish. This minute's event is
                # written, so they flush at the next minute boundary even if no
                # further denial comes (the worker rolls them into a new window).
                state.due = _next_minute_deadline()
            else:
                state.detail = {}
                state.due = _NO_DEADLINE
        else:
            state.reported = pending.previous_reported
            state.due = time.monotonic() + AUDIT_FLUSH_DELAY
    _QUOTA_AUDIT_WAKE.set()


def _roll_carry_locked(
    states: dict[tuple[str, str], _QuotaAuditState],
    key: tuple[str, str],
    state: _QuotaAuditState,
    now: float,
) -> _QuotaAuditState:
    """Replace a published window by a new one holding its unreported denials."""
    carried = _QuotaAuditState(
        minute=int(time.time() // 60),
        account_id=state.account_id,
        actor=state.actor,
        bus_ref=state.bus_ref,
        touched=now,
        due=now,
        count=state.count - state.reported,
        detail=state.detail,
    )
    states[key] = carried
    return carried


def _take_due_quota_audits_locked() -> tuple[list[_PendingQuotaAudit], float]:
    """Reserve due bursts and return the earliest remaining deadline."""
    now = time.monotonic()
    pending: list[_PendingQuotaAudit] = []
    next_deadline = _NO_DEADLINE
    with _QUOTA_AUDIT_LOCK:
        for states in tuple(_QUOTA_AUDITS.values()):
            for key, state in tuple(states.items()):
                if (
                    state.due <= now
                    and state.event_id is not None
                    and not state.in_flight
                    and state.count > state.reported
                ):
                    state = _roll_carry_locked(states, key, state, now)
                if state.due <= now:
                    reserved = _pending_quota_audit_locked(state)
                    if reserved is not None:
                        pending.append(reserved)
                if state.count > state.reported and not state.in_flight:
                    next_deadline = min(next_deadline, state.due)
    return pending, next_deadline


def _quota_audit_worker_loop() -> None:
    """Flush audits whose quiet-period deadline has passed; one daemon thread."""
    while True:
        _QUOTA_AUDIT_WAKE.clear()
        pending, next_deadline = _take_due_quota_audits_locked()
        for reserved in pending:
            _publish_quota_audit(reserved)
        wait_seconds = (
            None if next_deadline == _NO_DEADLINE else max(0.0, next_deadline - time.monotonic())
        )
        _QUOTA_AUDIT_WAKE.wait(wait_seconds)


def flush_quota_audits(
    target: tuple[weakref.ReferenceType[Bus], tuple[str, str]] | None = None,
) -> None:
    """Flush pending denial events; tests call this explicitly."""
    pending: list[_PendingQuotaAudit] = []
    with _QUOTA_AUDIT_LOCK:
        for states in tuple(_QUOTA_AUDITS.values()):
            for key, state in tuple(states.items()):
                if target is not None and (state.bus_ref != target[0] or key != target[1]):
                    continue
                reserved = _pending_quota_audit_locked(state)
                if reserved is not None:
                    pending.append(reserved)
    for reserved in pending:
        _publish_quota_audit(reserved)


def audit_quota_denial(
    ctx: OperationContext,
    principal: Principal,
    account_id: str,
    quota: str,
    detail: dict[str, Any],
) -> None:
    """Count a denial and emit at most one ``account_quota_denied`` per minute.

    Each denial re-arms a shared quiet-period deadline, so a spread burst
    produces one event with ``suppressed = N - 1``. Denials that arrive during
    an in-flight publish are carried into the next minute instead of being
    dropped; no per-denial timer or thread is created.
    """
    key = (account_id, quota)
    minute = int(time.time() // 60)
    touched = time.monotonic()
    pending = None
    with _QUOTA_AUDIT_LOCK:
        states = _QUOTA_AUDITS.setdefault(ctx.bus, {})
        state = states.get(key)
        if state is None:
            state = _QuotaAuditState(
                minute=minute,
                account_id=account_id,
                actor=principal.user_id,
                bus_ref=weakref.ref(ctx.bus),
                touched=touched,
            )
            states[key] = state
        elif state.minute != minute:
            pending = _pending_quota_audit_locked(state)
            carry = state.count - state.reported
            state = _QuotaAuditState(
                minute=minute,
                account_id=account_id,
                actor=principal.user_id,
                bus_ref=weakref.ref(ctx.bus),
                touched=touched,
                count=carry,
            )
            if carry:
                state.due = touched + AUDIT_FLUSH_DELAY
            states[key] = state
        state.count += 1
        state.touched = touched
        state.detail = dict(detail)
        if state.event_id is None:
            state.due = touched + AUDIT_FLUSH_DELAY
        elif state.due == _NO_DEADLINE:
            # Already published this minute: flush the extra denial at the
            # next boundary instead of waiting for a later denial.
            state.due = _next_minute_deadline()
        _prune_quota_audits_locked(touched)
        _start_quota_audit_worker_locked()
    _QUOTA_AUDIT_WAKE.set()
    if pending is not None:
        _publish_quota_audit(pending)
