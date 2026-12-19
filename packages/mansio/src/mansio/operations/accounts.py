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

from mansio.account_login_store import ROOT_ACCOUNT_ID
from mansio.operations import OperationContext, OperationError
from mansio.operations.admin import require_account_admin, require_admin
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


@dataclass(frozen=True, slots=True)
class AccountCreateReport:
    """Outcome of creating an account and its first key; ``key`` is plaintext once."""

    account: dict[str, Any]
    key: dict[str, Any]
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountDeleteReport:
    """Outcome of a non-forced account delete.

    An account with agent tokens is disabled instead of deleted; ``disabled``
    is true and ``tokens_affected`` is non-zero in that case.
    """

    account_id: str
    deleted: bool
    disabled: bool = False
    tokens_affected: int = 0
    keys_deleted: int = 0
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
    """Return every account (an account-bound login sees only its own)."""
    store = _store(ctx)
    if principal.is_account_admin:
        own = store.get_account(principal.account_id or "")
        return [own] if own is not None else []
    require_admin(ctx, principal)
    return store.list_accounts()


def account_get(ctx: OperationContext, principal: Principal, account_id: str) -> dict[str, Any]:
    """Return one account or raise ``not_found``."""
    require_account_admin(ctx, principal, account_id)
    store = _store(ctx)
    _check_id(account_id)
    account = store.get_account(account_id)
    if account is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    return account


def account_create(
    ctx: OperationContext,
    principal: Principal,
    account_id: str,
    display_name: str = "",
    label: str = "",
) -> AccountCreateReport:
    """Create an account plus its first account key (root only).

    The key is the only secret in the report and is never persisted in
    plaintext. Creation is represented by the ``account_key_created`` audit
    event, so an account cannot exist without at least one audited key.
    """
    from mansio.operations import account_keys as key_operations

    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(account_id)
    try:
        account = store.create_account(
            account_id,
            display_name,
            actor=_actor(principal),  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise OperationError("conflict", str(exc)) from exc
    key_report = key_operations.key_create(ctx, principal, account_id, label)
    return AccountCreateReport(
        account=account,
        key=key_report.key,
        audit_event_id=key_report.audit_event_id,
        audit_error=key_report.audit_error,
    )


def account_delete(
    ctx: OperationContext, principal: Principal, account_id: str
) -> AccountDeleteReport:
    """Delete an account, or disable it when agent tokens still belong to it.

    Root only. The store refuses to remove an account that any agent token
    references; this operation then applies the same disable used by the state
    route. When the delete succeeds, the account row (including its panel
    login) and its keys are removed. The root account is never deleted.
    """
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(account_id)
    if account_id == ROOT_ACCOUNT_ID:
        raise OperationError("forbidden", "The root account cannot be deleted")
    outcome = store.delete_account(account_id)
    if outcome is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    if outcome.deleted:
        report = AccountDeleteReport(
            account_id=account_id,
            deleted=True,
            keys_deleted=outcome.keys_deleted,
        )
        try:
            event_id = _write_audit(
                ctx.bus,
                principal.actor,
                "account_deleted",
                account_id,
                {"keys_deleted": outcome.keys_deleted},
            )
        except Exception as exc:  # noqa: BLE001 - the delete is applied; report, do not undo
            return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
        return replace(report, audit_event_id=event_id)

    reason = "Account has agent tokens; disabled instead of deleted"
    previous_state = store.get_account(account_id)
    if previous_state is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    state_outcome = store.set_account_state(
        account_id,
        "disabled",
        reason=reason,
        actor=_actor(principal),  # type: ignore[arg-type]
    )
    if state_outcome is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    _, changed = state_outcome
    report = AccountDeleteReport(
        account_id=account_id,
        deleted=False,
        disabled=True,
        tokens_affected=outcome.tokens_affected,
    )
    if not changed:
        return report
    try:
        event_id = _write_audit(
            ctx.bus,
            principal.actor,
            "account_disabled",
            account_id,
            {
                "reason": reason,
                "previous": previous_state["state"],
                "requested": "delete",
                "tokens_affected": outcome.tokens_affected,
            },
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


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
            principal.actor,
            "account_quota_set",
            dto.account_id,
            {"before": before, "after": after},
        )
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


def _actor(principal: Principal) -> str:
    """Return the audit actor for *principal* (user id, account id, else kind)."""
    return principal.actor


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

    try:
        outcome = store.set_account_state(
            dto.account_id,
            state,
            reason=dto.reason,
            actor=_actor(principal),  # type: ignore[arg-type]
        )
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc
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
            principal.actor,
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
    *,
    extra_metadata: dict[str, Any] | None = None,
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
    metadata = {"audit_version": AUDIT_VERSION, "account_id": account_id, "event": event}
    if extra_metadata:
        metadata.update(extra_metadata)
    return bus.publish(
        AUDIT_CHANNEL,
        "_system",
        event,
        payload,
        metadata=metadata,
    )


AUDIT_FLUSH_DELAY = 0.05
MAX_PENDING_DENIAL_AUDITS = 1024
DENIAL_AUDIT_TTL = 300.0
QUOTA_DENIED_EVENT = "account_quota_denied"
LOGIN_DENIED_EVENT = "account_login_denied"
_NO_DEADLINE = float("inf")


def _next_minute_deadline() -> float:
    """Monotonic time of the next wall-clock minute boundary.

    Windows are keyed by wall-clock minute while the worker waits on the
    monotonic clock, so a wall-clock step (NTP, manual change) can make a
    deadline fire early or late by the size of the step. That only shifts when
    a carried denial is reported; it never drops one.
    """
    return time.monotonic() + (60.0 - time.time() % 60.0)


@dataclass(frozen=True, slots=True)
class _PendingDenialAudit:
    """One reserved burst; ``previous_reported`` is restored on write failure.

    ``key`` lets a failed publish find the state that is current by then: a
    minute rollover replaces the reserved state, so restoring ``reported`` on
    the orphan would lose the denials.
    """

    bus_ref: weakref.ReferenceType[Bus]
    state: _DenialAuditState
    key: tuple[str, str, str]
    previous_reported: int
    detail: dict[str, Any]


@dataclass(slots=True)
class _DenialAuditState:
    """One minute's denials for an event and its account-scoped key.

    The bus is held weakly: a state must never keep an OperationContext,
    Principal or Bus alive. ``reported`` covers denials already published or
    reserved for publication; ``count - reported`` is carried to the next
    minute so a denial arriving during an in-flight flush is not lost.
    """

    event: str
    key: tuple[str, str, str]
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
    metadata: dict[str, Any] = field(default_factory=dict)
    in_flight: bool = False


_DENIAL_AUDITS: weakref.WeakKeyDictionary[Bus, dict[tuple[str, str, str], _DenialAuditState]] = (
    weakref.WeakKeyDictionary()
)
_DENIAL_AUDIT_LOCK = threading.Lock()
_DENIAL_AUDIT_WAKE = threading.Event()
_DENIAL_AUDIT_WORKER: threading.Thread | None = None


def _start_denial_audit_worker_locked() -> None:
    """Start the one daemon flusher; callers hold ``_DENIAL_AUDIT_LOCK``."""
    global _DENIAL_AUDIT_WORKER
    if _DENIAL_AUDIT_WORKER is None:
        worker = threading.Thread(
            target=_denial_audit_worker_loop,
            name="mansio-denial-audit",
            daemon=True,
        )
        _DENIAL_AUDIT_WORKER = worker
        worker.start()


def _prune_denial_audits_locked(now: float) -> None:
    """Drop expired or excess states; callers hold ``_DENIAL_AUDIT_LOCK``."""
    total = 0
    for bus, states in tuple(_DENIAL_AUDITS.items()):
        for key, state in tuple(states.items()):
            if state.in_flight or state.count > state.reported:
                total += 1
                continue
            if now - state.touched > DENIAL_AUDIT_TTL:
                states.pop(key, None)
            else:
                total += 1
        if not states:
            _DENIAL_AUDITS.pop(bus, None)
    while total > MAX_PENDING_DENIAL_AUDITS:
        candidates = [
            (state.touched, bus, key)
            for bus, states in _DENIAL_AUDITS.items()
            for key, state in states.items()
            if not state.in_flight and state.count == state.reported
        ]
        if not candidates:
            break
        _, bus, key = min(candidates, key=lambda candidate: candidate[0])
        _DENIAL_AUDITS[bus].pop(key)
        total -= 1


def _pending_denial_audit_locked(state: _DenialAuditState) -> _PendingDenialAudit | None:
    """Reserve one burst for publishing; callers hold the lock."""
    if state.in_flight or state.event_id is not None or state.count <= state.reported:
        return None
    state.in_flight = True
    previous_reported = state.reported
    state.reported = state.count
    return _PendingDenialAudit(
        bus_ref=state.bus_ref,
        state=state,
        key=state.key,
        previous_reported=previous_reported,
        detail={**state.detail, "suppressed": state.count - 1},
    )


def _restore_failed_burst_locked(pending: _PendingDenialAudit) -> None:
    """Give a failed publish's denials back; callers hold the lock.

    If the reserved state is still current, undo the reservation. If a minute
    rollover replaced it meanwhile, add the reserved denials to the current
    state of the same key (or reinstate the old state when none exists), so a
    write failure never loses a denial.
    """
    state = pending.state
    reserved = state.reported - pending.previous_reported
    bus = pending.bus_ref()
    states = _DENIAL_AUDITS.get(bus) if bus is not None else None
    current = states.get(pending.key) if states is not None else None
    if states is None or current is state:
        state.reported = pending.previous_reported
        state.due = time.monotonic() + AUDIT_FLUSH_DELAY
        return
    # Orphaned: the replacement owns the key now.
    if current is None:
        state.reported = pending.previous_reported
        states[pending.key] = state
        state.due = time.monotonic() + AUDIT_FLUSH_DELAY
        return
    current.count += reserved
    current.due = (
        time.monotonic() + AUDIT_FLUSH_DELAY
        if current.event_id is None
        else min(current.due, _next_minute_deadline())
    )


def _publish_denial_audit(pending: _PendingDenialAudit) -> None:
    """Publish a reserved burst outside the lock, then clear its in-flight flag."""
    bus = pending.bus_ref()
    event_id = None
    if bus is not None:
        with contextlib.suppress(Exception):
            event_id = _write_audit(
                bus,
                pending.state.actor,
                pending.state.event,
                pending.state.account_id,
                pending.detail,
                extra_metadata=pending.state.metadata,
            )
    with _DENIAL_AUDIT_LOCK:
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
            _restore_failed_burst_locked(pending)
    _DENIAL_AUDIT_WAKE.set()


def _roll_carry_locked(
    states: dict[tuple[str, str, str], _DenialAuditState],
    key: tuple[str, str, str],
    state: _DenialAuditState,
    now: float,
) -> _DenialAuditState:
    """Replace a published window by a new one holding its unreported denials."""
    carried = _DenialAuditState(
        event=state.event,
        key=state.key,
        minute=int(time.time() // 60),
        account_id=state.account_id,
        actor=state.actor,
        bus_ref=state.bus_ref,
        touched=now,
        due=now,
        count=state.count - state.reported,
        detail=state.detail,
        metadata=state.metadata,
    )
    states[key] = carried
    return carried


def _take_due_denial_audits_locked() -> tuple[list[_PendingDenialAudit], float]:
    """Reserve due bursts and return the earliest remaining deadline."""
    now = time.monotonic()
    pending: list[_PendingDenialAudit] = []
    next_deadline = _NO_DEADLINE
    with _DENIAL_AUDIT_LOCK:
        for states in tuple(_DENIAL_AUDITS.values()):
            for key, state in tuple(states.items()):
                if (
                    state.due <= now
                    and state.event_id is not None
                    and not state.in_flight
                    and state.count > state.reported
                ):
                    state = _roll_carry_locked(states, key, state, now)
                if state.due <= now:
                    reserved = _pending_denial_audit_locked(state)
                    if reserved is not None:
                        pending.append(reserved)
                if state.count > state.reported and not state.in_flight:
                    next_deadline = min(next_deadline, state.due)
    return pending, next_deadline


def _denial_audit_worker_loop() -> None:
    """Flush audits whose quiet-period deadline has passed; one daemon thread."""
    while True:
        _DENIAL_AUDIT_WAKE.clear()
        pending, next_deadline = _take_due_denial_audits_locked()
        for reserved in pending:
            _publish_denial_audit(reserved)
        wait_seconds = (
            None if next_deadline == _NO_DEADLINE else max(0.0, next_deadline - time.monotonic())
        )
        _DENIAL_AUDIT_WAKE.wait(wait_seconds)


def flush_denial_audits(
    target: tuple[weakref.ReferenceType[Bus], tuple[str, str, str]] | None = None,
    *,
    event: str | None = None,
) -> None:
    """Flush pending denial events; tests call this explicitly."""
    pending: list[_PendingDenialAudit] = []
    with _DENIAL_AUDIT_LOCK:
        for states in tuple(_DENIAL_AUDITS.values()):
            for key, state in tuple(states.items()):
                if event is not None and state.event != event:
                    continue
                if target is not None and (state.bus_ref != target[0] or key != target[1]):
                    continue
                reserved = _pending_denial_audit_locked(state)
                if reserved is not None:
                    pending.append(reserved)
    for reserved in pending:
        _publish_denial_audit(reserved)


def flush_quota_audits() -> None:
    """Flush pending quota-denial events; tests call this explicitly."""
    flush_denial_audits(event=QUOTA_DENIED_EVENT)


def flush_login_denials() -> None:
    """Flush pending login-denial events; tests call this explicitly."""
    flush_denial_audits(event=LOGIN_DENIED_EVENT)


def audit_quota_denial(
    ctx: OperationContext,
    principal: Principal,
    account_id: str,
    quota: str,
    detail: dict[str, Any],
) -> None:
    """Count a denial and coalesce it into ``account_quota_denied`` events.

    Each denial re-arms a shared quiet-period deadline, so a spread burst
    produces one event with ``suppressed = N - 1``. Denials that arrive during
    an in-flight publish, or after the minute's event, are carried to the next
    minute boundary and reported there even if no further denial comes, so a
    boundary carry and a post-roll denial can share a wall minute (more than
    one event, never a lost count). No per-denial timer or thread is created.
    """
    _audit_denial(
        ctx,
        event=QUOTA_DENIED_EVENT,
        account_id=account_id,
        discriminator=quota,
        actor=principal.actor,
        detail=detail,
        metadata={},
    )


class AccountDisabledError(OperationError):
    """The caller's account is disabled; ``account_id`` names it."""

    def __init__(self, account_id: str, user_id: str) -> None:
        super().__init__("forbidden", f"Account '{account_id}' of user '{user_id}' is disabled")
        self.account_id = account_id
        self.user_id = user_id


def user_principal(ctx: OperationContext, user_id: str) -> Principal:
    """Build the principal for a user that has no token to present (IRC).

    A wire adapter that authenticates by token gets the account from the
    token; one that maps an external identity to a user (the IRC nick map)
    has none, so it resolves the account here, per call:

    - no token store: ``Principal.user(user_id)`` (the account defaults to the
      user id, as before);
    - the user has no tokens (never had any, or they were revoked): the
      account defaults to the user id, so that account is looked up and a
      ``disabled`` one is refused. Revoking tokens does not delete the account
      row, so a disabled account stays blocked. **Limit:** if the user's real
      account has another id (tokens were in ``acme``) and the tokens are
      gone, nothing links the user to it any more; such a user publishes under
      its own id's account until its nick is unmapped;
    - the user's tokens name one account: that account, so quotas count under
      it, not under the user id;
    - any of those accounts is ``disabled``: :class:`AccountDisabledError`;
    - tokens in more than one account and none disabled: ``OperationError``
      (``forbidden``). There is no token to pick one, and a quota or state
      check against a guessed account could be wrong either way.
    """
    store = ctx.token_store
    if store is None:
        return Principal.user(user_id)
    accounts = sorted({token["account_id"] for token in store.list_user_tokens(user_id)})
    if not accounts:
        own = store.get_account(user_id)
        if own is not None and own["state"] == "disabled":
            raise AccountDisabledError(user_id, user_id)
        return Principal.user(user_id)
    for account_id in accounts:
        account = store.get_account(account_id)
        if account is not None and account["state"] == "disabled":
            raise AccountDisabledError(account_id, user_id)
    if len(accounts) > 1:
        raise OperationError(
            "forbidden",
            f"User '{user_id}' has tokens in several accounts ({', '.join(accounts)}); "
            "the account cannot be chosen without a token",
        )
    return Principal.user(user_id, account_id=accounts[0])


def audit_irc_login_denial(ctx: OperationContext, account_id: str, nick: str, user_id: str) -> None:
    """Audit a disabled-account IRC publish, one event per account and nick per minute.

    Same event and coalescing as :func:`audit_login_denial`, but the identity
    is an IRC nick (``detail.via == "irc"``), since there is no token.
    """
    _audit_denial(
        ctx,
        event=LOGIN_DENIED_EVENT,
        account_id=account_id,
        discriminator=f"irc:{nick}",
        actor=None,
        detail={"via": "irc", "nick": nick},
        metadata={"via": "irc", "nick": nick, "user_id": user_id},
    )


def audit_login_denial(
    ctx: OperationContext,
    account_id: str,
    token_id: str,
    user_id: str | None,
) -> None:
    """Audit one disabled-account login denial per account and token per minute.

    The token must have matched before this is called. A burst is folded into
    one event whose ``detail.suppressed`` count describes the denied attempts
    after the first. Unknown tokens never reach this path.
    """
    metadata = {"token_id": token_id}
    if user_id is not None:
        metadata["user_id"] = user_id
    _audit_denial(
        ctx,
        event=LOGIN_DENIED_EVENT,
        account_id=account_id,
        discriminator=token_id,
        actor=None,
        detail={"token_id": token_id},
        metadata=metadata,
    )


def audit_denial(
    ctx: OperationContext,
    *,
    event: str,
    account_id: str,
    discriminator: str,
    actor: str | None,
    detail: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    """Coalesce one denial event per (event, account, discriminator) per minute.

    Public so other audit sources (account logins) share the same worker and
    suppression; ``account_id`` may be empty for an event with no account.
    """
    _audit_denial(
        ctx,
        event=event,
        account_id=account_id,
        discriminator=discriminator,
        actor=actor,
        detail=detail,
        metadata=metadata,
    )


def _audit_denial(
    ctx: OperationContext,
    *,
    event: str,
    account_id: str,
    discriminator: str,
    actor: str | None,
    detail: dict[str, Any],
    metadata: dict[str, Any],
) -> None:
    """Coalesce one denial event under the shared worker and state lock."""
    key = (event, account_id, discriminator)
    minute = int(time.time() // 60)
    touched = time.monotonic()
    pending = None
    with _DENIAL_AUDIT_LOCK:
        states = _DENIAL_AUDITS.setdefault(ctx.bus, {})
        state = states.get(key)
        if state is None:
            state = _DenialAuditState(
                event=event,
                key=key,
                minute=minute,
                account_id=account_id,
                actor=actor,
                bus_ref=weakref.ref(ctx.bus),
                touched=touched,
            )
            states[key] = state
        elif state.minute != minute:
            pending = _pending_denial_audit_locked(state)
            carry = state.count - state.reported
            state = _DenialAuditState(
                event=event,
                key=key,
                minute=minute,
                account_id=account_id,
                actor=actor,
                bus_ref=weakref.ref(ctx.bus),
                touched=touched,
                count=carry,
            )
            if carry:
                state.due = touched + AUDIT_FLUSH_DELAY
            states[key] = state
        state.count += 1
        state.touched = touched
        state.actor = actor
        state.detail = dict(detail)
        state.metadata = dict(metadata)
        if state.event_id is None:
            state.due = touched + AUDIT_FLUSH_DELAY
        elif state.due == _NO_DEADLINE:
            # Already published this minute: flush the extra denial at the
            # next boundary instead of waiting for a later denial.
            state.due = _next_minute_deadline()
        _prune_denial_audits_locked(touched)
        _start_denial_audit_worker_locked()
    _DENIAL_AUDIT_WAKE.set()
    if pending is not None:
        _publish_denial_audit(pending)
