"""Account key administration (root only): create, list, rotate and revoke an account's keys.

The plaintext key is returned once by :func:`key_create` or :func:`key_rotate`
and never again; no other function returns it or its hash. At most
:attr:`mansio.token_store.TokenStore.max_account_keys` keys are active per
account (default 3). Changes are audited (``account_key_created``,
``account_key_rotated``, ``account_key_revoked``) with the caller as actor and
the key id (never the key) in the detail.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mansio.operations import OperationContext, OperationError
from mansio.operations.admin import require_admin
from mansio.operations.audit_events import write_event
from mansio.principal import Principal


@dataclass(frozen=True, slots=True)
class KeyReport:
    """Outcome of a key change; ``key`` is the plaintext on create only."""

    key: dict[str, Any]
    changed: bool = True
    audit_event_id: str | None = None
    audit_error: str | None = None


def _store(ctx: OperationContext):
    if ctx.token_store is None:
        raise OperationError("unavailable", "Token store is not configured")
    return ctx.token_store


def key_list(ctx: OperationContext, principal: Principal, account_id: str) -> list[dict[str, Any]]:
    """Return an account's keys (no key, no hash); unknown account is ``not_found``."""
    require_admin(ctx, principal)
    store = _store(ctx)
    if store.get_account(account_id) is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    return store.list_account_keys(account_id)


def key_create(
    ctx: OperationContext, principal: Principal, account_id: str, label: str = ""
) -> KeyReport:
    """Create a key for an existing account and return it with its plaintext once."""
    require_admin(ctx, principal)
    store = _store(ctx)
    if store.get_account(account_id) is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    try:
        key = store.create_account_key(account_id, label, created_by=principal.actor)
    except ValueError as exc:
        raise OperationError(
            "conflict" if "active keys" in str(exc) else "bad_request", str(exc)
        ) from exc
    event_id, error = write_event(
        ctx,
        principal,
        "account_key_created",
        account_id,
        {"key_id": key["id"], "label": label},
        key_id=key["id"],
    )
    return KeyReport(key=key, audit_event_id=event_id, audit_error=error)


def key_revoke(
    ctx: OperationContext, principal: Principal, account_id: str, key_id: str
) -> KeyReport:
    """Revoke a key (idempotent); a key of another account is ``not_found``."""
    require_admin(ctx, principal)
    outcome = _store(ctx).revoke_account_key(account_id, key_id)
    if outcome is None:
        raise OperationError("not_found", f"Account key '{key_id}' not found")
    key, changed = outcome
    if not changed:
        return KeyReport(key=key, changed=False)
    event_id, error = write_event(
        ctx,
        principal,
        "account_key_revoked",
        account_id,
        {"key_id": key_id},
        key_id=key_id,
    )
    return KeyReport(key=key, audit_event_id=event_id, audit_error=error)


def key_rotate(
    ctx: OperationContext, principal: Principal, account_id: str, key_id: str
) -> KeyReport:
    """Rotate an active key; the old secret stops working immediately.

    A key of another account or an unknown id is ``not_found``. A revoked key is
    ``conflict``: it has no useful secret left to rotate.
    """
    require_admin(ctx, principal)
    outcome = _store(ctx).rotate_account_key(account_id, key_id)
    if outcome is None:
        raise OperationError("not_found", f"Account key '{key_id}' not found")
    key, changed = outcome
    if not changed:
        raise OperationError("conflict", f"Account key '{key_id}' is revoked")
    event_id, error = write_event(
        ctx,
        principal,
        "account_key_rotated",
        account_id,
        {"key_id": key_id},
        key_id=key_id,
    )
    return KeyReport(key=key, changed=True, audit_event_id=event_id, audit_error=error)
