"""HTTP transport for MansioClient — connects to an HttpAdapter server.

Uses vendored zerodep modules:
- ``_vendor.httpclient`` for HTTP requests (supports HTTP + HTTPS)
- ``_vendor.sse`` for SSE streaming (auto-reconnect, W3C-compliant parser)
"""

from __future__ import annotations

import logging
import math
import socket
import threading
import urllib.parse
from collections import deque
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Literal, NamedTuple, overload

from mansio_core.contracts import (
    ContractError,
    WarningEvent,
    parse_stream_event,
    parse_warning_event,
)
from mansio_core.types import (
    ACLEntry,
    ChannelMeta,
    ClaimResult,
    Message,
    UserPresence,
)

from mansio_client._vendor.httpclient import Client as HttpClient
from mansio_client._vendor.sse import SSEClient

logger = logging.getLogger(__name__)

#: Seconds to wait for the SSE thread to notice a stop request.
SSE_JOIN_TIMEOUT = 3.0

#: How many recent SSE warnings the transport keeps for inspection.
WARNING_HISTORY = 100


class _Subscription(NamedTuple):
    """One ``subscribe()`` registration.

    Holds the callback, its error hook, and whether messages sent by this
    transport's own ``user_id`` are delivered.
    """

    callback: Callable[[Message], None]
    on_error: Callable[[Message, Exception], None] | None
    include_own: bool


class MansioAPIError(Exception):
    """Raised when the Mansio server returns a non-2xx HTTP response.

    Attributes:
        status_code: The HTTP status code from the server.
        retry_after: Seconds to wait before retrying, from the response's
            ``Retry-After`` header (delay-seconds or HTTP-date); ``None`` when
            the header is absent or unusable.
    """

    def __init__(self, status_code: int, message: str, retry_after: float | None = None) -> None:
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(f"HTTP {status_code}: {message}")


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """Parse a ``Retry-After`` value into seconds from now.

    Accepts delay-seconds or an HTTP-date; a date in the past gives ``0.0``.
    Anything else (missing, negative, non-finite, unparsable) gives ``None``.
    """
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _response_socket(resp: object) -> socket.socket | None:
    """Return the live socket behind a streaming response, if any.

    ``http.client`` detaches ``HTTPConnection.sock`` when the response will
    close the connection (``Connection: close`` or HTTP/1.0). The socket
    then lives behind the response's buffered reader, so reach it there.
    """
    conn = getattr(resp, "_sync_conn", None)
    sock = getattr(conn, "sock", None) if conn is not None else None
    if sock is not None:
        return sock
    sync_resp = getattr(resp, "_sync_resp", None)
    fp = getattr(sync_resp, "fp", None)
    raw = getattr(fp, "raw", None)
    return getattr(raw, "_sock", None)


class HttpTransport:
    """Client-side transport that talks to a remote HttpAdapter.

    Implements the Transport protocol for MansioClient, enabling
    remote agent communication over HTTP/HTTPS.

    Args:
        base_url: Server URL, e.g. ``"http://localhost:8742"`` or
            ``"https://mansio.example.com"``.
        user_id: User identifier for SSE subscriptions.
        timeout: HTTP request timeout in seconds.
        token: Optional Bearer token for API authentication (``mst-...``).
        session_id: Optional runtime session. When set, every request sends
            ``X-Mansio-Session`` and the server scopes subscriptions, presence
            and directed DMs to it.
    """

    def __init__(
        self,
        base_url: str,
        user_id: str = "",
        timeout: float = 10.0,
        token: str | None = None,
        session_id: str | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._user_id = user_id
        self._timeout = timeout
        self._token = token
        self._session_id = session_id

        # Cache for require_auth, populated lazily on first property access.
        self._require_auth: bool | None = None

        # Shared HTTP client (thread-safe, connection pooling). The session
        # header is part of the shared header map, so publish/query/SSE all
        # send it without each call site remembering to.
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if session_id:
            headers["X-Mansio-Session"] = session_id
        self._http = HttpClient(headers=headers, timeout=timeout)

        # SSE state
        self._sse_client: SSEClient | None = None
        self._sse_thread: threading.Thread | None = None
        self._sse_channels: set[str] = set()
        self._sse_callbacks: dict[str, dict[str, _Subscription]] = {}
        self._sse_lock = threading.Lock()
        self._sse_stop = threading.Event()
        self._sub_counter = 0
        self._last_event_id: str = ""  # track across SSE restarts

        # SSE warnings: history for inspection, callback for direct users.
        # The callback runs on the SSE thread.
        self.warning_callback: Callable[[WarningEvent], None] | None = None
        self._warnings: deque[WarningEvent] = deque(maxlen=WARNING_HISTORY)
        self._warnings_lock = threading.Lock()

    # ── Transport Protocol ────────────────────────────────────────

    def publish(
        self,
        channel: str,
        sender: str,
        msg_type: str,
        payload: str,
        metadata: dict | None = None,
        *,
        queue: bool = False,
        parent_id: str | None = None,
        intent: str | None = None,
    ) -> str:
        """Publish a message via the remote server.

        Returns:
            The message ID assigned by the server.
        """
        body: dict = {
            "channel": channel,
            "sender": sender,
            "msg_type": msg_type,
            "payload": payload,
        }
        if metadata:
            body["metadata"] = metadata
        if queue:
            body["queue"] = True
        if parent_id:
            body["parent_id"] = parent_id
        if intent:
            body["intent"] = intent

        resp = self._http.post(f"{self._base_url}/v1/publish", json=body)
        self._check_response(resp)
        return resp.json()["message_id"]

    def queue_claim(
        self,
        channel: str,
        claimed_by: str,
        *,
        lease_seconds: int = 300,
        message_id: str | None = None,
        assignee: str | None = None,
    ) -> ClaimResult | None:
        """Claim the oldest unclaimed/lease-expired message.

        ``message_id`` / ``assignee`` narrow which message is eligible.
        """
        body: dict = {"channel": channel, "claimed_by": claimed_by}
        if lease_seconds != 300:
            body["lease_seconds"] = lease_seconds
        if message_id is not None:
            body["message_id"] = message_id
        if assignee is not None:
            body["assignee"] = assignee
        resp = self._http.post(f"{self._base_url}/v1/queue/claim", json=body)
        self._check_response(resp)
        data = resp.json()
        if not data.get("claimed"):
            return None
        r = data["result"]
        return ClaimResult(
            message=self._dict_to_msg(r["message"]),
            status=r["status"],
            claimed_by=r["claimed_by"],
            claimed_at=r["claimed_at"],
            lease_until=r.get("lease_until"),
            acked_at=r.get("acked_at"),
        )

    def queue_ack(self, message_id: str, claimed_by: str) -> ClaimResult | None:
        """Acknowledge a claimed message as completed."""
        resp = self._http.post(
            f"{self._base_url}/v1/queue/ack",
            json={"message_id": message_id, "claimed_by": claimed_by},
        )
        self._check_response(resp)
        data = resp.json()
        if not data.get("acked"):
            return None
        r = data["result"]
        return ClaimResult(
            message=self._dict_to_msg(r["message"]),
            status=r["status"],
            claimed_by=r["claimed_by"],
            claimed_at=r["claimed_at"],
            lease_until=r.get("lease_until"),
            acked_at=r.get("acked_at"),
        )

    def queue_status(self, message_id: str) -> dict | None:
        """Return the queue status dict for a single message.

        Returns:
            Dict with 'status', 'claimed_by', 'claimed_at', etc.,
            or None if the message has no queue status.
        """
        params = urllib.parse.urlencode({"message_id": message_id})
        resp = self._http.get(f"{self._base_url}/v1/queue/status?{params}")
        if resp.status_code == 404:
            return None
        self._check_response(resp)
        return resp.json().get("status")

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
        """Query messages from a channel via the remote server."""
        params: dict[str, str] = {"channel": channel, "limit": str(limit)}
        if after:
            params["after"] = after
        if msg_type:
            params["msg_type"] = msg_type
        if order != "oldest":
            params["order"] = order
        if thread_id:
            params["thread_id"] = thread_id
        if intent:
            params["intent"] = intent
        if offset:
            params["offset"] = str(offset)
        for field, value in (
            ("kind", kind),
            ("project", project),
            ("task", task),
            ("assignee", assignee),
            ("reviewer", reviewer),
        ):
            if value is not None:
                params[field] = value
        if schema_version is not None:
            params["schema_version"] = str(int(schema_version))

        url = f"{self._base_url}/v1/query?{urllib.parse.urlencode(params)}"
        resp = self._http.get(url)
        self._check_response(resp)
        return [self._dict_to_msg(m) for m in resp.json().get("messages", [])]

    @overload
    def channels(self, *, include_system: bool = False) -> list[str]: ...
    @overload
    def channels(self, *, detail: Literal[False], include_system: bool = False) -> list[str]: ...
    @overload
    def channels(self, *, detail: Literal[True], include_system: bool = False) -> list[dict]: ...

    def channels(
        self, *, detail: bool = False, include_system: bool = False
    ) -> list[str] | list[dict]:
        """List all channels on the remote server.

        Args:
            detail: If True, return list of dicts with channel metadata
                instead of plain channel name strings.
            include_system: If True, include ``_system:*`` channels.

        Returns:
            List of channel name strings, or list of dicts when
            *detail* is True.
        """
        params = {}
        if detail:
            params["detail"] = "true"
        if include_system:
            params["include_system"] = "true"
        url = f"{self._base_url}/v1/channels"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        resp = self._http.get(url)
        self._check_response(resp)
        return resp.json().get("channels", [])

    def streams_list(
        self, namespace: str | None = None, stream_type: str | None = None
    ) -> list[dict]:
        """List namespace-bound registry streams from the remote server."""
        params: dict[str, str] = {}
        if namespace is not None:
            params["namespace"] = namespace
        if stream_type is not None:
            params["type"] = stream_type
        url = f"{self._base_url}/v1/streams"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        resp = self._http.get(url)
        self._check_response(resp)
        return list(resp.json().get("streams", []))

    @property
    def require_auth(self) -> bool:
        """Whether the remote bus requires authentication.

        The server reports ``auth_mode`` as ``"required"`` or ``"disabled"``.
        A server that requires auth but has no tokens yet still reports
        ``"required"``, which is the correct closed default.
        """
        if self._require_auth is None:
            resp = self._http.get(f"{self._base_url}/v1/auth/check")
            self._check_response(resp)
            self._require_auth = resp.json().get("auth_mode") == "required"
        return self._require_auth

    # ── Presence ──────────────────────────────────────────────────

    def heartbeat(self, user_id: str, metadata: dict | None = None) -> None:
        """Record a heartbeat for *user_id*."""
        body: dict = {"user_id": user_id}
        if metadata is not None:  # {} is a value (kept empty); only None is omitted
            body["metadata"] = metadata
        resp = self._http.post(f"{self._base_url}/v1/presence/heartbeat", json=body)
        self._check_response(resp)

    def subscriptions_list(self, user_id: str) -> list[dict]:
        """Return the caller's subscriptions."""
        params = urllib.parse.urlencode({"user_id": user_id})
        resp = self._http.get(f"{self._base_url}/v1/subscriptions?{params}")
        self._check_response(resp)
        return list(resp.json().get("subscriptions", []))

    def subscription_create(
        self,
        user_id: str,
        stream: str,
        mode: str = "pull",
        filter: dict | None = None,
    ) -> dict:
        """Create or return the subscription for ``(stream, mode, filter)``."""
        body: dict = {"user_id": user_id, "stream": stream, "mode": mode}
        if filter is not None:
            body["filter"] = filter
        resp = self._http.post(f"{self._base_url}/v1/subscriptions", json=body)
        self._check_response(resp)
        return resp.json()["subscription"]

    def subscription_advance(self, subscription_id: str, cursor: str) -> dict:
        """Advance one subscription's scan high-water mark."""
        quoted = urllib.parse.quote(subscription_id, safe="")
        resp = self._http.post(
            f"{self._base_url}/v1/subscriptions/{quoted}/advance",
            json={"cursor": cursor},
        )
        self._check_response(resp)
        return resp.json()["subscription"]

    def subscription_delete(self, subscription_id: str) -> bool:
        """Delete one subscription. Returns whether it existed."""
        quoted = urllib.parse.quote(subscription_id, safe="")
        resp = self._http.delete(f"{self._base_url}/v1/subscriptions/{quoted}")
        if resp.status_code == 404:
            return False
        self._check_response(resp)
        data = resp.json()
        if "deleted" in data:
            return bool(data["deleted"])
        return True

    def subscription_poll(self, subscription_id: str, limit: int = 100) -> dict:
        """Poll one server-side subscription page."""
        quoted = urllib.parse.quote(subscription_id, safe="")
        resp = self._http.post(
            f"{self._base_url}/v1/subscriptions/{quoted}/poll",
            json={"limit": limit},
        )
        self._check_response(resp)
        data = resp.json()
        return {
            "messages": [self._dict_to_msg(item) for item in data.get("messages", [])],
            "truncated": bool(data.get("truncated", False)),
            "next_position": str(data.get("next_position", "")),
        }

    def subscription_unread(self, subscription_id: str, include_own: bool = False) -> dict:
        """Count unread rows for one server-side subscription."""
        quoted = urllib.parse.quote(subscription_id, safe="")
        params = urllib.parse.urlencode({"include_own": "true" if include_own else "false"})
        resp = self._http.get(f"{self._base_url}/v1/subscriptions/{quoted}/unread?{params}")
        self._check_response(resp)
        data = resp.json()
        return {
            "unread": {str(k): int(v) for k, v in data.get("unread", {}).items()},
            "capped": [str(name) for name in data.get("capped", [])],
            "covered": [str(name) for name in data.get("covered", [])],
        }

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        """Return all known agents with computed online/offline status."""
        params = urllib.parse.urlencode({"timeout": str(timeout_seconds)})
        resp = self._http.get(f"{self._base_url}/v1/presence?{params}")
        self._check_response(resp)
        return [
            UserPresence(
                user_id=a["user_id"],
                status=a["status"],
                last_seen=a["last_seen"],
                metadata=a.get("metadata"),
                session_id=a.get("session_id", ""),
            )
            for a in resp.json().get("agents", [])
        ]

    def user_status(self, user_id: str, timeout_seconds: int = 120) -> UserPresence | None:
        """Return presence for a single agent, or ``None`` if unknown."""
        params = urllib.parse.urlencode({"timeout": str(timeout_seconds)})
        resp = self._http.get(
            f"{self._base_url}/v1/presence/{urllib.parse.quote(user_id, safe='')}?{params}"
        )
        if resp.status_code == 404:
            return None
        self._check_response(resp)
        data = resp.json()
        return UserPresence(
            user_id=data["user_id"],
            status=data["status"],
            last_seen=data["last_seen"],
            metadata=data.get("metadata"),
            session_id=data.get("session_id", ""),
        )

    def close(self) -> None:
        """Stop SSE thread and release resources.

        Returns promptly even while a subscription is open: the SSE
        stream's blocking read is aborted rather than left to finish.
        """
        self._stop_sse()
        self._http.close()

    # ── Channel Management ────────────────────────────────────────

    def channel_create(
        self,
        name: str,
        owner: str,
        visibility: str = "public",
        stream_type: str = "log",
    ) -> dict:
        """Create a channel.

        Args:
            name: Channel name.
            owner: Agent id of the creator.
            visibility: ``"public"`` or ``"private"``.
            stream_type: Stream preset: ``"log"``, ``"queue"`` or
                ``"record"``. The server derives delivery and access from
                it; ``record`` is replay + owner-only, not a delivery mode.

        Returns:
            Channel metadata dict (name, owner, visibility, created_at, type).
        """
        body = {
            "name": name,
            "owner": owner,
            "visibility": visibility,
            "type": stream_type,
        }
        resp = self._http.post(f"{self._base_url}/v1/channels", json=body)
        self._check_response(resp)
        return resp.json()["channel"]

    def channel_meta(self, channel: str) -> ChannelMeta:
        """Return a channel's metadata.

        Raises:
            MansioAPIError: if the channel does not exist or the caller may
                not read it; the server returns 404 for both.
        """
        resp = self._http.get(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(channel, safe='')}/meta"
        )
        self._check_response(resp)
        data = resp.json()["channel"]
        # `type` is the stored preset. The server also derives `delivery`
        # (log/record -> replay, queue -> lease) and `access` (record ->
        # owner, otherwise policy); ChannelMeta keeps only the preset here.
        return ChannelMeta(
            name=data["name"],
            owner=data["owner"],
            visibility=data["visibility"],
            created_at=data["created_at"],
            type=data.get("type", "log"),
            namespace=data.get("namespace"),
        )

    def channel_delete(self, name: str) -> int:
        """Delete a channel and all its messages.

        Returns:
            Number of messages deleted.
        """
        resp = self._http.delete(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(name, safe='')}"
        )
        self._check_response(resp)
        return resp.json()["deleted"]

    def message_delete(self, message_id: str) -> bool:
        """Delete a single message by ID.

        Returns:
            True if the message was deleted.
        """
        resp = self._http.delete(
            f"{self._base_url}/v1/messages/{urllib.parse.quote(message_id, safe='')}"
        )
        self._check_response(resp)
        return resp.json()["deleted"]

    # ── ACL ───────────────────────────────────────────────────────

    def acl_get(self, channel: str) -> list[ACLEntry]:
        """Return ACL entries for a channel."""
        resp = self._http.get(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(channel, safe='')}/acl"
        )
        self._check_response(resp)
        return [
            ACLEntry(
                channel=e["channel"],
                user_id=e["user_id"],
                permission=e["permission"],
                granted_at=e.get("granted_at", ""),
                granted_by=e.get("granted_by"),
            )
            for e in resp.json()["acl"]
        ]

    def acl_set(self, channel: str, entries: list[ACLEntry]) -> int:
        """Replace all ACL entries for a channel.

        Returns:
            Number of entries set.
        """
        body = {"acl": [{"user_id": e.user_id, "permission": e.permission} for e in entries]}
        resp = self._http.put(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(channel, safe='')}/acl",
            json=body,
        )
        self._check_response(resp)
        return resp.json()["count"]

    def acl_add(self, channel: str, user_id: str, permission: str = "read") -> ACLEntry:
        """Add an ACL entry for a channel.

        Returns:
            The created ACLEntry.
        """
        body = {"user_id": user_id, "permission": permission}
        resp = self._http.post(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(channel, safe='')}/acl",
            json=body,
        )
        self._check_response(resp)
        e = resp.json()["entry"]
        return ACLEntry(
            channel=e["channel"],
            user_id=e["user_id"],
            permission=e["permission"],
        )

    def acl_remove(self, channel: str, user_id: str) -> bool:
        """Remove an ACL entry.

        Returns:
            True if the entry was removed.
        """
        resp = self._http.delete(
            f"{self._base_url}/v1/channels/{urllib.parse.quote(channel, safe='')}/acl/{urllib.parse.quote(user_id, safe='')}"
        )
        self._check_response(resp)
        return True

    # ── Namespaces ────────────────────────────────────────────────

    def namespace_create(self, name: str | None = None, template: str = "project") -> dict:
        """Create a namespace and provision its template streams.

        ``self`` and ``tenant`` namespaces are ensure-like on the server:
        repeating the request returns the existing namespace unchanged.
        """
        body: dict = {"template": template}
        if name is not None:
            body["name"] = name
        resp = self._http.post(f"{self._base_url}/v1/namespaces", json=body)
        self._check_response(resp)
        return resp.json()["namespace"]

    def namespace_list(self, template: str | None = None) -> list[dict]:
        """Return namespaces visible to the caller, optionally by template."""
        url = f"{self._base_url}/v1/namespaces"
        if template is not None:
            url += "?" + urllib.parse.urlencode({"template": template})
        resp = self._http.get(url)
        self._check_response(resp)
        return list(resp.json().get("namespaces", []))

    def namespace_get(self, name: str) -> dict:
        """Return one namespace's wire document."""
        resp = self._http.get(f"{self._base_url}/v1/namespaces/{urllib.parse.quote(name, safe='')}")
        self._check_response(resp)
        return resp.json()["namespace"]

    def namespace_delete(self, name: str) -> bool:
        """Delete a namespace, its streams and their messages."""
        resp = self._http.delete(
            f"{self._base_url}/v1/namespaces/{urllib.parse.quote(name, safe='')}"
        )
        self._check_response(resp)
        return bool(resp.json()["deleted"])

    def namespace_acl_get(self, name: str) -> list[ACLEntry]:
        """Return a namespace's default ACL entries."""
        resp = self._http.get(
            f"{self._base_url}/v1/namespaces/{urllib.parse.quote(name, safe='')}/acl"
        )
        self._check_response(resp)
        return [
            ACLEntry(
                channel=e["channel"],
                user_id=e["user_id"],
                permission=e["permission"],
                granted_at=e.get("granted_at", ""),
                granted_by=e.get("granted_by"),
            )
            for e in resp.json()["acl"]
        ]

    def namespace_acl_add(self, name: str, user_id: str, permission: str = "read") -> ACLEntry:
        """Add or update one namespace ACL default."""
        resp = self._http.post(
            f"{self._base_url}/v1/namespaces/{urllib.parse.quote(name, safe='')}/acl",
            json={"user_id": user_id, "permission": permission},
        )
        self._check_response(resp)
        entry = resp.json()["entry"]
        return ACLEntry(
            channel=entry["channel"],
            user_id=entry["user_id"],
            permission=entry["permission"],
        )

    def namespace_acl_remove(self, name: str, user_id: str) -> bool:
        """Remove one namespace ACL default."""
        resp = self._http.delete(
            f"{self._base_url}/v1/namespaces/{urllib.parse.quote(name, safe='')}/acl/"
            f"{urllib.parse.quote(user_id, safe='')}"
        )
        self._check_response(resp)
        return True

    # ── Registry ──────────────────────────────────────────────────

    def registry_lookup(self, user_id: str) -> bool:
        """Check if a user is registered.

        Returns:
            True if the user exists in the token store.
        """
        resp = self._http.get(
            f"{self._base_url}/v1/registry/lookup",
            params={"user_id": user_id},
        )
        self._check_response(resp)
        return resp.json()["found"]

    # ── SSE Subscription ─────────────────────────────────────────

    def subscribe(
        self,
        channel: str,
        callback: Callable[[Message], None],
        on_error: Callable[[Message, Exception], None] | None = None,
        *,
        include_own: bool = True,
    ) -> str:
        """Subscribe to real-time notifications via SSE.

        The callback fires in the SSE background thread when a
        new message arrives on the channel.

        Args:
            channel: Channel to subscribe to.
            callback: Function called with each new Message.
            on_error: Called with ``(message, exception)`` when *callback*
                raises, so the subscriber can retry or record the failure.
                When omitted, the exception is logged with its traceback.
            include_own: When False, messages sent by this transport's
                ``user_id`` are not delivered to *callback*. The transport
                default is True; ``MansioClient.subscribe()`` defaults to
                False.

        Returns:
            Subscription ID for unsubscribe().
        """
        with self._sse_lock:
            self._sub_counter += 1
            sub_id = f"http-sub-{self._sub_counter}"

            if channel not in self._sse_callbacks:
                self._sse_callbacks[channel] = {}
            self._sse_callbacks[channel][sub_id] = _Subscription(callback, on_error, include_own)

            needs_restart = channel not in self._sse_channels
            self._sse_channels.add(channel)

        if needs_restart:
            self._restart_sse()

        return sub_id

    def unsubscribe(self, subscription_id: str) -> None:
        """Remove a subscription.

        When this was the last subscription for its channel, the SSE
        stream is reopened without that channel, or stopped entirely if
        no subscriptions remain.

        Args:
            subscription_id: ID returned by subscribe().
        """
        channels_changed = False
        with self._sse_lock:
            for channel, subs in list(self._sse_callbacks.items()):
                if subscription_id in subs:
                    del subs[subscription_id]
                    if not subs:
                        del self._sse_callbacks[channel]
                        self._sse_channels.discard(channel)
                        channels_changed = True
                    break
            remaining = bool(self._sse_channels)

        if not channels_changed:
            return
        if remaining:
            self._restart_sse()
        else:
            self._stop_sse()

    # ── SSE Background Thread ─────────────────────────────────────

    def _restart_sse(self) -> None:
        """(Re)start the SSE background thread with current channels."""
        self._stop_sse()

        self._sse_stop = threading.Event()
        self._sse_thread = threading.Thread(target=self._sse_loop, daemon=True, name="mansio-sse")
        self._sse_thread.start()

    def _stop_sse(self) -> None:
        """Stop the SSE thread, aborting any read it is blocked on."""
        self._sse_stop.set()
        client = self._sse_client
        if client is not None:
            # stop() before abort: it only sets the flag the reader
            # loop checks, so by the time the abort below interrupts
            # the blocked read, the reader already knows to exit rather
            # than reconnect. Calling client.close() here instead would
            # race the reader thread's own cleanup of the same response
            # once that read unblocks — close() reaches into the same
            # http.client connection the reader may be mid-readline()
            # on, and the stdlib object isn't safe for that. The reader
            # thread closes it itself, from its own finally, once its
            # read returns.
            client.stop()
        # Abort second: the server may not write for another keepalive
        # interval, so without this the reader would stay blocked until
        # then despite already having been told to stop.
        self._abort_sse_read()

        thread = self._sse_thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=SSE_JOIN_TIMEOUT)
            if thread.is_alive():
                logger.warning("SSE thread did not stop within the join timeout")
        self._sse_thread = None

    def _abort_sse_read(self) -> None:
        """Shut down the SSE socket so a blocked read returns at once.

        The server only writes on a message or on its idle keepalive, so a
        graceful close would wait out the keepalive interval — and would
        itself block behind the read holding the response buffer's lock.
        Shutting the socket down makes that read return immediately.

        This reaches into the vendored SSE client and HTTP client for the
        live response and its connection; the regression test asserting
        close() returns quickly is what catches a rename upstream. A
        response that will close its connection (the server sends
        ``Connection: close`` for SSE) has already detached
        ``HTTPConnection.sock``, so fall back to the socket held by the
        response's buffered reader.
        """
        client = self._sse_client
        if client is None:
            return
        resp = client._response
        if resp is None:
            return

        sock = _response_socket(resp)
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError as exc:
            # The socket is already closed or was never connected, so no
            # read can still be in flight on it — nothing left to abort.
            logger.debug("SSE socket shutdown failed: %s", exc)

    def _sse_loop(self) -> None:
        """Background loop: connect to SSE endpoint via zerodep SSEClient."""
        with self._sse_lock:
            channels = list(self._sse_channels)
        if not channels:
            return

        url = self._build_sse_url(channels)
        headers: dict[str, str] = {}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._session_id:
            headers["X-Mansio-Session"] = self._session_id

        try:
            self._sse_client = SSEClient(
                url,
                headers=headers,
                timeout=self._timeout + 20,  # longer than keepalive interval
                max_retries=-1,  # unlimited reconnect
                last_event_id=self._last_event_id,
            )
            for event in self._sse_client:
                if self._sse_stop.is_set():
                    break
                self._handle_sse_event(event)
        except Exception as exc:
            # SSEClient reconnects internally, so reaching here means the
            # stream is finished: either a deliberate stop or a failure
            # the client gave up on.
            if self._sse_stop.is_set():
                logger.debug("SSE stream ended during shutdown: %s", exc)
            else:
                logger.error("SSE stream failed for %s", url, exc_info=exc)
        finally:
            if self._sse_client:
                self._sse_client.close()
                self._sse_client = None

    def _build_sse_url(self, channels: list[str]) -> str:
        """Build the full SSE subscribe URL."""
        params = urllib.parse.urlencode(
            [("channel", ch) for ch in channels] + [("user_id", self._user_id)]
        )
        return f"{self._base_url}/v1/subscribe?{params}"

    def _handle_sse_event(self, event: Any) -> None:
        """Route one parsed SSE record.

        ``event: warning`` records go through the warning contract; every
        other record follows the existing message path. Comments never
        reach this method, because the SSE parser does not emit them.
        """
        if event.id:
            self._last_event_id = event.id
        if event.event == "warning":
            self._handle_warning_record(event.data)
        else:
            self._dispatch_sse_event(event.data)

    @property
    def recent_warnings(self) -> tuple[WarningEvent, ...]:
        """Recent SSE warnings, oldest first (at most ``WARNING_HISTORY``)."""
        with self._warnings_lock:
            return tuple(self._warnings)

    def _handle_warning_record(self, data: str) -> None:
        """Parse one ``event: warning`` record and record it.

        A malformed warning is logged and dropped; the stream and message
        delivery continue. The callback runs on the SSE thread, so an
        exception from it is logged and never re-raised.
        """
        try:
            warning = parse_warning_event(data)
        except ContractError as exc:
            logger.warning("invalid SSE warning event: %s", exc)
            return
        with self._warnings_lock:
            self._warnings.append(warning)
        callback = self.warning_callback
        if callback is None:
            logger.warning(
                "SSE warning: %s (count=%d, channel=%s)",
                warning.kind,
                warning.count,
                warning.channel or "-",
            )
            return
        try:
            callback(warning)
        except Exception:
            logger.exception("SSE warning callback failed")

    def _dispatch_sse_event(self, data: str) -> None:
        """Parse SSE event data and dispatch to callbacks."""
        try:
            event = parse_stream_event(data)
        except ContractError:
            return

        channel = event.channel
        msg = event.message

        with self._sse_lock:
            subs = list((self._sse_callbacks.get(channel) or {}).values())

        for sub in subs:
            if not sub.include_own and msg.sender == self._user_id:
                continue
            try:
                sub.callback(msg)
            except Exception as exc:
                self._report_callback_error(sub, msg, exc)

    def _report_callback_error(self, sub: _Subscription, msg: Message, exc: Exception) -> None:
        """Surface an exception raised by a subscriber callback.

        Runs in the SSE thread, where re-raising would kill the stream for
        every other subscriber, so the failure is handed to the
        subscription's error hook, or logged when it has none.
        """
        if sub.on_error is None:
            logger.error(
                "subscriber callback failed for message %s on %s",
                msg.id,
                msg.channel,
                exc_info=exc,
            )
            return

        try:
            sub.on_error(msg, exc)
        except Exception as hook_exc:
            logger.error(
                "on_error hook failed for message %s on %s (original error: %r)",
                msg.id,
                msg.channel,
                exc,
                exc_info=hook_exc,
            )

    # ── Helpers ────────────────────────────────────────────────────

    @staticmethod
    def _retry_after_of(resp) -> float | None:
        """Read ``Retry-After`` from *resp*; a response without headers has none."""
        headers = getattr(resp, "headers", None)
        getter = getattr(headers, "get", None)
        if getter is None:
            return None
        return parse_retry_after(getter("Retry-After"))

    @staticmethod
    def _check_response(resp) -> None:
        """Raise MansioAPIError if the response indicates a failure."""
        if resp.status_code >= 400:
            try:
                error = resp.json() if resp.content else {}
            except Exception as exc:
                # A body that isn't JSON carries no message to relay, so
                # fall back to the generic text below.
                logger.debug("non-JSON error body from server: %s", exc)
                error = {}
            raise MansioAPIError(
                resp.status_code,
                error.get("message", "Request failed")
                if isinstance(error, dict)
                else "Request failed",
                retry_after=HttpTransport._retry_after_of(resp),
            )

    @staticmethod
    def _dict_to_msg(d: dict) -> Message:
        return Message(
            id=d["id"],
            channel=d["channel"],
            sender=d["sender"],
            msg_type=d["msg_type"],
            payload=d["payload"],
            timestamp=d["timestamp"],
            metadata=d.get("metadata"),
            parent_id=d.get("parent_id"),
            thread_id=d.get("thread_id"),
            intent=d.get("intent"),
        )

    def __repr__(self) -> str:
        auth = "auth" if self._token else "no-auth"
        return f"HttpTransport({self._base_url!r}, {auth})"
