"""Wire-level validation of the L4 consumption boundary (PR #570).

Only HTTP and the ``mansio-mcp`` stdio surface are observed. ``poll`` is the
consuming operation and pages with ``{messages, truncated}``; ``read`` is a
window query that never advances a subscription; ``check_unread`` reports
counts without advancing and names capped channels.
"""

from __future__ import annotations

import io
import threading
import time

import pytest
from _mcp_child import McpChild
from mansio import MansioServer
from mansio.adapters import HttpAdapter
from mansio.backends import MemoryBackend
from mansio.bus import Bus
from mansio.token_store import TokenStore
from mansio_client import MansioClient
from mansio_client.agent import watch
from mansio_client.delivery import AgentDelivery

A_ID = "claude-l4-1"
B_ID = "codex-l4-1"
_NS = "l4boundary"
LOG = f"project:{_NS}/log"


@pytest.fixture()
def boundary(mansio_server):
    """Two HTTP clients plus the URL and tokens for an MCP child."""
    url, token_store, _bus, _server = mansio_server
    tokens = {
        user_id: token_store.create_token(user_id=user_id, label=f"{user_id} l4")["token"]
        for user_id in (A_ID, B_ID)
    }
    a = MansioClient(url, A_ID, token=tokens[A_ID])
    b = MansioClient(url, B_ID, token=tokens[B_ID])
    try:
        a.namespace_create(_NS)
        a.namespace_acl_add(f"project:{_NS}", B_ID, "member")
        a.channel_create(LOG, stream_type="log")
        yield url, a, b, tokens
    finally:
        a.close()
        b.close()


def test_mansio_poll_pages_with_limit_and_truncated(boundary) -> None:
    url, _a, b, tokens = boundary
    for index in range(5):
        b.channel_send(LOG, f"m{index}")

    child = McpChild(url, A_ID, tokens[A_ID])
    try:
        child.initialize()

        first = child.tool("mansio_poll", {"channel": LOG, "limit": 2})
        assert set(first) == {"messages", "truncated"}, first
        assert first["truncated"] is True, first
        assert [m["payload"] for m in first["messages"]] == ["m0", "m1"], first

        second = child.tool("mansio_poll", {"channel": LOG, "limit": 2})
        assert second["truncated"] is True, second
        assert [m["payload"] for m in second["messages"]] == ["m2", "m3"], second

        third = child.tool("mansio_poll", {"channel": LOG, "limit": 2})
        assert third["truncated"] is False, third
        assert [m["payload"] for m in third["messages"]] == ["m4"], third

        fourth = child.tool("mansio_poll", {"channel": LOG, "limit": 2})
        assert fourth == {"messages": [], "truncated": False}, fourth
    finally:
        child.close()


def test_mansio_poll_selectors_keep_independent_positions(boundary) -> None:
    url, _a, b, tokens = boundary
    b.channel_send(LOG, "chat", msg_type="chat")
    b.channel_send(LOG, "task-fyi", msg_type="task", intent="FYI_ONLY")
    b.channel_send(LOG, "task-reply", msg_type="task", intent="REQUIRES_RESPONSE")

    child = McpChild(url, A_ID, tokens[A_ID])
    try:
        child.initialize()

        tasks = child.tool("mansio_poll", {"channel": LOG, "msg_type": "task"})
        assert tasks["truncated"] is False, tasks
        assert [m["payload"] for m in tasks["messages"]] == ["task-fyi", "task-reply"], tasks
        assert child.tool("mansio_poll", {"channel": LOG, "msg_type": "task"}) == {
            "messages": [],
            "truncated": False,
        }

        fyi = child.tool("mansio_poll", {"channel": LOG, "intent": "FYI_ONLY"})
        assert [m["payload"] for m in fyi["messages"]] == ["task-fyi"], fyi

        everything = child.tool("mansio_poll", {"channel": LOG})
        assert [m["payload"] for m in everything["messages"]] == [
            "chat",
            "task-fyi",
            "task-reply",
        ], everything
    finally:
        child.close()


def test_read_observes_and_poll_consumes(boundary) -> None:
    url, _a, b, tokens = boundary
    b.channel_send(LOG, "hello")

    child = McpChild(url, A_ID, tokens[A_ID])
    try:
        child.initialize()

        read = child.tool("mansio_read", {"channel": LOG})
        assert [m["payload"] for m in read] == ["hello"], read

        unread = child.tool("mansio_check_unread", {})
        assert unread["unread"].get(LOG) == 1, unread
        assert unread["capped"] == [], unread
        assert unread["total_unread"] >= 1, unread

        polled = child.tool("mansio_poll", {"channel": LOG})
        assert polled["truncated"] is False, polled
        assert [m["payload"] for m in polled["messages"]] == ["hello"], polled

        after = child.tool("mansio_check_unread", {})
        assert LOG not in after["unread"], after
        assert after["total_unread"] == 0, after
        assert after["capped"] == [], after

        assert child.tool("mansio_poll", {"channel": LOG}) == {
            "messages": [],
            "truncated": False,
        }
    finally:
        child.close()


def test_poll_at_server_max_query_limit_still_reports_truncation(tmp_path) -> None:
    """Real server clamp of limit+1 must not hide the remaining row."""
    token_store = TokenStore(str(tmp_path / "clamped-tokens.db"))
    bus = Bus(backend=MemoryBackend())
    adapter = HttpAdapter(host="127.0.0.1", port=0, token_store=token_store, max_query_limit=5)
    server = MansioServer(bus)
    server.add_adapter(adapter)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.3)
    try:
        host, port = adapter.address
        url = f"http://{host}:{port}"
        token = token_store.create_token(user_id=A_ID, label="l4 clamp")["token"]
        client = MansioClient(url, A_ID, token=token)
        try:
            client.namespace_create(_NS)
            client.channel_create(LOG, stream_type="log")
            for index in range(6):
                client.channel_send(LOG, f"m{index}")

            first = client.channel_poll_batch(LOG, include_own=True, limit=5)
            assert [m.payload for m in first.messages] == ["m0", "m1", "m2", "m3", "m4"]
            assert first.truncated is True
            assert first.next_position == first.messages[-1].id

            second = client.channel_poll_batch(LOG, include_own=True, limit=5)
            assert [m.payload for m in second.messages] == ["m5"]
            assert second.truncated is False
        finally:
            client.close()
    finally:
        server.shutdown()
        bus.close()


def test_skip_backlog_drains_the_watch_subscription(boundary) -> None:
    """Arm-at-head must drain the same subscription the watcher polls."""
    _url, a, b, _tokens = boundary
    a.channel_send(LOG, "own-backlog")
    b.channel_send(LOG, "peer-backlog")
    delivery = AgentDelivery(a)

    assert watch.skip_backlog(delivery, [LOG], stderr=io.StringIO()) is True
    assert watch._poll_once(delivery, [LOG], set(), io.StringIO()) == []

    b.channel_send(LOG, "new-message")
    found = watch._poll_once(delivery, [LOG], set(), io.StringIO())
    assert [message.payload for _, message in found] == ["new-message"]
