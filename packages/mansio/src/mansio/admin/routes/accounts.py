"""Admin routes for accounts: list, detail, state, quota, login and password."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import (
    parse_account_create,
    parse_account_password,
    parse_account_quota,
    parse_account_state,
)

from mansio.operations import OperationError

from ..auth import SessionAuth
from ._shared import (
    json_body,
    operation_error,
    same_origin,
    service_unavailable,
)

if TYPE_CHECKING:
    from mansio._vendor.httpserver import App

    from ._shared import RouteContext


def register(app: App, ctx: RouteContext) -> None:
    """Register account read, state, quota and login routes."""
    view = ctx.view
    token_store = ctx.token_store

    @app.get("/api/accounts")
    def list_accounts(request: Any) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        try:
            return view.accounts(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.get("/api/accounts/<account_id>")
    def get_account(request: Any, account_id: str) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        try:
            return view.account(request.state.principal, account_id).to_dict()
        except OperationError as err:
            return operation_error(err)

    _register_delete_route(app, ctx)

    def _change(request: Any, account_id: str, *, disable: bool) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin account change is not allowed")
            )
        try:
            dto = parse_account_state(json_body(request) if request.body else {}, account_id)
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.account_state(request.state.principal, dto, disable=disable).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/accounts/<account_id>/disable")
    def disable_account(request: Any, account_id: str) -> dict | tuple:
        return _change(request, account_id, disable=True)

    @app.post("/api/accounts/<account_id>/enable")
    def enable_account(request: Any, account_id: str) -> dict | tuple:
        return _change(request, account_id, disable=False)

    _register_login_routes(app, ctx)
    _register_quota_route(app, ctx)


def _refusal(token_store: Any, request: Any) -> tuple | None:
    """503 without a token store, 403 for a cross-origin mutation."""
    if token_store is None:
        return service_unavailable()
    if not same_origin(request):
        return operation_error(
            OperationError("forbidden", "Cross-origin account change is not allowed")
        )
    return None


def _register_delete_route(app: App, ctx: RouteContext) -> None:
    """Register the root-only, non-forced account delete."""
    view = ctx.view
    token_store = ctx.token_store
    auth = ctx.auth

    @app.delete("/api/accounts/<account_id>")
    def delete_account(request: Any, account_id: str) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin account deletion is not allowed")
            )
        try:
            result = view.account_deleted(request.state.principal, account_id)
        except OperationError as err:
            return operation_error(err)
        if result.deleted and auth is not None:
            # The account row and its login are gone; end every session it had.
            auth.revoke_account_sessions(account_id)
        return result.to_dict()


def _register_login_routes(app: App, ctx: RouteContext) -> None:
    """Register who-am-I, create-account and password routes."""
    view = ctx.view

    @app.get("/api/me")
    def me(request: Any) -> dict | tuple:
        try:
            return view.me(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    _register_create_route(app, ctx)
    _register_password_route(app, ctx)


def _register_create_route(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    token_store = ctx.token_store

    @app.post("/api/accounts")
    def create_account(request: Any) -> dict | tuple:
        if (refused := _refusal(token_store, request)) is not None:
            return refused
        try:
            dto = parse_account_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.account_created(request.state.principal, dto).to_dict(), 201
        except OperationError as err:
            return operation_error(err)


def _register_password_route(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    token_store = ctx.token_store
    auth = ctx.auth

    @app.post("/api/accounts/<account_id>/password")
    def change_password(request: Any, account_id: str) -> dict | tuple:
        if (refused := _refusal(token_store, request)) is not None:
            return refused
        try:
            dto = parse_account_password(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        client_ip = request.client_addr[0]
        if auth is not None:
            wait = auth._check_rate_limit(client_ip)
            if wait > 0:
                return {"error": "Too many attempts", "retry_after": round(wait, 1)}, 429
        try:
            result = view.account_password(request.state.principal, account_id, dto)
        except OperationError as err:
            if auth is not None and err.message == "Current password is incorrect":
                auth._record_failure(client_ip)
            return operation_error(err)
        if auth is not None:
            # A new password ends the account's other sessions; the caller keeps its own.
            auth.revoke_account_sessions(
                account_id, keep=request.cookies.get(SessionAuth.COOKIE_NAME)
            )
        return result.to_dict()


def _register_quota_route(app: App, ctx: RouteContext) -> None:
    """Register the quota mutation separately to keep register simple."""
    view = ctx.view
    token_store = ctx.token_store

    @app.post("/api/accounts/<account_id>/quota")
    def set_account_quota(request: Any, account_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin account change is not allowed")
            )
        if token_store is None:
            return service_unavailable()
        try:
            dto = parse_account_quota(json_body(request) if request.body else {}, account_id)
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.account_quota(request.state.principal, dto).to_dict()
        except OperationError as err:
            return operation_error(err)
