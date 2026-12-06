"""Typed contracts for the admin HTTP API.

Request parsers turn admin mutation bodies into dataclasses.  Response
documents are assembled by ``mansio.admin.view.AdminView`` and serialize
through the same ``WireResult`` base as the bus API.  Every field here is a
primitive (``str``, ``int``, ``bool``, ``dict``, ``list``) or a document made
of primitives; no store or server type crosses into core.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar

from mansio_core.contracts.base import WireResult
from mansio_core.contracts.errors import ContractError
from mansio_core.types import is_valid_user_id

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{1,31}$")


def _object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ContractError("Request body must be a JSON object")
    return body


def _label(data: Mapping[str, Any], default: str) -> str:
    label = data.get("label", default)
    if not isinstance(label, str):
        raise ContractError("'label' must be a string", field="label")
    return label


@dataclass(frozen=True, slots=True)
class AdminMessagesQuery:
    """Query parameters of ``GET /api/messages``."""

    channel: str
    sender: str | None = None
    msg_type: str | None = None
    limit: int = 100


@dataclass(frozen=True, slots=True)
class PrefixCreateRequest:
    """Body of ``POST /api/prefixes``."""

    prefix: str
    label: str = ""


@dataclass(frozen=True, slots=True)
class UserCreateRequest:
    """Body of ``POST /api/users``.

    ``account_id`` is the account the initial token belongs to; omitted keeps
    the legacy default of ``user_id``.
    """

    user_id: str
    label: str = "initial token"
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class TokenCreateRequest:
    """Body of ``POST /api/tokens``.

    ``account_id`` binds a new agent token to an explicit account. Omitted,
    the route derives it from the user's existing tokens, or falls back to
    ``user_id`` for a new agent (the legacy default for old clients).
    """

    user_id: str | None = None
    label: str = ""
    supertoken: bool = False
    account_id: str | None = None


MAX_ACCOUNT_REASON = 500
MAX_GROUP_NAME = 120
ADMIN_USER_STATES = ("active", "disabled")
ACCOUNT_QUOTA_KEYS = ("max_tokens", "max_owned_channels", "max_publish_per_minute")


@dataclass(frozen=True, slots=True)
class AccountCreateRequest:
    """Body of ``POST /api/accounts`` (root only; returns one key once)."""

    account_id: str
    display_name: str = ""
    label: str = ""


@dataclass(frozen=True, slots=True)
class AccountStateRequest:
    """Body of ``POST /api/accounts/<account_id>/disable`` and ``.../enable``."""

    account_id: str
    reason: str = ""
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class AccountQuotaRequest:
    """Body of ``POST /api/accounts/<account_id>/quota``.

    Only keys present in the body appear in ``limits``; ``None`` means
    unlimited. A missing key is left unchanged.
    """

    account_id: str
    limits: dict[str, int | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminUserCreateRequest:
    """Body of ``POST /api/admin-users``."""

    username: str
    password: str
    account_id: str | None = None
    role: str = "admin"


@dataclass(frozen=True, slots=True)
class AdminUserStateRequest:
    """Body of ``PATCH /api/admin-users/<id>``."""

    state: str


@dataclass(frozen=True, slots=True)
class AdminUserPasswordRequest:
    """Body of ``POST /api/admin-users/<id>/password``."""

    new_password: str
    current_password: str | None = None


@dataclass(frozen=True, slots=True)
class AgentLinkRequest:
    """Body of ``PUT /api/me/agent``."""

    user_id: str


@dataclass(frozen=True, slots=True)
class MyTokenRequest:
    """Body of ``POST /api/me/token``."""

    label: str = ""


@dataclass(frozen=True, slots=True)
class AccountKeyCreateRequest:
    """Body of ``POST /api/accounts/<account_id>/keys``."""

    account_id: str
    label: str = ""


@dataclass(frozen=True, slots=True)
class GroupCreateRequest:
    """Body of ``POST /api/groups``."""

    group_id: str
    account_id: str
    name: str = ""


@dataclass(frozen=True, slots=True)
class GroupMemberRequest:
    """Body of ``POST /api/groups/<group_id>/members``."""

    group_id: str
    user_id: str


@dataclass(frozen=True, slots=True)
class DeprovisionRequest:
    """Body of ``POST /api/users/<user_id>/deprovision``."""

    user_id: str
    dry_run: bool = False


@dataclass(frozen=True, slots=True)
class AdminConfigUpdate:
    """Body of ``PATCH /api/config``: allowlisted key/value pairs."""

    values: dict[str, Any]


def parse_admin_messages(params: Mapping[str, Any]) -> AdminMessagesQuery:
    """Parse ``GET /api/messages`` query parameters."""
    channel = (params.get("channel") or [None])[0]
    if not channel:
        raise ContractError("Query param 'channel' required", field="channel")
    sender = (params.get("sender") or [None])[0]
    msg_type = (params.get("msg_type") or [None])[0]
    raw_limit = (params.get("limit") or ["100"])[0]
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise ContractError("'limit' must be an integer", field="limit") from exc
    if limit < 1:
        raise ContractError("'limit' must be at least 1", field="limit")
    return AdminMessagesQuery(channel=channel, sender=sender, msg_type=msg_type, limit=limit)


def parse_prefix_create(body: Any) -> PrefixCreateRequest:
    """Parse ``POST /api/prefixes``."""
    data = _object(body)
    prefix = data.get("prefix", "")
    if not isinstance(prefix, str):
        raise ContractError(
            "Prefix must be 2-32 lowercase alphanumeric, start with letter",
            field="prefix",
        )
    prefix = prefix.strip().lower()
    if not _PREFIX_RE.match(prefix):
        raise ContractError(
            "Prefix must be 2-32 lowercase alphanumeric, start with letter",
            field="prefix",
        )
    return PrefixCreateRequest(prefix=prefix, label=_label(data, ""))


def parse_user_create(body: Any) -> UserCreateRequest:
    """Parse ``POST /api/users``."""
    data = _object(body)
    user_id = data.get("user_id", "")
    if not isinstance(user_id, str):
        raise ContractError("user_id is required", field="user_id")
    user_id = user_id.strip()
    if not user_id:
        raise ContractError("user_id is required", field="user_id")
    if not is_valid_user_id(user_id):
        raise ContractError(
            "user_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="user_id",
        )
    account_id = _id_field(data, "account_id") if data.get("account_id") is not None else None
    return UserCreateRequest(
        user_id=user_id, label=_label(data, "initial token"), account_id=account_id
    )


def parse_token_create(body: Any) -> TokenCreateRequest:
    """Parse ``POST /api/tokens``."""
    data = _object(body)
    supertoken = data.get("supertoken", False)
    if not isinstance(supertoken, bool):
        raise ContractError("supertoken must be a boolean", field="supertoken")
    account_id = _id_field(data, "account_id") if data.get("account_id") is not None else None
    user_id = data.get("user_id")
    if supertoken:
        if user_id is not None:
            raise ContractError("user_id must be omitted when supertoken is true", field="user_id")
        if account_id is not None:
            raise ContractError(
                "account_id must be omitted when supertoken is true", field="account_id"
            )
        return TokenCreateRequest(label=_label(data, ""), supertoken=True)
    if not isinstance(user_id, str) or not user_id.strip():
        raise ContractError("user_id must be a non-empty string", field="user_id")
    user_id = user_id.strip()
    if not is_valid_user_id(user_id):
        raise ContractError(
            "user_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="user_id",
        )
    return TokenCreateRequest(
        user_id=user_id, label=_label(data, ""), supertoken=False, account_id=account_id
    )


def parse_deprovision(body: Any, user_id: str) -> DeprovisionRequest:
    """Parse ``POST /api/users/<user_id>/deprovision``."""
    data = _object(body)
    if not is_valid_user_id(user_id):
        raise ContractError(
            "user_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="user_id",
        )
    dry_run = data.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ContractError("dry_run must be a boolean", field="dry_run")
    return DeprovisionRequest(user_id=user_id, dry_run=dry_run)


def parse_account_state(body: Any, account_id: str) -> AccountStateRequest:
    """Parse the body of an account disable or enable request."""
    data = _object(body)
    if not is_valid_user_id(account_id):
        raise ContractError(
            "account_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="account_id",
        )
    reason = data.get("reason", "")
    if not isinstance(reason, str):
        raise ContractError("reason must be a string", field="reason")
    if len(reason) > MAX_ACCOUNT_REASON:
        raise ContractError(
            f"reason must be at most {MAX_ACCOUNT_REASON} characters", field="reason"
        )
    dry_run = data.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise ContractError("dry_run must be a boolean", field="dry_run")
    return AccountStateRequest(account_id=account_id, reason=reason, dry_run=dry_run)


def parse_account_quota(body: Any, account_id: str) -> AccountQuotaRequest:
    """Parse the body of a quota update; only supplied keys change."""
    data = _object(body)
    if not is_valid_user_id(account_id):
        raise ContractError(
            "account_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="account_id",
        )
    unknown = set(data) - set(ACCOUNT_QUOTA_KEYS)
    if unknown:
        raise ContractError(f"unknown quota keys {sorted(unknown)}", field=sorted(unknown)[0])
    limits: dict[str, int | None] = {}
    for key in ACCOUNT_QUOTA_KEYS:
        if key not in data:
            continue
        value = data[key]
        if value is not None and (
            not isinstance(value, int) or isinstance(value, bool) or value < 0
        ):
            raise ContractError(f"{key} must be a non-negative integer or null", field=key)
        limits[key] = value
    return AccountQuotaRequest(account_id=account_id, limits=limits)


_ID_MESSAGE = "{name} must be 3-64 chars, lowercase alphanumeric + hyphens"


def _id_field(data: Mapping[str, Any], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not is_valid_user_id(value.strip()):
        raise ContractError(_ID_MESSAGE.format(name=name), field=name)
    return value.strip()


def parse_group_create(body: Any) -> GroupCreateRequest:
    """Parse ``POST /api/groups``."""
    data = _object(body)
    name = data.get("name", "")
    if not isinstance(name, str):
        raise ContractError("name must be a string", field="name")
    if len(name) > MAX_GROUP_NAME:
        raise ContractError(f"name must be at most {MAX_GROUP_NAME} characters", field="name")
    return GroupCreateRequest(
        group_id=_id_field(data, "group_id"),
        account_id=_id_field(data, "account_id"),
        name=name,
    )


def parse_group_member(body: Any, group_id: str) -> GroupMemberRequest:
    """Parse ``POST /api/groups/<group_id>/members``."""
    data = _object(body)
    if not is_valid_user_id(group_id):
        raise ContractError(_ID_MESSAGE.format(name="group_id"), field="group_id")
    return GroupMemberRequest(group_id=group_id, user_id=_id_field(data, "user_id"))


def _string(data: Mapping[str, Any], name: str, *, required: bool = True) -> str | None:
    value = data.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value:
        raise ContractError(f"{name} must be a non-empty string", field=name)
    return value


def parse_admin_user_create(body: Any) -> AdminUserCreateRequest:
    """Parse ``POST /api/admin-users``."""
    data = _object(body)
    account_id = _string(data, "account_id", required=False)
    role = data.get("role", "admin")
    if not isinstance(role, str):
        raise ContractError("role must be a string", field="role")
    return AdminUserCreateRequest(
        username=_string(data, "username") or "",
        password=_string(data, "password") or "",
        account_id=account_id,
        role=role,
    )


def parse_admin_user_state(body: Any) -> AdminUserStateRequest:
    """Parse ``PATCH /api/admin-users/<id>``."""
    data = _object(body)
    unknown = set(data) - {"state"}
    if unknown:
        raise ContractError(f"unknown fields: {', '.join(sorted(unknown))}", field="state")
    state = data.get("state")
    if state not in ADMIN_USER_STATES:
        raise ContractError(f"state must be one of {', '.join(ADMIN_USER_STATES)}", field="state")
    return AdminUserStateRequest(state=state)


def parse_admin_user_password(body: Any) -> AdminUserPasswordRequest:
    """Parse ``POST /api/admin-users/<id>/password``."""
    data = _object(body)
    return AdminUserPasswordRequest(
        new_password=_string(data, "new_password") or "",
        current_password=_string(data, "current_password", required=False),
    )


def parse_agent_link(body: Any) -> AgentLinkRequest:
    """Parse ``PUT /api/me/agent``."""
    data = _object(body)
    return AgentLinkRequest(user_id=_id_field(data, "user_id"))


def parse_my_token(body: Any) -> MyTokenRequest:
    """Parse ``POST /api/me/token``."""
    data = _object(body)
    label = data.get("label", "")
    if not isinstance(label, str) or len(label) > MAX_GROUP_NAME:
        raise ContractError(
            f"label must be a string of at most {MAX_GROUP_NAME} characters", field="label"
        )
    return MyTokenRequest(label=label)


def parse_account_key_create(body: Any, account_id: str) -> AccountKeyCreateRequest:
    """Parse ``POST /api/accounts/<account_id>/keys``."""
    data = _object(body)
    if not is_valid_user_id(account_id):
        raise ContractError(_ID_MESSAGE.format(name="account_id"), field="account_id")
    label = data.get("label", "")
    if not isinstance(label, str) or len(label) > MAX_GROUP_NAME:
        raise ContractError(
            f"label must be a string of at most {MAX_GROUP_NAME} characters", field="label"
        )
    return AccountKeyCreateRequest(account_id=account_id, label=label)


def parse_account_create(body: Any) -> AccountCreateRequest:
    """Parse ``POST /api/accounts``."""
    data = _object(body)
    account_id = data.get("account_id", "")
    if not isinstance(account_id, str) or not is_valid_user_id(account_id.strip()):
        raise ContractError(_ID_MESSAGE.format(name="account_id"), field="account_id")
    display_name = data.get("display_name", "")
    if not isinstance(display_name, str) or len(display_name) > MAX_GROUP_NAME:
        raise ContractError(
            f"display_name must be a string of at most {MAX_GROUP_NAME} characters",
            field="display_name",
        )
    label = data.get("label", "")
    if not isinstance(label, str) or len(label) > MAX_GROUP_NAME:
        raise ContractError(
            f"label must be a string of at most {MAX_GROUP_NAME} characters", field="label"
        )
    return AccountCreateRequest(
        account_id=account_id.strip(), display_name=display_name, label=label
    )


def parse_roster_group(params: Mapping[str, Any]) -> bool:
    """Return whether ``GET /api/users`` asked for account grouping."""
    values = params.get("group") or []
    return bool(values) and str(values[0]) == "account"


def parse_token_filter(params: Mapping[str, Any]) -> str | None:
    """Return the optional ``account_id`` filter of ``GET /api/tokens``."""
    values = params.get("account_id") or []
    if not values:
        return None
    account_id = str(values[0]).strip()
    if not account_id:
        return None
    if not is_valid_user_id(account_id):
        raise ContractError(
            "account_id must be 3-64 chars, lowercase alphanumeric + hyphens",
            field="account_id",
        )
    return account_id


def parse_user_token_create(body: Any) -> str:
    """Parse the label of ``POST /api/users/<user_id>/tokens``."""
    return _label(_object(body), "")


def parse_config_update(body: Any) -> AdminConfigUpdate:
    """Parse ``PATCH /api/config``; key and value validation is server-side.

    The wire body is ``{"values": {...}}``. A flat key/value object is also
    accepted for callers that send the settings map directly.
    """
    data = _object(body)
    raw = data.get("values", data)
    if "values" in data and set(data) != {"values"}:
        raise ContractError("config update body must contain only 'values'")
    raw_values = _object(raw)
    values: dict[str, Any] = {}
    for key, value in raw_values.items():
        if not isinstance(key, str) or not key:
            raise ContractError("setting keys must be non-empty strings")
        if value is None:
            raise ContractError(f"'{key}' must not be null", field=key)
        values[key] = value
    if not values:
        raise ContractError("at least one setting is required")
    return AdminConfigUpdate(values=values)


# ── Read-route response documents ────────────────────────────────


@dataclass(frozen=True, slots=True)
class AdminStatsResult(WireResult):
    """Response of ``GET /api/stats``.

    The backend defines the stat keys, so the document is the dict itself
    rather than a field of it.
    """

    stats: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return dict(self.stats)


@dataclass(frozen=True, slots=True)
class AdminThroughputResult(WireResult):
    """Response of ``GET /api/stats/throughput``."""

    window_seconds: int = 60
    buckets: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminChannelSummary(WireResult):
    """One entry of ``GET /api/channels``."""

    name: str
    message_count: int
    sender_count: int
    subscription_count: int
    last_message_time: str | None = None


@dataclass(frozen=True, slots=True)
class AdminChannelsResult(WireResult):
    """Response of ``GET /api/channels``."""

    channels: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminChannelDetail(WireResult):
    """Response of ``GET /api/channels/<name>``."""

    name: str
    message_count: int
    senders: list = field(default_factory=list)
    msg_types: list = field(default_factory=list)
    last_message_time: str | None = None


@dataclass(frozen=True, slots=True)
class AdminMessagesResult(WireResult):
    """Response of ``GET /api/messages``."""

    count: int = 0
    messages: list = field(default_factory=list)


@dataclass(frozen=True, slots=True, kw_only=True)
class AdminPublishResult(WireResult):
    """Response of ``POST /api/messages``."""

    success: bool = True
    message_id: str


@dataclass(frozen=True, slots=True)
class AdminSubscriptionsResult(WireResult):
    """Response of ``GET /api/subscriptions``."""

    total: int = 0
    channels: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminSystemResult(WireResult):
    """Response of ``GET /api/system``."""

    version: str = ""
    backend: dict = field(default_factory=dict)
    tokens: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminConfigField(WireResult):
    """One effective configuration field returned by ``GET /api/config``."""

    key: str
    label: str
    value: str
    source: str
    secret: bool
    restart_required: bool
    editable: bool
    group: str
    value_type: str = "string"
    cli_hint: str = ""
    note: str = ""


@dataclass(frozen=True, slots=True)
class AdminConfigAudit(WireResult):
    """One recent live-settings change."""

    key: str
    user: str
    timestamp: str
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class AdminConfigResult(WireResult):
    """Response of ``GET /api/config`` and ``PATCH /api/config``."""

    fields: list = field(default_factory=list)
    audit: list = field(default_factory=list)
    settings_file: str = ""


@dataclass(frozen=True, slots=True)
class AdminPrefixesResult(WireResult):
    """Response of ``GET /api/prefixes``."""

    prefixes: list = field(default_factory=list)
    enabled: bool = False


@dataclass(frozen=True, slots=True)
class AdminPrefixCreatedResult(WireResult):
    """Response of ``POST /api/prefixes``."""

    ok: bool = True
    prefix: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminPrefixDeletedResult(WireResult):
    """Response of ``DELETE /api/prefixes/<prefix>``."""

    ok: bool = True
    deleted: str = ""


@dataclass(frozen=True, slots=True)
class AdminUsersResult(WireResult):
    """Response of ``GET /api/users``.

    ``enabled`` is always present: ``False`` when no token store is
    configured, ``True`` otherwise.  Key order is ``users``, ``enabled``.
    ``groups`` appears only when account grouping was requested.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"groups"})

    users: list = field(default_factory=list)
    enabled: bool = False
    groups: list | None = None


@dataclass(frozen=True, slots=True)
class AdminUserRegisteredResult(WireResult):
    """Response of ``POST /api/users``."""

    ok: bool = True
    user_id: str = ""
    token: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminUserDetailResult(WireResult):
    """Response of ``GET /api/users/<user_id>``."""

    user_id: str
    tokens: list = field(default_factory=list)
    status: str = "unknown"
    last_seen: str | None = None
    presence_metadata: dict | None = None


@dataclass(frozen=True, slots=True)
class AdminUserDeletedResult(WireResult):
    """Response of ``DELETE /api/users/<user_id>``."""

    ok: bool = True
    deleted_tokens: int = 0


@dataclass(frozen=True, slots=True)
class AdminUserTokensResult(WireResult):
    """Response of ``GET /api/users/<user_id>/tokens``."""

    user_id: str
    tokens: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminTokenCreatedResult(WireResult):
    """Response of ``POST /api/tokens`` and ``POST /api/users/<id>/tokens``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"supertoken"})

    ok: bool = True
    supertoken: bool | None = None
    token: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminTokensResult(WireResult):
    """Response of ``GET /api/tokens``."""

    tokens: list = field(default_factory=list)
    enabled: bool = False


@dataclass(frozen=True, slots=True)
class AdminTokenDeletedResult(WireResult):
    """Response of ``DELETE /api/tokens/<token_id>``."""

    ok: bool = True
    deleted: str = ""


@dataclass(frozen=True, slots=True)
class AdminTokenRotatedResult(WireResult):
    """Response of ``POST /api/tokens/<token_id>/rotate``."""

    ok: bool = True
    token: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DeprovisionResult(WireResult):
    """Response of ``POST /api/users/<user_id>/deprovision``.

    Counts describe the plan: in a dry-run they say what would be touched,
    and no record changes. ``audit_event_id`` is omitted for a dry-run and
    for a repeat call with nothing left to do.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id"})

    ok: bool = True
    user_id: str = ""
    dry_run: bool = False
    tokens_revoked: int = 0
    acl_entries_removed: int = 0
    presence_rows_removed: int = 0
    cursor_rows_removed: int = 0
    claims_released: int = 0
    channels_transferred: list = field(default_factory=list)
    channels_archived: list = field(default_factory=list)
    channels_repaired: list = field(default_factory=list)
    audit_event_id: str | None = None
    already_deprovisioned: bool = False


@dataclass(frozen=True, slots=True)
class AdminAccountsResult(WireResult):
    """Response of ``GET /api/accounts``."""

    accounts: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminAccountResult(WireResult):
    """Response of ``GET /api/accounts/<account_id>``."""

    account: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AccountStateResult(WireResult):
    """Response of ``POST /api/accounts/<account_id>/disable`` and ``.../enable``.

    ``changed`` is false when the account already had the requested state (the
    first reason and timestamp stay). In a dry-run nothing changes and
    ``changed`` says whether the call would change something.
    ``tokens_affected`` counts the account's tokens, which stop (or resume)
    validating. ``audit_event_id`` is omitted for a dry-run and an unchanged
    call. ``audit_error`` is set only when the state change was applied but
    its audit event could not be written.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    account_id: str = ""
    state: str = ""
    previous_state: str = ""
    changed: bool = False
    dry_run: bool = False
    tokens_affected: int = 0
    account: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountQuotaResult(WireResult):
    """Response of ``POST /api/accounts/<account_id>/quota``.

    ``before`` and ``account`` carry the three quota fields, so a caller can
    see the applied values without a second request. ``changed`` is false
    when every supplied value was already set. ``audit_error`` is set only
    when the quota change was applied but its audit event could not be
    written.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    account_id: str = ""
    account: dict = field(default_factory=dict)
    before: dict = field(default_factory=dict)
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminGroupsResult(WireResult):
    """Response of ``GET /api/groups``."""

    groups: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminGroupResult(WireResult):
    """Response of ``GET /api/groups/<group_id>``."""

    group: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class GroupCreatedResult(WireResult):
    """Response of ``POST /api/groups``.

    ``audit_error`` is set only when the group was created but its audit event
    could not be written.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    group: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class GroupDeletedResult(WireResult):
    """Response of ``DELETE /api/groups/<group_id>``.

    The group's memberships and every ``group:<id>`` ACL entry are removed;
    the counts say how many.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    group_id: str = ""
    members_removed: int = 0
    acl_entries_removed: int = 0
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class GroupMemberAddedResult(WireResult):
    """Response of ``POST /api/groups/<group_id>/members``.

    ``changed`` is false when the user already was a member (no audit event).
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    group_id: str = ""
    user_id: str = ""
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class GroupMemberRemovedResult(WireResult):
    """Response of ``DELETE /api/groups/<group_id>/members/<user_id>``.

    ``changed`` is false when the user was not a member (no audit event).
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    group_id: str = ""
    user_id: str = ""
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminMeResult(WireResult):
    """Response of ``GET /api/me``.

    ``user`` describes the caller. ``legacy`` is true for a session that has no
    admin user row (auth off, or no token store).
    """

    user: dict = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AdminUserRosterResult(WireResult):
    """Response of ``GET /api/admin-users``."""

    users: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AdminUserCreatedResult(WireResult):
    """Response of ``POST /api/admin-users``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    user: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminUserUpdatedResult(WireResult):
    """Response of ``PATCH /api/admin-users/<id>``.

    ``changed`` is false when the user already had the state (no audit event).
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    user: dict = field(default_factory=dict)
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminUserPasswordResult(WireResult):
    """Response of ``POST /api/admin-users/<id>/password``."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    user_id: str = ""
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminAccountKeysResult(WireResult):
    """Response of ``GET /api/accounts/<account_id>/keys`` (no key, no hash)."""

    keys: list = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class AccountCreatedResult(WireResult):
    """Response of ``POST /api/accounts``: the new account plus one key.

    ``key`` carries the plaintext ``act-`` key under ``key.key``, this once.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    account: dict = field(default_factory=dict)
    key: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountKeyCreatedResult(WireResult):
    """Response of ``POST /api/accounts/<account_id>/keys``.

    ``key`` carries the plaintext ``act-`` key under ``key.key``, this once.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    key: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountKeyRevokedResult(WireResult):
    """Response of ``DELETE /api/accounts/<account_id>/keys/<key_id>``.

    ``changed`` is false when the key was already revoked (no audit event).
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    key: dict = field(default_factory=dict)
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AccountKeyRotatedResult(WireResult):
    """Response of ``POST /api/accounts/<account_id>/keys/<key_id>/rotate``.

    ``key`` carries the replacement plaintext ``act-`` key, this once. The
    key id, label and creation metadata stay; the old secret stops working.
    """

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    key: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AdminMyAgentResult(WireResult):
    """Response of ``GET /api/me/agent``; ``agent`` is null when none is linked."""

    agent: dict | None = None


@dataclass(frozen=True, slots=True)
class AgentLinkedResult(WireResult):
    """Response of ``PUT /api/me/agent``; ``changed`` is false when already linked."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    agent: dict = field(default_factory=dict)
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class AgentUnlinkedResult(WireResult):
    """Response of ``DELETE /api/me/agent``; ``changed`` is false when nothing was linked."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    changed: bool = False
    audit_event_id: str | None = None
    audit_error: str | None = None


@dataclass(frozen=True, slots=True)
class MyTokenCreatedResult(WireResult):
    """Response of ``POST /api/me/token``; ``token.token`` is the plaintext, this once."""

    _omit_none: ClassVar[frozenset[str]] = frozenset({"audit_event_id", "audit_error"})

    ok: bool = True
    token: dict = field(default_factory=dict)
    audit_event_id: str | None = None
    audit_error: str | None = None
