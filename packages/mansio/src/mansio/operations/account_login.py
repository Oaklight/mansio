"""Account login use cases: who am I, create an account login, change password.

An account login is a panel identity stored on the ``accounts`` row (identity
model M1): the row is both the tenant boundary (state, quotas, ACL groups,
audit) and the human login (username, scrypt password, role). One account has
one login; ``root`` is the privileged account.

Only root (or a legacy admin session, or auth-off) may create accounts. Any
login may change its own password with the current one, and root may set
another account's password. Account-bound logins reach their own account's data
through the account operations, nothing else.

Changes write an audit event to ``_system:audit`` after they are applied
(``account_login_created``, ``account_login_password_changed``) in the envelope
of :mod:`mansio.operations.accounts`; the actor is the caller's account id
(``Principal.actor``). Events never carry a password or hash. A failed audit
write leaves the change applied and is reported as ``audit_error``. Failed
logins are audited by :func:`audit_login_denied`, coalesced per username and
client address per minute.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from mansio_core.contracts.admin import AccountCreateRequest, AccountPasswordRequest

from mansio.account_login_store import check_password_policy
from mansio.operations import OperationContext, OperationError
from mansio.operations.accounts import AUDIT_CHANNEL, AUDIT_VERSION, audit_denial
from mansio.operations.admin import require_admin
from mansio.principal import Principal, PrincipalKind

LOGIN_DENIED_EVENT = "panel_login_denied"


@dataclass(frozen=True, slots=True)
class AccountLoginReport:
    """Outcome of an account-login change."""

    account: dict[str, Any]
    changed: bool = True
    audit_event_id: str | None = None
    audit_error: str | None = None


def _store(ctx: OperationContext):
    store = ctx.token_store
    if store is None:
        raise OperationError("unavailable", "Token store is not configured")
    return store


def _require_root(ctx: OperationContext, principal: Principal) -> None:
    """Root, a legacy admin session, or auth-off may manage accounts."""
    if principal.is_account_admin:
        raise OperationError("forbidden", "Only the root account may manage other accounts")
    require_admin(ctx, principal)


def me(ctx: OperationContext, principal: Principal) -> dict[str, Any]:
    """Describe the signed-in account, or a legacy/no-auth session."""
    if principal.kind is PrincipalKind.ADMIN_USER:
        account = _store(ctx).get_login(principal.admin_user_id or "")
        if account is None:
            raise OperationError("unauthorized", "Account login no longer exists")
        return {**account, "legacy": False}
    require_admin(ctx, principal)
    return {
        "account_id": None,
        "username": None,
        "role": "root",
        "agent_id": None,
        "state": "active",
        "display_name": "",
        "created_at": None,
        "updated_at": None,
        "last_login_at": None,
        "legacy": True,
    }


def login_create(
    ctx: OperationContext, principal: Principal, dto: AccountCreateRequest
) -> AccountLoginReport:
    """Create an account with its ``admin`` login (root only)."""
    _require_root(ctx, principal)
    store = _store(ctx)
    try:
        account = store.create_login(dto.account_id, dto.username, dto.password)
    except ValueError as exc:
        message = str(exc)
        kind = "conflict" if ("taken" in message or "already has" in message) else "bad_request"
        raise OperationError(kind, message) from exc
    report = AccountLoginReport(account=account)
    return _audited(
        ctx,
        principal,
        report,
        "account_login_created",
        {"username": account["username"]},
    )


def login_change_password(
    ctx: OperationContext,
    principal: Principal,
    account_id: str,
    dto: AccountPasswordRequest,
) -> AccountLoginReport:
    """Change a password: its owner with the current one, or root for anyone else."""
    store = _store(ctx)
    target = store.get_login(account_id)
    is_self = principal.kind is PrincipalKind.ADMIN_USER and principal.admin_user_id == account_id
    if not is_self:
        _require_root(ctx, principal)
    if target is None:
        raise OperationError("not_found", f"Account login '{account_id}' not found")
    try:
        check_password_policy(dto.new_password)
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc
    if is_self and (
        not dto.current_password or not store.check_login_password(account_id, dto.current_password)
    ):
        raise OperationError("forbidden", "Current password is incorrect")
    store.set_login_password(account_id, dto.new_password)
    updated = store.get_login(account_id) or target
    report = AccountLoginReport(account=updated)
    return _audited(
        ctx,
        principal,
        report,
        "account_login_password_changed",
        {"username": target["username"], "self": is_self},
    )


def audit_login_denied(ctx: OperationContext, username: str, client_ip: str) -> None:
    """Audit a failed login: one event per username and client address per minute.

    The username is whatever was submitted (it may not exist); the event never
    carries the password. Repeats within the minute are folded into one event
    with ``detail.suppressed``.
    """
    name = username[:64]
    audit_denial(
        ctx,
        event=LOGIN_DENIED_EVENT,
        account_id="",
        discriminator=f"{name}|{client_ip}",
        actor=None,
        detail={"username": name, "client_ip": client_ip},
        metadata={"username": name, "client_ip": client_ip},
    )


def _audited(
    ctx: OperationContext,
    principal: Principal,
    report: AccountLoginReport,
    event: str,
    detail: dict[str, Any],
) -> AccountLoginReport:
    """Write the audit event after the change; report a failure, never undo."""
    account = report.account
    account_id = account.get("account_id") or ""
    metadata = {
        "audit_version": AUDIT_VERSION,
        "account_id": account_id,
        "event": event,
    }
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": principal.actor,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
        },
        sort_keys=True,
    )
    try:
        event_id = ctx.bus.publish(AUDIT_CHANNEL, "_system", event, payload, metadata=metadata)
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)


__all__ = [
    "LOGIN_DENIED_EVENT",
    "AccountLoginReport",
    "audit_login_denied",
    "login_change_password",
    "login_create",
    "me",
]
