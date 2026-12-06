"""Subscription-backed poll positions for :class:`MansioClient`.

A subscription owns one stream, mode and filter, plus one scan high-water
mark.  Polling finds or creates the pull subscription for a
``(channel, filter)`` pair and advances only that subscription, so two
filters on one channel keep independent positions.  The server is the
source of truth: restoring a client loads its subscriptions through the
transport and no cursor snapshot or fallback channel is involved.
"""

from __future__ import annotations

import json
import logging
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from mansio_core.types import Message, Subscription

if TYPE_CHECKING:
    from mansio_client._state import ClientState

_log = logging.getLogger(__name__)


def _canonical_filter(filter: dict[str, Any] | None) -> str:
    """Return a stable index key for a subscription filter."""
    if not filter:
        return ""
    return json.dumps(filter, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _matches_filter(message: Message, filter: dict[str, Any] | None) -> bool:
    """Check a message against a tag filter client-side."""
    if not filter:
        return True
    metadata = message.metadata or {}
    return all(metadata.get(key) == value for key, value in filter.items())


def _parse_subscription(data: dict[str, Any]) -> Subscription:
    """Build a :class:`Subscription` from a transport document."""
    return Subscription(
        id=data["id"],
        user_id=data["user_id"],
        session_id=data.get("session_id", ""),
        stream=data["stream"],
        mode=data.get("mode", "pull"),
        filter=data.get("filter"),
        cursor=data.get("cursor", ""),
        created_at=data.get("created_at", ""),
        updated_at=data.get("updated_at", ""),
    )


class SubscriptionMixin:
    """Subscription restore/advance, polling, and unread counting."""

    @staticmethod
    def _tag_filter(
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
    ) -> dict[str, Any] | None:
        """Return the tag filter for a poll, or ``None`` when unfiltered."""
        values = {
            "kind": kind,
            "project": project,
            "task": task,
            "assignee": assignee,
            "reviewer": reviewer,
            "schema_version": schema_version,
        }
        return {key: value for key, value in values.items() if value is not None} or None

    def _restore_subscriptions(self: ClientState) -> None:
        """Load the caller's subscriptions at startup.

        Transport failures propagate: a client that starts with no
        position silently replays every message it has already seen,
        which is worse than failing to start.
        """
        self._subscriptions = {}
        self._subscription_index = {}
        self._persisted = {}
        for data in self._transport.subscriptions_list(self._user_id):
            subscription = _parse_subscription(data)
            self._subscriptions[subscription.id] = subscription
            self._subscription_index[
                (subscription.stream, subscription.mode, _canonical_filter(subscription.filter))
            ] = subscription.id
            self._persisted[subscription.id] = subscription.cursor

    def _find_or_create_pull_subscription(
        self: ClientState, stream: str, filter: dict[str, Any] | None
    ) -> Subscription:
        """Return the pull subscription for ``(stream, filter)``, creating it if absent."""
        key = (stream, "pull", _canonical_filter(filter))
        subscription_id = self._subscription_index.get(key)
        if subscription_id is not None:
            subscription = self._subscriptions.get(subscription_id)
            if subscription is not None:
                return subscription
            self._subscription_index.pop(key, None)
        data = self._transport.subscription_create(
            self._user_id, stream, mode="pull", filter=filter
        )
        subscription = _parse_subscription(data)
        self._subscriptions[subscription.id] = subscription
        self._subscription_index[key] = subscription.id
        self._persisted.setdefault(subscription.id, subscription.cursor)
        return subscription

    def _advance_subscription(self: ClientState, subscription_id: str, cursor: str) -> None:
        """Move one subscription forward and persist the new position."""
        subscription = self._subscriptions.get(subscription_id)
        if subscription is None or not cursor or cursor <= subscription.cursor:
            return
        self._subscriptions[subscription_id] = replace(subscription, cursor=cursor)
        self._persist_subscription_advance(subscription_id)

    def _persist_subscription_advance(self: ClientState, subscription_id: str) -> bool:
        """Send one pending advance; return whether it reached the server."""
        subscription = self._subscriptions.get(subscription_id)
        if subscription is None:
            return True
        if self._persisted.get(subscription_id) == subscription.cursor:
            return True
        try:
            data = self._transport.subscription_advance(subscription_id, subscription.cursor)
        except Exception:
            # Leave _persisted untouched so the unsaved advance is retried
            # by the next poll or by close().
            _log.warning(
                "failed to advance subscription %s for %s",
                subscription_id,
                self._user_id,
                exc_info=True,
            )
            return False
        updated = _parse_subscription(data)
        self._subscriptions[updated.id] = updated
        self._subscription_index[
            (updated.stream, updated.mode, _canonical_filter(updated.filter))
        ] = updated.id
        self._persisted[updated.id] = updated.cursor
        return True

    def _flush_subscription_advances(self: ClientState) -> None:
        """Retry every pending advance, for ``close()``."""
        for subscription_id in list(self._subscriptions):
            self._persist_subscription_advance(subscription_id)

    def channel_poll(
        self: ClientState,
        channel: str,
        *,
        include_own: bool = False,
        kind: str | None = None,
        project: str | None = None,
        task: str | None = None,
        assignee: str | None = None,
        reviewer: str | None = None,
        schema_version: int | None = None,
    ) -> list[Message]:
        """Return messages on *channel* since this subscription's last poll.

        Each ``(channel, tag filter)`` pair has its own pull subscription.
        The scan advances to the last message in the query page, including
        messages that do not match the tag filter and messages sent by this
        user; only matching messages are returned, so a later poll with the
        same filter does not return them again.

        The tag filter is applied on this side, not in the server query.
        That keeps the subscription cursor a true scan high-water mark: a
        page made only of non-matching messages still advances, so a long
        run of them cannot pin the subscription in place.

        Messages this user sent are omitted by default; pass
        ``include_own=True`` to receive them. The new position is written to
        the server before returning, so it survives a client that never gets
        to call :meth:`close`.

        Args:
            channel: Channel (stream) to poll.
            include_own: Include messages this user sent (default False).
            kind: Restrict to messages whose ``metadata.kind`` equals this.
            project: Restrict to messages whose ``metadata.project`` equals
                this.
            task: Restrict to messages whose ``metadata.task`` equals this.
            assignee: Restrict to messages whose ``metadata.assignee``
                equals this.
            reviewer: Restrict to messages whose ``metadata.reviewer``
                equals this.
            schema_version: Restrict to messages whose
                ``metadata.schema_version`` equals this.

        Returns:
            Matching messages in the order the server returned them.
        """
        tag_filter = self._tag_filter(
            kind=kind,
            project=project,
            task=task,
            assignee=assignee,
            reviewer=reviewer,
            schema_version=schema_version,
        )
        subscription = self._find_or_create_pull_subscription(channel, tag_filter)
        msgs = self._transport.query(channel, after=subscription.cursor or None)
        self._remember_messages(msgs)
        if msgs:
            self._advance_subscription(subscription.id, msgs[-1].id)
        visible = [message for message in msgs if _matches_filter(message, tag_filter)]
        if include_own:
            return visible
        return [message for message in visible if message.sender != self._user_id]

    def check_unread(self: ClientState, *, include_own: bool = False) -> dict[str, int]:
        """Return per-channel unread message counts without advancing.

        Stored subscriptions supply the position and tag filter for their
        stream; a channel without a subscription starts from no cursor and
        no filter.  Messages that appear under more than one matching
        subscription are counted once.

        Args:
            include_own: Count messages this user sent (default False,
                matching :meth:`channel_poll`).

        Returns:
            Dict mapping channel name to unread count (only channels
            with at least one unread message are included).
        """
        channels = self.channel_list()
        user_channels = [channel for channel in channels if not channel.startswith("_system:")]
        channel_set = set(user_channels)
        subscriptions: dict[str, list[Subscription]] = {}
        for subscription in self._subscriptions.values():
            if subscription.stream in channel_set:
                subscriptions.setdefault(subscription.stream, []).append(subscription)

        unread: dict[str, int] = {}
        for channel in user_channels:
            subscription_list = subscriptions.get(channel)
            seen: set[str] = set()
            if subscription_list:
                for subscription in subscription_list:
                    subscription_filter = subscription.filter or {}
                    msgs = self._transport.query(
                        channel,
                        after=subscription.cursor or None,
                        msg_type=subscription_filter.get("msg_type"),
                        thread_id=subscription_filter.get("thread_id"),
                        intent=subscription_filter.get("intent"),
                        kind=subscription_filter.get("kind"),
                        project=subscription_filter.get("project"),
                        task=subscription_filter.get("task"),
                        assignee=subscription_filter.get("assignee"),
                        reviewer=subscription_filter.get("reviewer"),
                        schema_version=subscription_filter.get("schema_version"),
                    )
                    count_own = include_own or bool(subscription_filter.get("include_own"))
                    seen.update(
                        message.id
                        for message in msgs
                        if count_own or message.sender != self._user_id
                    )
            else:
                msgs = self._transport.query(channel)
                seen.update(
                    message.id for message in msgs if include_own or message.sender != self._user_id
                )
            if seen:
                unread[channel] = len(seen)
        return unread
