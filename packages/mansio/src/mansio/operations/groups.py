"""Group administration use cases: list, create, delete, add and remove members.

Admin only (:func:`mansio.operations.admin.require_admin`).  Groups live in the
backend (``GroupStore``) and belong to an account in the token store; this
module is the only place that joins the two, so the account checks happen here
and not in the backend.  A member must belong to the group's account (cross
account sharing is out of scope), and a group can only be created for an
account that exists.

Every change writes an audit event to ``_system:audit`` after it is applied:
``account_group_created``, ``account_group_deleted``,
``account_group_member_added`` and ``account_group_member_removed``.  The
envelope matches :mod:`mansio.operations.accounts` (``audit_version: 1``,
``account_id`` and ``event`` in the metadata, plus ``group_id`` and, for
member events, ``user_id``).  If the audit write fails the change stays
applied and the report carries ``audit_error``.  Adding a member that is
already one, or removing one that is not, changes nothing and writes no event.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

from mansio_core.contracts.admin import GroupCreateRequest, GroupMemberRequest
from mansio_core.types import ACLGroup, is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.operations.accounts import AUDIT_CHANNEL, AUDIT_VERSION
from mansio.operations.admin import require_admin
from mansio.principal import Principal


@dataclass(frozen=True, slots=True)
class GroupReport:
    """Outcome of a group change."""

    group: dict[str, Any] | None = None
    group_id: str = ""
    user_id: str = ""
    changed: bool = True
    members_removed: int = 0
    acl_entries_removed: int = 0
    audit_event_id: str | None = None
    audit_error: str | None = None


def _store(ctx: OperationContext):
    store = ctx.token_store
    if store is None:
        raise OperationError("unavailable", "Token store is not configured")
    return store


def _check_id(value: str, name: str) -> None:
    if not is_valid_user_id(value):
        raise OperationError(
            "bad_request", f"{name} must be 3-64 chars, lowercase alphanumeric + hyphens"
        )


def _unsupported() -> OperationError:
    return OperationError("unavailable", "This backend does not support ACL groups")


def _group_dict(ctx: OperationContext, group: ACLGroup, *, members: bool) -> dict[str, Any]:
    listed = ctx.bus.list_group_members(group.group_id)
    entry: dict[str, Any] = {
        "group_id": group.group_id,
        "account_id": group.account_id,
        "name": group.name,
        "created_at": group.created_at,
        "created_by": group.created_by,
        "member_count": len(listed),
    }
    if members:
        entry["members"] = listed
    return entry


def _require_group(ctx: OperationContext, group_id: str) -> ACLGroup:
    try:
        group = ctx.bus.get_group(group_id)
    except NotImplementedError as exc:
        raise _unsupported() from exc
    if group is None:
        raise OperationError("not_found", f"Group '{group_id}' not found")
    return group


def group_list(
    ctx: OperationContext, principal: Principal, account_id: str | None = None
) -> list[dict[str, Any]]:
    """Return groups (without member lists), optionally of one account."""
    require_admin(ctx, principal)
    _store(ctx)
    if account_id is not None:
        _check_id(account_id, "account_id")
    try:
        groups = ctx.bus.list_groups(account_id)
    except NotImplementedError as exc:
        raise _unsupported() from exc
    return [_group_dict(ctx, group, members=False) for group in groups]


def group_get(ctx: OperationContext, principal: Principal, group_id: str) -> dict[str, Any]:
    """Return one group with its members."""
    require_admin(ctx, principal)
    _store(ctx)
    _check_id(group_id, "group_id")
    return _group_dict(ctx, _require_group(ctx, group_id), members=True)


def group_create(
    ctx: OperationContext, principal: Principal, dto: GroupCreateRequest
) -> GroupReport:
    """Create a group for an existing account; ``conflict`` if the id is taken."""
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(dto.group_id, "group_id")
    _check_id(dto.account_id, "account_id")
    if store.get_account(dto.account_id) is None:
        raise OperationError("not_found", f"Account '{dto.account_id}' not found")
    group = ACLGroup(
        group_id=dto.group_id,
        account_id=dto.account_id,
        name=dto.name,
        created_at=_now(),
        created_by=_actor(principal),
    )
    try:
        ctx.bus.create_group(group)
    except NotImplementedError as exc:
        raise _unsupported() from exc
    except ValueError as exc:
        raise OperationError("conflict", str(exc)) from exc
    report = GroupReport(group=_group_dict(ctx, group, members=True), group_id=dto.group_id)
    return _audited(
        ctx,
        principal,
        report,
        "account_group_created",
        dto.account_id,
        {"name": dto.name},
    )


def group_delete(ctx: OperationContext, principal: Principal, group_id: str) -> GroupReport:
    """Delete a group, its memberships and every ``group:<id>`` ACL entry."""
    require_admin(ctx, principal)
    _store(ctx)
    _check_id(group_id, "group_id")
    group = _require_group(ctx, group_id)
    members = len(ctx.bus.list_group_members(group_id))
    acl_entries = ctx.bus.count_group_acl_entries(group_id)
    ctx.bus.delete_group(group_id)
    report = GroupReport(
        group_id=group_id, members_removed=members, acl_entries_removed=acl_entries
    )
    return _audited(
        ctx,
        principal,
        report,
        "account_group_deleted",
        group.account_id,
        {"members_removed": members, "acl_entries_removed": acl_entries},
    )


def group_add_member(
    ctx: OperationContext, principal: Principal, dto: GroupMemberRequest
) -> GroupReport:
    """Add a user of the group's account to the group (idempotent)."""
    require_admin(ctx, principal)
    store = _store(ctx)
    _check_id(dto.group_id, "group_id")
    _check_id(dto.user_id, "user_id")
    group = _require_group(ctx, dto.group_id)
    tokens = store.list_user_tokens(dto.user_id)
    if not tokens:
        raise OperationError("not_found", f"User '{dto.user_id}' not found")
    if not any(token["account_id"] == group.account_id for token in tokens):
        raise OperationError(
            "forbidden",
            f"User '{dto.user_id}' belongs to another account than group '{dto.group_id}'",
        )
    try:
        added = ctx.bus.add_group_member(dto.group_id, dto.user_id)
    except ValueError as exc:  # the group vanished between the read and the write
        raise OperationError("not_found", str(exc)) from exc
    report = GroupReport(group_id=dto.group_id, user_id=dto.user_id, changed=added)
    if not added:
        return report
    return _audited(ctx, principal, report, "account_group_member_added", group.account_id, {})


def group_remove_member(
    ctx: OperationContext, principal: Principal, group_id: str, user_id: str
) -> GroupReport:
    """Remove a member from the group (idempotent)."""
    require_admin(ctx, principal)
    _store(ctx)
    _check_id(group_id, "group_id")
    _check_id(user_id, "user_id")
    group = _require_group(ctx, group_id)
    removed = ctx.bus.remove_group_member(group_id, user_id)
    report = GroupReport(group_id=group_id, user_id=user_id, changed=removed)
    if not removed:
        return report
    return _audited(ctx, principal, report, "account_group_member_removed", group.account_id, {})


def _actor(principal: Principal) -> str:
    """Name the caller: the user id, else the principal kind (``admin`` for a session).

    An admin session carries no user id, so ``created_by`` and the audit
    ``actor`` record ``admin`` (or ``no_auth`` when auth is off) rather than
    ``None``. The session itself is not recorded: a ``Principal`` does not
    carry one.
    """
    return principal.user_id or principal.kind.value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _audited(
    ctx: OperationContext,
    principal: Principal,
    report: GroupReport,
    event: str,
    account_id: str,
    detail: dict[str, Any],
) -> GroupReport:
    """Write the audit event after the change; report a failure, never undo."""
    metadata: dict[str, Any] = {
        "audit_version": AUDIT_VERSION,
        "account_id": account_id,
        "event": event,
        "group_id": report.group_id,
    }
    if report.user_id:
        metadata["user_id"] = report.user_id
    payload = json.dumps(
        {
            "event": event,
            "account_id": account_id,
            "actor": _actor(principal),
            "at": _now(),
            "detail": {"group_id": report.group_id, **detail}
            | ({"user_id": report.user_id} if report.user_id else {}),
        },
        sort_keys=True,
    )
    try:
        event_id = ctx.bus.publish(AUDIT_CHANNEL, "_system", event, payload, metadata=metadata)
    except Exception as exc:  # noqa: BLE001 - the change is applied; report, do not undo
        return replace(report, audit_error=f"{type(exc).__name__}: {exc}")
    return replace(report, audit_event_id=event_id)
