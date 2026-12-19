"""Admin routes for account keys: list, create and revoke (root only)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_account_key_create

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
    """Register ``/api/accounts/<id>/keys``; operations require a root admin."""
    view = ctx.view

    @app.get("/api/accounts/<account_id>/keys")
    def list_keys(request: Any, account_id: str) -> dict | tuple:
        if ctx.token_store is None:
            return service_unavailable()
        try:
            return view.account_keys(request.state.principal, account_id).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/accounts/<account_id>/keys")
    def create_key(request: Any, account_id: str) -> dict | tuple:
        if ctx.token_store is None:
            return service_unavailable()
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin account key change is not allowed")
            )
        try:
            dto = parse_account_key_create(json_body(request) if request.body else {}, account_id)
        except ContractError as err:
            return err.as_error(), 400
        try:
            result = view.account_key_created(request.state.principal, dto.account_id, dto.label)
        except OperationError as err:
            return operation_error(err)
        return result.to_dict(), 201

    @app.delete("/api/accounts/<account_id>/keys/<key_id>")
    def revoke_key(request: Any, account_id: str, key_id: str) -> dict | tuple:
        if ctx.token_store is None:
            return service_unavailable()
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin account key change is not allowed")
            )
        try:
            return view.account_key_revoked(request.state.principal, account_id, key_id).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/accounts/<account_id>/keys/<key_id>/rotate")
    def rotate_key(request: Any, account_id: str, key_id: str) -> dict | tuple:
        return _rotate_key(request, view, ctx.token_store, account_id, key_id)


def _rotate_key(
    request: Any, view: Any, token_store: Any, account_id: str, key_id: str
) -> dict | tuple:
    """Rotate one key, showing the replacement secret once (root only)."""
    if token_store is None:
        return service_unavailable()
    if not same_origin(request):
        return operation_error(
            OperationError("forbidden", "Cross-origin account key change is not allowed")
        )
    try:
        return view.account_key_rotated(request.state.principal, account_id, key_id).to_dict()
    except OperationError as err:
        return operation_error(err)
