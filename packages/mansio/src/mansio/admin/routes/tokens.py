"""Token CRUD routes."""

from __future__ import annotations

from typing import Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_token_create, parse_token_filter

from mansio._vendor.httpserver import App
from mansio.operations import OperationError
from mansio.operations import accounts as account_operations
from mansio.quotas import QuotaExceeded, quota_operation_error

from ._shared import RouteContext, json_body, operation_error, same_origin, service_unavailable


def register(app: App, ctx: RouteContext) -> None:
    """Register token listing, creation, deletion and rotation."""
    token_store = ctx.token_store
    view = ctx.view

    @app.get("/api/tokens")
    def list_tokens(request: Any) -> dict | tuple:
        try:
            account_id = parse_token_filter(request.query_params)
        except ContractError as err:
            return err.as_error(), 400
        return view.tokens(account_id).to_dict()

    _register_create_route(app, ctx)

    @app.delete("/api/tokens/<token_id>")
    def delete_token(request: Any, token_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin token changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        if token_store.delete_token(token_id):
            return view.token_deleted(token_id).to_dict()
        return {"error": "Not Found", "message": f"Token '{token_id}' not found"}, 404

    @app.post("/api/tokens/<token_id>/rotate")
    def rotate_token(request: Any, token_id: str) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin token changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        result = token_store.rotate_token(token_id)
        if result is None:
            return {"error": "Not Found", "message": f"Token '{token_id}' not found"}, 404
        return view.token_rotated(result).to_dict()


def _register_create_route(app: App, ctx: RouteContext) -> None:
    """Register token creation, including the quota-denial mapping."""
    token_store = ctx.token_store
    view = ctx.view

    @app.post("/api/tokens")
    def create_token(request: Any) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin token changes are not allowed")
            )
        if token_store is None:
            return service_unavailable()
        try:
            payload = parse_token_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        if payload.supertoken:
            entry = token_store.create_token(user_id=None, label=payload.label)
            return view.token_created(entry, supertoken=True).to_dict(), 201
        try:
            entry = token_store.create_token(user_id=payload.user_id, label=payload.label)
        except QuotaExceeded as exc:
            account_operations.audit_quota_denial(
                ctx.operations,
                request.state.principal,
                exc.account_id,
                exc.quota,
                exc.detail("create_token"),
            )
            return operation_error(quota_operation_error(exc))
        return view.token_created(entry).to_dict(), 201
