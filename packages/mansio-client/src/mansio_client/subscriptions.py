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
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from mansio_core.types import Message, Subscription, looks_like_stream_pattern

if TYPE_CHECKING:
    from mansio_client._state import ClientState

_log = logging.getLogger(__name__)

DEFAULT_POLL_LIMIT = 100
MAX_POLL_LIMIT = 10_000
UNREAD_PAGE_LIMIT = 100
UNREAD_MAX_PAGES = 10

_SELECTOR_MESSAGE_FIELDS = frozenset({"msg_type", "thread_id", "intent"})


@dataclass(frozen=True, slots=True)
class PollBatch:
    """One committed poll page.

    Attributes:
        messages: Messages that matched the selector among the scanned rows, in
            server order. Fewer rows may be returned than ``limit`` scanned rows
            when a selector or ``include_own`` filters them.
        truncated: True when more stream rows remain after this scanned page.
        next_position: Subscription position after the commit (last row
            examined, not the last matching message).
    """

    messages: list[Message]
    truncated: bool
    next_position: str


@dataclass(frozen=True, slots=True)
class UnreadReport:
    """Unread counts plus the channels whose count stopped at the page cap."""

    unread: dict[str, int]
    capped: list[str]


def _canonical_filter(filter: dict[str, Any] | None) -> str:
    """Return a stable index key for a subscription filter."""
    if not filter:
        return ""
    return json.dumps(filter, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _matches_filter(message: Message, filter: dict[str, Any] | None) -> bool:
    """Check a message against a stored selector.

    ``msg_type``, ``thread_id`` and ``intent`` address message fields; every
    other key except ``include_own`` is an equality filter on ``metadata``.
    """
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
        msg_type: str | None = None,
        thread_id: str | None = None,
        intent: str | None = None,
        include_own: bool = False,
    ) -> dict[str, Any] | None:
        """Return the filter for a poll, or ``None`` when unfiltered.

        ``include_own=True`` is recorded in the filter itself, so a poll that
        includes this user's own messages uses a separate subscription and
        cursor from the default own-excluding poll.
        """
        values = {
            "msg_type": msg_type,
            "thread_id": thread_id,
            "intent": intent,
            "kind": kind,
            "project": project,
            "task": task,
            "assignee": assignee,
            "reviewer": reviewer,
            "schema_version": schema_version,
        }
        result = {key: value for key, value in values.items() if value is not None}
        if include_own:
            result["include_own"] = True
        return result or None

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
        msg_type: str | None = None,
        thread_id: str | None = None,
        intent: str | None = None,
        limit: int = DEFAULT_POLL_LIMIT,
    ) -> list[Message]:
        """Return messages on *channel* since this subscription's last poll.

        Poll is the consuming operation: it returns messages and advances the
        subscription. Each distinct ``(channel, selector, include_own)``
        filter has its own pull subscription and cursor; joining the same
        stream with ``include_own=True`` never reuses the default
        own-excluding subscription's cursor.

        The scan advances to the last message in the query page, including
        messages that do not match the selector and messages sent by this
        user; only matching messages are returned, so a later poll with the
        same selector does not return them again.

        The selector is applied on this side, not in the server query. That
        keeps the subscription cursor a true scan high-water mark: a page made
        only of non-matching messages still advances, so a long run of them
        cannot pin the subscription in place.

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
            msg_type: Restrict to messages whose ``msg_type`` equals this.
            thread_id: Restrict to messages in this thread.
            intent: Restrict to messages carrying this intent label.
            limit: Maximum number of stream rows to scan in this poll
                (1-10000, default 100). The selector and ``include_own`` are
                applied to the scanned rows, so fewer messages may be returned.

        Returns:
            Matching messages in the order the server returned them.
        """
        return self.channel_poll_batch(
            channel,
            include_own=include_own,
            kind=kind,
            project=project,
            task=task,
            assignee=assignee,
            reviewer=reviewer,
            schema_version=schema_version,
            msg_type=msg_type,
            thread_id=thread_id,
            intent=intent,
            limit=limit,
        ).messages

    def channel_poll_batch(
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
        msg_type: str | None = None,
        thread_id: str | None = None,
        intent: str | None = None,
        limit: int = DEFAULT_POLL_LIMIT,
    ) -> PollBatch:
        """Poll one page and report whether more stream rows remain.

        ``limit`` bounds the number of stream rows scanned, not the number of
        matching messages returned: the selector and ``include_own`` are
        applied after the scan, so a page can return fewer messages (or none)
        while ``truncated`` is true. The subscription advances to the last
        scanned row, not the last matching message.

        Fetches ``limit + 1`` rows so a full page can be told apart from a
        stream that continues; the extra row is not consumed. When the server
        clamps the query below ``limit + 1`` (``max_query_limit``), the page
        comes back short and one ``limit=1`` look-ahead row after it tells a
        clamp apart from the end of the stream. Only returned rows are passed
        to loop detection.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if limit > MAX_POLL_LIMIT:
            raise ValueError(f"limit must be at most {MAX_POLL_LIMIT}")
        tag_filter = self._tag_filter(
            kind=kind,
            project=project,
            task=task,
            assignee=assignee,
            reviewer=reviewer,
            schema_version=schema_version,
            msg_type=msg_type,
            thread_id=thread_id,
            intent=intent,
            include_own=include_own,
        )
        subscription = self._find_or_create_pull_subscription(channel, tag_filter)
        if looks_like_stream_pattern(channel):
            result = self._transport.subscription_poll(subscription.id, limit=limit)
            messages = list(result.get("messages", []))
            self._remember_messages(messages)
            return PollBatch(
                messages=messages,
                truncated=bool(result.get("truncated", False)),
                next_position=str(result.get("next_position", "")),
            )
        page = self._transport.query(channel, after=subscription.cursor or None, limit=limit + 1)
        msgs = page[:limit]
        if len(page) > limit:
            truncated = True
        elif msgs:
            # A short page can be the stream end or a server-side clamp of
            # the limit+1 prefetch; probe one row without consuming it.
            lookahead = self._transport.query(channel, after=msgs[-1].id, limit=1)
            truncated = bool(lookahead)
        else:
            truncated = False
        self._remember_messages(msgs)
        if msgs:
            self._advance_subscription(subscription.id, msgs[-1].id)
        visible = [message for message in msgs if _matches_filter(message, tag_filter)]
        if not include_own:
            visible = [message for message in visible if message.sender != self._user_id]
        return PollBatch(
            messages=visible,
            truncated=truncated,
            next_position=msgs[-1].id if msgs else subscription.cursor,
        )

    def check_unread(self: ClientState, *, include_own: bool = False) -> dict[str, int]:
        """Return per-channel unread message counts without advancing.

        Stored subscriptions supply the position and selector for their
        stream; a channel without a subscription starts from no cursor and
        no selector. Messages that appear under more than one matching
        subscription are counted once.

        Args:
            include_own: Count messages this user sent (default False,
                matching :meth:`channel_poll`).

        Returns:
            Dict mapping channel name to unread count (only channels
            with at least one unread message are included).
        """
        return self.check_unread_report(include_own=include_own).unread

    def check_unread_report(self: ClientState, *, include_own: bool = False) -> UnreadReport:
        """Return unread counts plus the channels that stopped at the page cap.

        Each matching subscription is scanned from its own cursor. A count is
        exact when the scan reaches the end of the stream within
        ``UNREAD_MAX_PAGES`` pages; a channel that stopped at the page cap
        with rows still remaining is listed in ``capped`` and its count may be
        a lower bound.
        """
        channels = self.channel_list()
        user_channels = [channel for channel in channels if not channel.startswith("_system:")]
        channel_set = set(user_channels)
        subscriptions: dict[str, list[Subscription]] = {}
        for subscription in self._subscriptions.values():
            if subscription.stream in channel_set:
                subscriptions.setdefault(subscription.stream, []).append(subscription)

        pattern_reports = [
            self._transport.subscription_unread(subscription.id, include_own=include_own)
            for subscription in self._subscriptions.values()
            if looks_like_stream_pattern(subscription.stream)
        ]
        pattern_unread: dict[str, int] = {}
        pattern_covered: set[str] = set()
        for report in pattern_reports:
            pattern_covered.update(str(name) for name in report.get("covered", []))
            for channel, count in report.get("unread", {}).items():
                count_int = int(count)
                if count_int:
                    pattern_unread[channel] = max(pattern_unread.get(channel, 0), count_int)

        unread: dict[str, int] = {}
        capped: list[str] = []
        for channel in user_channels:
            subscription_list = subscriptions.get(channel)
            seen: set[str] = set()
            hit_cap = False
            if subscription_list:
                for subscription in subscription_list:
                    subscription_filter = subscription.filter or {}
                    ids, capped_here = self._scan_unread(
                        channel,
                        after=subscription.cursor or None,
                        selector=subscription_filter,
                        include_own=include_own,
                    )
                    seen.update(ids)
                    hit_cap = hit_cap or capped_here
            elif channel in pattern_covered:
                continue
            else:
                ids, hit_cap = self._scan_unread(
                    channel, after=None, selector=None, include_own=include_own
                )
                seen.update(ids)
            if seen:
                unread[channel] = len(seen)
            if hit_cap:
                capped.append(channel)
        for channel, count in pattern_unread.items():
            unread[channel] = max(unread.get(channel, 0), count)
        for report in pattern_reports:
            for channel in report.get("capped", []):
                if channel not in capped:
                    capped.append(channel)
        return UnreadReport(unread=unread, capped=capped)

    def _scan_unread(
        self: ClientState,
        channel: str,
        *,
        after: str | None,
        selector: dict[str, Any] | None,
        include_own: bool,
    ) -> tuple[list[str], bool]:
        """Scan pages from *after* and return matching ids plus a capped flag.

        The capped flag is True only when the scan used all
        ``UNREAD_MAX_PAGES`` pages and at least one row remains after the last
        scanned row. A short page is confirmed with a one-row probe because a
        server ``max_query_limit`` can clamp a page below the requested size.
        """
        selector = selector or {}
        query_kwargs = {
            "msg_type": selector.get("msg_type"),
            "thread_id": selector.get("thread_id"),
            "intent": selector.get("intent"),
            "kind": selector.get("kind"),
            "project": selector.get("project"),
            "task": selector.get("task"),
            "assignee": selector.get("assignee"),
            "reviewer": selector.get("reviewer"),
            "schema_version": selector.get("schema_version"),
        }

        def fetch(limit: int, cursor: str | None) -> list[Message]:
            return self._transport.query(channel, after=cursor or None, limit=limit, **query_kwargs)

        ids: list[str] = []
        cursor = after
        for _ in range(UNREAD_MAX_PAGES):
            msgs = fetch(UNREAD_PAGE_LIMIT, cursor)
            if not msgs:
                return ids, False
            visible = [
                message
                for message in msgs
                if _matches_filter(message, selector)
                and (include_own or message.sender != self._user_id)
            ]
            ids.extend(message.id for message in visible)
            if msgs[-1].id == cursor:
                return ids, False
            cursor = msgs[-1].id
            if len(msgs) < UNREAD_PAGE_LIMIT and not fetch(1, cursor):
                return ids, False
        return ids, bool(fetch(1, cursor))
