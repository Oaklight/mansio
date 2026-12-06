"""Admin routes for admin users: who am I, roster, create, disable, password."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import (
    parse_admin_user_create,
    parse_admin_user_password,
    parse_admin_user_state,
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


def _refusal(ctx: RouteContext, request: Any) -> tuple | None:
    """503 without a token store, 403 for a cross-origin mutation."""
    if ctx.token_store is None:
        return service_unavailable()
    if not same_origin(request):
        return operation_error(
            OperationError("forbidden", "Cross-origin admin user change is not allowed")
        )
    return None


def register(app: App, ctx: RouteContext) -> None:
    """Register the admin user routes."""
    _register_reads(app, ctx)
    _register_changes(app, ctx)
    _register_password(app, ctx)


def _register_reads(app: App, ctx: RouteContext) -> None:
    view = ctx.view

    @app.get("/api/me")
    def me(request: Any) -> dict | tuple:
        try:
            return view.me(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.get("/api/admin-users")
    def list_admin_users(request: Any) -> dict | tuple:
        if ctx.token_store is None:
            return service_unavailable()
        try:
            return view.admin_users(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)


def _register_changes(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    auth = ctx.auth

    @app.post("/api/admin-users")
    def create_admin_user(request: Any) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_admin_user_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.admin_user_created(request.state.principal, dto).to_dict(), 201
        except OperationError as err:
            return operation_error(err)

    @app.patch("/api/admin-users/<admin_user_id>")
    def update_admin_user(request: Any, admin_user_id: str) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_admin_user_state(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            result = view.admin_user_updated(request.state.principal, admin_user_id, dto)
        except OperationError as err:
            return operation_error(err)
        if dto.state == "disabled" and auth is not None:
            auth.revoke_user_sessions(admin_user_id)
        return result.to_dict()


def _register_password(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    auth = ctx.auth

    @app.post("/api/admin-users/<admin_user_id>/password")
    def change_password(request: Any, admin_user_id: str) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_admin_user_password(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        client_ip = request.client_addr[0]
        if auth is not None:
            wait = auth._check_rate_limit(client_ip)
            if wait > 0:
                return {"error": "Too many attempts", "retry_after": round(wait, 1)}, 429
        try:
            result = view.admin_user_password(request.state.principal, admin_user_id, dto)
        except OperationError as err:
            if auth is not None and err.message == "Current password is incorrect":
                auth._record_failure(client_ip)
            return operation_error(err)
        if auth is not None:
            # A new password ends the user's other sessions; the caller keeps its own.
            auth.revoke_user_sessions(
                admin_user_id, keep=request.cookies.get(SessionAuth.COOKIE_NAME)
            )
        return result.to_dict()
