"""User CRUD and per-user token routes."""

from __future__ import annotations

from typing import Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import (
    parse_deprovision,
    parse_roster_group,
    parse_user_create,
    parse_user_token_create,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationError
from mansio.operations import accounts as account_operations
from mansio.quotas import QuotaExceeded

from ._scope import account_owns_user, forbidden, resolve_token_account, scope_of
from ._shared import RouteContext, json_body, operation_error, same_origin, service_unavailable

_ADMIN_ACTION_HEADER = "x-mansio-admin-action"


def register(app: App, ctx: RouteContext) -> None:
    """Register user listing, registration, detail, deletion and tokens."""
    _register_user_routes(app, ctx)
    _register_deprovision_route(app, ctx)
    _register_user_token_routes(app, ctx)


def _register_user_routes(app: App, ctx: RouteContext) -> None:
    token_store = ctx.token_store
    view = ctx.view

    @app.get("/api/users")
    def list_users(request: Any) -> dict | tuple:
        try:
            grouped = parse_roster_group(request.query_params)
            return view.users(request.state.principal, grouped).to_dict()
        except OperationError as err:
            return operation_error(err)

    _register_user_creation_route(app, ctx)

    @app.get("/api/users/<user_id>")
    def get_user(request: Any, user_id: str) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        try:
            detail = view.user_detail(request.state.principal, user_id)
        except OperationError as err:
            return operation_error(err)
        if detail is None:
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        return detail.to_dict()

    @app.delete("/api/users/<user_id>")
    def delete_user(request: Any, user_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin user changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        count = token_store.delete_user(user_id)
        if count == 0:
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        return view.user_deleted(count).to_dict()


def _register_deprovision_route(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    token_store = ctx.token_store

    @app.post("/api/users/<user_id>/deprovision")
    def deprovision_user(request: Any, user_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin deprovision is not allowed")
            )
        if token_store is None:
            return service_unavailable()
        if request.headers.get(_ADMIN_ACTION_HEADER) != "deprovision":
            return operation_error(
                OperationError("forbidden", f"Missing {_ADMIN_ACTION_HEADER.upper()} header")
            )
        try:
            dto = parse_deprovision(json_body(request) if request.body else {}, user_id)
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.deprovision(request.state.principal, dto).to_dict()
        except OperationError as err:
            return operation_error(err)


def _register_user_token_routes(app: App, ctx: RouteContext) -> None:
    token_store = ctx.token_store
    view = ctx.view

    @app.get("/api/users/<user_id>/tokens")
    def list_user_tokens(request: Any, user_id: str) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        scope = scope_of(request)
        if scope is not None and not account_owns_user(token_store, user_id, scope):
            # One answer for "missing", "tokenless" and "another account's", so
            # the response does not tell whether the id exists.
            return forbidden("User is not in your account")
        return view.user_tokens(user_id).to_dict()

    @app.post("/api/users/<user_id>/tokens")
    def create_user_token(request: Any, user_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin token changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        scope = scope_of(request)
        if scope is not None and not account_owns_user(token_store, user_id, scope):
            return forbidden("Only root may create tokens for a new or another account's user")
        if not token_store.user_exists(user_id):
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        try:
            label = parse_user_token_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            account_id = resolve_token_account(token_store, user_id, None, scope)
        except OperationError as err:
            return operation_error(err)
        try:
            entry = token_store.create_token(user_id=user_id, label=label, account_id=account_id)
        except QuotaExceeded as exc:
            account_operations.audit_quota_denial(
                ctx.operations,
                request.state.principal,
                exc.account_id,
                exc.quota,
                exc.detail("create_token"),
            )
            return operation_error(OperationError("quota_exceeded", str(exc)))
        return view.user_token_created(entry).to_dict(), 201


def _register_user_creation_route(app: App, ctx: RouteContext) -> None:
    """Register user creation, including the quota-denial mapping."""
    token_store = ctx.token_store
    view = ctx.view

    @app.post("/api/users")
    def register_user(request: Any) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin user changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        try:
            payload = parse_user_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        if token_store.user_exists(payload.user_id):
            return {
                "error": "Conflict",
                "message": f"User '{payload.user_id}' already exists",
            }, 409
        try:
            entry = token_store.create_token(
                user_id=payload.user_id,
                label=payload.label,
                account_id=payload.account_id or payload.user_id,
            )
        except QuotaExceeded as exc:
            account_operations.audit_quota_denial(
                ctx.operations,
                request.state.principal,
                exc.account_id,
                exc.quota,
                exc.detail("create_token"),
            )
            return operation_error(OperationError("quota_exceeded", str(exc)))
        return view.user_registered(payload.user_id, entry).to_dict(), 201
