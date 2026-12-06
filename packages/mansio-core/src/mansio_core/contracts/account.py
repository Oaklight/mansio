"""Contracts of the account-key API (``/v1/account``).

An account key manages one account's agent tokens. The account is always the
key's: a body or query that names another one is refused, and these documents
never carry a key or a token hash.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, ClassVar

from mansio_core.contracts.base import WireResult
from mansio_core.contracts.errors import ContractError
from mansio_core.types import is_valid_user_id

MAX_TOKEN_LABEL = 120


@dataclass(frozen=True, slots=True)
class AccountTokenCreateRequest:
    """Body of ``POST /v1/account/tokens``."""

    user_id: str
    label: str = ""


def parse_account_token_create(body: Any) -> AccountTokenCreateRequest:
    """Parse ``POST /v1/account/tokens``; an ``account_id`` in the body is refused."""
    if not isinstance(body, dict):
        raise ContractError("Request body must be a JSON object")
    if "account_id" in body:
        raise ContractError(
            "account_id is taken from the key and cannot be set", field="account_id"
        )
    user_id = body.get("user_id")
    if not isinstance(user_id, str) or not is_valid_user_id(user_id.strip()):
        raise ContractError(
            "user_id must be 3-64 chars, lowercase alphanumeric + hyphens", field="user_id"
        )
    label = body.get("label", "")
    if not isinstance(label, str) or len(label) > MAX_TOKEN_LABEL:
        raise ContractError(
            f"label must be a string of at most {MAX_TOKEN_LABEL} characters", field="label"
        )
    return AccountTokenCreateRequest(user_id=user_id.strip(), label=label)


@dataclass(frozen=True, slots=True)
class AccountResult(WireResult):
    """Response of ``GET /v1/account``: the key's account, quotas and usage."""

    account: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AccountTokensResult(WireResult):
    """Response of ``GET /v1/account/tokens`` (no secrets)."""

    account_id: str = ""
    tokens: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AccountTokenCreatedResult(WireResult):
    """Response of ``POST /v1/account/tokens``; ``token`` carries the plaintext once."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    token: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountTokenRotatedResult(WireResult):
    """Response of ``POST /v1/account/tokens/<id>/rotate``; token shown once."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    token: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountTokenRevokedResult(WireResult):
    """Response of ``DELETE /v1/account/tokens/<id>``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    deleted: str = ""
    audit_event_id: str | None = None
    audit_error: str | None = None
