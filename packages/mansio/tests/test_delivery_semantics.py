"""Wire-level delivery semantics matrix (target architecture v2, section 09).

Pins the three delivery guarantees and the presentation boundary on today's
behaviour, before the client Delivery refactor (M6f):

- Pull: cursor-based, at most once per message.
- Queue: lease-based, at least once until acknowledged.
- Stream: push-based, advisory; pull still sees messages missed by a stream.
- Format: the MCP result shapes, which carry no delivery semantics.

Only HTTP and the MCP stdio surface are observed; no client internals are
touched, so the tests should survive the refactor.  Stream warning-frame
overflow (the drop counter under buffer pressure) is intentionally not
covered here.
"""

from __future__ import annotations

import threading
import time

import pytest
from _mcp_child import McpChild
from mansio_client import MansioClient
from mansio_core.types import Message

A_ID = "claude-demo-1"
B_ID = "codex-demo-1"
_NS = "delivery"
PULL_CHANNEL = f"project:{_NS}/pull-once"
READ_CHANNEL = f"project:{_NS}/read-only"
QUEUE_CHANNEL = f"project:{_NS}/queue-lane"
STREAM_CHANNEL = f"project:{_NS}/stream-lane"
EMPTY_CHANNEL = f"project:{_NS}/empty"
REQUEST_TIMEOUT = 10.0

# Lease is 1 s; wait a little past it without a long sleep.
LEASE_SECONDS = 1
LEASE_EXPIRY_WAIT_SECONDS = 1.3


@pytest.fixture()
def identities(mansio_server):
    """Two HTTP clients plus the URL and tokens for an MCP child."""
    url, token_store, _bus, _server = mansio_server
    tokens = {
        user_id: token_store.create_token(user_id=user_id, label=f"{user_id} delivery")["token"]
        for user_id in (A_ID, B_ID)
    }
    a = MansioClient(url, A_ID, token=tokens[A_ID])
    b = MansioClient(url, B_ID, token=tokens[B_ID])
    try:
        a.namespace_create(_NS)
        a.namespace_acl_add(f"project:{_NS}", B_ID, "member")
        for channel in (PULL_CHANNEL, READ_CHANNEL, STREAM_CHANNEL, EMPTY_CHANNEL):
            a.channel_create(channel, stream_type="log")
        a.channel_create(QUEUE_CHANNEL, stream_type="queue")
        yield url, a, b, tokens
    finally:
        a.close()
        b.close()


# ── 1. Pull: at most once ───────────────────────────────────────────


def test_pull_delivers_each_message_at_most_once(identities) -> None:
    url, _a, b, tokens = identities
    b.channel_send(PULL_CHANNEL, "one")
    b.channel_send(PULL_CHANNEL, "two")

    child = McpChild(url, A_ID, tokens[A_ID])
    try:
        child.initialize()

        first = child.tool("mansio_poll", {"channel": PULL_CHANNEL, "include_own": True})
        assert first["truncated"] is False, first
        assert [m["payload"] for m in first["messages"]] == ["one", "two"], first
        assert [m["sender"] for m in first["messages"]] == [B_ID, B_ID], first

        second = child.tool("mansio_poll", {"channel": PULL_CHANNEL, "include_own": True})
        assert second == {"messages": [], "truncated": False}, second

        # Read and check_unread observe without consuming; pull still sees it.
        b.channel_send(READ_CHANNEL, "read-me")
        read = child.tool("mansio_read", {"channel": READ_CHANNEL})
        assert [m["payload"] for m in read] == ["read-me"], read
        unread = child.tool("mansio_check_unread", {})
        assert unread["unread"].get(READ_CHANNEL) == 1, unread
        assert unread["total_unread"] >= 1, unread

        still_there = child.tool("mansio_poll", {"channel": READ_CHANNEL})
        assert [m["payload"] for m in still_there["messages"]] == ["read-me"], still_there

        consumed = child.tool("mansio_poll", {"channel": READ_CHANNEL})
        assert consumed == {"messages": [], "truncated": False}, consumed
    finally:
        child.close()


# ── 2. Queue: at least once ─────────────────────────────────────────


def test_queue_redelivers_until_acknowledged(identities) -> None:
    _url, a, b, _tokens = identities
    message_id = b.queue_publish(QUEUE_CHANNEL, "job")

    pending = a.queue_status(message_id)
    assert pending is not None
    assert pending["status"] == "unclaimed", pending
    assert pending["claimed_by"] is None, pending

    first = a.queue_claim(QUEUE_CHANNEL, lease_seconds=LEASE_SECONDS)
    assert first is not None
    assert first.id == message_id
    assert first.claimed_by == A_ID
    claimed = a.queue_status(message_id)
    assert claimed is not None
    assert claimed["status"] == "claimed", claimed
    assert claimed["claimed_by"] == A_ID, claimed
    assert claimed["lease_until"], claimed

    # The lease expires; an unacknowledged message goes to the next claimer.
    time.sleep(LEASE_EXPIRY_WAIT_SECONDS)
    second = b.queue_claim(QUEUE_CHANNEL, lease_seconds=LEASE_SECONDS)
    assert second is not None
    assert second.id == message_id, "an expired lease must redeliver the same message"
    re_claimed = b.queue_status(message_id)
    assert re_claimed is not None
    assert re_claimed["status"] == "claimed", re_claimed
    assert re_claimed["claimed_by"] == B_ID, re_claimed

    ack = b.queue_ack(message_id)
    assert ack is not None
    assert ack.status == "completed"
    completed = b.queue_status(message_id)
    assert completed is not None
    assert completed["status"] == "completed", completed
    assert completed["claimed_by"] == B_ID, completed

    assert a.queue_claim(QUEUE_CHANNEL, lease_seconds=LEASE_SECONDS) is None


# ── 3. Stream: advisory ─────────────────────────────────────────────


def test_stream_is_advisory_and_pull_sees_messages_missed_while_down(identities) -> None:
    _url, a, b, _tokens = identities
    received: list[Message] = []
    arrived = threading.Event()

    def on_message(message: Message) -> None:
        received.append(message)
        arrived.set()

    subscription = a.subscribe(STREAM_CHANNEL, on_message)
    try:
        # Let the SSE request connect before publishing; the stream is
        # advisory, so a message published before it is live would be missed
        # by design.  Same handshake as test_remote_transport's SSE test.
        time.sleep(0.5)
        b.channel_send(STREAM_CHANNEL, "streamed")
        assert arrived.wait(REQUEST_TIMEOUT), "the SSE stream did not push the message"
        assert [m.payload for m in received] == ["streamed"], received
    finally:
        a.unsubscribe(subscription)

    # With no stream open, the message still lands in the store and pull sees it.
    b.channel_send(STREAM_CHANNEL, "while-down")
    polled = a.channel_poll(STREAM_CHANNEL, include_own=True)
    assert "while-down" in [m.payload for m in polled], polled


# ── 4. Format boundary ───────────────────────────────────────────────


def test_format_boundary_keeps_wait_and_poll_shapes(identities) -> None:
    url, _a, _b, tokens = identities
    child = McpChild(url, A_ID, tokens[A_ID])
    try:
        child.initialize()

        wait = child.tool("mansio_wait", {"channel": EMPTY_CHANNEL, "timeout_seconds": 0})
        assert set(wait) == {"messages", "timed_out"}, wait
        assert wait == {"messages": [], "timed_out": True}, wait

        poll = child.tool("mansio_poll", {"channel": EMPTY_CHANNEL})
        assert poll == {"messages": [], "truncated": False}, poll
    finally:
        child.close()
