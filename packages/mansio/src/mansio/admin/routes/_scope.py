"""Account scoping for admin routes that an account-bound admin user may use.

An admin user bound to one account (not root) reaches only the routes in
:data:`ACCOUNT_ADMIN_ROUTES`; the server middleware answers 403 for every other
admin route, so a route that is added later is closed to them until it is listed
here on purpose. The routes listed still enforce the account: they never return
or change another account's tokens or users, and an account admin cannot mint a
supertoken. Root and the legacy admin session are not scoped.
"""

from __future__ import annotations

import re
from typing import Any

from mansio.operations import OperationError

from ._shared import operation_error

# (method, path regex) an account-bound admin user may call at all.
ACCOUNT_ADMIN_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (method, re.compile(pattern))
    for method, pattern in (
        ("GET", r"^/api/me$"),
        ("GET", r"^/api/me/agent$"),
        ("PUT", r"^/api/me/agent$"),
        ("DELETE", r"^/api/me/agent$"),
        ("POST", r"^/api/me/token$"),
        ("GET", r"^/api/auth-check$"),
        ("GET", r"^/api/accounts$"),
        ("GET", r"^/api/accounts/[^/]+$"),
        ("POST", r"^/api/admin-users/[^/]+/password$"),
        ("GET", r"^/api/tokens$"),
        ("POST", r"^/api/tokens$"),
        ("DELETE", r"^/api/tokens/[^/]+$"),
        ("POST", r"^/api/tokens/[^/]+/rotate$"),
        ("GET", r"^/api/users/[^/]+/tokens$"),
        ("POST", r"^/api/users/[^/]+/tokens$"),
    )
)


READ_METHODS = frozenset({"GET", "HEAD"})


def account_admin_may_call(method: str, path: str) -> bool:
    """Whether an account-bound admin user may call this route at all (HEAD is GET)."""
    method = "GET" if method == "HEAD" else method
    return any(m == method and pattern.match(path) for m, pattern in ACCOUNT_ADMIN_ROUTES)


def scope_of(request: Any) -> str | None:
    """The account an account-bound admin user is limited to, else ``None``."""
    principal = request.state.principal
    return principal.account_id if principal.is_account_admin else None


def forbidden(message: str) -> tuple:
    """A 403 admin error document."""
    return operation_error(OperationError("forbidden", message))


def token_account(store: Any, token_id: str) -> str | None:
    """The account of token *token_id*, or ``None`` if there is no such token."""
    for token in store.list_tokens():
        if token["id"] == token_id:
            return token["account_id"]
    return None


def user_accounts(store: Any, user_id: str) -> set[str]:
    """The accounts a user's tokens belong to (empty if the user has none)."""
    return {token["account_id"] for token in store.list_user_tokens(user_id)}


def account_owns_user(store: Any, user_id: str, account_id: str) -> bool:
    """Whether *user_id* already has live tokens and every one is in *account_id*.

    A user id with no tokens (never had any, or all revoked) is **not** owned by
    any account: message-plane authorization is keyed by user id, so minting a
    token for a tokenless id would hand out whatever that id was granted
    (channel ACLs, notebook, DMs). Only root may create a new user, until the
    membership record of the identity model exists.
    """
    return bool(store.account_owns_user(user_id, account_id))


def resolve_token_account(
    store: Any,
    user_id: str,
    requested: str | None,
    scope: str | None,
) -> str:
    """Pick the explicit account for a new agent token.

    An account-bound admin user is confined to *scope*. Root or the legacy
    admin session may pass *requested*, but an agent already in one account
    cannot silently move to another. Without *requested*, an existing single
    account wins; a brand-new user falls back to ``user_id`` (the legacy
    default) so old clients keep working.

    Raises:
        OperationError: ``forbidden`` for another account or a move between
            accounts, ``bad_request`` when the agent already spans accounts.
    """
    accounts = user_accounts(store, user_id)
    if scope is not None:
        if requested is not None and requested != scope:
            raise OperationError("forbidden", "A new token must stay in your account")
        return scope
    if requested is not None:
        if accounts and requested not in accounts:
            raise OperationError(
                "forbidden", f"User '{user_id}' already belongs to another account"
            )
        return requested
    if len(accounts) == 1:
        return next(iter(accounts))
    if len(accounts) > 1:
        raise OperationError(
            "bad_request", f"User '{user_id}' has tokens in multiple accounts; pass account_id"
        )
    return user_id
