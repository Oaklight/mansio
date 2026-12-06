"""AdminUser use cases: who am I, roster, create, disable/enable, password change.

An AdminUser is a human who logs into the admin panel (not a messaging
identity). Roles: ``root`` (global, created by the startup bootstrap, cannot be
disabled or created through the API) and ``admin`` (bound to one account).
Only root, or a legacy admin session, may list, create or disable users; any
user may change its own password with the current one, and root may set another
user's password. Account-bound admins reach their own account's data through the
account operations, nothing else.

Changes write an audit event to ``_system:audit`` after they are applied
(``admin_user_created``, ``admin_user_updated``, ``admin_user_password_changed``)
in the envelope of :mod:`mansio.operations.accounts`; the actor is the caller's
admin user id (``Principal.actor``). Events never carry a password or hash. A
failed audit write leaves the change applied and is reported as ``audit_error``.
Failed logins are audited by :func:`audit_login_denied`, coalesced per username
and client address per minute.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from mansio_core.contracts.admin import (
    AdminUserCreateRequest,
    AdminUserPasswordRequest,
    AdminUserStateRequest,
)

from mansio.admin_user_store import ROOT_USERNAME, check_password_policy
from mansio.operations import OperationContext, OperationError
from mansio.operations.accounts import AUDIT_CHANNEL, AUDIT_VERSION, audit_denial
from mansio.operations.admin import require_admin
from mansio.principal import Principal, PrincipalKind

LOGIN_DENIED_EVENT = "admin_user_login_denied"


@dataclass(frozen=True, slots=True)
class AdminUserReport:
    """Outcome of an admin-user change."""

    user: dict[str, Any]
    changed: bool = True
    audit_event_id: str | None = None
    audit_error: str | None = None


def _store(ctx: OperationContext):
    store = ctx.token_store
    if store is None:
        raise OperationError("unavailable", "Token store is not configured")
    return store


def _require_root(ctx: OperationContext, principal: Principal) -> None:
    """Root admin users, legacy admin sessions (and auth-off) may manage users."""
    if principal.is_account_admin:
        raise OperationError("forbidden", "Only the root admin user may manage admin users")
    require_admin(ctx, principal)


def me(ctx: OperationContext, principal: Principal) -> dict[str, Any]:
    """Describe the caller: the admin user row, or a legacy/no-auth session."""
    if principal.kind is PrincipalKind.ADMIN_USER:
        store = _store(ctx)
        user = store.get_admin_user(principal.admin_user_id or "")
        if user is None:
            raise OperationError("unauthorized", "Admin user no longer exists")
        return {**user, "legacy": False}
    require_admin(ctx, principal)
    return {
        "id": None,
        "username": None,
        "role": "root",
        "account_id": None,
        "agent_id": None,
        "state": "active",
        "created_at": None,
        "updated_at": None,
        "last_login_at": None,
        "legacy": True,
    }


def user_list(ctx: OperationContext, principal: Principal) -> list[dict[str, Any]]:
    """Return every admin user (root only; no password hashes)."""
    _require_root(ctx, principal)
    return _store(ctx).list_admin_users()


def user_create(
    ctx: OperationContext, principal: Principal, dto: AdminUserCreateRequest
) -> AdminUserReport:
    """Create an ``admin``-role user bound to an existing account."""
    _require_root(ctx, principal)
    store = _store(ctx)
    if dto.role != "admin":
        raise OperationError(
            "bad_request", "Only 'admin' users can be created; root is bootstrapped"
        )
    if dto.account_id is None or store.get_account(dto.account_id) is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    try:
        user = store.create_admin_user(
            dto.username, dto.password, role="admin", account_id=dto.account_id
        )
    except ValueError as exc:
        kind = "conflict" if "taken" in str(exc) else "bad_request"
        raise OperationError(kind, str(exc)) from exc
    report = AdminUserReport(user=user)
    return _audited(
        ctx,
        principal,
        report,
        "admin_user_created",
        {"username": user["username"], "role": "admin"},
    )


def user_set_state(
    ctx: OperationContext, principal: Principal, admin_user_id: str, dto: AdminUserStateRequest
) -> AdminUserReport:
    """Disable or enable a user (idempotent; root cannot be disabled)."""
    _require_root(ctx, principal)
    store = _store(ctx)
    try:
        outcome = store.set_admin_state(admin_user_id, dto.state)
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc
    if outcome is None:
        raise OperationError("not_found", f"Admin user '{admin_user_id}' not found")
    user, changed = outcome
    report = AdminUserReport(user=user, changed=changed)
    if not changed:
        return report
    return _audited(
        ctx,
        principal,
        report,
        "admin_user_updated",
        {"username": user["username"], "state": user["state"]},
    )


def user_change_password(
    ctx: OperationContext,
    principal: Principal,
    admin_user_id: str,
    dto: AdminUserPasswordRequest,
) -> AdminUserReport:
    """Change a password: its owner with the current one, or root for anyone else."""
    store = _store(ctx)
    target = store.get_admin_user(admin_user_id)
    is_self = (
        principal.kind is PrincipalKind.ADMIN_USER and principal.admin_user_id == admin_user_id
    )
    if not is_self:
        _require_root(ctx, principal)
    if target is None:
        raise OperationError("not_found", f"Admin user '{admin_user_id}' not found")
    try:
        check_password_policy(dto.new_password)
    except ValueError as exc:
        raise OperationError("bad_request", str(exc)) from exc
    if is_self and (
        not dto.current_password
        or not store.check_admin_password(admin_user_id, dto.current_password)
    ):
        raise OperationError("forbidden", "Current password is incorrect")
    store.set_admin_password(admin_user_id, dto.new_password)
    updated = store.get_admin_user(admin_user_id) or target
    report = AdminUserReport(user=updated)
    return _audited(
        ctx,
        principal,
        report,
        "admin_user_password_changed",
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
    report: AdminUserReport,
    event: str,
    detail: dict[str, Any],
) -> AdminUserReport:
    """Write the audit event after the change; report a failure, never undo."""
    user = report.user
    account_id = user.get("account_id") or ""
    metadata = {
        "audit_version": AUDIT_VERSION,
        "account_id": account_id,
        "event": event,
        "admin_user_id": user["id"],
    }
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": principal.actor,
            "at": datetime.now(timezone.utc).isoformat(),
            "detail": {"admin_user_id": user["id"], **detail},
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
    "ROOT_USERNAME",
    "AdminUserReport",
    "audit_login_denied",
    "me",
    "user_change_password",
    "user_create",
    "user_list",
    "user_set_state",
]
