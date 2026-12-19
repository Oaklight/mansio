"""Admin read use cases and the admin session gate.

Every operation requires an :class:`OperationContext` and a
:class:`Principal`, and calls :func:`require_admin` first.  Admin sessions
are the only wire identity for these routes; ``NO_AUTH`` is accepted only
when the composition root allows unauthenticated access.

The functions return store values or small frozen rows.  Response document
assembly stays in the admin view; this module does not import
``mansio``.
"""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass, field, replace

from mansio_core.contracts.admin import AdminConfigUpdate, AdminMessagesQuery, DeprovisionRequest
from mansio_core.types import (
    ChannelMeta,
    Message,
    UserPresence,
    is_valid_user_id,
    parse_stream_pattern,
)

from mansio.authz import ARCHIVE_OWNER, DM_PREFIX, dm_participants
from mansio.operations import OperationContext, OperationError
from mansio.principal import Principal, PrincipalKind
from mansio.settings import ConfigSnapshot, SettingsUpdateError


@dataclass(frozen=True, slots=True)
class ChannelSummary:
    """One row of the admin channel list."""

    name: str
    message_count: int
    sender_count: int
    subscription_count: int
    watcher_count: int
    type: str
    last_message_time: str | None
    retention: dict | None = None


@dataclass(frozen=True, slots=True)
class ChannelDetail:
    """Admin detail for one channel with at least one message."""

    name: str
    message_count: int
    senders: list[str]
    msg_types: list[dict]
    type: str
    last_message_time: str
    retention: dict | None = None


def require_admin(ctx: OperationContext, principal: Principal) -> None:
    """Raise ``forbidden`` unless *principal* may call an admin endpoint."""
    if principal.kind is PrincipalKind.ADMIN or principal.is_root_admin:
        return
    if principal.kind is PrincipalKind.NO_AUTH and ctx.allow_unauthenticated:
        return
    raise OperationError("forbidden", "Admin endpoints require an admin session")


def require_account_admin(ctx: OperationContext, principal: Principal, account_id: str) -> None:
    """Raise ``forbidden`` unless *principal* may read or manage *account_id*.

    A root or legacy admin may use any account; an account-bound login
    only its own. Everything else is refused.
    """
    if principal.is_account_admin:
        if principal.account_id == account_id:
            return
        raise OperationError("forbidden", f"Admin user cannot access account '{account_id}'")
    require_admin(ctx, principal)


def stats(ctx: OperationContext, principal: Principal) -> dict:
    """Return backend stats plus the number of active subscriptions."""
    require_admin(ctx, principal)
    result = dict(ctx.bus.stats())
    result["active_subscriptions"] = sum(len(ids) for ids in ctx.bus.subscription_counts().values())
    return result


def throughput(ctx: OperationContext, principal: Principal, window_seconds: int = 60) -> list:
    """Return the throughput buckets for *window_seconds*."""
    require_admin(ctx, principal)
    return ctx.bus.metrics.get_throughput(window_seconds)


def channels(
    ctx: OperationContext, principal: Principal, include_system: bool = False
) -> list[ChannelSummary]:
    """Summarize channels from their latest 1000 messages; ``_system:*`` only on request.

    ``subscription_count`` is the number of persisted :class:`Subscription`
    rows on the stream across all owners; ``watcher_count`` is the number of
    live in-process SSE watchers attached to it.
    """
    require_admin(ctx, principal)
    raw_subscriptions = ctx.bus.persisted_subscription_counts()
    watchers = ctx.bus.subscription_counts()
    try:
        metas = {meta.name: meta for meta in ctx.bus.list_channels_meta()}
    except NotImplementedError:
        metas = {}
    subscriptions: dict[str, int] = {}
    for selector, count in raw_subscriptions.items():
        try:
            pattern = parse_stream_pattern(selector)
        except ValueError:
            subscriptions[selector] = subscriptions.get(selector, 0) + count
            continue
        for meta in metas.values():
            if meta.namespace is not None and pattern.matches_namespace(meta.namespace):
                subscriptions[meta.name] = subscriptions.get(meta.name, 0) + count
    summaries: list[ChannelSummary] = []
    for name in ctx.bus.channels():
        if not include_system and name.startswith("_system:"):
            continue
        messages = ctx.bus.query(name, limit=1000)
        summaries.append(
            ChannelSummary(
                name=name,
                message_count=len(messages),
                sender_count=len({message.sender for message in messages}),
                subscription_count=subscriptions.get(name, 0),
                watcher_count=len(watchers.get(name, [])),
                type=metas[name].type if name in metas else "log",
                last_message_time=messages[-1].timestamp if messages else None,
                retention=(
                    metas[name].retention.to_dict()
                    if name in metas and metas[name].retention is not None
                    else None
                ),
            )
        )
    return summaries


def channel_detail(ctx: OperationContext, principal: Principal, name: str) -> ChannelDetail | None:
    """Return the admin detail for *name*, or ``None`` when it has no messages."""
    require_admin(ctx, principal)
    messages = ctx.bus.query(name, limit=1000)
    if not messages:
        return None
    type_counts: dict[str, int] = {}
    for message in messages:
        type_counts[message.msg_type] = type_counts.get(message.msg_type, 0) + 1
    try:
        meta = ctx.bus.get_channel_meta(name)
    except NotImplementedError:
        meta = None
    return ChannelDetail(
        name=name,
        message_count=len(messages),
        senders=sorted({message.sender for message in messages}),
        msg_types=[
            {"msg_type": msg_type, "count": count} for msg_type, count in type_counts.items()
        ],
        type=meta.type if meta is not None else "log",
        last_message_time=messages[-1].timestamp,
        retention=(
            meta.retention.to_dict() if meta is not None and meta.retention is not None else None
        ),
    )


def search_messages(
    ctx: OperationContext, principal: Principal, query: AdminMessagesQuery
) -> list[Message]:
    """Return messages matching the admin filter."""
    require_admin(ctx, principal)
    return ctx.bus.search(
        channel=query.channel,
        sender=query.sender,
        msg_type=query.msg_type,
        limit=query.limit,
    )


def subscriptions(ctx: OperationContext, principal: Principal) -> dict[str, list[str]]:
    """Return subscription ids grouped by channel."""
    require_admin(ctx, principal)
    return ctx.bus.subscription_counts()


def backend_info(ctx: OperationContext, principal: Principal) -> dict:
    """Return backend information for the system screen."""
    require_admin(ctx, principal)
    return ctx.bus.info()


def config_snapshot(ctx: OperationContext, principal: Principal) -> ConfigSnapshot:
    """Return the effective configuration assembled at the composition root.

    A composition root without live settings still has an empty snapshot, so
    the admin UI can render the card without special-casing the response.
    """
    require_admin(ctx, principal)
    if ctx.settings is None:
        return ConfigSnapshot(fields=[], audit=[], settings_file="")
    return ctx.settings.snapshot()


def update_config(
    ctx: OperationContext, principal: Principal, dto: AdminConfigUpdate
) -> ConfigSnapshot:
    """Apply an allowlisted live settings patch and return the refreshed view.

    Principal gate: admin session only (or ``NO_AUTH`` when the composition
    root allows it). Unknown and CLI-locked keys are rejected here, not in
    the route.
    """
    require_admin(ctx, principal)
    if ctx.settings is None:
        raise OperationError("not_found", "Live settings are not configured")
    try:
        return ctx.settings.update(dto.values, ctx.session_id or "admin-session")
    except SettingsUpdateError as err:
        raise OperationError(err.kind, err.message) from err


def _presence_rank(presence: UserPresence) -> tuple[bool, str]:
    """Rank one presence row: online first, then the newest ``last_seen``."""
    return presence.status == "online", presence.last_seen


def _effective_timeout(ctx: OperationContext, timeout: int | None) -> int:
    """Resolve an omitted timeout through runtime settings."""
    if timeout is not None:
        return timeout
    return ctx.settings.presence_timeout if ctx.settings is not None else 120


def presence_map(
    ctx: OperationContext, principal: Principal, timeout_seconds: int | None = None
) -> dict[str, UserPresence]:
    """Return presence by user id; backends without presence report none.

    The store keeps one row per ``(user, session)``; the admin view needs
    one answer per user, so the best row wins (online, then newest).
    """
    require_admin(ctx, principal)
    try:
        users = ctx.bus.users(timeout_seconds=_effective_timeout(ctx, timeout_seconds))
    except NotImplementedError:
        return {}
    best: dict[str, UserPresence] = {}
    for user in users:
        current = best.get(user.user_id)
        if current is None or _presence_rank(user) > _presence_rank(current):
            best[user.user_id] = user
    return best


def user_status(ctx: OperationContext, principal: Principal, user_id: str) -> UserPresence | None:
    """Return one user's presence, or ``None`` when the agent is unknown."""
    require_admin(ctx, principal)
    try:
        return ctx.bus.user_status(user_id)
    except NotImplementedError:
        return None


@dataclass(frozen=True, slots=True)
class DeprovisionReport:
    """Outcome (or dry-run plan) of :func:`deprovision`."""

    user_id: str
    dry_run: bool = False
    tokens_revoked: int = 0
    acl_entries_removed: int = 0
    presence_rows_removed: int = 0
    cursor_rows_removed: int = 0
    claims_released: int = 0
    group_memberships_removed: int = 0
    channels_transferred: list[str] = field(default_factory=list)
    channels_archived: list[str] = field(default_factory=list)
    channels_repaired: list[str] = field(default_factory=list)
    audit_event_id: str | None = None
    already_deprovisioned: bool = False


@dataclass(frozen=True, slots=True)
class _Plan:
    """Read-only inventory of everything that belongs to one user."""

    acl_channels: list[str]
    acl_entries: int
    presence_rows: int
    subscription_rows: int
    claims: list[str]
    owned: list[ChannelMeta]
    archived_dm_repairs: list[tuple[str, str]]
    group_ids: list[str] = field(default_factory=list)

    @property
    def has_work(self) -> bool:
        """Whether any record would be touched."""
        return bool(
            self.acl_entries
            or self.presence_rows
            or self.subscription_rows
            or self.claims
            or self.owned
            or self.archived_dm_repairs
            or self.group_ids
        )


def _channel_names(ctx: OperationContext) -> list[str]:
    """Return metadata-backed and message-backed channel names."""
    names = set(ctx.bus.channels())
    with contextlib.suppress(NotImplementedError):
        names.update(meta.name for meta in ctx.bus.list_channels_meta())
    return sorted(names)


def _archived_dm_repairs(ctx: OperationContext, user_id: str) -> list[tuple[str, str]]:
    """Find archived DMs of *user_id* whose distinct surviving participant exists."""
    store = ctx.token_store
    assert store is not None
    repairs: list[tuple[str, str]] = []
    try:
        metas = ctx.bus.list_channels_meta()
    except NotImplementedError:
        return repairs
    for meta in metas:
        if not meta.name.startswith(DM_PREFIX) or meta.owner != ARCHIVE_OWNER:
            continue
        participants = dm_participants(meta.name)
        if participants is None or user_id not in participants:
            continue
        first, second = participants
        survivor = second if first == user_id else first
        if survivor == user_id:
            continue
        if store.user_exists(survivor):
            repairs.append((meta.name, survivor))
    return sorted(repairs)


def _user_groups(ctx: OperationContext, user_id: str) -> list[str]:
    """Groups *user_id* belongs to; empty on a backend without groups."""
    try:
        return ctx.bus.list_user_groups(user_id)
    except NotImplementedError:
        return []


def _plan(ctx: OperationContext, user_id: str) -> _Plan:
    """Inventory the user's records without changing anything.

    Claim planning scans at most 100,000 messages per channel.
    """
    names = _channel_names(ctx)
    acl_channels: list[str] = []
    acl_entries = 0
    for name in names:
        try:
            entries = ctx.bus.get_acl(name)
        except NotImplementedError:
            continue
        matched = sum(1 for entry in entries if entry.user_id == user_id)
        if matched:
            acl_channels.append(name)
            acl_entries += matched

    try:
        presence_rows = [
            row for row in ctx.bus.users(timeout_seconds=10**9) if row.user_id == user_id
        ]
    except NotImplementedError:
        presence_rows = []

    subscription_rows = 0
    if ctx.bus.subscriptions_supported:
        with contextlib.suppress(NotImplementedError):
            sessions = {"", *ctx.bus.subscription_sessions(user_id)}
            subscription_rows = sum(
                len(ctx.bus.list_subscriptions(user_id, session)) for session in sorted(sessions)
            )

    claims: list[str] = []
    for name in ctx.bus.channels():
        for message in ctx.bus.query(name, limit=100_000):
            state = ctx.bus.queue_status(message.id)
            if state and state.get("status") == "claimed" and state.get("claimed_by") == user_id:
                claims.append(message.id)

    try:
        owned = [
            meta
            for meta in ctx.bus.list_channels_meta()
            if meta.owner == user_id and not meta.name.startswith(DM_PREFIX)
        ]
    except NotImplementedError:
        owned = []

    return _Plan(
        acl_channels=acl_channels,
        acl_entries=acl_entries,
        presence_rows=len(presence_rows),
        subscription_rows=subscription_rows,
        claims=claims,
        owned=owned,
        archived_dm_repairs=_archived_dm_repairs(ctx, user_id),
        group_ids=_user_groups(ctx, user_id),
    )


def _account_and_successor(ctx: OperationContext, user_id: str) -> tuple[str, str | None]:
    """Resolve the user's account and another member who can inherit channels."""
    store = ctx.token_store
    assert store is not None
    tokens = store.list_user_tokens(user_id)
    account_id = tokens[0]["account_id"] if tokens else user_id
    candidates = sorted(
        {
            row["user_id"]
            for row in store.list_users(account_key=True)
            if row.get("account_id") == account_id and row["user_id"] != user_id
        }
    )
    return account_id, candidates[0] if candidates else None


def _handle_owned(
    ctx: OperationContext, owned: list[ChannelMeta], successor: str | None, dry_run: bool
) -> tuple[list[str], list[str]]:
    """Transfer owned channels to a successor, or archive them without deletion."""
    transferred: list[str] = []
    archived: list[str] = []
    for meta in owned:
        owner = successor if successor else ARCHIVE_OWNER
        if not dry_run and not ctx.bus.update_channel(meta.name, owner=owner):
            continue
        if successor:
            transferred.append(meta.name)
        else:
            archived.append(meta.name)
    return transferred, archived


def _handle_archived_dms(
    ctx: OperationContext, repairs: list[tuple[str, str]], dry_run: bool
) -> list[str]:
    """Restore archived DMs to the surviving participant, or just list them.

    A channel deleted concurrently is not reported as repaired.
    """
    repaired: list[str] = []
    for name, survivor in repairs:
        if not dry_run and not ctx.bus.update_channel(name, owner=survivor):
            continue
        repaired.append(name)
    return repaired


def _write_audit(
    ctx: OperationContext, principal: Principal, report: DeprovisionReport, account_id: str
) -> str:
    """Append an immutable deprovision event to the system audit channel."""
    payload = json.dumps(
        {
            "user_id": report.user_id,
            "account_id": account_id,
            "actor": principal.actor,
            "tokens_revoked": report.tokens_revoked,
            "acl_entries_removed": report.acl_entries_removed,
            "presence_rows_removed": report.presence_rows_removed,
            "cursor_rows_removed": report.cursor_rows_removed,
            "claims_released": report.claims_released,
            "group_memberships_removed": report.group_memberships_removed,
            "channels_transferred": report.channels_transferred,
            "channels_archived": report.channels_archived,
            "channels_repaired": report.channels_repaired,
        },
        sort_keys=True,
    )
    return ctx.bus.publish(
        "_system:audit",
        "_system",
        "account_deprovision",
        payload,
        metadata={"user_id": report.user_id, "account_id": account_id},
    )


def _was_deprovisioned(ctx: OperationContext, user_id: str) -> bool:
    """Return whether an audit event records an earlier deprovision.

    Scans at most 100,000 audit events.
    """
    for event in ctx.bus.query("_system:audit", msg_type="account_deprovision", limit=100_000):
        metadata = event.metadata if isinstance(event.metadata, dict) else {}
        if metadata.get("user_id") == user_id:
            return True
        try:
            payload = json.loads(event.payload)
        except (ValueError, TypeError):
            continue
        if isinstance(payload, dict) and payload.get("user_id") == user_id:
            return True
    return False


def deprovision(
    ctx: OperationContext, principal: Principal, dto: DeprovisionRequest
) -> DeprovisionReport:
    """Remove every record owned by one agent, or report the plan in a dry-run.

    Principal gate: admin session only (or ``NO_AUTH`` when the composition
    root allows it). Shared messages, verdicts, decision records and DMs are
    never touched. A user with an earlier deprovision audit event and nothing
    left to remove is a no-op; a never-existing user raises ``not_found``.
    Backends without a bulk claim index or presence table report zero rows for
    those steps.
    """
    require_admin(ctx, principal)
    store = ctx.token_store
    if store is None:
        raise OperationError("unavailable", "Token store is not configured")
    if not is_valid_user_id(dto.user_id):
        raise OperationError(
            "bad_request",
            "user_id must be 3-64 chars, lowercase alphanumeric + hyphens",
        )

    plan = _plan(ctx, dto.user_id)
    account_id, successor = _account_and_successor(ctx, dto.user_id)
    if not plan.has_work and not store.list_user_tokens(dto.user_id):
        if not _was_deprovisioned(ctx, dto.user_id):
            raise OperationError("not_found", f"User '{dto.user_id}' not found")
        return DeprovisionReport(
            user_id=dto.user_id, dry_run=dto.dry_run, already_deprovisioned=True
        )

    if dto.dry_run:
        transferred, archived = _handle_owned(ctx, plan.owned, successor, dry_run=True)
        repaired = _handle_archived_dms(ctx, plan.archived_dm_repairs, dry_run=True)
        return DeprovisionReport(
            user_id=dto.user_id,
            dry_run=True,
            tokens_revoked=len(store.list_user_tokens(dto.user_id)),
            acl_entries_removed=plan.acl_entries,
            presence_rows_removed=plan.presence_rows,
            cursor_rows_removed=plan.subscription_rows,
            claims_released=len(plan.claims),
            group_memberships_removed=len(plan.group_ids),
            channels_transferred=transferred,
            channels_archived=archived,
            channels_repaired=repaired,
        )

    tokens_revoked = store.delete_user(dto.user_id)
    acl_removed = sum(
        1 for name in plan.acl_channels if ctx.bus.remove_acl_entry(name, dto.user_id)
    )
    try:
        presence_removed = ctx.bus.delete_presence(dto.user_id)
    except NotImplementedError:
        presence_removed = 0
    subscriptions_removed = 0
    if ctx.bus.subscriptions_supported:
        with contextlib.suppress(NotImplementedError):
            subscriptions_removed = ctx.bus.delete_subscriptions(dto.user_id)
    claims_released = ctx.bus.release_claims(dto.user_id)
    memberships_removed = 0
    if plan.group_ids:
        with contextlib.suppress(NotImplementedError):
            memberships_removed = ctx.bus.remove_user_from_groups(dto.user_id)
    transferred, archived = _handle_owned(ctx, plan.owned, successor, dry_run=False)
    repaired = _handle_archived_dms(ctx, plan.archived_dm_repairs, dry_run=False)

    report = DeprovisionReport(
        user_id=dto.user_id,
        tokens_revoked=tokens_revoked,
        acl_entries_removed=acl_removed,
        presence_rows_removed=presence_removed,
        cursor_rows_removed=subscriptions_removed,
        claims_released=claims_released,
        group_memberships_removed=memberships_removed,
        channels_transferred=transferred,
        channels_archived=archived,
        channels_repaired=repaired,
    )
    return replace(report, audit_event_id=_write_audit(ctx, principal, report, account_id))


def roster_groups(
    ctx: OperationContext, principal: Principal, timeout_seconds: int | None = None
) -> list[dict]:
    """Return the token roster grouped by owning account.

    Presence is attached to each user row; users without tokens stay
    outside the roster, as in the ungrouped listing.
    """
    require_admin(ctx, principal)
    store = ctx.token_store
    if store is None:
        return []
    presence = presence_map(ctx, principal, timeout_seconds)
    grouped: dict[str, list[dict]] = {}
    for user in store.list_users(account_key=True):
        entry = dict(user)
        status = presence.get(user["user_id"])
        entry["status"] = status.status if status else "unknown"
        entry["last_seen"] = status.last_seen if status else None
        entry["presence_metadata"] = status.metadata if status else None
        grouped.setdefault(user["account_id"], []).append(entry)
    return [
        {"account_id": account_id, "users": grouped[account_id]} for account_id in sorted(grouped)
    ]
