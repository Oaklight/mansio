"""Human-as-agent: an admin user links one existing agent and mints tokens for it.

Ownership rule (until a membership record exists): an account-bound admin user
may link only an agent that is already owned by its account, i.e. an existing user
id whose live tokens are all in that account (``TokenStore.account_owns_user``).
A user id with no tokens (never had any, or all revoked) is not owned by anyone,
so it cannot be claimed: message-plane authorization is keyed by user id and the
id would carry whatever it was granted. Creating a brand-new agent identity stays
root-only. Root has no account and may link any agent that has live tokens.

The link is checked again whenever a token is minted, so a link that stopped being
valid (tokens revoked, agent moved) mints nothing. Tokens are issued in the
agent's single account; ``max_tokens`` and the disabled-account rule apply.
Changes are audited (``admin_user_agent_linked``, ``admin_user_agent_unlinked``,
``account_token_issued``) with the admin user id as actor and ids only: never the
token.
"""

from __future__ import annotations

from typing import Any

from mansio_core.types import is_valid_user_id

from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_operations
from mansio.operations.audit_events import write_event
from mansio.principal import Principal, PrincipalKind
from mansio.quotas import QuotaExceeded


def _session(ctx: OperationContext, principal: Principal) -> tuple[Any, dict[str, Any]]:
    """The token store and the signed-in admin user's row."""
    if principal.kind is not PrincipalKind.ADMIN_USER or not principal.admin_user_id:
        raise OperationError(
            "bad_request", "This needs a signed-in admin user, not a legacy session"
        )
    store = ctx.token_store
    if store is None:
        raise OperationError("unavailable", "Token store is not configured")
    user = store.get_admin_user(principal.admin_user_id)
    if user is None:
        raise OperationError("unauthorized", "Admin user no longer exists")
    return store, user


def _agent_accounts(store: Any, agent_id: str) -> list[str]:
    return sorted({t["account_id"] for t in store.list_user_tokens(agent_id)})


def _check_linkable(store: Any, principal: Principal, agent_id: str) -> None:
    """Raise unless this admin user may link (or keep linked) *agent_id*."""
    if principal.is_account_admin:
        if not store.account_owns_user(agent_id, principal.account_id or ""):
            raise OperationError(
                "forbidden",
                "An account admin may link only an agent that already belongs to its account; "
                "ask root to create a new agent",
            )
    elif not _agent_accounts(store, agent_id):
        raise OperationError("not_found", f"Agent '{agent_id}' not found")


def _describe(store: Any, agent_id: str) -> dict[str, Any]:
    tokens = store.list_user_tokens(agent_id)
    return {
        "user_id": agent_id,
        "token_count": len(tokens),
        "accounts": sorted({t["account_id"] for t in tokens}),
    }


def agent_get(ctx: OperationContext, principal: Principal) -> dict[str, Any] | None:
    """The linked agent (with its token count and accounts), or ``None``."""
    store, user = _session(ctx, principal)
    return _describe(store, user["agent_id"]) if user["agent_id"] else None


def agent_link(
    ctx: OperationContext, principal: Principal, agent_id: str
) -> tuple[dict[str, Any], bool, str | None, str | None]:
    """Link *agent_id*; return ``(agent, changed, audit_event_id, audit_error)``."""
    store, user = _session(ctx, principal)
    if not is_valid_user_id(agent_id):
        raise OperationError(
            "bad_request", "user_id must be 3-64 chars, lowercase alphanumeric + hyphens"
        )
    _check_linkable(store, principal, agent_id)
    if user["agent_id"] == agent_id:
        return _describe(store, agent_id), False, None, None
    store.set_admin_agent(user["id"], agent_id)
    event_id, error = write_event(
        ctx,
        principal,
        "admin_user_agent_linked",
        user["account_id"] or "",
        {"admin_user_id": user["id"], "agent_id": agent_id, "previous": user["agent_id"]},
        admin_user_id=user["id"],
    )
    return _describe(store, agent_id), True, event_id, error


def agent_unlink(
    ctx: OperationContext, principal: Principal
) -> tuple[bool, str | None, str | None]:
    """Unlink the agent; return ``(changed, audit_event_id, audit_error)``."""
    store, user = _session(ctx, principal)
    if not user["agent_id"]:
        return False, None, None
    store.set_admin_agent(user["id"], None)
    event_id, error = write_event(
        ctx,
        principal,
        "admin_user_agent_unlinked",
        user["account_id"] or "",
        {"admin_user_id": user["id"], "agent_id": user["agent_id"]},
        admin_user_id=user["id"],
    )
    return True, event_id, error


def agent_token(
    ctx: OperationContext, principal: Principal, label: str = ""
) -> tuple[dict[str, Any], str | None, str | None]:
    """Mint a token for the linked agent; return ``(token entry, event_id, audit_error)``."""
    store, user = _session(ctx, principal)
    agent_id = user["agent_id"]
    if not agent_id:
        raise OperationError("bad_request", "Link an agent first (PUT /api/me/agent)")
    _check_linkable(store, principal, agent_id)
    accounts = _agent_accounts(store, agent_id)
    if len(accounts) != 1:
        raise OperationError(
            "forbidden",
            f"Agent '{agent_id}' has tokens in {len(accounts)} accounts; cannot choose one",
        )
    account_id = accounts[0]
    account = store.get_account(account_id)
    if account is not None and account["state"] == "disabled":
        raise OperationError("forbidden", f"Account '{account_id}' is disabled")
    try:
        entry = store.create_token(user_id=agent_id, label=label, account_id=account_id)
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
        {"token_id": entry["id"], "user_id": agent_id, "via": "admin_user"},
        admin_user_id=user["id"],
    )
    return entry, event_id, error
