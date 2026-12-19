"""Shared dependencies and error mapping for the admin route modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from mansio_core.contracts import ContractError, ErrorResult

from mansio.operations import OperationContext, OperationError

if TYPE_CHECKING:
    from mansio.token_store import TokenStore

    from ..auth import SessionAuth
    from ..view import AdminView

_OPERATION_STATUS = {
    "bad_request": 400,
    "unauthorized": 401,
    "forbidden": 403,
    "not_found": 404,
    "conflict": 409,
    "unavailable": 503,
    "quota_exceeded": 403,
    "rate_limited": 429,
}

_OPERATION_LABEL = {
    "bad_request": "Bad Request",
    "unauthorized": "Unauthorized",
    "forbidden": "Forbidden",
    "not_found": "Not Found",
    "conflict": "Conflict",
    "unavailable": "Service Unavailable",
    "quota_exceeded": "Quota Exceeded",
    "rate_limited": "Too Many Requests",
}


@dataclass(frozen=True, slots=True)
class RouteContext:
    """Dependencies shared by the admin route modules."""

    view: AdminView
    operations: OperationContext
    token_store: TokenStore | None
    auth: SessionAuth | None
    serve_ui: bool


def json_body(request: Any, message: str = "Request body must be valid JSON") -> Any:
    """Decode an admin request body, mapping decode failures to a contract error."""
    try:
        return request.json()
    except ValueError as exc:
        raise ContractError(message) from exc


def same_origin(request: Any) -> bool:
    """Reject a cross-origin mutation when the browser sends an Origin header."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    parts = urlsplit(origin)
    return parts.scheme in ("http", "https") and parts.netloc == request.headers.get("host", "")


def service_unavailable(
    message: str = "Token store not configured",
) -> tuple[dict[str, str], int]:
    """Return the standard admin 503 document for a missing dependency."""
    return {"error": "Service Unavailable", "message": message}, 503


def operation_error(
    err: OperationError,
) -> tuple[dict[str, str], int] | tuple[dict[str, str], int, dict[str, str]]:
    """Map an operation failure to the admin error document and headers."""
    body, status = (
        ErrorResult(error=_OPERATION_LABEL[err.kind], message=err.message).to_dict(),
        _OPERATION_STATUS[err.kind],
    )
    if err.retry_after is None:
        return body, status
    return body, status, {"Retry-After": str(err.retry_after)}
