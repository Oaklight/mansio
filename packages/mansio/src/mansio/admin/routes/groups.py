"""Admin routes for ACL groups: list, create, delete, add and remove members."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_group_create, parse_group_member

from mansio.operations import OperationError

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
            OperationError("forbidden", "Cross-origin group change is not allowed")
        )
    return None


def register(app: App, ctx: RouteContext) -> None:
    """Register group read and change routes."""
    _register_groups(app, ctx)
    _register_members(app, ctx)


def _register_groups(app: App, ctx: RouteContext) -> None:
    view = ctx.view
    token_store = ctx.token_store

    @app.get("/api/groups")
    def list_groups(request: Any) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        account_id = request.query_params.get("account_id")
        if isinstance(account_id, list):
            account_id = account_id[0] if account_id else None
        try:
            return view.groups(request.state.principal, account_id or None).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/groups")
    def create_group(request: Any) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_group_create(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.group_created(request.state.principal, dto).to_dict(), 201
        except OperationError as err:
            return operation_error(err)

    @app.get("/api/groups/<group_id>")
    def get_group(request: Any, group_id: str) -> dict | tuple:
        if token_store is None:
            return service_unavailable()
        try:
            return view.group(request.state.principal, group_id).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.delete("/api/groups/<group_id>")
    def delete_group(request: Any, group_id: str) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            return view.group_deleted(request.state.principal, group_id).to_dict()
        except OperationError as err:
            return operation_error(err)


def _register_members(app: App, ctx: RouteContext) -> None:
    view = ctx.view

    @app.post("/api/groups/<group_id>/members")
    def add_member(request: Any, group_id: str) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_group_member(json_body(request) if request.body else {}, group_id)
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.group_member_added(request.state.principal, dto).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.delete("/api/groups/<group_id>/members/<user_id>")
    def remove_member(request: Any, group_id: str, user_id: str) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            return view.group_member_removed(request.state.principal, group_id, user_id).to_dict()
        except OperationError as err:
            return operation_error(err)
