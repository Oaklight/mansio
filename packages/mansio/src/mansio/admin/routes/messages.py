"""Message query and publish routes."""

from __future__ import annotations

from typing import Any

from mansio_core.contracts import ContractError, parse_publish
from mansio_core.contracts.admin import parse_admin_messages

from mansio._vendor.httpserver import App
from mansio.operations import OperationError
from mansio.operations import messages as message_operations

from ._shared import RouteContext, json_body, operation_error, same_origin


def register(app: App, ctx: RouteContext) -> None:
    """Register message reads and the publish route."""
    view = ctx.view

    @app.get("/api/messages")
    def get_messages(request: Any) -> dict | tuple:
        try:
            query = parse_admin_messages(request.query_params)
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.messages(request.state.principal, query).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.post("/api/messages")
    def publish_message(request: Any) -> dict | tuple:
        if not same_origin(request):
            return operation_error(
                OperationError("forbidden", "Cross-origin publishing is not allowed")
            )
        try:
            payload = parse_publish(json_body(request))
        except ContractError as err:
            return err.as_error(), 400
        try:
            outcome = message_operations.publish(ctx.operations, request.state.principal, payload)
        except OperationError as err:
            return operation_error(err)
        return view.message_published(outcome.message_id).to_dict()
