"""Health and auth-check contracts."""

from __future__ import annotations

from dataclasses import dataclass

from mansio_core.contracts.base import WireResult


@dataclass(frozen=True, slots=True)
class HealthResult(WireResult):
    """Response of ``GET /health``."""

    status: str = "ok"


@dataclass(frozen=True, slots=True)
class AuthCheckResult(WireResult):
    """Response of ``GET /v1/auth/check``."""

    auth_mode: str
    has_tokens: bool
