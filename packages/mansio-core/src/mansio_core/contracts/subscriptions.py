"""Subscription request and response contracts.

A subscription owns one stream and one cursor.  Its filter is stored on the
subscription, so two consumers of the same stream can advance independently.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from mansio_core.contracts.base import WireResult
from mansio_core.contracts.errors import ContractError
from mansio_core.types import SUBSCRIPTION_MODES, Message, Subscription

MAX_SUBSCRIPTION_STREAM_LEN = 256
MAX_SUBSCRIPTION_POLL_LIMIT = 10_000
MAX_SUBSCRIPTION_FILTER_KEYS = 32
MAX_SUBSCRIPTION_FILTER_VALUE_LEN = 256
SUBSCRIPTION_FILTER_KEYS = frozenset(
    {
        "msg_type",
        "thread_id",
        "intent",
        "kind",
        "project",
        "task",
        "assignee",
        "reviewer",
        "schema_version",
        "include_own",
    }
)
_SUBSCRIPTION_ID = re.compile(r"[0-9A-Za-z_-]{1,128}")
QueryValue = str | Sequence[str] | None


@dataclass(frozen=True, slots=True)
class SubscriptionListRequest:
    """Query parameters of ``GET /v1/subscriptions``."""

    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubscriptionCreateRequest:
    """Body of ``POST /v1/subscriptions``."""

    stream: str
    mode: str = "pull"
    filter: dict[str, Any] | None = None
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubscriptionAdvanceRequest:
    """Body of ``POST /v1/subscriptions/<id>/advance``."""

    cursor: str
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class SubscriptionResult(WireResult):
    """Response carrying one subscription."""

    subscription: Subscription


@dataclass(frozen=True, slots=True)
class SubscriptionsResult(WireResult):
    """Response carrying a list of subscriptions."""

    subscriptions: list[Subscription]


@dataclass(frozen=True, slots=True)
class SubscriptionPollRequest:
    """Body of ``POST /v1/subscriptions/<id>/poll``."""

    limit: int = 100


@dataclass(frozen=True, slots=True)
class SubscriptionPollResult(WireResult):
    """Response of ``POST /v1/subscriptions/<id>/poll``."""

    messages: list[Message]
    truncated: bool
    next_position: str


@dataclass(frozen=True, slots=True)
class SubscriptionUnreadRequest:
    """Query parameters of ``GET /v1/subscriptions/<id>/unread``."""

    include_own: bool = False


@dataclass(frozen=True, slots=True)
class SubscriptionUnreadResult(WireResult):
    """Response of ``GET /v1/subscriptions/<id>/unread``."""

    unread: dict[str, int]
    capped: list[str]
    covered: list[str] = field(default_factory=list)


def _first(params: Mapping[str, QueryValue], key: str) -> str | None:
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)) and value:
        first = value[0]
        return first if isinstance(first, str) else None
    return None


def _optional_user_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContractError("'user_id' must be a string", field="user_id")
    return value.strip() or None


def _stream(value: Any) -> str:
    if not isinstance(value, str):
        raise ContractError("'stream' is required", field="stream")
    value = value.strip()
    if not value or len(value) > MAX_SUBSCRIPTION_STREAM_LEN or not value.isprintable():
        raise ContractError("'stream' must be a printable name", field="stream")
    return value


def _mode(value: Any) -> str:
    if value is None:
        return "pull"
    if not isinstance(value, str) or value not in SUBSCRIPTION_MODES:
        allowed = ", ".join(SUBSCRIPTION_MODES)
        raise ContractError(f"'mode' must be one of: {allowed}", field="mode")
    return value


def _filter(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ContractError("'filter' must be an object", field="filter")
    if len(value) > MAX_SUBSCRIPTION_FILTER_KEYS:
        raise ContractError(
            f"'filter' has more than {MAX_SUBSCRIPTION_FILTER_KEYS} keys", field="filter"
        )
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key not in SUBSCRIPTION_FILTER_KEYS:
            allowed = ", ".join(sorted(SUBSCRIPTION_FILTER_KEYS))
            raise ContractError(f"'filter' key must be one of: {allowed}", field=f"filter.{key}")
        if isinstance(item, (bool, int)):
            result[key] = item
        elif isinstance(item, str):
            if len(item) > MAX_SUBSCRIPTION_FILTER_VALUE_LEN:
                raise ContractError(f"'filter.{key}' is too long", field=f"filter.{key}")
            result[key] = item
        else:
            raise ContractError(
                f"'filter.{key}' must be a string, integer or boolean", field=f"filter.{key}"
            )
    return result or None


def _subscription_id(value: Any) -> str:
    if not isinstance(value, str) or not _SUBSCRIPTION_ID.fullmatch(value):
        raise ContractError("invalid subscription id", field="subscription_id")
    return value


def parse_subscription_list(params: Mapping[str, QueryValue]) -> SubscriptionListRequest:
    """Parse ``GET /v1/subscriptions``."""
    return SubscriptionListRequest(user_id=_optional_user_id(_first(params, "user_id")))


def parse_subscription_create(body: Any) -> SubscriptionCreateRequest:
    """Parse ``POST /v1/subscriptions``."""
    if not isinstance(body, dict):
        raise ContractError("Request body must be a JSON object")
    return SubscriptionCreateRequest(
        stream=_stream(body.get("stream")),
        mode=_mode(body.get("mode")),
        filter=_filter(body.get("filter")),
        user_id=_optional_user_id(body.get("user_id")),
    )


def parse_subscription_advance(body: Any) -> SubscriptionAdvanceRequest:
    """Parse ``POST /v1/subscriptions/<id>/advance``."""
    if not isinstance(body, dict):
        raise ContractError("Request body must be a JSON object")
    cursor = body.get("cursor")
    if not isinstance(cursor, str) or not _SUBSCRIPTION_ID.fullmatch(cursor):
        raise ContractError("'cursor' must be a message id", field="cursor")
    return SubscriptionAdvanceRequest(cursor=cursor, user_id=_optional_user_id(body.get("user_id")))


def parse_subscription_id(value: Any) -> str:
    """Validate a subscription id from a path segment."""
    return _subscription_id(value)


def parse_subscription_poll(body: Any) -> SubscriptionPollRequest:
    """Parse ``POST /v1/subscriptions/<id>/poll``."""
    if body is None:
        return SubscriptionPollRequest()
    if not isinstance(body, dict):
        raise ContractError("Request body must be a JSON object")
    limit = body.get("limit", 100)
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or limit < 1
        or limit > MAX_SUBSCRIPTION_POLL_LIMIT
    ):
        raise ContractError(
            f"'limit' must be an integer between 1 and {MAX_SUBSCRIPTION_POLL_LIMIT}",
            field="limit",
        )
    return SubscriptionPollRequest(limit=limit)


def parse_subscription_unread(params: Mapping[str, QueryValue]) -> SubscriptionUnreadRequest:
    """Parse ``GET /v1/subscriptions/<id>/unread``."""
    raw = _first(params, "include_own")
    if raw is None or raw == "":
        return SubscriptionUnreadRequest()
    value = raw.strip().lower()
    if value not in ("true", "false", "1", "0"):
        raise ContractError("'include_own' must be true or false", field="include_own")
    return SubscriptionUnreadRequest(include_own=value in ("true", "1"))
