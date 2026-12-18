"""Message bus implementation."""

from __future__ import annotations

import contextlib
import threading
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, overload

from mansio_core.types import (
    ACLEntry,
    ACLGroup,
    ChannelMeta,
    ClaimResult,
    Message,
    Namespace,
    RetentionPolicy,
    StreamPattern,
    Subscription,
    UserPresence,
    parse_stream_pattern,
)

from mansio._vendor.structlog import get_logger
from mansio.backend_ports import (
    Backend,
    ChannelStore,
    Compactable,
    Deletable,
    GroupStore,
    NamespaceStore,
    Presenceable,
    Retentionable,
    SubscriptionStore,
    Watchable,
)
from mansio.backends import MemoryBackend, SQLiteBackend
from mansio.metrics import MetricsCollector
from mansio.system_policy import CompactionPolicy, system_channel_policy

logger = get_logger(__name__)

# Thread-safe monotonic sequence for _uuid7 fallback
_seq_lock = threading.Lock()
_seq_last_ms = 0
_seq_counter = 0


def _uuid7() -> str:
    """Generate a UUID v7 (time-ordered) as string.

    Falls back to a time-sortable synthetic ID on Python < 3.14.
    Uses a per-millisecond sequence counter to guarantee strict
    lexicographic ordering even within the same millisecond.
    """
    try:
        return str(uuid.uuid7())
    except AttributeError:
        global _seq_last_ms, _seq_counter  # noqa: PLW0603
        ts_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        with _seq_lock:
            if ts_ms == _seq_last_ms:
                _seq_counter += 1
            else:
                _seq_last_ms = ts_ms
                _seq_counter = 0
            seq = _seq_counter
        ts_hex = f"{ts_ms:012x}"
        seq_hex = f"{seq:04x}"
        rand = uuid.uuid4().hex[16:]
        return f"{ts_hex[:8]}-{ts_hex[8:12]}-7{seq_hex[:3]}-{seq_hex[3]}{rand[:3]}-{rand[3:15]}"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Bus:
    """Composable message bus.

    Combines a Backend for message transport/persistence with
    in-process pub/sub.

    Args:
        backend: Message backend for transport and persistence.
            Defaults to in-memory SQLite.
        compaction_policy: Callable invoked after each publish with
            ``(backend, channel)``. Defaults to
            :func:`system_channel_policy`.

    Example:
        >>> bus = Bus()  # in-memory SQLite
        >>> bus = Bus(backend=SQLiteBackend("workspace/.mansio.db"))
        >>> bus = Bus(backend=MemoryBackend())  # pure in-memory for tests
    """

    def __init__(
        self,
        backend: Backend | None = None,
        *,
        compaction_policy: CompactionPolicy | None = None,
    ) -> None:
        self._backend = backend or SQLiteBackend()
        self._compaction_policy = compaction_policy or system_channel_policy
        self._subs: dict[str, dict[str, Callable[[Message], None]]] = defaultdict(dict)
        # Serializes the subscription registry and dispatch snapshots.
        # Callbacks are invoked outside this lock.
        self._subs_lock = threading.RLock()
        # Channel → backend watch ID, for backends that deliver messages
        # stored by other processes.  One watch per watched channel.
        self._watches: dict[str, str] = {}
        # Serializes watch creation/removal so concurrent first subscribers
        # cannot create two watches for one channel.
        self._watch_lock = threading.Lock()
        self._ensured_channels: set[str] = set()
        self._metrics = MetricsCollector()
        # Backends without persistent subscription storage (Maildir, NATS)
        # still serve /v1/subscriptions from an in-process store, so the
        # client has one API on every backend. Positions live only as long
        # as this Bus; they are not persisted.
        self._subscription_fallback: MemoryBackend | None = (
            None if isinstance(self._backend, SubscriptionStore) else MemoryBackend()
        )

    @property
    def backend(self) -> Backend:
        """The underlying message backend."""
        return self._backend

    @property
    def metrics(self) -> MetricsCollector:
        """In-process metrics collector for throughput tracking."""
        return self._metrics

    def get_message(self, message_id: str) -> Message | None:
        """Look up a single message by ID.

        Args:
            message_id: The message ID to look up.

        Returns:
            The Message if found, otherwise None.
        """
        return self._backend.get_message(message_id)

    def publish(
        self,
        channel: str,
        sender: str,
        msg_type: str,
        payload: str,
        metadata: dict | None = None,
        *,
        queue: bool | None = None,
        parent_id: str | None = None,
        intent: str | None = None,
    ) -> str:
        """Publish a message to a channel.

        The Bus is auth-unaware: an adapter authorizes the sender before
        calling this method.

        Args:
            channel: Target channel name.
            sender: Agent ID of the sender.
            msg_type: Application-defined type string.
            payload: Message content.
            metadata: Optional extra fields.
            queue: Queue delivery. ``None`` leaves the choice to the channel
                type: a queue stream is stored as a queue item and a log or
                record stream is stored normally. ``True`` on a log or record
                stream raises ``ValueError``; ``False`` on a queue stream
                raises ``ValueError``.
            parent_id: Optional ID of the message being replied to.
                Server auto-computes ``thread_id`` from the parent.
            intent: Optional intent label for semantic filtering.

        Returns:
            The message ID.

        Subscriber callbacks are isolated: an exception raised by one is
        logged and does not abort the publish or reach the other subscribers.

        Raises:
            ValueError: If a field has the wrong type or is empty, if
                parent_id references a non-existent message or a message in
                a different channel, or if *queue* conflicts with the
                channel's delivery type.
        """
        for name, value in (
            ("channel", channel),
            ("sender", sender),
            ("msg_type", msg_type),
            ("payload", payload),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        for name, value in (("parent_id", parent_id), ("intent", intent)):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{name} must be a string or None")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be a dict or None")

        # Auto-create channel metadata for sugar prefixes, then resolve the
        # channel's delivery type. A queue publish to an unregistered channel
        # creates the channel as a queue stream.
        queue = self._resolve_queue_delivery(channel, sender, queue)

        msg_id = _uuid7()
        timestamp = _now_iso()
        thread_id = self._thread_id_for(channel, parent_id)

        msg = Message(
            id=msg_id,
            channel=channel,
            sender=sender,
            msg_type=msg_type,
            payload=payload,
            timestamp=timestamp,
            metadata=metadata,
            parent_id=parent_id,
            thread_id=thread_id,
            intent=intent,
        )

        if queue:
            self._backend.store_queue(msg)
        else:
            self._backend.store(msg)

        self._metrics.record()
        self._compaction_policy(self._backend, channel)
        removed = self.apply_retention(channel)

        # Notify subscribers of this process's own publish when the message
        # survived retention. Publishes from other processes reach the same
        # subscribers through the backend watch started in subscribe().
        if removed == 0 or self._backend.get_message(msg_id) is not None:
            self._notify(channel, msg)

        return msg_id

    def _resolve_queue_delivery(self, channel: str, sender: str, queue: bool | None) -> bool:
        """Resolve whether a publish is stored as a queue item.

        A channel created from a queue publish is a queue stream. An explicit
        ``queue`` that conflicts with the channel's type is an error.

        Args:
            channel: Target channel name.
            sender: Agent ID of the sender, used when auto-creating a stream.
            queue: Caller's queue choice, or ``None`` to follow the stream.

        Returns:
            Whether the message is stored as a queue item.

        Raises:
            ValueError: If *queue* conflicts with the channel's stream type.
        """
        if not isinstance(self._backend, ChannelStore):
            return bool(queue)
        self._ensure_sugar_channel(channel, sender)
        meta = self._backend.get_channel(channel)
        if meta is None and queue is True:
            meta = self.ensure_channel(channel, sender, stream_type="queue")
        stream_type = meta.type if meta is not None else "log"
        if queue is True and stream_type in ("log", "record"):
            raise ValueError(
                f"Channel '{channel}' is a {stream_type} stream; queue publish is not allowed"
            )
        if queue is False and stream_type == "queue":
            raise ValueError(f"Channel '{channel}' is a queue stream; publish with queue=True")
        return stream_type == "queue" if queue is None else queue

    def _thread_id_for(self, channel: str, parent_id: str | None) -> str | None:
        """Derive the thread id from *parent_id*, validating it first.

        Args:
            channel: Channel the new message will be stored in.
            parent_id: Parent message id, or ``None`` for a root message.

        Returns:
            The thread id, or ``None`` when there is no parent.

        Raises:
            ValueError: If the parent is missing or belongs to another channel.
        """
        if parent_id is None:
            return None
        parent = self._backend.get_message(parent_id)
        if parent is None:
            raise ValueError(f"parent_id '{parent_id}' not found")
        if parent.channel != channel:
            raise ValueError(
                f"parent_id '{parent_id}' belongs to channel '{parent.channel}', not '{channel}'"
            )
        # The parent is the root unless it already belongs to a thread.
        return parent.thread_id or parent_id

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

        The Bus is auth-unaware: an adapter authorizes the reader first.

        Args:
            channel: Channel to read from.
            after: If provided, only return messages with ID greater than this.
            limit: Maximum number of messages to return.
            msg_type: If provided, only return messages of this type.
            order: ``"oldest"`` returns the first *limit* messages;
                ``"newest"`` returns the last *limit* messages.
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
        if isinstance(self._backend, ChannelStore):
            meta = self._backend.get_channel(channel)
            if meta is not None:
                self._expire_if_due(meta, datetime.now(timezone.utc))
        return self._backend.query(
            channel,
            after=after,
            limit=limit,
            msg_type=msg_type,
            order=order,
            thread_id=thread_id,
            intent=intent,
            offset=offset,
            kind=kind,
            project=project,
            task=task,
            assignee=assignee,
            reviewer=reviewer,
            schema_version=schema_version,
        )

    def message_count(self, channel: str | None = None) -> int:
        """Return the number of stored messages.

        Args:
            channel: If provided, count only messages in this channel.
                Otherwise count all messages across all channels.

        Returns:
            Message count.
        """
        return self._backend.message_count(channel)

    def subscribe(
        self,
        channel: str,
        callback: Callable[[Message], None],
    ) -> str:
        """Register a callback for new messages on a channel.

        For messages published through this process the callback runs
        synchronously inside publish(), on the publishing thread.  If the
        backend implements :class:`~mansio.backend_ports.Watchable` — as the
        NATS backend does — the callback also receives messages published
        through other processes sharing the same broker, delivered on a
        backend thread.  Callbacks must therefore be thread-safe.

        Backends without a shared transport (SQLite, Memory, Maildir)
        deliver in-process messages only; use query() to see what other
        processes wrote.

        Args:
            channel: Channel to watch.
            callback: Function called with each new Message.

        Returns:
            Subscription ID for use with unsubscribe().
        """
        sub_id = uuid.uuid4().hex[:8]
        with self._subs_lock:
            self._subs[channel][sub_id] = callback
        self._start_watch(channel)
        return sub_id

    def unsubscribe(self, subscription_id: str) -> None:
        """Remove a subscription.

        Args:
            subscription_id: ID returned by subscribe().
        """
        stopped_channel: str | None = None
        with self._subs_lock:
            for channel, channel_subs in self._subs.items():
                if channel_subs.pop(subscription_id, None) is not None:
                    if not channel_subs:
                        stopped_channel = channel
                    break
        if stopped_channel is not None:
            self._stop_watch(stopped_channel)

    def _notify(self, channel: str, message: Message) -> None:
        """Deliver *message* to this channel's in-process subscribers.

        Each callback runs isolated.  A callback that raises is logged and
        skipped so the publisher and the remaining subscribers are not
        affected; this also keeps a Watchable backend's delivery thread
        alive.  The callback list is snapshotted under the registry lock
        and invoked after releasing it, so a callback may subscribe or
        unsubscribe during delivery and concurrent mutation cannot break
        the iteration.
        """
        with self._subs_lock:
            callbacks = list(self._subs.get(channel, {}).values())
        for callback in callbacks:
            try:
                callback(message)
            except Exception:
                logger.exception(
                    "subscriber callback raised",
                    channel=channel,
                    message_id=message.id,
                )

    def _start_watch(self, channel: str) -> None:
        """Ensure a backend watch exists for *channel*, if the backend supports it."""
        with self._watch_lock:
            if channel in self._watches or not isinstance(self._backend, Watchable):
                return

            def _deliver(msg: Message) -> None:
                self._notify(channel, msg)

            self._watches[channel] = self._backend.watch(channel, _deliver)

    def _stop_watch(self, channel: str) -> None:
        """Release the backend watch for *channel*, if one is active."""
        with self._watch_lock:
            watch_id = self._watches.pop(channel, None)
            if watch_id is not None and isinstance(self._backend, Watchable):
                self._backend.unwatch(watch_id)

    @overload
    def channels(self) -> list[str]: ...
    @overload
    def channels(self, *, detail: Literal[False]) -> list[str]: ...
    @overload
    def channels(self, *, detail: Literal[True]) -> list[dict]: ...

    def channels(self, *, detail: bool = False) -> list[str] | list[dict]:
        """List every registered stream, including streams with no messages.

        Args:
            detail: If True, return list of dicts with channel metadata
                instead of plain channel name strings. Falls back to
                plain names if the backend doesn't support detail.

        Returns:
            Sorted list of channel names, or list of dicts when
            *detail* is True and supported by the backend.
        """
        if detail:
            try:
                metas = self.list_channels_meta()
            except NotImplementedError:
                metas = []
            try:
                rows = self._backend.list_channels_detail()
            except NotImplementedError:
                rows = [
                    {
                        "name": name,
                        "message_count": 0,
                        "last_activity": None,
                        "sender_count": 0,
                        "type": "log",
                    }
                    for name in self._backend.list_channels()
                ]
            by_name = {row["name"]: row for row in rows}
            for meta in metas:
                row = by_name.setdefault(
                    meta.name,
                    {
                        "name": meta.name,
                        "message_count": 0,
                        "last_activity": None,
                        "sender_count": 0,
                    },
                )
                row["type"] = meta.type
                row["namespace"] = meta.namespace
                row["delivery"] = meta.delivery
                row["access"] = meta.access
                if meta.retention is not None:
                    row["retention"] = meta.retention.to_dict()
            return sorted(by_name.values(), key=lambda item: item["name"])
        try:
            metas = self.list_channels_meta()
        except NotImplementedError:
            metas = []
        names = set(self._backend.list_channels())
        names.update(meta.name for meta in metas)
        return sorted(names)

    def channels_detail(self) -> list[dict]:
        """List every registered stream with metadata, including empty ones.

        Returns:
            List of dicts with keys: name, message_count, last_activity,
            sender_count, type, namespace, delivery, access.
        """
        return self.channels(detail=True)  # type: ignore[return-value]

    def subscription_counts(self) -> dict[str, list[str]]:
        """Active subscription IDs grouped by channel.

        Only channels with active subscriptions are included.
        """
        with self._subs_lock:
            return {ch: list(subs.keys()) for ch, subs in self._subs.items() if subs}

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

        Only a declared queue stream may be claimed. An unregistered channel
        is left to the backend (a backend without ``ChannelStore`` has no
        type to check).
        """
        try:
            meta = self.get_channel_meta(channel)
        except NotImplementedError:
            meta = None
        if meta is not None and meta.type != "queue":
            raise ValueError(
                f"Channel '{channel}' is a {meta.type} stream; only queue streams can be claimed"
            )
        return self._backend.queue_claim(
            channel,
            claimed_by,
            lease_seconds=lease_seconds,
            message_id=message_id,
            assignee=assignee,
            owner=owner,
        )

    def queue_ack(self, message_id: str, claimed_by: str) -> ClaimResult | None:
        """Mark a claimed message as completed."""
        return self._backend.queue_ack(message_id, claimed_by)

    def queue_status(self, message_id: str) -> dict | None:
        """Return the queue status dict for a single message.

        Returns:
            Dict with 'status', 'claimed_by', 'claimed_at', etc.,
            or None if the message has no queue status.
        """
        return self._backend.queue_status(message_id)

    def release_claims(self, claimed_by: str) -> int:
        """Release all unacknowledged queue claims held by *claimed_by*.

        Returns zero on backends without bulk release support.
        """
        try:
            return self._backend.release_claims(claimed_by)
        except NotImplementedError:
            return 0

    # ── Sugar channel auto-creation ──────────────────────────

    def _ensure_sugar_channel(self, channel: str, sender: str) -> None:
        """Auto-create channel metadata for structural namespaces.

        - ``dm:alice:bob`` → private, ``log`` delivery, owner = sender,
          ACL = both agents (member): a DM has two readers.
        - ``broadcast:*`` → public, ``log``, owner = sender
        - ``_system:*`` → public, ``log``, owner = ``_system``

        Policy streams (``<namespace>/<stream>``) are provisioned with their
        namespace and are never auto-created here.
        """
        if channel in self._ensured_channels:
            return
        if not isinstance(self._backend, ChannelStore):
            return
        cs = self._backend
        if cs.get_channel(channel) is not None:
            self._ensured_channels.add(channel)
            return

        now = _now_iso()

        if channel.startswith("dm:"):
            parts = channel.split(":")
            # ``dm:<sender>:<recipient>[:<session>]`` — the optional session
            # scopes delivery, not the reader set, so only the two agent ids
            # belong in the ACL.
            agents = sorted(parts[1:3])  # canonicalize
            acl = [
                ACLEntry(channel=channel, user_id=a, permission="member", granted_at=now)
                for a in agents
            ]
            meta = ChannelMeta(
                name=channel,
                owner=sender,
                visibility="private",
                created_at=now,
                type="log",
            )
        elif channel.startswith("broadcast:"):
            meta = ChannelMeta(
                name=channel,
                owner=sender,
                visibility="public",
                created_at=now,
                type="log",
            )
            acl = None
        elif channel.startswith("_system:"):
            meta = ChannelMeta(
                name=channel,
                owner="_system",
                visibility="public",
                created_at=now,
                type="log",
            )
            acl = None
        else:
            # Regular user channels — no auto-creation
            return

        with contextlib.suppress(ValueError):
            cs.create_channel(meta, acl)
        self._ensured_channels.add(channel)

    # ── Channel metadata & ACL (optional — ChannelStore backends) ──

    def _require_channel_store(self) -> ChannelStore:
        if not isinstance(self._backend, ChannelStore):
            raise NotImplementedError(
                f"{type(self._backend).__name__} does not implement ChannelStore"
            )
        return self._backend

    def _require_namespace_store(self) -> NamespaceStore:
        if not isinstance(self._backend, NamespaceStore):
            raise NotImplementedError(
                f"{type(self._backend).__name__} does not implement NamespaceStore"
            )
        return self._backend

    @property
    def namespaces_supported(self) -> bool:
        """Whether the backend persists namespaces and their template streams."""
        return isinstance(self._backend, NamespaceStore)

    @property
    def stream_registry_supported(self) -> bool:
        """Whether the backend has registry metadata for namespace-bound streams."""
        return isinstance(self._backend, ChannelStore) and isinstance(self._backend, NamespaceStore)

    @property
    def patterns_supported(self) -> bool:
        """Whether the backend supports pattern subscriptions and per-stream cursors."""
        return (
            isinstance(self._backend, ChannelStore)
            and isinstance(self._backend, NamespaceStore)
            and isinstance(self._backend, SubscriptionStore)
        )

    def create_namespace(self, namespace: Namespace) -> Namespace:
        """Create a namespace and provision its template streams.

        Raises:
            NotImplementedError: If the backend does not support namespaces.
            ValueError: If the namespace already exists.
        """
        self._require_namespace_store().create_namespace(namespace)
        return namespace

    def get_namespace(self, name: str) -> Namespace | None:
        """Return a namespace, or ``None``."""
        return self._require_namespace_store().get_namespace(name)

    def list_namespaces(self) -> list[Namespace]:
        """Return every namespace."""
        return self._require_namespace_store().list_namespaces()

    def delete_namespace(self, name: str) -> bool:
        """Delete a namespace, its streams, and their messages."""
        return self._require_namespace_store().delete_namespace(name)

    def get_namespace_acl(self, namespace: str) -> list[ACLEntry]:
        """Return namespace-level ACL defaults."""
        return self._require_namespace_store().get_namespace_acl(namespace)

    def add_namespace_acl_entry(self, entry: ACLEntry) -> None:
        """Add or update one namespace ACL entry."""
        self._require_namespace_store().add_namespace_acl_entry(entry)

    def remove_namespace_acl_entry(self, namespace: str, user_id: str) -> bool:
        """Remove one namespace ACL entry."""
        return self._require_namespace_store().remove_namespace_acl_entry(namespace, user_id)

    def check_namespace_access(self, namespace: str, user_id: str, required: str = "read") -> bool:
        """Check a namespace-level default permission."""
        try:
            return self._require_namespace_store().check_namespace_access(
                namespace, user_id, required
            )
        except NotImplementedError:
            return False

    def create_channel(
        self,
        name: str,
        owner: str,
        *,
        visibility: str = "public",
        stream_type: str = "log",
        namespace: str | None = None,
        acl: list[ACLEntry] | None = None,
        retention: RetentionPolicy | None = None,
    ) -> ChannelMeta:
        """Create a channel with explicit metadata.

        Args:
            name: Channel name.
            owner: Agent ID of the channel creator.
            visibility: ``"public"`` or ``"private"``.
            stream_type: Delivery type: ``"log"``, ``"queue"`` or ``"record"``.
            namespace: Namespace the stream belongs to, or ``None`` for a
                structural channel.
            acl: Optional initial ACL entries.

        Returns:
            The created ChannelMeta.

        Raises:
            NotImplementedError: If backend is not ChannelStore.
            ValueError: If the channel already exists or the type is unknown.
        """
        cs = self._require_channel_store()
        meta = ChannelMeta(
            name=name,
            owner=owner,
            visibility=visibility,
            created_at=_now_iso(),
            type=stream_type,
            namespace=namespace,
            retention=retention,
        )
        cs.create_channel(meta, acl)
        return meta

    def ensure_channel(
        self,
        name: str,
        owner: str,
        *,
        visibility: str = "public",
        stream_type: str = "log",
        namespace: str | None = None,
        acl: list[ACLEntry] | None = None,
        retention: RetentionPolicy | None = None,
    ) -> ChannelMeta:
        """Get or create a channel. Idempotent.

        If the channel already exists, returns existing metadata
        (ignores the owner/visibility/type/acl arguments).

        Returns:
            The ChannelMeta (existing or newly created).
        """
        cs = self._require_channel_store()
        existing = cs.get_channel(name)
        if existing is not None:
            return existing
        meta = ChannelMeta(
            name=name,
            owner=owner,
            visibility=visibility,
            created_at=_now_iso(),
            type=stream_type,
            namespace=namespace,
            retention=retention,
        )
        try:
            cs.create_channel(meta, acl)
        except ValueError:
            # Race: channel created between get and create
            return cs.get_channel(name) or meta
        return meta

    @staticmethod
    def _now_datetime(now: str | datetime | None) -> datetime:
        if now is None:
            return datetime.now(timezone.utc)
        if isinstance(now, datetime):
            return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
        parsed = datetime.fromisoformat(now.replace("Z", "+00:00"))
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

    @staticmethod
    def _is_expired_meta(meta: ChannelMeta, now_dt: datetime) -> bool:
        policy = meta.retention
        if policy is None or policy.ttl_seconds is None:
            return False
        try:
            created = datetime.fromisoformat(meta.created_at.replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            expires = created + timedelta(seconds=policy.ttl_seconds)
        except (OverflowError, ValueError):
            # Defensive guard for stored metadata written before TTL bounds
            # existed: an unrepresentable expiry never becomes due here.
            return False
        return now_dt >= expires

    def _expire_if_due(self, meta: ChannelMeta, now_dt: datetime) -> bool:
        """Delete *meta* when its TTL elapsed and no queue claim protects it."""
        if not self._is_expired_meta(meta, now_dt):
            return False
        if (
            meta.type == "queue"
            and isinstance(self._backend, Retentionable)
            and self._backend.has_unacked_claims(meta.name)
        ):
            return False
        try:
            self.delete_channel(meta.name)
        except NotImplementedError:
            return False
        return True

    def get_channel_meta(self, name: str) -> ChannelMeta | None:
        """Return channel metadata, or None."""
        cs = self._require_channel_store()
        meta = cs.get_channel(name)
        if meta is None or self._expire_if_due(meta, datetime.now(timezone.utc)):
            return None
        return meta

    def list_channels_meta(self) -> list[ChannelMeta]:
        """Return metadata for every registered channel.

        Raises:
            NotImplementedError: If backend is not ChannelStore.
        """
        cs = self._require_channel_store()
        metas = cs.list_channels_meta()
        now_dt = datetime.now(timezone.utc)
        return [meta for meta in metas if not self._expire_if_due(meta, now_dt)]

    def apply_retention(self, channel: str) -> int:
        """Apply *channel*'s retention policy; return removed message count.

        No-op when the backend has no ChannelStore or Retentionable capability,
        or when the channel has no policy.
        """
        if not isinstance(self._backend, ChannelStore):
            return 0
        meta = self._backend.get_channel(channel)
        if meta is None or meta.retention is None:
            return 0
        if not isinstance(self._backend, Retentionable):
            return 0
        policy = meta.retention
        return self._backend.apply_retention(
            channel,
            max_messages=policy.max_messages,
            max_bytes=policy.max_bytes,
            keep_latest_per_sender=policy.compaction == "keep_latest_per_sender",
        )

    def reap_expired_channels(self, now: str | datetime | None = None) -> list[str]:
        """Delete streams whose ephemeral ``ttl_seconds`` has elapsed.

        Streams expire relative to ``ChannelMeta.created_at``. A queue stream
        with an unacknowledged claim is not reclaimed until the claim is acked
        or released. Reclamation also removes persisted subscriptions for the
        stream. Returns the deleted stream names.
        """
        if not isinstance(self._backend, ChannelStore):
            return []
        now_dt = self._now_datetime(now)
        deleted: list[str] = []
        for meta in self._backend.list_channels_meta():
            if self._expire_if_due(meta, now_dt):
                deleted.append(meta.name)
        return deleted

    def update_channel(
        self,
        name: str,
        *,
        visibility: str | None = None,
        owner: str | None = None,
        stream_type: str | None = None,
    ) -> bool:
        """Update channel metadata; return False when the channel is unknown.

        Raises:
            NotImplementedError: If backend is not ChannelStore.
        """
        return self._require_channel_store().update_channel(
            name, visibility=visibility, owner=owner, stream_type=stream_type
        )

    def check_access(self, channel: str, user_id: str, required: str = "read") -> bool:
        """Check if an agent has the required permission on a channel.

        Returns True for backends that don't implement ChannelStore
        (backward compatible: no ACL = open access).
        """
        if not isinstance(self._backend, ChannelStore):
            return True
        return self._backend.check_access(channel, user_id, required)

    def check_access_many(
        self, channels: Sequence[str], user_id: str, required: str = "read"
    ) -> dict[str, bool]:
        """Check one verb for many channels in one backend call.

        Same answers as calling :meth:`check_access` per channel.  Backends
        without ``ChannelStore`` treat every channel as public, so the
        result is all True there without touching the backend.
        """
        if not isinstance(self._backend, ChannelStore):
            return {channel: True for channel in channels}
        return self._backend.check_access_many(channels, user_id, required)

    def get_acl(self, channel: str) -> list[ACLEntry]:
        """Return the raw ACL entries of a channel (``group:<id>`` grantees included)."""
        cs = self._require_channel_store()
        return cs.get_acl(channel)

    def get_effective_permissions(self, channel: str, user_id: str) -> list[str]:
        """Return the stored permissions that apply to *user_id* on *channel*.

        The user's own entry plus every entry granted to a group the user
        belongs to. Owner and visibility are not consulted: this is what
        ``broadcast_write_allowed`` evaluates, so a public channel's implicit
        ``publish`` never leaks into it. A ChannelStore without groups
        returns only the user's own entry.

        Raises:
            NotImplementedError: If the backend is not a ChannelStore.
        """
        cs = self._require_channel_store()
        if isinstance(self._backend, GroupStore):
            return self._backend.get_effective_permissions(channel, user_id)
        return [e.permission for e in cs.get_acl(channel) if e.user_id == user_id]

    # ── Groups (optional: GroupStore backends only) ──────────

    def _require_group_store(self) -> GroupStore:
        if not isinstance(self._backend, GroupStore):
            raise NotImplementedError("backend does not support ACL groups")
        return self._backend

    def create_group(self, group: ACLGroup) -> None:
        """Create an ACL group (``ValueError`` if the id exists)."""
        self._require_group_store().create_group(group)

    def get_group(self, group_id: str) -> ACLGroup | None:
        """Return one group, or ``None``."""
        return self._require_group_store().get_group(group_id)

    def list_groups(self, account_id: str | None = None) -> list[ACLGroup]:
        """Return groups, optionally only those of *account_id*."""
        return self._require_group_store().list_groups(account_id)

    def delete_group(self, group_id: str) -> bool:
        """Delete a group with its memberships and ``group:<id>`` ACL entries."""
        return self._require_group_store().delete_group(group_id)

    def count_group_acl_entries(self, group_id: str) -> int:
        """Count the ``group:<id>`` ACL entries a group delete would remove."""
        return self._require_group_store().count_group_acl_entries(group_id)

    def add_group_member(self, group_id: str, user_id: str) -> bool:
        """Add a member (``ValueError`` if the group is unknown)."""
        return self._require_group_store().add_group_member(group_id, user_id)

    def remove_group_member(self, group_id: str, user_id: str) -> bool:
        """Remove a member."""
        return self._require_group_store().remove_group_member(group_id, user_id)

    def list_group_members(self, group_id: str) -> list[str]:
        """Return a group's members."""
        return self._require_group_store().list_group_members(group_id)

    def list_user_groups(self, user_id: str) -> list[str]:
        """Return the groups *user_id* belongs to."""
        return self._require_group_store().list_user_groups(user_id)

    def remove_user_from_groups(self, user_id: str) -> int:
        """Remove *user_id* from every group."""
        return self._require_group_store().remove_user_from_groups(user_id)

    def set_acl(self, channel: str, entries: list[ACLEntry]) -> None:
        """Replace ACL for a channel."""
        cs = self._require_channel_store()
        cs.set_acl(channel, entries)

    def add_acl_entry(self, entry: ACLEntry) -> None:
        """Add or update a single ACL entry."""
        cs = self._require_channel_store()
        cs.add_acl_entry(entry)

    def remove_acl_entry(self, channel: str, user_id: str) -> bool:
        """Remove an ACL entry."""
        cs = self._require_channel_store()
        return cs.remove_acl_entry(channel, user_id)

    # ── Deletion (optional — Deletable backends only) ────────

    def _require_deletable(self) -> Deletable:
        if not isinstance(self._backend, Deletable):
            raise NotImplementedError(
                f"{type(self._backend).__name__} does not implement Deletable"
            )
        return self._backend

    def delete_channel(self, channel: str) -> int:
        """Delete a channel and all its messages.

        Also removes any in-process subscriptions for the channel.
        The Bus is auth-unaware: an adapter authorizes the delete first.

        Args:
            channel: Channel name to delete.

        Returns:
            Number of messages deleted.

        Raises:
            NotImplementedError: If backend is not Deletable.
        """
        dl = self._require_deletable()
        count = dl.delete_channel(channel)
        # Clean up subscriptions
        with self._subs_lock:
            self._subs.pop(channel, None)
        self._stop_watch(channel)
        # Invalidate sugar-channel cache
        self._ensured_channels.discard(channel)
        # Clean up channel metadata if backend supports it
        if isinstance(self._backend, ChannelStore):
            self._backend.delete_channel_meta(channel)
        # Clean up persisted subscriptions for this stream when supported.
        store = (
            self._backend
            if isinstance(self._backend, SubscriptionStore)
            else self._subscription_fallback
        )
        deleter = getattr(store, "delete_subscriptions_for_stream", None)
        if callable(deleter):
            deleter(channel)
        return count

    def delete_message(self, message_id: str) -> bool:
        """Delete a single message by ID.

        The Bus is auth-unaware: an adapter checks sender ownership or the
        delete verb before calling this method.

        Args:
            message_id: ID of the message to delete.

        Returns:
            True if the message was found and deleted.

        Raises:
            NotImplementedError: If backend is not Deletable.
        """
        dl = self._require_deletable()
        return dl.delete_message(message_id)

    # ── Subscriptions (optional — SubscriptionStore backends only) ─

    @property
    def subscriptions_supported(self) -> bool:
        """Whether the backend persists subscriptions."""
        return isinstance(self._backend, SubscriptionStore)

    @property
    def supports_newest_order(self) -> bool:
        """Whether the backend honors ``query(order="newest")``."""
        return getattr(self._backend, "supports_newest_order", True)

    @property
    def channel_deletion_supported(self) -> bool:
        """Whether the backend supports deleting whole channels."""
        return isinstance(self._backend, Deletable)

    def _require_subscriptions(self) -> SubscriptionStore:
        if isinstance(self._backend, SubscriptionStore):
            return self._backend
        if self._subscription_fallback is None:
            self._subscription_fallback = MemoryBackend()
        return self._subscription_fallback

    def create_or_get_subscription(
        self,
        user_id: str,
        session_id: str,
        stream: str,
        mode: str,
        filter: dict | None,
    ) -> Subscription:
        """Return the matching subscription, creating it when absent.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().create_or_get_subscription(
            user_id, session_id, stream, mode, filter
        )

    def get_subscription(self, sub_id: str, user_id: str) -> Subscription | None:
        """Return one subscription owned by *user_id*.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().get_subscription(sub_id, user_id)

    def find_subscription(self, sub_id: str) -> Subscription | None:
        """Return one subscription by id without an owner filter.

        Only a privileged caller uses this; adapters and operations resolve
        ownership first.
        """
        return self._require_subscriptions().find_subscription(sub_id)

    def list_subscriptions(self, user_id: str, session_id: str | None = None) -> list[Subscription]:
        """Return subscriptions owned by *user_id*.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().list_subscriptions(user_id, session_id)

    def advance_subscription(self, sub_id: str, user_id: str, cursor: str) -> Subscription | None:
        """Advance one subscription's cursor; forward-only.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().advance_subscription(sub_id, user_id, cursor)

    def delete_subscription(self, sub_id: str, user_id: str) -> bool:
        """Delete one subscription owned by *user_id*.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().delete_subscription(sub_id, user_id)

    def delete_subscriptions(self, user_id: str, session_id: str | None = None) -> int:
        """Delete subscriptions for one user or one of their sessions.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().delete_subscriptions(user_id, session_id)

    def subscription_sessions(self, user_id: str) -> list[str]:
        """Return sorted session ids with subscriptions for *user_id*.

        Raises:
            NotImplementedError: If backend is not a SubscriptionStore.
        """
        return self._require_subscriptions().subscription_sessions(user_id)

    def persisted_subscription_counts(self) -> dict[str, int]:
        """Count persisted subscriptions per stream across all owners.

        Unlike :meth:`subscription_counts`, which lists live in-process SSE
        watcher ids, this counts stored :class:`Subscription` rows on the
        backend's :class:`SubscriptionStore` (or the in-process fallback on
        a backend without persistent subscription storage).
        """
        return self._require_subscriptions().subscription_counts_by_stream()

    def persisted_subscription_counts_by_channel(self) -> dict[str, int]:
        """Count persisted subscriptions per concrete channel row.

        A pattern subscription contributes one to every registry stream it
        matches and creates no row of its own. The pattern object itself is
        still one subscription row in :meth:`persisted_subscription_counts`.
        """
        raw = self.persisted_subscription_counts()
        try:
            metas = self.list_channels_meta()
        except NotImplementedError:
            return dict(raw)
        counts: dict[str, int] = {}
        pattern_entries: list[tuple[StreamPattern, int]] = []
        for stream, count in raw.items():
            try:
                pattern = parse_stream_pattern(stream)
            except ValueError:
                counts[stream] = counts.get(stream, 0) + count
                continue
            pattern_entries.append((pattern, count))
        for pattern, count in pattern_entries:
            for meta in metas:
                if meta.namespace is not None and pattern.matches_namespace(meta.namespace):
                    counts[meta.name] = counts.get(meta.name, 0) + count
        return counts

    def get_subscription_cursors(self, sub_id: str) -> dict[str, str]:
        """Return one pattern subscription's per-stream cursor map."""
        return self._require_subscriptions().get_subscription_cursors(sub_id)

    def advance_subscription_cursors(self, sub_id: str, cursors: dict[str, str]) -> dict[str, str]:
        """Atomically advance per-stream cursors of a pattern subscription."""
        return self._require_subscriptions().advance_subscription_cursors(sub_id, cursors)

    def delete_subscription_cursors_for_stream(self, stream: str) -> int:
        """Delete per-stream cursor entries for a deleted concrete stream."""
        return self._require_subscriptions().delete_subscription_cursors_for_stream(stream)

    # ── Presence (optional — Presenceable backends only) ─────

    def _require_presence(self) -> Presenceable:
        if not isinstance(self._backend, Presenceable):
            raise NotImplementedError(
                f"{type(self._backend).__name__} does not implement Presenceable"
            )
        return self._backend

    def heartbeat(
        self, user_id: str, metadata: dict | None = None, *, session_id: str = ""
    ) -> None:
        """Record a heartbeat for *user_id*.

        *session_id* selects a session row; the empty string is the
        user-level row used by clients that send no session.

        Raises:
            NotImplementedError: If backend is not Presenceable.
        """
        pr = self._require_presence()
        pr.heartbeat(user_id, metadata, session_id=session_id)

    def touch_presence(self, user_id: str, *, session_id: str = "") -> None:
        """Record activity: refresh ``last_seen`` without touching the metadata.

        Unlike :meth:`heartbeat`, whose ``None`` clears the metadata, this keeps
        what a client announced, so ordinary requests do not wipe it. Every
        Presenceable backend implements it.

        Raises:
            NotImplementedError: If backend is not Presenceable.
        """
        self._require_presence().touch_presence(user_id, session_id=session_id)

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        """Return all known agents with computed online/offline status.

        One entry per stored (user, session) row.

        Raises:
            NotImplementedError: If backend is not Presenceable.
        """
        pr = self._require_presence()
        return pr.users(timeout_seconds)

    def user_status(
        self, user_id: str, timeout_seconds: int = 120, *, session_id: str | None = None
    ) -> UserPresence | None:
        """Return presence for a single agent, or ``None`` if unknown.

        With *session_id*, only that session row matches.  Without it, the
        user-level row is preferred and the newest session row is the
        fallback.

        Raises:
            NotImplementedError: If backend is not Presenceable.
        """
        pr = self._require_presence()
        return pr.user_status(user_id, timeout_seconds, session_id=session_id)

    def delete_presence(self, user_id: str) -> int:
        """Delete all presence rows of *user_id*, including its sessions.

        Raises:
            NotImplementedError: If backend is not Presenceable.
        """
        return self._require_presence().delete_presence(user_id)

    def stats(self) -> dict:
        """Return aggregate statistics for admin dashboard.

        Delegates to the backend's stats() template method.

        Returns:
            Dict with total_messages, total_channels, total_senders,
            channel_breakdown, and msg_type_distribution.
        """
        return self._backend.stats()

    def search(
        self,
        after: str | None = None,
        limit: int = 100,
        channel: str | None = None,
        sender: str | None = None,
        msg_type: str | None = None,
    ) -> list[Message]:
        """Query messages across all channels with optional filters.

        Delegates to the backend's search() template method.

        Args:
            after: Cursor for pagination (message ID).
            limit: Maximum number of messages to return.
            channel: Filter by channel name.
            sender: Filter by sender.
            msg_type: Filter by message type.

        Returns:
            Messages in chronological order (oldest first).
        """
        return self._backend.search(
            after=after, limit=limit, channel=channel, sender=sender, msg_type=msg_type
        )

    def info(self) -> dict:
        """Return backend type and basic info.

        Delegates to the backend's info() template method.

        Returns:
            Dict with at least a 'type' key.
        """
        return self._backend.info()

    # ── Compaction (optional — Compactable backends only) ──────

    def _require_compactable(self) -> Compactable:
        if not isinstance(self._backend, Compactable):
            raise NotImplementedError(
                f"{type(self._backend).__name__} does not implement Compactable"
            )
        return self._backend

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

        Raises:
            NotImplementedError: If backend is not Compactable.
        """
        cp = self._require_compactable()
        return cp.compact(
            channel,
            max_messages=max_messages,
            keep_latest_per_sender=keep_latest_per_sender,
        )

    def close(self) -> None:
        """Release backend watches and resources held by the backend."""
        with self._watch_lock:
            watched = list(self._watches)
        for channel in watched:
            self._stop_watch(channel)
        self._backend.close()

    def __enter__(self) -> Bus:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"Bus(backend={self._backend!r})"


class SQLiteBus(Bus):
    """Convenience subclass: SQLite-backed bus.

    Shorthand for ``Bus(backend=SQLiteBackend(db_path))``.

    Args:
        db_path: Path to SQLite database file. Use ":memory:" for
            ephemeral in-memory bus (testing).

    Example:
        >>> bus = SQLiteBus("workspace/.mansio.db")
        >>> msg_id = bus.publish("sync", "agent-a", "context_sync", '{"commits": ["abc"]}')
        >>> messages = bus.query("sync")
    """

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        force_init: bool = False,
    ) -> None:
        super().__init__(backend=SQLiteBackend(db_path, force_init=force_init))

    def __repr__(self) -> str:
        return f"SQLiteBus({self._backend!r})"
