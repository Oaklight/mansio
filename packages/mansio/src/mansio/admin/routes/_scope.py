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


def account_admin_may_call(method: str, path: str) -> bool:
    """Whether an account-bound admin user may call this route at all."""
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
