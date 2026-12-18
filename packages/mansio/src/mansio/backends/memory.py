"""In-memory message backend for mansio bus."""

from __future__ import annotations

import dataclasses
import json
import threading
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Literal

from mansio_core.types import (
    STREAM_TYPES,
    SUBSCRIPTION_MODES,
    ACLEntry,
    ACLGroup,
    ChannelMeta,
    ClaimResult,
    Message,
    Namespace,
    Subscription,
    UserPresence,
    metadata_matches,
    namespace_stream_name,
    permission_allows,
)

from mansio.authz import access_allowed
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
    claim_selector_matches,
    retention_kept_indices,
    validate_retention_limits,
)

_CHANNEL_TYPE_PREFIXES: list[tuple[str, str]] = [
    ("dm:", "dm"),
    ("notebook:", "notebook"),
    ("memory:", "memory"),
    ("broadcast:", "broadcast"),
    ("_system:", "system"),
]


def _infer_channel_type(name: str) -> str:
    """Infer channel type from its name prefix."""
    for prefix, ctype in _CHANNEL_TYPE_PREFIXES:
        if name.startswith(prefix):
            return ctype
    return "user"


def _validate_stream_type(value: str) -> str:
    """Return *value* when it is a supported delivery type."""
    if value not in STREAM_TYPES:
        allowed = ", ".join(STREAM_TYPES)
        raise ValueError(f"channel type must be one of: {allowed}")
    return value


def _filter_key(filter: dict | None) -> str:
    """Canonical identity of a subscription filter."""
    if not filter:
        return ""
    return json.dumps(filter, sort_keys=True, separators=(",", ":"))


def _normalized_filter(filter: dict | None) -> dict | None:
    """Return a detached, canonical filter mapping."""
    key = _filter_key(filter)
    return json.loads(key) if key else None


class MemoryBackend(
    Backend,
    Presenceable,
    SubscriptionStore,
    Retentionable,
    Compactable,
    Deletable,
    ChannelStore,
    NamespaceStore,
    GroupStore,
):
    """In-memory message backend for testing.

    Messages are stored in plain Python lists, protected by a lock for
    thread safety. Not suitable for cross-process communication.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._messages: dict[str, list[Message]] = defaultdict(list)
        self._messages_by_id: dict[str, Message] = {}
        self._queue_status_map: dict[str, dict] = {}
        # (user_id, session_id) → {last_seen, metadata}; "" is user-level.
        self._presence: dict[tuple[str, str], dict] = {}
        self._subscriptions: dict[str, Subscription] = {}
        self._subscription_cursors: dict[str, dict[str, str]] = {}
        self._channels: dict[str, ChannelMeta] = {}
        self._acl: dict[str, dict[str, ACLEntry]] = defaultdict(dict)  # channel → {agent → entry}
        self._namespaces: dict[str, Namespace] = {}
        # namespace → {user → ACL entry}
        self._namespace_acl: dict[str, dict[str, ACLEntry]] = defaultdict(dict)
        self._groups: dict[str, ACLGroup] = {}
        self._group_members: dict[str, set[str]] = defaultdict(set)  # group → {user}

    def store(self, message: Message) -> None:
        """Store a regular message in memory.

        Args:
            message: Message to store.
        """
        with self._lock:
            self._messages[message.channel].append(message)
            self._messages_by_id[message.id] = message

    def store_queue(self, message: Message) -> None:
        """Store a message and mark it as claimable.

        Args:
            message: Message to store as a queue item.
        """
        with self._lock:
            self._messages[message.channel].append(message)
            self._messages_by_id[message.id] = message
            self._queue_status_map[message.id] = {
                "status": "unclaimed",
                "claimed_by": None,
                "claimed_at": None,
                "acked_at": None,
            }

    def get_message(self, message_id: str) -> Message | None:
        """Retrieve a single message by ID."""
        with self._lock:
            return self._messages_by_id.get(message_id)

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
            order: ``"oldest"`` returns the first *limit* messages;
                ``"newest"`` returns the last *limit* messages.  Both
                return results in chronological (ascending ID) order.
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
        with self._lock:
            msgs = list(self._messages.get(channel, []))
        if after:
            msgs = [m for m in msgs if m.id > after]
        if msg_type is not None:
            msgs = [m for m in msgs if m.msg_type == msg_type]
        if thread_id is not None:
            msgs = [m for m in msgs if m.thread_id == thread_id]
        if intent is not None:
            msgs = [m for m in msgs if m.intent == intent]
        tag_filters = {
            "kind": kind,
            "project": project,
            "task": task,
            "assignee": assignee,
            "reviewer": reviewer,
            "schema_version": schema_version,
        }
        if any(value is not None for value in tag_filters.values()):
            msgs = [
                m
                for m in msgs
                if metadata_matches(
                    m.metadata,
                    kind=kind,
                    project=project,
                    task=task,
                    assignee=assignee,
                    reviewer=reviewer,
                    schema_version=schema_version,
                )
            ]
        if order == "newest":
            if offset:
                msgs = msgs[: len(msgs) - offset] if offset < len(msgs) else []
            return msgs[-limit:]
        return msgs[offset : offset + limit]

    def list_channels_detail(self) -> list[dict]:
        """List all channels with metadata.

        Returns:
            List of dicts with keys: name, message_count, last_activity,
            sender_count, type.
        """
        with self._lock:
            result: list[dict] = []
            for ch in sorted(self._messages):
                msgs = self._messages[ch]
                if not msgs:
                    continue
                senders: set[str] = set()
                last_activity = ""
                for m in msgs:
                    senders.add(m.sender)
                    if m.timestamp > last_activity:
                        last_activity = m.timestamp
                result.append(
                    {
                        "name": ch,
                        "message_count": len(msgs),
                        "last_activity": last_activity,
                        "sender_count": len(senders),
                        "type": _infer_channel_type(ch),
                    }
                )
            return result

    def list_channels(self) -> list[str]:
        """List all channels that have at least one message.

        Returns:
            Sorted list of channel names.
        """
        with self._lock:
            return sorted(ch for ch, msgs in self._messages.items() if msgs)

    def message_count(self, channel: str | None = None) -> int:
        """Count messages, optionally filtered by channel.

        Args:
            channel: If provided, count only messages in this channel.

        Returns:
            Number of messages.
        """
        with self._lock:
            if channel:
                return len(self._messages.get(channel, []))
            return sum(len(msgs) for msgs in self._messages.values())

    def search(
        self,
        after: str | None = None,
        limit: int = 100,
        channel: str | None = None,
        sender: str | None = None,
        msg_type: str | None = None,
    ) -> list[Message]:
        """Query messages across all channels with optional filters.

        Args:
            after: Cursor for pagination (message ID).
            limit: Maximum number of messages to return.
            channel: Filter by channel name.
            sender: Filter by sender.
            msg_type: Filter by message type.

        Returns:
            Messages in chronological order (oldest first).
        """
        with self._lock:
            if channel:
                msgs = list(self._messages.get(channel, []))
            else:
                msgs = [m for ch_msgs in self._messages.values() for m in ch_msgs]
                msgs.sort(key=lambda m: m.id)

        msgs = self._apply_filters(msgs, after=after, sender=sender, msg_type=msg_type)
        return msgs[:limit]

    @staticmethod
    def _apply_filters(
        msgs: list[Message],
        after: str | None = None,
        sender: str | None = None,
        msg_type: str | None = None,
    ) -> list[Message]:
        """Apply optional filters to a message list."""
        if after:
            msgs = [m for m in msgs if m.id > after]
        if sender:
            msgs = [m for m in msgs if m.sender == sender]
        if msg_type is not None:
            msgs = [m for m in msgs if m.msg_type == msg_type]
        return msgs

    def stats(self) -> dict:
        """Return aggregate statistics for admin dashboard.

        Returns:
            Dict with total_messages, total_channels, total_senders,
            channel_breakdown, and msg_type_distribution.
        """
        with self._lock:
            all_msgs = [m for ch_msgs in self._messages.values() for m in ch_msgs]
            # Count only channels that still hold messages, matching
            # list_channels() and SQLite's COUNT(DISTINCT channel).
            n_channels = sum(1 for msgs in self._messages.values() if msgs)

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
            "total_channels": n_channels,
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

    def recent_timestamps(self, seconds: int = 60) -> list[str]:
        """Return timestamps of messages from the last N seconds.

        Args:
            seconds: Time window in seconds.

        Returns:
            List of ISO 8601 timestamp strings, sorted ascending.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
        result = []
        with self._lock:
            for msgs in self._messages.values():
                for m in msgs:
                    if m.timestamp > cutoff:
                        result.append(m.timestamp)
        result.sort()
        return result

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
        now = datetime.now(timezone.utc)
        claimed_at = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self._lock:
            for msg in self._messages.get(channel, []):
                qs = self._queue_status_map.get(msg.id)
                if not qs:
                    continue
                if not claim_selector_matches(
                    msg, message_id=message_id, assignee=assignee, owner=owner
                ):
                    continue
                claimable = qs["status"] == "unclaimed" or (
                    qs["status"] == "claimed" and qs.get("lease_until", "") < claimed_at
                )
                if claimable:
                    qs["status"] = "claimed"
                    qs["claimed_by"] = claimed_by
                    qs["claimed_at"] = claimed_at
                    qs["lease_until"] = lease_until
                    return ClaimResult(
                        message=msg,
                        status="claimed",
                        claimed_by=claimed_by,
                        claimed_at=claimed_at,
                        lease_until=lease_until,
                    )
        return None

    def queue_ack(self, message_id: str, claimed_by: str) -> ClaimResult | None:
        with self._lock:
            qs = self._queue_status_map.get(message_id)
            if not qs or qs["status"] != "claimed" or qs["claimed_by"] != claimed_by:
                return None
            qs["status"] = "completed"
            qs["acked_at"] = datetime.now(timezone.utc).isoformat()
            msg = self._messages_by_id.get(message_id)
            if msg is None:
                return None
            return ClaimResult(
                message=msg,
                status="completed",
                claimed_by=qs["claimed_by"],
                claimed_at=qs["claimed_at"],
                acked_at=qs["acked_at"],
            )

    def queue_status(self, message_id: str) -> dict | None:
        with self._lock:
            qs = self._queue_status_map.get(message_id)
            return dict(qs) if qs else None

    def release_claims(self, claimed_by: str) -> int:
        """Reset every claim held by *claimed_by* to unclaimed."""
        with self._lock:
            released = 0
            for state in self._queue_status_map.values():
                if state.get("status") == "claimed" and state.get("claimed_by") == claimed_by:
                    state.update(
                        status="unclaimed", claimed_by=None, claimed_at=None, lease_until=None
                    )
                    released += 1
            return released

    def queue_stats(self, channel: str | None = None) -> dict:
        result = {"unclaimed": 0, "claimed": 0, "completed": 0}
        with self._lock:
            if channel:
                ids = {m.id for m in self._messages.get(channel, [])}
                for mid, qs in self._queue_status_map.items():
                    if mid in ids and qs["status"] in result:
                        result[qs["status"]] += 1
            else:
                for qs in self._queue_status_map.values():
                    if qs["status"] in result:
                        result[qs["status"]] += 1
        return result

    def queue_retire(self, max_age_seconds: int = 86400, max_per_channel: int = 1000) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat()
        with self._lock:
            to_remove = self._collect_retire_ids(cutoff, max_per_channel)
            return self._remove_messages(to_remove)

    def _collect_retire_ids(self, cutoff: str, max_per_channel: int) -> set[str]:
        to_remove: set[str] = set()
        for mid, qs in self._queue_status_map.items():
            if qs["status"] == "completed" and qs["claimed_at"] and qs["claimed_at"] < cutoff:
                to_remove.add(mid)
        per_channel: dict[str, list[str]] = defaultdict(list)
        for ch, msgs in self._messages.items():
            for msg in msgs:
                qs = self._queue_status_map.get(msg.id)
                if qs and qs["status"] == "completed" and msg.id not in to_remove:
                    per_channel[ch].append(msg.id)
        for _ch, ids in per_channel.items():
            if len(ids) > max_per_channel:
                to_remove.update(ids[: len(ids) - max_per_channel])
        return to_remove

    def _remove_messages(self, to_remove: set[str]) -> int:
        deleted = 0
        for ch in list(self._messages):
            before = len(self._messages[ch])
            kept = [m for m in self._messages[ch] if m.id not in to_remove]
            deleted += before - len(kept)
            if kept:
                self._messages[ch] = kept
            else:
                # Drop the key so an emptied channel disappears from
                # stats()/info(), matching list_channels() and SQLite.
                del self._messages[ch]
        for mid in to_remove:
            self._forget_message(mid)
        return deleted

    @staticmethod
    def _dedup_per_sender(msgs: list[Message]) -> list[Message]:
        """Keep only the latest message per sender."""
        seen: set[str] = set()
        kept: list[Message] = []
        for m in reversed(msgs):
            if m.sender not in seen:
                seen.add(m.sender)
                kept.append(m)
        kept.reverse()
        return kept

    def _forget_message(self, message_id: str) -> None:
        """Drop lookup and queue bookkeeping for a message removed from storage."""
        self._messages_by_id.pop(message_id, None)
        self._queue_status_map.pop(message_id, None)

    def _trim_to_limit(self, msgs: list[Message], max_messages: int) -> list[Message]:
        """Trim *msgs* to *max_messages*, forgetting the dropped messages."""
        if len(msgs) <= max_messages:
            return msgs
        for m in msgs[:-max_messages]:
            self._forget_message(m.id)
        return msgs[-max_messages:]

    def _cleanup_deduped_index(self, channel: str, kept_msgs: list[Message]) -> None:
        """Forget messages no longer present in *kept_msgs*."""
        kept_ids = {m.id for m in kept_msgs}
        for m in self._messages.get(channel, []):
            if m.id not in kept_ids:
                self._forget_message(m.id)

    def delete_subscriptions_for_stream(self, stream: str) -> int:
        """Delete concrete subscriptions and pattern cursors on *stream*."""
        with self._lock:
            for cursor_map in self._subscription_cursors.values():
                cursor_map.pop(stream, None)
            keys = [sub_id for sub_id, sub in self._subscriptions.items() if sub.stream == stream]
            for sub_id in keys:
                del self._subscriptions[sub_id]
                self._subscription_cursors.pop(sub_id, None)
            return len(keys)

    def has_unacked_claims(self, channel: str) -> bool:
        """Whether *channel* has a claimed queue message not yet acked."""
        with self._lock:
            for message in self._messages.get(channel, []):
                qs = self._queue_status_map.get(message.id)
                if qs is not None and qs.get("status") == "claimed" and qs.get("acked_at") is None:
                    return True
            return False

    def _protected_claim_ids(self, messages: Sequence[Message]) -> set[str]:
        return {
            message.id
            for message in messages
            if (qs := self._queue_status_map.get(message.id)) is not None
            and qs.get("status") == "claimed"
            and qs.get("acked_at") is None
        }

    def apply_retention(
        self,
        channel: str,
        *,
        max_messages: int | None = None,
        max_bytes: int | None = None,
        keep_latest_per_sender: bool = False,
    ) -> int:
        """Enforce message-count, byte-size and compaction retention on *channel*."""
        with self._lock:
            msgs = self._messages.get(channel)
            if not msgs:
                validate_retention_limits(max_messages, max_bytes)
                return 0
            protected = self._protected_claim_ids(msgs)
            kept_indices = retention_kept_indices(
                msgs,
                protected,
                max_messages=max_messages,
                max_bytes=max_bytes,
                keep_latest_per_sender=keep_latest_per_sender,
            )
            kept_set = set(kept_indices)
            dropped = [message for idx, message in enumerate(msgs) if idx not in kept_set]
            if not dropped:
                return 0
            self._messages[channel] = [msgs[idx] for idx in kept_indices]
            for message in dropped:
                self._forget_message(message.id)
            return len(dropped)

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
        if max_messages is not None and max_messages < 1:
            raise ValueError("max_messages must be at least 1")
        with self._lock:
            msgs = self._messages.get(channel)
            if not msgs:
                return 0

            original_count = len(msgs)

            if keep_latest_per_sender:
                msgs = self._dedup_per_sender(msgs)

            if max_messages is not None:
                msgs = self._trim_to_limit(msgs, max_messages)

            if keep_latest_per_sender:
                self._cleanup_deduped_index(channel, msgs)

            self._messages[channel] = msgs
            return original_count - len(msgs)

    # ── Deletion ─────────────────────────────────────────────

    def delete_channel(self, channel: str) -> int:
        """Delete a channel and all its messages.

        Args:
            channel: Channel name to delete.

        Returns:
            Number of messages deleted.
        """
        with self._lock:
            msgs = self._messages.pop(channel, [])
            for m in msgs:
                self._forget_message(m.id)
            return len(msgs)

    def delete_message(self, message_id: str) -> bool:
        """Delete a single message by ID.

        Args:
            message_id: ID of the message to delete.

        Returns:
            True if the message was found and deleted, False otherwise.
        """
        with self._lock:
            msg = self._messages_by_id.pop(message_id, None)
            if msg is None:
                return False
            ch_msgs = self._messages.get(msg.channel)
            if ch_msgs is not None:
                self._messages[msg.channel] = [m for m in ch_msgs if m.id != message_id]
                if not self._messages[msg.channel]:
                    del self._messages[msg.channel]
            self._queue_status_map.pop(message_id, None)
            return True

    def info(self) -> dict:
        """Return backend type and usage info."""
        import sys

        with self._lock:
            total_msgs = sum(len(msgs) for msgs in self._messages.values())
            n_channels = sum(1 for msgs in self._messages.values() if msgs)
            size_bytes = sys.getsizeof(self._messages)
            for msgs in self._messages.values():
                size_bytes += sys.getsizeof(msgs)
                for m in msgs:
                    size_bytes += sys.getsizeof(m)

        return {
            "type": "memory",
            "total_messages": total_msgs,
            "total_channels": n_channels,
            "estimated_size_bytes": size_bytes,
            "estimated_size_mb": round(size_bytes / (1024 * 1024), 2),
        }

    # ── Subscriptions ─────────────────────────────────────────

    def create_or_get_subscription(
        self,
        user_id: str,
        session_id: str,
        stream: str,
        mode: str,
        filter: dict | None,
    ) -> Subscription:
        if mode not in SUBSCRIPTION_MODES:
            allowed = ", ".join(SUBSCRIPTION_MODES)
            raise ValueError(f"subscription mode must be one of: {allowed}")
        key = _filter_key(filter)
        with self._lock:
            for sub in self._subscriptions.values():
                if (
                    sub.user_id == user_id
                    and sub.session_id == session_id
                    and sub.stream == stream
                    and sub.mode == mode
                    and _filter_key(sub.filter) == key
                ):
                    return sub
            now = datetime.now(timezone.utc).isoformat()
            sub = Subscription(
                id=str(uuid.uuid4()),
                user_id=user_id,
                session_id=session_id,
                stream=stream,
                mode=mode,
                filter=_normalized_filter(filter),
                cursor="",
                created_at=now,
                updated_at=now,
            )
            self._subscriptions[sub.id] = sub
            return sub

    def get_subscription(self, sub_id: str, user_id: str) -> Subscription | None:
        with self._lock:
            sub = self._subscriptions.get(sub_id)
            return sub if sub is not None and sub.user_id == user_id else None

    def find_subscription(self, sub_id: str) -> Subscription | None:
        with self._lock:
            return self._subscriptions.get(sub_id)

    def list_subscriptions(self, user_id: str, session_id: str | None = None) -> list[Subscription]:
        with self._lock:
            return sorted(
                (
                    sub
                    for sub in self._subscriptions.values()
                    if sub.user_id == user_id
                    and (session_id is None or sub.session_id == session_id)
                ),
                key=lambda sub: (sub.created_at, sub.id),
            )

    def advance_subscription(self, sub_id: str, user_id: str, cursor: str) -> Subscription | None:
        with self._lock:
            sub = self._subscriptions.get(sub_id)
            if sub is None or sub.user_id != user_id:
                return None
            if cursor > sub.cursor:
                sub = dataclasses.replace(
                    sub,
                    cursor=cursor,
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
                self._subscriptions[sub_id] = sub
            return sub

    def delete_subscription(self, sub_id: str, user_id: str) -> bool:
        with self._lock:
            sub = self._subscriptions.get(sub_id)
            if sub is None or sub.user_id != user_id:
                return False
            del self._subscriptions[sub_id]
            self._subscription_cursors.pop(sub_id, None)
            return True

    def delete_subscriptions(self, user_id: str, session_id: str | None = None) -> int:
        with self._lock:
            keys = [
                key
                for key, sub in self._subscriptions.items()
                if sub.user_id == user_id and (session_id is None or sub.session_id == session_id)
            ]
            for key in keys:
                del self._subscriptions[key]
                self._subscription_cursors.pop(key, None)
            return len(keys)

    def subscription_sessions(self, user_id: str) -> list[str]:
        with self._lock:
            return sorted(
                {
                    sub.session_id
                    for sub in self._subscriptions.values()
                    if sub.user_id == user_id and sub.session_id
                }
            )

    def subscription_counts_by_stream(self) -> dict[str, int]:
        with self._lock:
            counts: dict[str, int] = {}
            for sub in self._subscriptions.values():
                counts[sub.stream] = counts.get(sub.stream, 0) + 1
            return counts

    def get_subscription_cursors(self, subscription_id: str) -> dict[str, str]:
        with self._lock:
            return dict(self._subscription_cursors.get(subscription_id, {}))

    def advance_subscription_cursors(
        self, subscription_id: str, cursors: Mapping[str, str]
    ) -> dict[str, str]:
        with self._lock:
            if subscription_id not in self._subscriptions:
                return {}
            current = self._subscription_cursors.setdefault(subscription_id, {})
            for stream, cursor in cursors.items():
                if not isinstance(stream, str) or not isinstance(cursor, str) or not cursor:
                    continue
                if cursor > current.get(stream, ""):
                    current[stream] = cursor
            return dict(current)

    def delete_subscription_cursors_for_stream(self, stream: str) -> int:
        with self._lock:
            removed = 0
            for cursor_map in self._subscription_cursors.values():
                if cursor_map.pop(stream, None) is not None:
                    removed += 1
            return removed

    # ── Presence ──────────────────────────────────────────────

    def heartbeat(
        self, user_id: str, metadata: dict | None = None, *, session_id: str = ""
    ) -> None:
        """Record a heartbeat for *user_id* (one row per session)."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._presence[(user_id, session_id)] = {
                "last_seen": now,
                "metadata": metadata,
            }

    def touch_presence(self, user_id: str, *, session_id: str = "") -> None:
        """Refresh ``last_seen`` and keep the stored metadata (``None`` for a new row)."""
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            row = self._presence.get((user_id, session_id))
            self._presence[(user_id, session_id)] = {
                "last_seen": now,
                "metadata": row["metadata"] if row is not None else None,
            }

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        """Return all known agents with computed online/offline status."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)).isoformat()
        result: list[UserPresence] = []
        with self._lock:
            for (user_id, session_id), rec in self._presence.items():
                status = "online" if rec["last_seen"] >= cutoff else "offline"
                result.append(
                    UserPresence(
                        user_id=user_id,
                        status=status,
                        last_seen=rec["last_seen"],
                        metadata=rec["metadata"],
                        session_id=session_id,
                    )
                )
        result.sort(key=lambda a: (a.user_id, a.session_id))
        return result

    def user_status(
        self, user_id: str, timeout_seconds: int = 120, *, session_id: str | None = None
    ) -> UserPresence | None:
        """Return presence for a single agent, or ``None`` if unknown.

        With no *session_id*, a user-level row wins and the newest session
        row is the fallback.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)).isoformat()
        with self._lock:
            if session_id is not None:
                rec = self._presence.get((user_id, session_id))
                row_session = session_id
            else:
                rec = self._presence.get((user_id, ""))
                row_session = ""
                if rec is None:
                    candidates = [
                        (key_session, row)
                        for (row_user, key_session), row in self._presence.items()
                        if row_user == user_id
                    ]
                    if candidates:
                        row_session, rec = max(candidates, key=lambda item: item[1]["last_seen"])
            if rec is None:
                return None
            status = "online" if rec["last_seen"] >= cutoff else "offline"
            return UserPresence(
                user_id=user_id,
                status=status,
                last_seen=rec["last_seen"],
                metadata=rec["metadata"],
                session_id=row_session,
            )

    def delete_presence(self, user_id: str) -> int:
        """Delete all presence rows of *user_id*, including sessions."""
        with self._lock:
            keys = [key for key in self._presence if key[0] == user_id]
            for key in keys:
                self._presence.pop(key)
            return len(keys)

    # ── Channel metadata & ACL ─────────────────────────────────

    def create_channel(self, meta: ChannelMeta, acl: list[ACLEntry] | None = None) -> None:
        _validate_stream_type(meta.type)
        with self._lock:
            if meta.name in self._channels:
                raise ValueError(f"Channel '{meta.name}' already exists")
            self._channels[meta.name] = meta
            if acl:
                for entry in acl:
                    self._acl[meta.name][entry.user_id] = entry

    def get_channel(self, name: str) -> ChannelMeta | None:
        with self._lock:
            return self._channels.get(name)

    def list_channels_meta(self, namespace: str | None = None) -> list[ChannelMeta]:
        with self._lock:
            metas = self._channels.values()
            if namespace is not None:
                metas = [meta for meta in metas if meta.namespace == namespace]
            return sorted(metas, key=lambda c: c.name)

    def update_channel(
        self,
        name: str,
        *,
        visibility: str | None = None,
        owner: str | None = None,
        stream_type: str | None = None,
    ) -> bool:
        if stream_type is not None:
            _validate_stream_type(stream_type)
        with self._lock:
            meta = self._channels.get(name)
            if meta is None:
                return False

            self._channels[name] = dataclasses.replace(
                meta,
                visibility=visibility if visibility is not None else meta.visibility,
                owner=owner if owner is not None else meta.owner,
                type=stream_type if stream_type is not None else meta.type,
            )
            return True

    def delete_channel_meta(self, name: str) -> bool:
        with self._lock:
            removed = self._channels.pop(name, None)
            self._acl.pop(name, None)
            for cursor_map in self._subscription_cursors.values():
                cursor_map.pop(name, None)
            return removed is not None

    def set_acl(self, channel: str, entries: list[ACLEntry]) -> None:
        with self._lock:
            self._acl[channel] = {e.user_id: e for e in entries}

    def get_acl(self, channel: str) -> list[ACLEntry]:
        with self._lock:
            return sorted(self._acl.get(channel, {}).values(), key=lambda e: e.user_id)

    def add_acl_entry(self, entry: ACLEntry) -> None:
        with self._lock:
            self._acl[entry.channel][entry.user_id] = entry

    def remove_acl_entry(self, channel: str, user_id: str) -> bool:
        with self._lock:
            entries = self._acl.get(channel, {})
            return entries.pop(user_id, None) is not None

    # ── Namespaces ────────────────────────────────────────────

    def create_namespace(self, namespace: Namespace) -> None:
        if namespace.template not in ("project", "tenant", "self"):
            raise ValueError(f"Unknown namespace template '{namespace.template}'")
        if namespace.template == "self" and not namespace.owner:
            raise ValueError("A self namespace requires an owner")
        owner = namespace.owner or namespace.account_id or "_system"
        provisioned = []
        for stream, stream_type in namespace.default_streams:
            _validate_stream_type(stream_type)
            channel = namespace_stream_name(namespace.name, stream)
            provisioned.append(
                (
                    channel,
                    ChannelMeta(
                        name=channel,
                        owner=owner,
                        visibility="private",
                        created_at=namespace.created_at,
                        type=stream_type,
                        namespace=namespace.name,
                        retention=namespace.retention,
                    ),
                )
            )
        with self._lock:
            if namespace.name in self._namespaces:
                raise ValueError(f"Namespace '{namespace.name}' already exists")
            for channel, _meta in provisioned:
                if channel in self._channels:
                    raise ValueError(f"Channel '{channel}' already exists")
            self._namespaces[namespace.name] = namespace
            for channel, meta in provisioned:
                self._channels[channel] = meta
                if namespace.template == "self":
                    self._acl[channel][owner] = ACLEntry(
                        channel=channel,
                        user_id=owner,
                        permission="owner",
                        granted_at=namespace.created_at,
                        granted_by=owner,
                    )

    def get_namespace(self, name: str) -> Namespace | None:
        with self._lock:
            return self._namespaces.get(name)

    def list_namespaces(self) -> list[Namespace]:
        with self._lock:
            return sorted(self._namespaces.values(), key=lambda ns: ns.name)

    def delete_namespace(self, name: str) -> bool:
        with self._lock:
            if name not in self._namespaces:
                return False
            channels = [ch for ch, meta in self._channels.items() if meta.namespace == name]
            for channel in channels:
                self._channels.pop(channel, None)
                self._acl.pop(channel, None)
                for cursor_map in self._subscription_cursors.values():
                    cursor_map.pop(channel, None)
                for subscription_id in [
                    sub_id for sub_id, sub in self._subscriptions.items() if sub.stream == channel
                ]:
                    self._subscriptions.pop(subscription_id, None)
                    self._subscription_cursors.pop(subscription_id, None)
                for message in self._messages.pop(channel, []):
                    self._messages_by_id.pop(message.id, None)
                    self._queue_status_map.pop(message.id, None)
            del self._namespaces[name]
            self._namespace_acl.pop(name, None)
            return True

    def get_namespace_acl(self, namespace: str) -> list[ACLEntry]:
        with self._lock:
            return sorted(self._namespace_acl.get(namespace, {}).values(), key=lambda e: e.user_id)

    def add_namespace_acl_entry(self, entry: ACLEntry) -> None:
        with self._lock:
            self._namespace_acl[entry.channel][entry.user_id] = entry

    def remove_namespace_acl_entry(self, namespace: str, user_id: str) -> bool:
        with self._lock:
            entries = self._namespace_acl.get(namespace, {})
            return entries.pop(user_id, None) is not None

    def check_namespace_access(self, namespace: str, user_id: str, required: str = "read") -> bool:
        with self._lock:
            ns = self._namespaces.get(namespace)
            if ns is None:
                return False
            if ns.owner == user_id:
                return True
            entry = self._namespace_acl.get(namespace, {}).get(user_id)
        return entry is not None and permission_allows(entry.permission, required)

    def check_access(self, channel: str, user_id: str, required: str = "read") -> bool:
        with self._lock:
            meta = self._channels.get(channel)
            return self._decide(meta, self._effective(channel, user_id), user_id, required)

    def check_access_many(
        self, channels: Sequence[str], user_id: str, required: str = "read"
    ) -> dict[str, bool]:
        with self._lock:
            result: dict[str, bool] = {}
            for name in dict.fromkeys(channels):
                meta = self._channels.get(name)
                result[name] = self._decide(meta, self._effective(name, user_id), user_id, required)
            return result

    @staticmethod
    def _decide(
        meta: ChannelMeta | None, permissions: list[str], user_id: str, required: str
    ) -> bool:
        """Allow when ``access_allowed`` allows for any applicable permission."""
        if meta is not None and meta.type == "record":
            # A record stream's reader set is owner-only; ACL cannot widen it.
            return meta.owner == user_id
        owner = meta.owner if meta is not None else None
        visibility = meta.visibility if meta is not None else None
        if not permissions:
            return access_allowed(owner, visibility, None, user_id, required)
        return any(access_allowed(owner, visibility, p, user_id, required) for p in permissions)

    def _effective(self, channel: str, user_id: str) -> list[str]:
        """Stored permissions for *user_id* on *channel*; caller holds the lock."""
        entries = self._acl.get(channel, {})
        grantees = [user_id]
        grantees += [
            f"group:{group_id}"
            for group_id, members in self._group_members.items()
            if user_id in members
        ]
        return [entries[g].permission for g in grantees if g in entries]

    # ── Groups ────────────────────────────────────────────────

    def create_group(self, group: ACLGroup) -> None:
        with self._lock:
            if group.group_id in self._groups:
                raise ValueError(f"group '{group.group_id}' already exists")
            self._groups[group.group_id] = group

    def get_group(self, group_id: str) -> ACLGroup | None:
        with self._lock:
            return self._groups.get(group_id)

    def list_groups(self, account_id: str | None = None) -> list[ACLGroup]:
        with self._lock:
            return sorted(
                (g for g in self._groups.values() if account_id in (None, g.account_id)),
                key=lambda g: g.group_id,
            )

    def delete_group(self, group_id: str) -> bool:
        with self._lock:
            grantee = f"group:{group_id}"
            for entries in self._acl.values():
                entries.pop(grantee, None)
            self._group_members.pop(group_id, None)
            return self._groups.pop(group_id, None) is not None

    def count_group_acl_entries(self, group_id: str) -> int:
        with self._lock:
            grantee = f"group:{group_id}"
            return sum(1 for entries in self._acl.values() if grantee in entries)

    def add_group_member(self, group_id: str, user_id: str) -> bool:
        with self._lock:
            if group_id not in self._groups:
                raise ValueError(f"group '{group_id}' not found")
            members = self._group_members[group_id]
            if user_id in members:
                return False
            members.add(user_id)
            return True

    def remove_group_member(self, group_id: str, user_id: str) -> bool:
        with self._lock:
            members = self._group_members.get(group_id, set())
            if user_id not in members:
                return False
            members.discard(user_id)
            return True

    def list_group_members(self, group_id: str) -> list[str]:
        with self._lock:
            return sorted(self._group_members.get(group_id, set()))

    def list_user_groups(self, user_id: str) -> list[str]:
        with self._lock:
            return sorted(g for g, members in self._group_members.items() if user_id in members)

    def remove_user_from_groups(self, user_id: str) -> int:
        with self._lock:
            removed = 0
            for members in self._group_members.values():
                if user_id in members:
                    members.discard(user_id)
                    removed += 1
            return removed

    def get_effective_permissions(self, channel: str, user_id: str) -> list[str]:
        with self._lock:
            return self._effective(channel, user_id)

    def close(self) -> None:
        """Clear all stored messages."""
        with self._lock:
            self._messages.clear()
            self._messages_by_id.clear()
            self._queue_status_map.clear()
            self._presence.clear()
            self._subscriptions.clear()
            self._channels.clear()
            self._acl.clear()

    def __repr__(self) -> str:
        return "MemoryBackend()"
