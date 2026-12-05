"""Channel listing route."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from mansio_core.contracts import ChannelsResult, parse_channels

from mansio._vendor.httpserver import App
from mansio.operations import OperationContext
from mansio.operations.channels import list_channels

from ._common import session_context

if TYPE_CHECKING:
    from mansio._vendor.httpserver import Request

    from . import RouteContext


def register(app: App, ctx: RouteContext) -> None:
    """Register GET /v1/channels."""
    operations = OperationContext(
        bus=ctx.bus,
        authz=ctx.authz,
        token_store=ctx.token_store,
        allow_unauthenticated=ctx.allow_unauthenticated,
        settings=ctx.settings,
    )

    @app.get("/v1/channels")
    async def channels(request: Request) -> dict | tuple:
        query = parse_channels(request.query_params)
        channels_out = await asyncio.to_thread(
            list_channels,
            session_context(operations, request),
            request.state.principal,
            query.detail,
            query.include_system,
        )
        return ChannelsResult(channels=channels_out).to_dict()
