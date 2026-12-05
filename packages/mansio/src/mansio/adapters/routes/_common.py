"""Response helpers shared by route modules.

Only helpers used by more than one route group live here; module-specific
helpers stay with their group. Policy lives in ``mansio.operations``;
the mapper below only turns an operation error into the HTTP error
document.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from mansio_core.contracts import ContractError, ErrorResult

from mansio.operations import OperationContext, OperationError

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


def session_context(operations: OperationContext, request: Any) -> OperationContext:
    """Return *operations* scoped to the request's ``X-Mansio-Session``.

    Each route registers one context at startup; a session is per request.
    The copy is cheap because the context is a frozen dataclass, and the
    original instance stays the no-session value for routes that do not
    read request state.
    """
    session_id = getattr(request.state, "session_id", None)
    if session_id is None:
        return operations
    return replace(operations, session_id=session_id)


def _operation_error(
    err: OperationError,
) -> tuple[dict, int] | tuple[dict, int, dict[str, str]]:
    """Map an operation failure to its HTTP error document and headers."""
    body, status = _error(_OPERATION_LABEL[err.kind], err.message, _OPERATION_STATUS[err.kind])
    if err.retry_after is None:
        return body, status
    return body, status, {"Retry-After": str(err.retry_after)}


def _error_body(error: str, message: str) -> dict[str, str]:
    """Return one of the shared error documents."""
    return ErrorResult(error=error, message=message).to_dict()


def _error(error: str, message: str, status: int) -> tuple[dict[str, str], int]:
    """Return an error document with its HTTP status."""
    return _error_body(error, message), status


def _bad_request(err: ContractError) -> tuple[dict[str, str], int]:
    """Return a contract error as an HTTP 400 response."""
    return _error_body("Bad Request", err.message), 400


def _json_body(request: Any, message: str = "Request body must be valid JSON") -> Any:
    """Decode the request body, mapping JSON failures to a contract error."""
    try:
        return request.json()
    except Exception as exc:
        raise ContractError(message) from exc
