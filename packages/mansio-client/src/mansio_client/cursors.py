"""Persisted poll cursors for :class:`MansioClient`.

A poll position survives a client restart.  When the server has the
``/v1/cursors`` endpoint the client loads and merges positions through it and
adopts the merged map the server returns.  Against a server without the
endpoint (the transport reports ``None``) it falls back to a per-user
``_system:cursors:<user>`` channel; a client with a runtime session writes
``_system:cursors:<user>:<session>`` there instead, so two sessions of one
user do not advance or roll back each other's position.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mansio_client._state import ClientState

_log = logging.getLogger(__name__)


class CursorMixin:
    """Cursor restore/save and unread counting."""

    # ``None`` until the first request tells us whether the server has the
    # endpoint; ``False`` sticks for the life of the client.
    _cursor_endpoint: bool | None = None

    @property
    def _cursor_channel(self: ClientState) -> str:
        channel = f"_system:cursors:{self._user_id}"
        if self._session_id:
            channel = f"{channel}:{self._session_id}"
        return channel

    @staticmethod
    def _parse_snapshot(payload: str) -> dict[str, str]:
        """Decode a stored snapshot, ignoring entries of the wrong shape."""
        data = json.loads(payload)
        if not isinstance(data, dict):
            raise TypeError(f"cursor snapshot is {type(data).__name__}, not a mapping")
        return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}

    def _read_cursor_snapshot(self: ClientState, channel: str) -> dict[str, str]:
        """Read the newest cursor snapshot stored on *channel*.

        The server keeps only the newest snapshot per channel and filters by
        message type, so a stray message on the cursor channel cannot hide the
        snapshot.
        """
        msgs = self._transport.query(
            channel,
            limit=1,
            order="newest",
            msg_type="cursor_snapshot",
        )
        for msg in msgs:
            if msg.msg_type != "cursor_snapshot":
                continue
            try:
                return self._parse_snapshot(msg.payload)
            except (json.JSONDecodeError, TypeError) as exc:
                # An unreadable snapshot is not recoverable, but refusing to
                # run is worse than restarting from an empty position, so
                # report it and carry on with no stored cursors.
                _log.warning(
                    "ignoring unreadable cursor snapshot for %s: %s",
                    self._user_id,
                    exc,
                )
        return {}

    def _endpoint_result(self: ClientState, result: object) -> dict[str, str] | None:
        """Record whether the endpoint answered, and return its map if so."""
        if not isinstance(result, dict):
            self._cursor_endpoint = False
            return None
        self._cursor_endpoint = True
        return {k: v for k, v in result.items() if isinstance(k, str) and isinstance(v, str)}

    def _endpoint_get(self: ClientState) -> dict[str, str] | None:
        """Read the effective map through ``GET /v1/cursors``, or ``None`` without it."""
        if self._cursor_endpoint is False:
            return None
        getter = getattr(self._transport, "cursors_get", None)
        if getter is None:
            self._cursor_endpoint = False
            return None
        return self._endpoint_result(getter(self._user_id))

    def _endpoint_put(self: ClientState) -> dict[str, str] | None:
        """Merge advanced positions through ``PUT /v1/cursors``, or ``None`` without it.

        Only positions that moved since the last save are sent; the server
        merges them per channel and returns the full map.
        """
        if self._cursor_endpoint is False:
            return None
        putter = getattr(self._transport, "cursors_put", None)
        if putter is None:
            self._cursor_endpoint = False
            return None
        moved = {ch: cur for ch, cur in self._cursors.items() if self._persisted.get(ch) != cur}
        return self._endpoint_result(putter(self._user_id, moved))

    def _fetch_cursors(self: ClientState) -> dict[str, str]:
        """Read the cursor snapshot this client should start from.

        Prefers the server endpoint, whose map already merges the legacy
        channels.  The rest of this method is the legacy-channel path.

        A client with a session reads its session channel first, then the
        user-level ``_system:cursors:<user>`` channel.  The user-level
        snapshot only fills channels the session snapshot does not have, so
        the first session after an upgrade resumes the old position instead
        of replaying history; the user-level channel stays authoritative
        for clients that never upgraded.
        """
        from_endpoint = self._endpoint_get()
        if from_endpoint is not None:
            return from_endpoint
        cursors = self._read_cursor_snapshot(self._cursor_channel)
        if self._session_id:
            legacy = self._read_cursor_snapshot(f"_system:cursors:{self._user_id}")
            for channel, cursor in legacy.items():
                cursors.setdefault(channel, cursor)
        return cursors

    def _restore_cursors(self: ClientState) -> None:
        """Load stored cursors at startup.

        Transport failures propagate: a client that starts with no
        position silently replays every message it has already seen,
        which is worse than failing to start.
        """
        self._cursors = self._fetch_cursors()
        self._persisted = dict(self._cursors)

    @staticmethod
    def _merge_cursors(a: dict[str, str], b: dict[str, str]) -> dict[str, str]:
        """Combine two cursor maps, keeping the later position per channel.

        Message IDs are time-ordered (UUIDv7), so the larger string is
        the more recent message.
        """
        merged = dict(a)
        for channel, cursor in b.items():
            current = merged.get(channel)
            if current is None or cursor > current:
                merged[channel] = cursor
        return merged

    def _save_cursors(self: ClientState) -> None:
        """Write advanced cursors to the server, if any have advanced.

        Through the endpoint the server does the merge atomically.  On the
        legacy path this reads the stored snapshot and merges rather than
        overwriting it,
        so a session that polls one channel cannot roll back the
        position another session recorded for a different channel.
        """
        if self._cursors == self._persisted:
            return
        try:
            from_endpoint = self._endpoint_put()
            if from_endpoint is not None:
                # The server merged per channel and returned the whole map;
                # adopt it, as a position another session advanced counts too.
                self._cursors = from_endpoint
                self._persisted = dict(from_endpoint)
                return
            remote = self._fetch_cursors()
            merged = self._merge_cursors(remote, self._cursors)
            if merged != remote:
                self._transport.publish(
                    self._cursor_channel,
                    self._user_id,
                    "cursor_snapshot",
                    json.dumps(merged),
                )
            # Adopt the merged view: another session sharing this user ID
            # may have advanced further than we have, and the user ID is
            # one logical reader.
            self._cursors = merged
            self._persisted = dict(merged)
        except Exception:
            # Leave _persisted untouched so the unsaved advance is
            # retried by the next poll or by close().
            _log.warning("failed to save poll cursors for %s", self._user_id, exc_info=True)

    def check_unread(self: ClientState, *, include_own: bool = False) -> dict[str, int]:
        """Return per-channel unread message counts without advancing cursors.

        Queries each non-system channel for messages newer than the
        last-polled cursor.  Cursors are **not** advanced, so a
        subsequent :meth:`channel_poll` still returns the same messages.

        Args:
            include_own: Count messages this user sent (default False,
                matching :meth:`channel_poll`).

        Returns:
            Dict mapping channel name to unread count (only channels
            with at least one unread message are included).
        """
        channels = self.channel_list()
        user_channels = [ch for ch in channels if not ch.startswith("_system:")]
        unread: dict[str, int] = {}
        for ch in user_channels:
            cursor = self._cursors.get(ch)
            msgs = self._transport.query(ch, after=cursor)
            if not include_own:
                msgs = [m for m in msgs if m.sender != self._user_id]
            if msgs:
                unread[ch] = len(msgs)
        return unread
