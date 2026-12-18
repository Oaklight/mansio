"""Protocols for mansio pluggable components.

Defines the Backend ABC and optional capability protocols
(Presenceable, SubscriptionStore, Compactable, Retentionable).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from typing import Literal, Protocol, runtime_checkable

from mansio_core.types import (
    ACLEntry,
    ACLGroup,
    ChannelMeta,
    ClaimResult,
    Message,
    Namespace,
    Subscription,
    UserPresence,
    message_size_bytes,
    metadata_matches,
)

from mansio._vendor.structlog import get_logger

logger = get_logger(__name__)


def assigned_to_other(message: Message, owner: str) -> bool:
    """Return True when *message* names an assignee other than *owner*.

    A message with no ``metadata.assignee`` (or a null one) is unassigned and
    open to anyone. The SQLite backend expresses the same rule in SQL; keep
    the two in step.
    """
    assigned = (message.metadata or {}).get("assignee")
    return assigned is not None and assigned != owner


def claim_selector_matches(
    message: Message,
    *,
    message_id: str | None = None,
    assignee: str | None = None,
    owner: str | None = None,
) -> bool:
    """Return True when *message* satisfies an optional claim selector.

    ``message_id`` must equal the message id. ``assignee`` requires a task
    (``metadata.kind == "task"``) whose ``metadata.assignee`` matches. ``owner``
    is the scoped claimant: a message assigned to anyone else is not eligible,
    whichever way it was selected. With no selector every message matches,
    which is the default oldest-first claim.
    """
    if message_id is not None and message.id != message_id:
        return False
    if owner is not None and assigned_to_other(message, owner):
        return False
    if assignee is not None:
        return metadata_matches(message.metadata, kind="task", assignee=assignee)
    return True


class Backend(ABC):
    """Abstract base class for message backends.

    A backend handles message transport and persistence as a single
    unit.  Implementations can use SQLite, Redis Streams, RabbitMQ,
    MQTT, NATS, or pure in-memory storage.

    Abstract methods (must implement):
        store, store_queue, query, get_message, list_channels,
        queue_claim, queue_ack, queue_status

    Template methods (have default implementations):
        close, search, message_count, stats, queue_stats,
        queue_retire, recent_timestamps, info, list_channels_detail
    """

    #: Whether ``query(order="newest")`` returns the newest messages rather
    #: than silently falling back to oldest-first. Callers that need the
    #: latest state should scan a bounded window when this is ``False``.
    supports_newest_order: bool = True

    # === Abstract (must implement) ===

    @abstractmethod
    def store(self, message: Message) -> None:
        """Persist a regular (non-queue) message.

        Args:
            message: Message to store.
        """
        ...

    @abstractmethod
    def store_queue(self, message: Message) -> None:
        """Persist a message and mark it as claimable (queue semantics).

        Args:
            message: Message to store as a queue item.
        """
        ...

    @abstractmethod
    def query(
        self,
        channel: str,
        after: str | None = None,
        limit: int = 100,
        msg_type: str | None = None,
        order: Literal["oldest", "newest"] = "oldest",
        thread_id: str | None = None,
        intent: str | None = None,
        offset: int = 0,
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
    ) -> list[Message]:
        """Retrieve messages from a channel.

        Args:
            channel: Channel to query.
            after: If provided, only return messages with ID > this value.
            limit: Maximum number of messages to return.
            msg_type: If provided, only return messages of this type.
            order: Return the oldest or newest messages first.
                Both return results in chronological (ascending ID) order;
                ``"newest"`` selects the last *limit* messages instead of
                the first *limit*.
            thread_id: If provided, only return messages in this thread.
            intent: If provided, only return messages with this intent.
            offset: Number of messages to skip before returning results.
            kind: If provided, match ``metadata.kind`` exactly.
            project: If provided, match ``metadata.project`` exactly.
            task: If provided, match ``metadata.task`` exactly.
            assignee: If provided, match ``metadata.assignee`` exactly.
            reviewer: If provided, match ``metadata.reviewer`` exactly.
            schema_version: If provided, match ``metadata.schema_version``
                exactly.

        Returns:
            Messages in chronological order (oldest first).
        """
        ...

    @abstractmethod
    def get_message(self, message_id: str) -> Message | None:
        """Retrieve a single message by ID.

        Args:
            message_id: The message ID to look up.

        Returns:
            The Message if found, otherwise None.
        """
        ...

    @abstractmethod
    def list_channels(self) -> list[str]:
        """List all channels that have at least one message.

        Returns:
            Sorted list of channel names.
        """
        ...

    def list_channels_detail(self) -> list[dict]:
        """List all channels with metadata.

        Returns:
            List of dicts with keys: name, message_count, last_activity,
            sender_count, type.
        """
        raise NotImplementedError

    @abstractmethod
    def queue_claim(
        self,
        channel: str,
        claimed_by: str,
        *,
        lease_seconds: int = 300,
        message_id: str | None = None,
        assignee: str | None = None,
        owner: str | None = None,
    ) -> ClaimResult | None:
        """Atomically claim the oldest unclaimed/lease-expired message.

        ``message_id`` restricts the claim to that one message, which must
        sit in *channel*. ``assignee`` restricts it to ``metadata.kind ==
        "task"`` rows with that ``metadata.assignee``. Both still honour the
        unclaimed-or-lease-expired rule and oldest-first order. ``owner`` is
        the scoped claimant: a message whose ``metadata.assignee`` names anyone
        else is skipped (default claim) or refused (``message_id``), as if it
        did not exist. ``None`` means a privileged caller with no restriction.
        """
        ...

    @abstractmethod
    def queue_ack(self, message_id: str, claimed_by: str) -> ClaimResult | None:
        """Mark a claimed message as completed."""
        ...

    @abstractmethod
    def queue_status(self, message_id: str) -> dict | None:
        """Return the queue status dict for a single message.

        Returns:
            Dict with 'status', 'claimed_by', 'claimed_at', etc.,
            or None if the message has no queue status.
        """
        ...

    def release_claims(self, claimed_by: str) -> int:
        """Reset every unacknowledged claim held by *claimed_by*.

        Messages return to ``unclaimed`` immediately instead of waiting for
        the lease to expire. Backends without a bulk claim index leave this
        unsupported; the Bus reports zero releases for them.
        """
        raise NotImplementedError(f"{type(self).__name__} does not support bulk claim release")

    # === Template methods (have default implementations) ===

    def close(self) -> None:  # noqa: B027
        """Release resources held by this backend."""

    def search(
        self,
        after: str | None = None,
        limit: int = 100,
        channel: str | None = None,
        sender: str | None = None,
        msg_type: str | None = None,
    ) -> list[Message]:
        """Query messages across all channels with optional filters.

        Default implementation iterates list_channels + query.

        Args:
            after: Cursor for pagination (message ID).
            limit: Maximum number of messages to return.
            channel: Filter by channel name.
            sender: Filter by sender.
            msg_type: Filter by message type.

        Returns:
            Messages in chronological order (oldest first).
        """
        if channel:
            msgs = self.query(channel, after=after, limit=limit, msg_type=msg_type)
            if sender:
                msgs = [m for m in msgs if m.sender == sender]
            return msgs
        result: list[Message] = []
        for ch in self.list_channels():
            result.extend(self.query(ch, after=after, limit=10000, msg_type=msg_type))
        if sender:
            result = [m for m in result if m.sender == sender]
        result.sort(key=lambda m: m.id)
        return result[:limit]

    def message_count(self, channel: str | None = None) -> int:
        """Count messages, optionally filtered by channel.

        Default implementation uses search/query.

        Args:
            channel: If provided, count only messages in this channel.

        Returns:
            Number of messages.
        """
        # Naive default — fetches up to 10M messages. Concrete backends should
        # override with efficient implementations (e.g., SQL COUNT/GROUP BY).
        if channel:
            return len(self.query(channel, limit=10_000_000))
        return len(self.search(limit=10_000_000))

    def stats(self) -> dict:
        """Return aggregate statistics for admin dashboard.

        Default implementation scans all messages via search.

        Returns:
            Dict with total_messages, total_channels, total_senders,
            channel_breakdown, and msg_type_distribution.
        """
        all_msgs = self.search(limit=10_000_000)
        channels = self.list_channels()

        senders: set[str] = set()
        types: dict[str, int] = {}
        breakdown: dict[str, dict] = {}

        for m in all_msgs:
            senders.add(m.sender)
            types[m.msg_type] = types.get(m.msg_type, 0) + 1
            if m.channel not in breakdown:
                breakdown[m.channel] = {
                    "channel": m.channel,
                    "message_count": 0,
                    "last_message_time": m.timestamp,
                    "sender_count": 0,
                    "_senders": set(),
                }
            bd = breakdown[m.channel]
            bd["message_count"] += 1
            bd["_senders"].add(m.sender)
            if m.timestamp > bd["last_message_time"]:
                bd["last_message_time"] = m.timestamp

        for bd in breakdown.values():
            bd["sender_count"] = len(bd.pop("_senders"))

        return {
            "total_messages": len(all_msgs),
            "total_channels": len(channels),
            "total_senders": len(senders),
            "channel_breakdown": sorted(
                breakdown.values(),
                key=lambda x: x["message_count"],
                reverse=True,
            ),
            "msg_type_distribution": [
                {"msg_type": t, "count": c}
                for t, c in sorted(types.items(), key=lambda x: x[1], reverse=True)
            ],
        }

    def queue_stats(self, channel: str | None = None) -> dict:
        """Return queue status counts (unclaimed, claimed, completed).

        Default implementation scans messages and checks queue_status.
        """
        result = {"unclaimed": 0, "claimed": 0, "completed": 0}
        channels = [channel] if channel else self.list_channels()
        for ch in channels:
            msgs = self.query(ch, limit=10_000_000)
            for msg in msgs:
                qs = self.queue_status(msg.id)
                if qs and qs.get("status") in result:
                    result[qs["status"]] += 1
        return result

    def queue_retire(self, max_age_seconds: int = 86400, max_per_channel: int = 1000) -> int:
        """Remove old completed queue messages. Returns count deleted.

        Default implementation returns 0 (no-op).
        """
        logger.debug("queue_retire not overridden — no queue cleanup performed")
        return 0

    def recent_timestamps(self, seconds: int = 60) -> list[str]:
        """Return timestamps of messages from the last N seconds.

        Default implementation scans all messages.

        Args:
            seconds: Time window in seconds.

        Returns:
            List of ISO 8601 timestamp strings, sorted ascending.
        """
        from datetime import datetime, timedelta, timezone

        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        result: list[str] = []
        for ch in self.list_channels():
            for m in self.query(ch, limit=10_000_000):
                if m.timestamp > cutoff:
                    result.append(m.timestamp)
        result.sort()
        return result

    def info(self) -> dict:
        """Return backend type and basic info.

        Returns:
            Dict with at least a 'type' key.
        """
        return {"type": type(self).__name__}


@runtime_checkable
class ChannelStore(Protocol):
    """Optional protocol for backends that support explicit channel metadata and ACL.

    Backends implementing this protocol store channel ownership, visibility,
    and per-agent access control entries. The adapter policy layer
    (``mansio.authz``) consults this for authorization decisions; the Bus
    itself is auth-unaware.
    """

    def create_channel(self, meta: ChannelMeta, acl: list[ACLEntry] | None = None) -> None:
        """Create a channel with metadata and optional initial ACL.

        Args:
            meta: Channel metadata (name, owner, visibility, created_at).
            acl: Optional initial ACL entries.

        Raises:
            ValueError: If the channel already exists.
        """
        ...

    def get_channel(self, name: str) -> ChannelMeta | None:
        """Return channel metadata, or None if the channel is not registered."""
        ...

    def list_channels_meta(self, namespace: str | None = None) -> list[ChannelMeta]:
        """Return metadata for all registered channels.

        Args:
            namespace: When set, return only streams of that namespace.
        """
        ...

    def update_channel(
        self,
        name: str,
        *,
        visibility: str | None = None,
        owner: str | None = None,
        stream_type: str | None = None,
    ) -> bool:
        """Update channel metadata fields.

        Args:
            name: Channel name.
            visibility: New visibility, when changing it.
            owner: New owner, when changing it.
            stream_type: New delivery type: ``"log"``, ``"queue"`` or
                ``"record"``.

        Returns:
            True if the channel was found and updated, False otherwise.
        """
        ...

    def delete_channel_meta(self, name: str) -> bool:
        """Delete channel metadata and its ACL entries.

        Does **not** delete messages — that is handled by ``Deletable``.

        Returns:
            True if the channel existed and was deleted.
        """
        ...

    def set_acl(self, channel: str, entries: list[ACLEntry]) -> None:
        """Replace the ACL for a channel.

        Args:
            channel: Channel name.
            entries: Complete list of ACL entries (replaces existing).
        """
        ...

    def get_acl(self, channel: str) -> list[ACLEntry]:
        """Return ACL entries for a channel."""
        ...

    def add_acl_entry(self, entry: ACLEntry) -> None:
        """Add or update a single ACL entry (upsert by channel + user_id)."""
        ...

    def remove_acl_entry(self, channel: str, user_id: str) -> bool:
        """Remove an ACL entry.

        Returns:
            True if the entry existed and was removed.
        """
        ...

    def check_access(self, channel: str, user_id: str, required: str = "read") -> bool:
        """Check if an agent has the required permission on a channel.

        Stored permissions are role presets (``viewer``, ``member``,
        ``owner``), single verbs (``read``, ``publish``, ``delete``,
        ``manage``), or legacy levels (``read``, ``write``, ``admin``).
        Public channels grant implicit ``read`` and ``publish`` to all
        agents. Unregistered channels (no metadata) are treated as public.

        Args:
            channel: Channel name.
            user_id: Agent to check.
            required: Verb needed (legacy ``write``/``admin`` are mapped
                to ``publish``/``manage``).

        Returns:
            True if access is granted.
        """
        ...

    def check_access_many(
        self, channels: Sequence[str], user_id: str, required: str = "read"
    ) -> dict[str, bool]:
        """Check one verb for many channels in one call.

        Same decision as :meth:`check_access` for every name, but without
        one round trip per channel.  Callers listing a bounded set of
        channels should use this; single-channel callers keep using
        :meth:`check_access`.

        Implementations must answer for names with no metadata row as
        public (True), and must not require the names to exist.

        Args:
            channels: Channel names to check.  Duplicates may be collapsed.
            user_id: Agent to check.
            required: Verb needed (legacy ``write``/``admin`` are mapped
                to ``publish``/``manage``).

        Returns:
            Mapping of channel name to the same answer
            :meth:`check_access` would return for that name.
        """
        ...


@runtime_checkable
class NamespaceStore(Protocol):
    """Optional capability: namespaces, template streams, and namespace ACL.

    A namespace is the policy and provisioning boundary above a stream.
    Backends that implement it own the namespace rows and the namespace-level
    ACL defaults that streams inherit.
    """

    def create_namespace(self, namespace: Namespace) -> None:
        """Create a namespace and its default streams atomically.

        Args:
            namespace: Namespace row. ``default_streams`` are provisioned by
                the implementation with owner ``namespace.owner``, private
                visibility, and the template's stream type.

        Raises:
            ValueError: If the namespace already exists.
        """
        ...

    def get_namespace(self, name: str) -> Namespace | None:
        """Return one namespace, or ``None``."""
        ...

    def list_namespaces(self) -> list[Namespace]:
        """Return every namespace, sorted by name."""
        ...

    def delete_namespace(self, name: str) -> bool:
        """Delete a namespace, its streams, and their messages."""
        ...

    def get_namespace_acl(self, namespace: str) -> list[ACLEntry]:
        """Return ACL defaults for *namespace* (``ACLEntry.channel`` holds it)."""
        ...

    def add_namespace_acl_entry(self, entry: ACLEntry) -> None:
        """Add or update one namespace ACL entry."""
        ...

    def remove_namespace_acl_entry(self, namespace: str, user_id: str) -> bool:
        """Remove one namespace ACL entry."""
        ...

    def check_namespace_access(self, namespace: str, user_id: str, required: str = "read") -> bool:
        """Check the namespace-level default permission for *user_id*."""
        ...


@runtime_checkable
class GroupStore(Protocol):
    """Optional capability: ACL groups with group-expanded access checks.

    Kept apart from :class:`ChannelStore` so adding it does not make a backend
    that implements only ``ChannelStore`` fail ``isinstance`` checks. A
    backend that implements both must expand ``group:<id>`` grantees inside
    ``ChannelStore.check_access``/``check_access_many``; the effective
    permissions of one user on one channel are the union of the user's own
    entry and every entry granted to a group the user belongs to.
    """

    def create_group(self, group: ACLGroup) -> None:
        """Create a group.

        Raises:
            ValueError: If the group id already exists.
        """
        ...

    def get_group(self, group_id: str) -> ACLGroup | None:
        """Return a group, or ``None``."""
        ...

    def list_groups(self, account_id: str | None = None) -> list[ACLGroup]:
        """Return groups ordered by id, optionally only one account's."""
        ...

    def delete_group(self, group_id: str) -> bool:
        """Delete a group, its memberships and every ``group:<id>`` ACL entry.

        Returns:
            True if the group existed.
        """
        ...

    def count_group_acl_entries(self, group_id: str) -> int:
        """Count the ``group:<id>`` ACL entries :meth:`delete_group` would remove.

        Counts every stored entry, including rows whose channel has no
        metadata row (orphans), because ``delete_group`` removes those too.
        """
        ...

    def add_group_member(self, group_id: str, user_id: str) -> bool:
        """Add a member; return False if already a member.

        Raises:
            ValueError: If the group does not exist.
        """
        ...

    def remove_group_member(self, group_id: str, user_id: str) -> bool:
        """Remove a member; return True if they were one."""
        ...

    def list_group_members(self, group_id: str) -> list[str]:
        """Return member user ids, sorted."""
        ...

    def list_user_groups(self, user_id: str) -> list[str]:
        """Return the ids of the groups *user_id* belongs to, sorted."""
        ...

    def remove_user_from_groups(self, user_id: str) -> int:
        """Remove *user_id* from every group; return how many memberships."""
        ...

    def get_effective_permissions(self, channel: str, user_id: str) -> list[str]:
        """Return stored permissions that apply to *user_id* on *channel*.

        The user's own entry plus every entry granted to one of the user's
        groups, in no particular order. Owner and visibility are not
        consulted.
        """
        ...


@runtime_checkable
class Watchable(Protocol):
    """Optional protocol for backends whose transport carries live notifications.

    Backends that speak to a shared broker can see messages stored by
    *other* processes sharing that broker.  Implementing this protocol
    lets the Bus push those messages to its subscribers instead of only
    the ones published through its own process.

    Implementations must deliver only messages that arrive after
    ``watch()`` returns — no replay of stored history — and must not
    re-deliver messages this same backend instance stored, because the
    Bus dispatches those to its subscribers during ``publish()``.
    """

    def watch(self, channel: str, callback: Callable[[Message], None]) -> str:
        """Start delivering messages stored by other processes on *channel*.

        Args:
            channel: Channel to watch.
            callback: Called with each message stored by another process.
                May be invoked from a background thread.

        Returns:
            A watch ID for use with ``unwatch()``.
        """
        ...

    def unwatch(self, watch_id: str) -> None:
        """Stop a watch and release its transport resources.

        Unknown IDs are ignored.
        """
        ...


@runtime_checkable
class Deletable(Protocol):
    """Optional protocol for backends that support channel/message deletion."""

    def delete_channel(self, channel: str) -> int:
        """Delete a channel and all its messages.

        Args:
            channel: Channel name to delete.

        Returns:
            Number of messages deleted.
        """
        ...

    def delete_message(self, message_id: str) -> bool:
        """Delete a single message by ID.

        Args:
            message_id: ID of the message to delete.

        Returns:
            True if the message was found and deleted, False otherwise.
        """
        ...


@runtime_checkable
class Presenceable(Protocol):
    """Optional protocol for backends that support agent presence tracking."""

    def heartbeat(
        self, user_id: str, metadata: dict | None = None, *, session_id: str = ""
    ) -> None:
        """Record a heartbeat for *user_id*.

        Upserts ``last_seen`` to now and stores *metadata* exactly, replacing
        the previous value: ``None`` clears it and ``{}`` stays an empty map
        (display_name, capabilities, ...).  *session_id* selects the row: an
        empty string is the user-level row, any other value a session row.
        """
        ...

    def touch_presence(self, user_id: str, *, session_id: str = "") -> None:
        """Record activity: refresh ``last_seen`` and keep the stored metadata.

        Unlike :meth:`heartbeat`, whose ``None`` clears the metadata, this leaves
        what a client announced untouched (a new row starts with ``None``).
        """
        ...

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        """Return all known agents with computed online/offline status.

        An agent is ``"online"`` if its last heartbeat is within
        *timeout_seconds* of now, otherwise ``"offline"``.  A user with
        several sessions appears once per stored row; each
        :class:`UserPresence` carries its ``session_id``.
        """
        ...

    def user_status(
        self, user_id: str, timeout_seconds: int = 120, *, session_id: str | None = None
    ) -> UserPresence | None:
        """Return presence for a single agent, or ``None`` if unknown.

        With *session_id*, only that session's row is considered.  Without
        it, the user-level row is preferred and the newest session row is
        the fallback.
        """
        ...

    def delete_presence(self, user_id: str) -> int:
        """Delete every presence row of *user_id* and return the row count.

        Raises:
            NotImplementedError: If the backend has no bulk presence delete.
        """
        raise NotImplementedError(f"{type(self).__name__} does not support bulk presence deletion")


@runtime_checkable
class SubscriptionStore(Protocol):
    """Optional protocol for backends that persist stream subscriptions.

    A subscription owns one stream, one delivery mode, one filter and one
    cursor. ``session_id == ""`` is the user-level row, as in
    :class:`Presenceable`. The tuple ``(user_id, session_id, stream, mode,
    filter)`` is unique, so creating the same subscription twice returns the
    stored row instead of a duplicate.
    """

    def create_or_get_subscription(
        self,
        user_id: str,
        session_id: str,
        stream: str,
        mode: str,
        filter: dict | None,
    ) -> Subscription:
        """Return the matching subscription, creating it when absent.

        Args:
            user_id: Owner.
            session_id: Runtime session, or ``""`` for the user-level row.
            stream: Stream (channel) name.
            mode: ``"pull"``, ``"queue"`` or ``"stream"``.
            filter: Optional query filter; an empty mapping and ``None``
                address the same subscription.

        Returns:
            The newly created or already stored subscription.

        Raises:
            ValueError: If *mode* is not a supported subscription mode.
        """
        ...

    def get_subscription(self, sub_id: str, user_id: str) -> Subscription | None:
        """Return one subscription owned by *user_id*, or ``None``."""
        ...

    def find_subscription(self, sub_id: str) -> Subscription | None:
        """Return one subscription by id, regardless of owner.

        This is the ownerless lookup a privileged caller uses when it
        addresses a subscription by id only. Scoped callers must go through
        :meth:`get_subscription`.
        """
        ...

    def list_subscriptions(self, user_id: str, session_id: str | None = None) -> list[Subscription]:
        """Return subscriptions owned by *user_id*.

        With *session_id*, only that session's rows (``""`` is the
        user-level row); with ``None``, every session of *user_id*.
        """
        ...

    def advance_subscription(self, sub_id: str, user_id: str, cursor: str) -> Subscription | None:
        """Advance one subscription's scan high-water mark.

        The cursor only moves forward: a smaller id never lowers a stored
        position. The stored row is returned even when the new cursor is not
        greater than the current one, or ``None`` when the subscription does
        not exist for *user_id*.
        """
        ...

    def delete_subscription(self, sub_id: str, user_id: str) -> bool:
        """Delete one subscription owned by *user_id*; return whether it existed."""
        ...

    def delete_subscriptions(self, user_id: str, session_id: str | None = None) -> int:
        """Delete subscriptions and return the number of rows removed.

        With *session_id*, only that session's rows (``""`` is the user-level
        row); with ``None``, every session of *user_id*.
        """
        ...

    def subscription_sessions(self, user_id: str) -> list[str]:
        """Return sorted non-empty session ids with subscriptions for *user_id*."""
        ...

    def subscription_counts_by_stream(self) -> dict[str, int]:
        """Count persisted subscriptions per stream across all owners.

        Returns:
            Mapping of stream name to the number of subscription rows on
            that stream, across every user and session. Streams with no
            subscriptions are absent.
        """
        ...

    def get_subscription_cursors(self, subscription_id: str) -> dict[str, str]:
        """Return the per-stream cursor map of a pattern subscription.

        A concrete subscription has no entries here; its scalar cursor is
        stored on the subscription row.  Concrete streams with no entry
        start at the beginning of the stream.
        """
        ...

    def advance_subscription_cursors(
        self, subscription_id: str, cursors: Mapping[str, str]
    ) -> dict[str, str]:
        """Atomically advance several per-stream cursors; forward-only.

        Every entry is applied in one transaction, so a failure advances no
        cursor.  A cursor smaller than or equal to the stored one is ignored.
        Returns the complete cursor map after the update.
        """
        ...

    def delete_subscription_cursors_for_stream(self, stream: str) -> int:
        """Delete per-stream cursor entries for a deleted concrete *stream*.

        Pattern subscription rows and their other cursors are kept.  Returns
        the number of cursor entries removed.
        """
        ...


@runtime_checkable
class Compactable(Protocol):
    """Optional protocol for backends that support channel compaction."""

    def compact(
        self,
        channel: str,
        *,
        max_messages: int | None = None,
        keep_latest_per_sender: bool = False,
    ) -> int:
        """Compact a channel by removing old messages.

        Args:
            channel: Channel to compact.
            max_messages: If set, keep only the latest *max_messages*
                messages (after per-sender dedup if enabled).
            keep_latest_per_sender: If True, keep only the latest
                message per sender, removing older duplicates.

        Returns:
            Number of messages removed.
        """
        ...


def validate_retention_limits(max_messages: int | None, max_bytes: int | None) -> None:
    """Validate retention numeric limits shared by backends."""
    if max_messages is not None and max_messages < 1:
        raise ValueError("max_messages must be at least 1")
    if max_bytes is not None and max_bytes < 1:
        raise ValueError("max_bytes must be at least 1")


def _retention_compaction(
    kept: list[int], messages: Sequence[Message], protected: set[str]
) -> list[int]:
    latest: dict[str, int] = {}
    for idx in kept:
        latest[messages[idx].sender] = idx
    keep_ids = set(latest.values()) | {idx for idx in kept if messages[idx].id in protected}
    return [idx for idx in kept if idx in keep_ids]


def _retention_trim_count(
    kept: list[int], messages: Sequence[Message], protected: set[str], limit: int | None
) -> list[int]:
    if limit is None:
        return kept
    result = list(kept)
    while len(result) > limit:
        drop = next((idx for idx in result if messages[idx].id not in protected), None)
        if drop is None:
            break
        result.remove(drop)
    return result


def _retention_trim_bytes(
    kept: list[int], messages: Sequence[Message], protected: set[str], limit: int | None
) -> list[int]:
    if limit is None:
        return kept
    result = list(kept)
    total = sum(message_size_bytes(messages[idx]) for idx in result)
    while result and total > limit:
        drop = next((idx for idx in result if messages[idx].id not in protected), None)
        if drop is None:
            break
        result.remove(drop)
        total -= message_size_bytes(messages[drop])
    return result


def retention_kept_indices(
    messages: Sequence[Message],
    protected_ids: set[str],
    *,
    max_messages: int | None = None,
    max_bytes: int | None = None,
    keep_latest_per_sender: bool = False,
) -> list[int]:
    """Return indices kept by retention, preserving protected claim ids.

    Oldest eligible messages are removed first. Compaction runs before
    count/byte limits; protected messages are never removed, so limits may
    remain exceeded while protected claims exist.
    """
    validate_retention_limits(max_messages, max_bytes)
    kept = list(range(len(messages)))
    if keep_latest_per_sender:
        kept = _retention_compaction(kept, messages, protected_ids)
    kept = _retention_trim_count(kept, messages, protected_ids, max_messages)
    return _retention_trim_bytes(kept, messages, protected_ids, max_bytes)


@runtime_checkable
class Retentionable(Protocol):
    """Optional protocol for backends that enforce per-stream retention."""

    def apply_retention(
        self,
        channel: str,
        *,
        max_messages: int | None = None,
        max_bytes: int | None = None,
        keep_latest_per_sender: bool = False,
    ) -> int:
        """Apply retention limits to *channel* and return removed count.

        Oldest eligible messages are removed first until both limits are
        satisfied. A queue message with an unacknowledged claim is never
        removed; limits may be exceeded while protected claims exist.
        ``max_bytes`` uses the canonical :func:`message_size_bytes` measure.
        """
        ...

    def has_unacked_claims(self, channel: str) -> bool:
        """Whether *channel* has a claimed queue message not yet acked."""
        ...
