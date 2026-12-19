"""Errors raised while parsing a wire contract, and the error document."""

from __future__ import annotations

from dataclasses import dataclass

from mansio_core.contracts.base import WireResult


class ContractError(ValueError):
    """A request body or query parameter violates its contract.

    The message is safe to return to the caller.  Route handlers map this
    to HTTP 400 with the shared error envelope.

    Args:
        message: Human-readable, caller-safe explanation.
        field: Optional field or parameter name.
    """

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.field = field

    def as_error(self) -> dict[str, str]:
        """Return the shared error envelope for this failure."""
        return {"error": "Bad Request", "message": self.message}


@dataclass(frozen=True, slots=True)
class ErrorResult(WireResult):
    """Error body shared by every bus route."""

    error: str
    message: str
