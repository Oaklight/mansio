"""Stream-subscription use cases.

A subscription owns one stream (or a validated namespace pattern), one
delivery mode, one filter and one cursor. A scoped caller addresses only its
own subscriptions; a privileged caller names the owner. The session comes
from the request context.
"""

from __future__ import annotations

from mansio_core.contracts import (
    SubscriptionAdvanceRequest,
    SubscriptionCreateRequest,
    SubscriptionListRequest,
    SubscriptionPollRequest,
    SubscriptionPollResult,
    SubscriptionUnreadRequest,
    SubscriptionUnreadResult,
)
from mansio_core.types import (
    MAX_PATTERN_STREAMS,
    Message,
    StreamPattern,
    Subscription,
    is_valid_namespace_name,
    is_valid_stream_name,
    is_valid_user_id,
    looks_like_stream_pattern,
    parse_stream_pattern,
    split_namespace_stream,
)

from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind

_SUBSCRIPTION_PRIVILEGED_KINDS = (
    PrincipalKind.SUPERTOKEN,
    PrincipalKind.ADMIN,
    PrincipalKind.NO_AUTH,
)

UNREAD_PAGE_LIMIT = 100
UNREAD_MAX_PAGES = 10
_SELECTOR_MESSAGE_FIELDS = frozenset({"msg_type", "thread_id", "intent"})
_NAMESPACE_PREFIXES = ("project:", "tenant:", "self:")


def _valid_concrete_namespace_stream(selector: str) -> bool:
    """Return True for a well-formed ``<namespace>/<stream>`` address."""
    parsed = split_namespace_stream(selector)
    if parsed is None:
        return False
    namespace, stream = parsed
    return is_valid_namespace_name(namespace) and is_valid_stream_name(stream)


def _owner(ctx: OperationContext, principal: Principal, requested: str | None) -> str:
    """Resolve whose subscriptions are addressed.

    A scoped caller addresses only itself. A privileged caller names the
    owner; a ``NO_AUTH`` caller counts as privileged only where the
    composition root allowed unauthenticated access, as in
    ``operations.admin.require_admin``.
    """
    if principal.user_id is None and principal.kind not in _SUBSCRIPTION_PRIVILEGED_KINDS:
        # Fail closed: only the kinds above may name another user. A kind
        # added later must be granted subscription access here explicitly.
        raise OperationError(
            "forbidden", "Subscription endpoints are not available to this credential"
        )
    bound = principal.user_id
    if bound is not None:
        if requested is not None and requested != bound:
            raise OperationError(
                "forbidden",
                f"Token bound to '{bound}', cannot address subscriptions of '{requested}'",
            )
        return bound
    if principal.kind is PrincipalKind.NO_AUTH and not ctx.allow_unauthenticated:
        raise OperationError("forbidden", "Subscription endpoints require authentication")
    if not requested:
        raise OperationError("bad_request", "Missing 'user_id'")
    if not is_valid_user_id(requested):
        raise OperationError("bad_request", f"Invalid user_id {requested!r}")
    return requested


def _ownerless(ctx: OperationContext, principal: Principal) -> bool:
    """Return whether a privileged caller may address a subscription by id.

    A scoped caller always resolves through :func:`_owner`; a privileged one
    may omit ``user_id`` for an id-addressed operation, and the operation
    then looks the owner up from the subscription row itself.
    """
    if principal.user_id is not None:
        return False
    if principal.kind not in _SUBSCRIPTION_PRIVILEGED_KINDS:
        raise OperationError(
            "forbidden", "Subscription endpoints are not available to this credential"
        )
    if principal.kind is PrincipalKind.NO_AUTH and not ctx.allow_unauthenticated:
        raise OperationError("forbidden", "Subscription endpoints require authentication")
    return True


def _unsupported(exc: NotImplementedError) -> OperationError:
    """Map a backend without subscription storage to a wire error."""
    return OperationError(
        "unavailable",
        f"Subscription storage is not supported by this backend: {exc}",
    )


def _require_pattern_support(ctx: OperationContext) -> None:
    """Reject pattern operations on a backend without the required stores."""
    if not ctx.bus.patterns_supported:
        raise OperationError(
            "unavailable",
            "Pattern subscriptions are not supported by this backend",
        )


def _require_registry_support(ctx: OperationContext) -> None:
    """Reject registry lookups on a backend without channel/namespace metadata."""
    if not ctx.bus.stream_registry_supported:
        raise OperationError(
            "unavailable",
            "The stream registry is not supported by this backend",
        )


def _authorize_pattern(principal: Principal, pattern: StreamPattern) -> None:
    """Apply the pattern-specific principal gates before expansion."""
    if pattern.template == "self":
        if principal.user_id is None or pattern.target != principal.user_id:
            raise OperationError(
                "forbidden",
                f"Token for '{principal.user_id}' cannot subscribe to '{pattern.selector}'",
            )
    elif pattern.template == "tenant" and (
        principal.account_id is None or pattern.target != principal.account_id
    ):
        raise OperationError(
            "forbidden",
            f"Caller account cannot subscribe to '{pattern.selector}'",
        )


def _expand_pattern(
    ctx: OperationContext,
    user_id: str,
    pattern: StreamPattern,
) -> list[str]:
    """Resolve *pattern* against the registry, apply ACLs, and enforce the cap.

    Raises:
        OperationError: ``unavailable`` when the backend lacks the registry,
            or ``bad_request`` when more than :data:`MAX_PATTERN_STREAMS`
            visible streams match. No truncation is performed.
    """
    _require_pattern_support(ctx)
    try:
        metas = ctx.bus.list_channels_meta()
    except NotImplementedError as exc:
        raise OperationError(
            "unavailable",
            f"The stream registry is not supported by this backend: {exc}",
        ) from exc
    matched = sorted(
        meta.name
        for meta in metas
        if meta.namespace is not None and pattern.matches_namespace(meta.namespace)
    )
    if user_id:
        allowed = ctx.authz.can_list_channels(user_id, matched, session_id=ctx.session_id)
        matched = [name for name in matched if allowed[name]]
    if len(matched) > MAX_PATTERN_STREAMS:
        raise OperationError(
            "bad_request",
            f"Pattern '{pattern.selector}' matches {len(matched)} visible streams; "
            f"the limit is {MAX_PATTERN_STREAMS}",
        )
    return matched


def _resolve_subscription(ctx: OperationContext, principal: Principal, sub_id: str) -> Subscription:
    """Return one subscription owned by the caller (privileged: by id)."""
    try:
        if _ownerless(ctx, principal):
            sub = ctx.bus.find_subscription(sub_id)
        else:
            sub = ctx.bus.get_subscription(sub_id, _owner(ctx, principal, None))
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if sub is None:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return sub


def _matches_filter(message: Message, filter: dict | None) -> bool:
    """Return whether *message* matches the stored subscription selector."""
    if not filter:
        return True
    metadata = message.metadata or {}
    for key, value in filter.items():
        if key == "include_own":
            continue
        if key in _SELECTOR_MESSAGE_FIELDS:
            if getattr(message, key) != value:
                return False
        elif metadata.get(key) != value:
            return False
    return True


def _pattern_selector(sub: Subscription) -> StreamPattern | None:
    """Return the parsed pattern when *sub* is a pattern subscription."""
    if not looks_like_stream_pattern(sub.stream):
        return None
    try:
        return parse_stream_pattern(sub.stream)
    except ValueError as exc:
        raise OperationError("bad_request", f"Invalid pattern subscription: {exc}") from exc


def create(
    ctx: OperationContext, principal: Principal, dto: SubscriptionCreateRequest
) -> Subscription:
    """Create or return the subscription for one stream/mode/filter tuple.

    A stream selector containing ``*`` must parse as a namespace pattern,
    must use ``mode="pull"``, passes the ``self``/``tenant`` owner gates and
    is expanded under the normal stream ACLs to enforce the 500-stream cap.
    Concrete streams keep their existing behavior.
    """
    user_id = _owner(ctx, principal, dto.user_id)
    pattern: StreamPattern | None = None
    namespace_shaped = dto.stream.startswith(_NAMESPACE_PREFIXES)
    if looks_like_stream_pattern(dto.stream) or (
        namespace_shaped and not _valid_concrete_namespace_stream(dto.stream)
    ):
        try:
            pattern = parse_stream_pattern(dto.stream)
        except ValueError as exc:
            raise OperationError("bad_request", str(exc)) from exc
        if dto.mode != "pull":
            raise OperationError("bad_request", "Pattern subscriptions require mode 'pull'")
        _authorize_pattern(principal, pattern)
        _require_pattern_support(ctx)
        _expand_pattern(ctx, user_id, pattern)
    elif not ctx.authz.can_read(user_id, dto.stream, session_id=ctx.session_id):
        raise OperationError(
            "forbidden",
            f"Token for '{user_id}' cannot subscribe to stream '{dto.stream}'",
        )
    try:
        return ctx.bus.create_or_get_subscription(
            user_id,
            ctx.session_id or "",
            dto.stream,
            dto.mode,
            dto.filter,
        )
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc


def list_subscriptions(
    ctx: OperationContext, principal: Principal, dto: SubscriptionListRequest
) -> list[Subscription]:
    """List the caller's subscriptions for its session (all sessions if none)."""
    user_id = _owner(ctx, principal, dto.user_id)
    try:
        return ctx.bus.list_subscriptions(user_id, ctx.session_id)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc


def get(ctx: OperationContext, principal: Principal, sub_id: str) -> Subscription:
    """Return one subscription owned by the caller (privileged: by id)."""
    return _resolve_subscription(ctx, principal, sub_id)


def advance(
    ctx: OperationContext,
    principal: Principal,
    sub_id: str,
    dto: SubscriptionAdvanceRequest,
) -> Subscription:
    """Advance one subscription's cursor; a lower cursor is ignored.

    A pattern subscription keeps a per-stream cursor map, not a scalar
    cursor, so advancing it through this endpoint is rejected with
    ``bad_request``; poll/wait/check-unread advance its per-stream cursors.
    """
    try:
        if dto.user_id is None and _ownerless(ctx, principal):
            found = ctx.bus.find_subscription(sub_id)
            if found is None:
                raise OperationError("not_found", f"Subscription '{sub_id}' not found")
            if looks_like_stream_pattern(found.stream):
                raise OperationError(
                    "bad_request",
                    "Pattern subscriptions advance per-stream cursors during poll, not advance",
                )
            sub = ctx.bus.advance_subscription(sub_id, found.user_id, dto.cursor)
        else:
            user_id = _owner(ctx, principal, dto.user_id)
            found = ctx.bus.get_subscription(sub_id, user_id)
            if found is not None and looks_like_stream_pattern(found.stream):
                raise OperationError(
                    "bad_request",
                    "Pattern subscriptions advance per-stream cursors during poll, not advance",
                )
            sub = ctx.bus.advance_subscription(sub_id, user_id, dto.cursor)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if sub is None:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return sub


def delete(ctx: OperationContext, principal: Principal, sub_id: str) -> bool:
    """Delete one subscription owned by the caller (privileged: by id)."""
    try:
        if _ownerless(ctx, principal):
            found = ctx.bus.find_subscription(sub_id)
            if found is None:
                raise OperationError("not_found", f"Subscription '{sub_id}' not found")
            deleted = ctx.bus.delete_subscription(sub_id, found.user_id)
        else:
            deleted = ctx.bus.delete_subscription(sub_id, _owner(ctx, principal, None))
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    if not deleted:
        raise OperationError("not_found", f"Subscription '{sub_id}' not found")
    return True


def poll(
    ctx: OperationContext,
    principal: Principal,
    sub_id: str,
    dto: SubscriptionPollRequest,
) -> SubscriptionPollResult:
    """Poll one page of a subscription, advancing per-stream cursors atomically.

    For a pattern subscription the expansion is ACL-filtered and cap-checked
    before any query; the scanned page is merged deterministically by message
    id and concrete channel, matching messages are returned with their
    concrete channel name, and every per-stream cursor is committed in one
    backend call. A failure advances no cursor.
    """
    sub = _resolve_subscription(ctx, principal, sub_id)
    pattern = _pattern_selector(sub)
    if pattern is not None:
        _require_pattern_support(ctx)
        streams = _expand_pattern(ctx, sub.user_id, pattern)
        try:
            cursors = ctx.bus.get_subscription_cursors(sub_id)
            scanned_rows: list[Message] = []
            for stream in streams:
                after = cursors.get(stream) or None
                scanned_rows.extend(ctx.bus.query(stream, after=after, limit=dto.limit + 1))
        except NotImplementedError as exc:
            raise _unsupported(exc) from exc
        scanned_rows.sort(key=lambda message: (message.id, message.channel))
        scanned = scanned_rows[: dto.limit]
        truncated = len(scanned_rows) > dto.limit
        filter_dict = sub.filter or {}
        include_own = bool(filter_dict.get("include_own"))
        visible = [
            message
            for message in scanned
            if _matches_filter(message, filter_dict)
            and (include_own or message.sender != sub.user_id)
        ]
        updates: dict[str, str] = {}
        for message in scanned:
            if message.id > updates.get(message.channel, ""):
                updates[message.channel] = message.id
        if updates:
            try:
                ctx.bus.advance_subscription_cursors(sub_id, updates)
            except NotImplementedError as exc:
                raise _unsupported(exc) from exc
        return SubscriptionPollResult(
            messages=visible,
            truncated=truncated,
            next_position=scanned[-1].id if scanned else "",
        )

    try:
        rows = ctx.bus.query(sub.stream, after=sub.cursor or None, limit=dto.limit + 1)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    scanned = rows[: dto.limit]
    truncated = len(rows) > dto.limit
    filter_dict = sub.filter or {}
    include_own = bool(filter_dict.get("include_own"))
    visible = [
        message
        for message in scanned
        if _matches_filter(message, filter_dict) and (include_own or message.sender != sub.user_id)
    ]
    if scanned:
        try:
            ctx.bus.advance_subscription(sub_id, sub.user_id, scanned[-1].id)
        except NotImplementedError as exc:
            raise _unsupported(exc) from exc
    return SubscriptionPollResult(
        messages=visible,
        truncated=truncated,
        next_position=scanned[-1].id if scanned else sub.cursor,
    )


def _scan_unread_stream(
    ctx: OperationContext,
    sub: Subscription,
    stream: str,
    after: str | None,
    include_own: bool,
) -> tuple[int, bool]:
    """Count unread matching rows on one stream from *after* without advancing."""
    selector = sub.filter or {}
    count = 0
    cursor = after
    for _ in range(UNREAD_MAX_PAGES):
        rows = ctx.bus.query(stream, after=cursor, limit=UNREAD_PAGE_LIMIT)
        if not rows:
            return count, False
        count += sum(
            1
            for message in rows
            if _matches_filter(message, selector) and (include_own or message.sender != sub.user_id)
        )
        if len(rows) < UNREAD_PAGE_LIMIT:
            # A short page from a direct store is still checked once for any
            # backend-side clamping; a one-row probe settles it.
            cursor = rows[-1].id
            if not ctx.bus.query(stream, after=cursor, limit=1):
                return count, False
            continue
        cursor = rows[-1].id
    return count, bool(ctx.bus.query(stream, after=cursor, limit=1))


def unread(
    ctx: OperationContext,
    principal: Principal,
    sub_id: str,
    dto: SubscriptionUnreadRequest,
) -> SubscriptionUnreadResult:
    """Count unread rows per concrete stream for a subscription.

    Pattern subscriptions scan each visible matched stream from its retained
    per-stream cursor; the scalar cursor and the per-stream map are never
    advanced. No count is returned for a stream with nothing unread.
    """
    sub = _resolve_subscription(ctx, principal, sub_id)
    pattern = _pattern_selector(sub)
    if pattern is None:
        try:
            count, capped = _scan_unread_stream(
                ctx, sub, sub.stream, sub.cursor or None, dto.include_own
            )
        except NotImplementedError as exc:
            raise _unsupported(exc) from exc
        return SubscriptionUnreadResult(
            unread={sub.stream: count} if count else {},
            capped=[sub.stream] if capped else [],
            covered=[sub.stream],
        )
    _require_pattern_support(ctx)
    streams = _expand_pattern(ctx, sub.user_id, pattern)
    try:
        cursors = ctx.bus.get_subscription_cursors(sub_id)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    counts: dict[str, int] = {}
    capped_streams: list[str] = []
    try:
        for stream in streams:
            count, capped = _scan_unread_stream(
                ctx,
                sub,
                stream,
                cursors.get(stream) or None,
                dto.include_own,
            )
            if count:
                counts[stream] = count
            if capped:
                capped_streams.append(stream)
    except NotImplementedError as exc:
        raise _unsupported(exc) from exc
    return SubscriptionUnreadResult(unread=counts, capped=capped_streams, covered=streams)
