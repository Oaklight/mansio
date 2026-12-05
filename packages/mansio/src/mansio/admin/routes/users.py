"""User CRUD and per-user token routes."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import (
    parse_deprovision,
    parse_roster_group,
    parse_user_create,
    parse_user_token_create,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationError

from ._shared import RouteContext, json_body, operation_error

_ADMIN_ACTION_HEADER = "x-mansio-admin-action"


def _same_origin(request: Any) -> bool:
    """Reject a cross-origin mutation when the browser sends an Origin header."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc == request.headers.get("host", "")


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

    @app.post("/api/users")
    def register_user(request: Any) -> dict | tuple:
        if token_store is None:
            return {
                "error": "Service Unavailable",
                "message": "Token store not configured",
            }, 503
        try:
            payload = parse_user_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        if token_store.user_exists(payload.user_id):
            return {
                "error": "Conflict",
                "message": f"User '{payload.user_id}' already exists",
            }, 409
        entry = token_store.create_token(user_id=payload.user_id, label=payload.label)
        return view.user_registered(payload.user_id, entry).to_dict(), 201

    @app.get("/api/users/<user_id>")
    def get_user(request: Any, user_id: str) -> dict | tuple:
        if token_store is None:
            return {"error": "Service Unavailable"}, 503
        try:
            detail = view.user_detail(request.state.principal, user_id)
        except OperationError as err:
            return operation_error(err)
        if detail is None:
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        return detail.to_dict()

    @app.delete("/api/users/<user_id>")
    def delete_user(request: Any, user_id: str) -> dict | tuple:
        if token_store is None:
            return {"error": "Service Unavailable"}, 503
        count = token_store.delete_user(user_id)
        if count == 0:
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        return view.user_deleted(count).to_dict()


def _register_deprovision_route(app: App, ctx: RouteContext) -> None:
    view = ctx.view

    @app.post("/api/users/<user_id>/deprovision")
    def deprovision_user(request: Any, user_id: str) -> dict | tuple:
        if request.headers.get(_ADMIN_ACTION_HEADER) != "deprovision":
            return operation_error(
                OperationError("forbidden", f"Missing {_ADMIN_ACTION_HEADER.upper()} header")
            )
        if not _same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin deprovision is not allowed")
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
            return {"error": "Service Unavailable"}, 503
        return view.user_tokens(user_id).to_dict()

    @app.post("/api/users/<user_id>/tokens")
    def create_user_token(request: Any, user_id: str) -> dict | tuple:
        if token_store is None:
            return {"error": "Service Unavailable"}, 503
        if not token_store.user_exists(user_id):
            return {"error": "Not Found", "message": f"User '{user_id}' not found"}, 404
        try:
            label = parse_user_token_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        entry = token_store.create_token(user_id=user_id, label=label)
        return view.user_token_created(entry).to_dict(), 201
