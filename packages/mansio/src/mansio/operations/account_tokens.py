"""Agent-token management for an authenticated account key (scope ``token_manage``).

Every function takes the key's principal and derives the account from it; there
is no account argument to forge. A key may issue a token only for a user id that
already has live tokens, all in its own account (so it cannot claim a tokenless,
revoked or foreign id), and may list, rotate or revoke only its own account's
tokens. ``max_tokens`` applies through :meth:`TokenStore.create_token`. Each
change is audited (``account_token_issued`` / ``account_token_rotated`` /
``account_token_revoked``) with the key's id as actor; events carry the token
id, never the token.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_operations
from mansio.operations.audit_events import write_event
from mansio.principal import Principal, PrincipalKind
from mansio.quotas import QuotaExceeded


@dataclass(frozen=True, slots=True)
class TokenReport:
    """Outcome of an issue or revoke."""

    token: dict[str, Any]
    audit_event_id: str | None = None
    audit_error: str | None = None


def _account(ctx: OperationContext, principal: Principal) -> tuple[Any, str]:
    """The token store and the key's account, or ``forbidden`` for any other caller."""
    if principal.kind is not PrincipalKind.ACCOUNT_KEY or not principal.account_id:
        raise OperationError("forbidden", "This endpoint requires an account key")
    if ctx.token_store is None:
        raise OperationError("unavailable", "Token store is not configured")
    return ctx.token_store, principal.account_id


def list_tokens(ctx: OperationContext, principal: Principal) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(account_id, tokens)`` of the key's account (no secrets)."""
    store, account_id = _account(ctx, principal)
    return account_id, store.list_tokens(account_id)


def account_info(ctx: OperationContext, principal: Principal) -> dict[str, Any]:
    """Return the key's account, including state, quotas and usage counts."""
    store, account_id = _account(ctx, principal)
    account = store.get_account(account_id)
    if account is None:
        raise OperationError("not_found", f"Account '{account_id}' not found")
    return account


def issue_token(
    ctx: OperationContext, principal: Principal, user_id: str, label: str = ""
) -> TokenReport:
    """Issue an agent token for an existing user of the key's account."""
    store, account_id = _account(ctx, principal)
    if not store.account_owns_user(user_id, account_id):
        raise OperationError(
            "forbidden",
            "An account key may issue tokens only for a user that already belongs to its "
            "account; ask root to create a new user",
        )
    try:
        entry = store.create_token(user_id=user_id, label=label, account_id=account_id)
    except QuotaExceeded as exc:
        account_operations.audit_quota_denial(
            ctx, principal, exc.account_id, exc.quota, exc.detail("create_token")
        )
        raise OperationError("quota_exceeded", str(exc)) from exc
    event_id, error = write_event(
        ctx,
        principal,
        "account_token_issued",
        account_id,
        {"token_id": entry["id"], "user_id": user_id},
        key_id=principal.account_key_id or "",
    )
    return TokenReport(token=entry, audit_event_id=event_id, audit_error=error)


def rotate_token(ctx: OperationContext, principal: Principal, token_id: str) -> TokenReport:
    """Rotate one of the key's account's tokens; another account's id is ``not_found``."""
    store, account_id = _account(ctx, principal)
    token = next((t for t in store.list_tokens(account_id) if t["id"] == token_id), None)
    if token is None:
        raise OperationError("not_found", f"Token '{token_id}' not found")
    entry = store.rotate_token(token_id)
    if entry is None:
        raise OperationError("not_found", f"Token '{token_id}' not found")
    event_id, error = write_event(
        ctx,
        principal,
        "account_token_rotated",
        account_id,
        {"token_id": token_id, "user_id": token["user_id"]},
        key_id=principal.account_key_id or "",
    )
    return TokenReport(token=entry, audit_event_id=event_id, audit_error=error)


def revoke_token(ctx: OperationContext, principal: Principal, token_id: str) -> TokenReport:
    """Delete one of the key's account's tokens; another account's id is ``not_found``."""
    store, account_id = _account(ctx, principal)
    token = next((t for t in store.list_tokens(account_id) if t["id"] == token_id), None)
    if token is None or not store.delete_token(token_id):
        raise OperationError("not_found", f"Token '{token_id}' not found")
    event_id, error = write_event(
        ctx,
        principal,
        "account_token_revoked",
        account_id,
        {"token_id": token_id, "user_id": token["user_id"]},
        key_id=principal.account_key_id or "",
    )
    return TokenReport(token=token, audit_event_id=event_id, audit_error=error)
