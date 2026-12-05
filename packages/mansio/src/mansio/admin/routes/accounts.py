"""Admin routes for accounts: list, detail, disable and enable."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_account_quota, parse_account_state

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


def register(app: App, ctx: RouteContext) -> None:
    """Register account read and state-change routes."""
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

    _register_quota_route(app, ctx)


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
