"""Channel use cases.

Each operation takes an :class:`OperationContext`, a required
:class:`Principal`, and the path or DTO arguments. It applies the
authorization rules, calls the Bus, and returns the value the adapter
formats. ``NotImplementedError`` is left to the adapter, which owns the
501 bodies.
"""

from __future__ import annotations

from mansio_core.contracts import (
    ChannelCreateRequest,
    RegistryLookupRequest,
    StreamInfo,
    StreamsRequest,
)
from mansio_core.types import (
    MAX_PATTERN_STREAMS,
    STREAM_TYPES,
    ChannelMeta,
    split_namespace_stream,
)

from mansio.operations import OperationContext, OperationError
from mansio.operations import accounts as account_operations
from mansio.operations.validation import validate_channel_name
from mansio.principal import Principal

DetailRow = dict[str, object]


SYSTEM_PREFIX = "_system:"
_EXEMPT_OWNED_PREFIXES = ("dm:", "broadcast:", SYSTEM_PREFIX)


def _owned_channel_count(ctx: OperationContext, account_id: str) -> int:
    """Count plain channels owned by a member of *account_id*."""
    store = ctx.token_store
    if store is None:
        return 0
    members = {
        row["user_id"]
        for row in store.list_users(account_key=True)
        if row.get("account_id") == account_id
    }
    try:
        metas = ctx.bus.list_channels_meta()
    except NotImplementedError:
        return 0
    return sum(
        1
        for meta in metas
        if meta.owner in members
        and not meta.name.startswith(_EXEMPT_OWNED_PREFIXES)
        and "/" not in meta.name
    )


def _check_owned_channel_quota(
    ctx: OperationContext, principal: Principal, account_id: str
) -> None:
    """Raise ``quota_exceeded`` when a plain channel would exceed the limit.

    The account limit comes from the token store and the owned channels from
    the bus backend. Those are two stores with no shared transaction, so
    concurrent creates for one account can overshoot by the number of
    concurrent writers. This is abuse containment, not a billing guarantee.
    """
    store = ctx.token_store
    if store is None:
        return
    account = store.get_account(account_id)
    limit = None if account is None else account["max_owned_channels"]
    if limit is None:
        return
    current = _owned_channel_count(ctx, account_id)
    if current < limit:
        return
    detail = {
        "quota": "max_owned_channels",
        "limit": limit,
        "current": current,
        "operation": "create_channel",
    }
    account_operations.audit_quota_denial(ctx, principal, account_id, "max_owned_channels", detail)
    raise OperationError(
        "quota_exceeded",
        f"max_owned_channels quota exceeded for account '{account_id}': {current}/{limit}",
    )


def _visible_channel_names(
    ctx: OperationContext, user_id: str | None, names: list[str]
) -> list[str]:
    """Filter *names* through the shared batched listing ACL rule."""
    if user_id is None:
        return list(names)
    if not names:
        return []
    allowed = ctx.authz.can_list_channels(user_id, names, session_id=ctx.session_id)
    return [name for name in names if allowed[name]]


def list_channels(
    ctx: OperationContext,
    principal: Principal,
    detail: bool,
    include_system: bool = False,
) -> list:
    """List channel names, or detail rows, filtered to what the caller may see.

    ``_system:*`` channels are internal state and are hidden unless
    *include_system* is set.
    """
    user_id = principal.user_id

    if detail:
        rows: list[DetailRow] = ctx.bus.channels_detail()
        if not include_system:
            rows = [row for row in rows if not str(row["name"]).startswith(SYSTEM_PREFIX)]
        visible = set(_visible_channel_names(ctx, user_id, [str(row["name"]) for row in rows]))
        return [row for row in rows if str(row["name"]) in visible]

    names = ctx.bus.channels(detail=False)
    if not include_system:
        names = [name for name in names if not name.startswith(SYSTEM_PREFIX)]
    return _visible_channel_names(ctx, user_id, names)


def list_streams(
    ctx: OperationContext, principal: Principal, dto: StreamsRequest
) -> list[StreamInfo]:
    """List namespace-bound registry streams visible to *principal*.

    Backed by ``ChannelStore`` and ``NamespaceStore`` metadata, including
    empty streams; structural ``dm:``, ``broadcast:`` and ``_system:``
    channels are excluded. Unknown namespaces yield an empty list. The
    visible set is capped at :data:`MAX_PATTERN_STREAMS` rather than
    silently truncated.
    """
    if not ctx.bus.stream_registry_supported:
        raise OperationError("unavailable", "The stream registry is not supported by this backend")
    try:
        metas = ctx.bus.list_channels_meta()
    except NotImplementedError as exc:
        raise OperationError(
            "unavailable",
            f"The stream registry is not supported by this backend: {exc}",
        ) from exc
    metas = [meta for meta in metas if meta.namespace is not None]
    if dto.namespace is not None:
        metas = [meta for meta in metas if meta.namespace == dto.namespace]
    if dto.type is not None:
        metas = [meta for meta in metas if meta.type == dto.type]
    metas.sort(key=lambda meta: meta.name)
    visible = set(_visible_channel_names(ctx, principal.user_id, [meta.name for meta in metas]))
    visible_metas = [meta for meta in metas if meta.name in visible]
    if len(visible_metas) > MAX_PATTERN_STREAMS:
        raise OperationError(
            "bad_request",
            f"The stream listing matches {len(visible_metas)} visible streams; "
            f"the limit is {MAX_PATTERN_STREAMS}; narrow the namespace or type filter",
        )
    return [
        StreamInfo(
            name=meta.name,
            namespace=meta.namespace or "",
            stream=meta.stream or "",
            type=meta.type,
            delivery=meta.delivery,
            access=meta.access,
            visibility=meta.visibility,
            owner=meta.owner,
            retention=meta.retention,
        )
        for meta in visible_metas
    ]


def create_channel(
    ctx: OperationContext, principal: Principal, dto: ChannelCreateRequest
) -> ChannelMeta:
    """Validate the name, resolve the owner, and create a stream.

    Policy streams must name an existing namespace and use a type the
    namespace template allows. Structural channels (DM, broadcast, system)
    stay log-only.
    """
    validate_channel_name(dto.name, token_store=ctx.token_store)
    if dto.type not in STREAM_TYPES:
        allowed = ", ".join(STREAM_TYPES)
        raise OperationError("bad_request", f"'type' must be one of: {allowed}")

    owner = dto.owner or ""
    user_id = principal.user_id
    if user_id is not None:
        denial = ctx.authz.create_denial(user_id, dto.name)
        if denial:
            raise OperationError("forbidden", denial)
        owner = user_id  # scoped tokens own what they create
    elif not owner:
        raise OperationError("bad_request", "'owner' is required for supertoken/no-auth")

    parsed = split_namespace_stream(dto.name)
    namespace_name: str | None = None
    inherited_retention = None
    if parsed is None:
        if dto.type != "log":
            raise OperationError(
                "bad_request",
                "Structural channels (dm:, broadcast:, _system:) are log streams",
            )
    else:
        namespace_name, _stream = parsed
        try:
            namespace = ctx.bus.get_namespace(namespace_name)
        except NotImplementedError as exc:
            raise NotImplementedError("Namespaces are not supported by this backend") from exc
        if namespace is None:
            raise OperationError("not_found", f"Namespace '{namespace_name}' not found")
        if dto.type not in namespace.allowed_types:
            allowed = ", ".join(namespace.allowed_types)
            raise OperationError(
                "bad_request",
                f"Namespace '{namespace_name}' ({namespace.template}) allows: {allowed}",
            )
        inherited_retention = namespace.retention

    if principal.account_id is not None:
        _check_owned_channel_quota(ctx, principal, principal.account_id)

    retention = dto.retention if dto.retention is not None else inherited_retention
    create_kwargs: dict[str, object] = {
        "visibility": "private" if parsed else dto.visibility,
        "stream_type": dto.type,
        "namespace": namespace_name,
    }
    if retention is not None:
        create_kwargs["retention"] = retention
    try:
        return ctx.bus.create_channel(dto.name, owner, **create_kwargs)
    except ValueError as exc:
        raise OperationError("conflict", str(exc)) from exc


def channel_meta(ctx: OperationContext, principal: Principal, channel: str) -> ChannelMeta:
    """Return channel metadata, or the same 404 a missing channel gets."""
    user_id = principal.user_id
    if user_id is not None and not ctx.authz.can_read(user_id, channel):
        # 404, not 403: a denied caller must not learn from the
        # status code that a private channel exists.  The message is
        # the same one an unknown channel returns.
        raise OperationError("not_found", f"Channel '{channel}' not found")

    meta = ctx.bus.get_channel_meta(channel)
    if meta is None:
        raise OperationError("not_found", f"Channel '{channel}' not found")
    return meta


def delete_channel(ctx: OperationContext, principal: Principal, channel: str) -> int:
    """Delete a channel and return the message count removed."""
    user_id = principal.user_id
    if user_id is not None:
        denial = ctx.authz.delete_channel_denial(user_id, channel)
        if denial:
            raise OperationError("forbidden", denial)

    count = ctx.bus.delete_channel(channel)
    if count == 0:
        raise OperationError("not_found", f"Channel '{channel}' not found or already empty")
    return count


def registry_lookup(
    ctx: OperationContext, principal: Principal, dto: RegistryLookupRequest
) -> bool:
    """Whether the token store knows *dto.user_id*."""
    store = ctx.token_store
    return store is not None and store.user_exists(dto.user_id)
