"""Poll-cursor routes."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mansio_core.contracts import (
    ContractError,
    CursorGetResult,
    CursorPutResult,
    parse_cursor_get,
    parse_cursor_put,
)

from mansio._vendor.httpserver import App
from mansio.operations import OperationContext, OperationError
from mansio.operations.cursors import get as get_cursors
from mansio.operations.cursors import put as put_cursors

from ._common import _bad_request, _json_body, _operation_error, session_context

if TYPE_CHECKING:
    from mansio._vendor.httpserver import Request

    from . import RouteContext


def register(app: App, ctx: RouteContext) -> None:
    """Register ``GET`` and ``PUT`` ``/v1/cursors``."""
    operations = OperationContext(
        bus=ctx.bus,
        authz=ctx.authz,
        token_store=ctx.token_store,
        allow_unauthenticated=ctx.allow_unauthenticated,
        settings=ctx.settings,
    )

    @app.get("/v1/cursors")
    async def cursors_get(request: Request) -> dict | tuple:
        try:
            query = parse_cursor_get(request.query_params)
        except ContractError as err:
            return _bad_request(err)

        try:
            cursors = await asyncio.to_thread(
                get_cursors, session_context(operations, request), request.state.principal, query
            )
        except OperationError as err:
            return _operation_error(err)

        return CursorGetResult(cursors=cursors).to_dict()

    @app.put("/v1/cursors")
    async def cursors_put(request: Request) -> dict | tuple:
        try:
            body = parse_cursor_put(_json_body(request, "JSON body required"))
        except ContractError as err:
            return _bad_request(err)

        try:
            cursors = await asyncio.to_thread(
                put_cursors, session_context(operations, request), request.state.principal, body
            )
        except OperationError as err:
            return _operation_error(err)

        return CursorPutResult(cursors=cursors).to_dict()
