"""Poll-cursor read and merge contracts.

A cursor map is ``channel -> message id`` for the caller's session; the
session comes from the request context (``X-Mansio-Session``), not the body.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mansio_core.contracts.base import WireResult


@dataclass(frozen=True, slots=True)
class CursorGetRequest:
    """Query parameters of ``GET /v1/cursors``.

    ``user_id`` names the owner and is required for a privileged caller; a
    scoped caller may omit it or repeat its own id.
    """

    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class CursorPutRequest:
    """Body of ``PUT /v1/cursors``: the positions to merge into the stored map."""

    cursors: dict[str, str] = field(default_factory=dict)
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class CursorGetResult(WireResult):
    """Response of ``GET /v1/cursors``: the caller's effective cursor map."""

    cursors: dict[str, str]


@dataclass(frozen=True, slots=True)
class CursorPutResult(WireResult):
    """Response of ``PUT /v1/cursors``: the merged map the client adopts."""

    cursors: dict[str, str]
