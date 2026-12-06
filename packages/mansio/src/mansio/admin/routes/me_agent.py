"""Routes for the signed-in admin user's own agent: link, unlink and mint a token."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_agent_link, parse_my_token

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
    """503 without a token store, 403 for a cross-origin change."""
    if ctx.token_store is None:
        return service_unavailable()
    if not same_origin(request):
        return operation_error(OperationError("forbidden", "Cross-origin change is not allowed"))
    return None


def register(app: App, ctx: RouteContext) -> None:
    """Register ``/api/me/agent`` and ``/api/me/token``."""
    view = ctx.view

    @app.get("/api/me/agent")
    def get_agent(request: Any) -> dict | tuple:
        if ctx.token_store is None:
            return service_unavailable()
        try:
            return view.my_agent(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.put("/api/me/agent")
    def link_agent(request: Any) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_agent_link(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.agent_linked(request.state.principal, dto.user_id).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.delete("/api/me/agent")
    def unlink_agent(request: Any) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            return view.agent_unlinked(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/me/token")
    def create_my_token(request: Any) -> dict | tuple:
        if (refused := _refusal(ctx, request)) is not None:
            return refused
        try:
            dto = parse_my_token(json_body(request) if request.body else {})
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.my_token_created(request.state.principal, dto.label).to_dict(), 201
        except OperationError as err:
            return operation_error(err)
