"""Effective configuration and live settings routes."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from mansio_core.contracts import ContractError
from mansio_core.contracts.admin import parse_config_update

from mansio._vendor.httpserver import App
from mansio.operations import OperationError

from ._shared import RouteContext, json_body, operation_error

ADMIN_ACTION_HEADER = "x-mansio-admin-action"
ADMIN_ACTION_VALUE = "config"


def _same_origin(request: Any) -> bool:
    """Reject a cross-origin PATCH when the browser sends an Origin header."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc == request.headers.get("host", "")


def _forbidden(message: str) -> tuple[dict[str, str], int]:
    """Return the standard admin error document for a rejected mutation."""
    return operation_error(OperationError("forbidden", message))


def register(app: App, ctx: RouteContext) -> None:
    """Register the configuration snapshot and live settings routes."""
    view = ctx.view

    @app.get("/api/config")
    def get_config(request: Any) -> dict | tuple:
        try:
            return view.config(request.state.principal).to_dict()
        except OperationError as err:
            return operation_error(err)

    @app.patch("/api/config")
    def patch_config(request: Any) -> dict | tuple:
        if request.headers.get(ADMIN_ACTION_HEADER) != ADMIN_ACTION_VALUE:
            return _forbidden(f"Missing {ADMIN_ACTION_HEADER.upper()} header")
        if not _same_origin(request):
            return _forbidden("Cross-origin configuration changes are not allowed")
        try:
            dto = parse_config_update(json_body(request))
        except ContractError as err:
            return err.as_error(), 400
        try:
            return view.update_config(request.state.principal, dto).to_dict()
        except OperationError as err:
            return operation_error(err)
