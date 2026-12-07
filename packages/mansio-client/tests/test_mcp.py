"""Tests for the MCP server module."""

from __future__ import annotations

import inspect
import json
import os
import unittest
from io import StringIO
from typing import Any, cast
from unittest.mock import MagicMock, patch

from mansio_client import MansioAPIError, MansioClient
from mansio_client.mcp import (
    _DISPATCH,
    _TOOLS,
    _call_tool,
    _handle_request,
    _ImplicitSession,
    _msg_to_dict,
    _SessionClients,
    _tool_agents,
    _tool_user_status,
    main,
    resolve_mcp_session,
    serve,
)
from mansio_client.subscriptions import PollBatch, UnreadReport
from mansio_core.types import (
    ALLOWED_PERMISSIONS,
    ACLEntry,
    ChannelMeta,
    ClaimResult,
    Message,
    UserPresence,
)


def _make_msg(**overrides: Any) -> Message:
    """Create a Message with sensible defaults."""
    defaults = {
        "id": "msg-1",
        "channel": "project:example/general",
        "sender": "user-a",
        "msg_type": "chat",
        "payload": "hello",
        "timestamp": "2026-01-01T00:00:00Z",
        "metadata": None,
        "parent_id": None,
        "thread_id": None,
        "intent": None,
    }
    defaults.update(overrides)
    return Message(**defaults)


def _make_acl_entry(**overrides: Any) -> ACLEntry:
    """Create an ACLEntry with sensible defaults."""
    defaults = {
        "channel": "project:example/general",
        "user_id": "user-a",
        "permission": "write",
        "granted_at": "2026-01-01T00:00:00Z",
        "granted_by": None,
    }
    defaults.update(overrides)
    return ACLEntry(**defaults)


class TestMsgToDict(unittest.TestCase):
    def test_basic(self) -> None:
        msg = _make_msg()
        d = _msg_to_dict(msg)
        assert d["id"] == "msg-1"
        assert d["payload"] == "hello"
        assert "metadata" not in d
        assert "parent_id" not in d

    def test_with_metadata_and_threading(self) -> None:
        msg = _make_msg(
            metadata={"key": "val"},
            parent_id="msg-0",
            thread_id="msg-0",
            intent="DIRECT_QUESTION",
        )
        d = _msg_to_dict(msg)
        assert d["metadata"] == {"key": "val"}
        assert d["parent_id"] == "msg-0"
        assert d["thread_id"] == "msg-0"
        assert d["intent"] == "DIRECT_QUESTION"


class TestHandleRequest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = MagicMock()

    def test_initialize(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {},
            },
        )
        assert resp is not None
        assert resp["id"] == 1
        result = resp["result"]
        assert "protocolVersion" in result
        assert "capabilities" in result
        assert "serverInfo" in result

    def test_initialized_notification(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            },
        )
        assert resp is None

    def test_ping(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "ping",
            },
        )
        assert resp is not None
        assert resp["result"] == {}

    def test_tools_list(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/list",
                "params": {},
            },
        )
        assert resp is not None
        tools = resp["result"]["tools"]
        assert len(tools) == len(_TOOLS)
        names = {t["name"] for t in tools}
        assert "mansio_send" in names
        assert "mansio_channels" in names

    def test_unknown_method(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "foo/bar",
            },
        )
        assert resp is not None
        assert "error" in resp
        assert resp["error"]["code"] == -32601

    def test_tools_call_success(self) -> None:
        self.client.channel_list.return_value = [
            "project:example/general",
            "project:example/random",
        ]
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "mansio_channels", "arguments": {}},
            },
        )
        assert resp is not None
        assert "result" in resp
        content = resp["result"]["content"]
        assert len(content) == 1
        assert content[0]["type"] == "text"
        data = json.loads(content[0]["text"])
        assert data == ["project:example/general", "project:example/random"]

    def test_tools_call_unknown_tool(self) -> None:
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "nonexistent", "arguments": {}},
            },
        )
        assert resp is not None
        assert "error" in resp
        assert resp["error"]["code"] == -32602

    def test_tools_call_runtime_error(self) -> None:
        self.client.channel_list.side_effect = ConnectionError("server down")
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "mansio_channels", "arguments": {}},
            },
        )
        assert resp is not None
        result = resp["result"]
        assert result["isError"] is True
        assert "server down" in result["content"][0]["text"]


class TestCallTool(unittest.TestCase):
    def setUp(self) -> None:
        self.client = MagicMock()

    def test_channels(self) -> None:
        self.client.channel_list.return_value = ["a", "b"]
        result = _call_tool(self.client, "mansio_channels", {})
        assert result == ["a", "b"]
        self.client.channel_list.assert_called_once_with(detail=False, include_system=False)

    def test_channels_include_system(self) -> None:
        self.client.channel_list.return_value = ["a", "_system:agents"]
        _call_tool(self.client, "mansio_channels", {"include_system": True})
        self.client.channel_list.assert_called_once_with(detail=False, include_system=True)

    def test_channels_detail(self) -> None:
        self.client.channel_list.return_value = [{"name": "a", "message_count": 5}]
        _result = _call_tool(self.client, "mansio_channels", {"detail": True})
        self.client.channel_list.assert_called_once_with(detail=True, include_system=False)

    def test_send(self) -> None:
        self.client.channel_send.return_value = "msg-42"
        result = _call_tool(
            self.client,
            "mansio_send",
            {
                "channel": "project:example/general",
                "content": "hello",
            },
        )
        assert result == {"message_id": "msg-42"}
        self.client.channel_send.assert_called_once_with(
            "project:example/general",
            "hello",
            msg_type="chat",
            metadata=None,
            parent_id=None,
            intent=None,
        )

    def test_send_with_metadata(self) -> None:
        self.client.channel_send.return_value = "msg-45"
        _call_tool(
            self.client,
            "mansio_send",
            {
                "channel": "project:example/general",
                "content": "hello",
                "metadata": {"correlation_id": "c-1", "priority": "high"},
            },
        )
        self.client.channel_send.assert_called_once_with(
            "project:example/general",
            "hello",
            msg_type="chat",
            metadata={"correlation_id": "c-1", "priority": "high"},
            parent_id=None,
            intent=None,
        )

    def test_send_with_parent(self) -> None:
        self.client.channel_send.return_value = "msg-43"
        _result = _call_tool(
            self.client,
            "mansio_send",
            {
                "channel": "project:example/general",
                "content": "reply",
                "parent_id": "msg-1",
                "msg_type": "note",
            },
        )
        self.client.channel_send.assert_called_once_with(
            "project:example/general",
            "reply",
            msg_type="note",
            metadata=None,
            parent_id="msg-1",
            intent=None,
        )

    def test_send_with_intent(self) -> None:
        self.client.channel_send.return_value = "msg-44"
        _result = _call_tool(
            self.client,
            "mansio_send",
            {
                "channel": "project:example/general",
                "content": "ping",
                "intent": "REQUIRES_RESPONSE",
            },
        )
        self.client.channel_send.assert_called_once_with(
            "project:example/general",
            "ping",
            msg_type="chat",
            metadata=None,
            parent_id=None,
            intent="REQUIRES_RESPONSE",
        )

    def test_read(self) -> None:
        self.client.channel_read.return_value = [_make_msg()]
        result = _call_tool(self.client, "mansio_read", {"channel": "project:example/general"})
        assert len(result) == 1
        assert result[0]["id"] == "msg-1"
        self.client.channel_read.assert_called_once_with(
            "project:example/general",
            limit=10,
            after=None,
            order="newest",
            thread_id=None,
            intent=None,
            msg_type=None,
            include_own=False,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_read_after_cursor(self) -> None:
        self.client.channel_read.return_value = []
        _call_tool(
            self.client,
            "mansio_read",
            {"channel": "project:example/general", "after": "msg-100"},
        )
        self.client.channel_read.assert_called_once_with(
            "project:example/general",
            limit=10,
            after="msg-100",
            order="newest",
            thread_id=None,
            intent=None,
            msg_type=None,
            include_own=False,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_read_with_thread(self) -> None:
        self.client.channel_read.return_value = []
        _call_tool(
            self.client,
            "mansio_read",
            {
                "channel": "dev",
                "thread_id": "msg-0",
                "limit": 5,
                "order": "oldest",
            },
        )
        self.client.channel_read.assert_called_once_with(
            "dev",
            limit=5,
            after=None,
            order="oldest",
            thread_id="msg-0",
            intent=None,
            msg_type=None,
            include_own=False,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_read_with_intent(self) -> None:
        self.client.channel_read.return_value = []
        _call_tool(
            self.client,
            "mansio_read",
            {
                "channel": "dev",
                "intent": "FYI_ONLY",
            },
        )
        self.client.channel_read.assert_called_once_with(
            "dev",
            limit=10,
            after=None,
            order="newest",
            thread_id=None,
            intent="FYI_ONLY",
            msg_type=None,
            include_own=False,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_read_with_include_own(self) -> None:
        self.client.channel_read.return_value = []
        _call_tool(
            self.client,
            "mansio_read",
            {"channel": "dev", "include_own": True},
        )
        self.client.channel_read.assert_called_once_with(
            "dev",
            limit=10,
            after=None,
            order="newest",
            thread_id=None,
            intent=None,
            msg_type=None,
            include_own=True,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_poll(self) -> None:
        self.client.channel_poll_batch.return_value = PollBatch(
            messages=[_make_msg()], truncated=False, next_position="msg-1"
        )
        result = _call_tool(self.client, "mansio_poll", {"channel": "project:example/general"})
        assert len(result["messages"]) == 1
        assert result["truncated"] is False
        self.client.channel_poll_batch.assert_called_once_with(
            "project:example/general",
            include_own=False,
            limit=100,
            msg_type=None,
            thread_id=None,
            intent=None,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_poll_with_include_own(self) -> None:
        self.client.channel_poll_batch.return_value = PollBatch(
            messages=[], truncated=True, next_position=""
        )
        result = _call_tool(
            self.client,
            "mansio_poll",
            {"channel": "project:example/general", "include_own": True},
        )
        assert result["truncated"] is True
        self.client.channel_poll_batch.assert_called_once_with(
            "project:example/general",
            include_own=True,
            limit=100,
            msg_type=None,
            thread_id=None,
            intent=None,
            kind=None,
            project=None,
            task=None,
            assignee=None,
            reviewer=None,
            schema_version=None,
        )

    def test_read_forwards_tag_filters(self) -> None:
        self.client.channel_read.return_value = []
        _call_tool(
            self.client,
            "mansio_read",
            {
                "channel": "project:example/general",
                "kind": "task",
                "project": "mansio",
                "task": "01a2",
                "assignee": "alice",
                "reviewer": "bob",
                "schema_version": 1,
            },
        )
        self.client.channel_read.assert_called_once_with(
            "project:example/general",
            limit=10,
            after=None,
            order="newest",
            thread_id=None,
            intent=None,
            msg_type=None,
            include_own=False,
            kind="task",
            project="mansio",
            task="01a2",
            assignee="alice",
            reviewer="bob",
            schema_version=1,
        )

    def test_queue_publish(self) -> None:
        self.client.queue_publish.return_value = "msg-q1"
        result = _call_tool(
            self.client,
            "mansio_queue_publish",
            {"channel": "work", "content": "do it"},
        )
        assert result == {"message_id": "msg-q1"}
        self.client.queue_publish.assert_called_once_with(
            "work", "do it", msg_type="task", metadata=None
        )

    def test_queue_publish_with_metadata(self) -> None:
        self.client.queue_publish.return_value = "msg-q1"
        _call_tool(
            self.client,
            "mansio_queue_publish",
            {
                "channel": "work",
                "content": "do it",
                "msg_type": "job",
                "metadata": {"priority": "high"},
            },
        )
        self.client.queue_publish.assert_called_once_with(
            "work", "do it", msg_type="job", metadata={"priority": "high"}
        )

    def test_queue_claim(self) -> None:
        self.client.queue_claim.return_value = ClaimResult(
            message=_make_msg(id="msg-q1", channel="work"),
            status="claimed",
            claimed_by="user-a",
            claimed_at="2026-01-01T00:00:00Z",
        )
        result = _call_tool(
            self.client,
            "mansio_queue_claim",
            {"channel": "work", "lease_seconds": 45},
        )
        assert result["status"] == "claimed"
        assert result["message"]["id"] == "msg-q1"
        assert result["claimed_by"] == "user-a"
        assert result["claimed_at"] == "2026-01-01T00:00:00Z"
        assert "lease_until" not in result
        self.client.queue_claim.assert_called_once_with("work", lease_seconds=45)

    def test_queue_claim_forwards_selectors_and_acked_at(self) -> None:
        self.client.queue_claim.return_value = ClaimResult(
            message=_make_msg(id="msg-q2", channel="work"),
            status="completed",
            claimed_by="user-a",
            claimed_at="2026-01-01T00:00:00Z",
            acked_at="2026-01-01T00:05:00Z",
        )
        result = _call_tool(
            self.client,
            "mansio_queue_claim",
            {"channel": "work", "message_id": "msg-q2", "assignee": "user-a"},
        )
        assert result["acked_at"] == "2026-01-01T00:05:00Z"
        self.client.queue_claim.assert_called_once_with(
            "work", lease_seconds=300, message_id="msg-q2", assignee="user-a"
        )

    def test_queue_claim_selectors_are_optional_in_the_schema(self) -> None:
        schema = next(t for t in _TOOLS if t["name"] == "mansio_queue_claim")["inputSchema"]
        assert schema["required"] == ["channel"]
        assert {"message_id", "assignee"} <= set(schema["properties"])

    def test_queue_claim_empty(self) -> None:
        self.client.queue_claim.return_value = None
        result = _call_tool(self.client, "mansio_queue_claim", {"channel": "work"})
        assert result is None
        self.client.queue_claim.assert_called_once_with("work", lease_seconds=300)

    def test_queue_ack(self) -> None:
        self.client.queue_ack.return_value = ClaimResult(
            message=_make_msg(id="msg-q1", channel="work"),
            status="completed",
            claimed_by="user-a",
            claimed_at="2026-01-01T00:00:00Z",
        )
        result = _call_tool(self.client, "mansio_queue_ack", {"message_id": "msg-q1"})
        assert result["status"] == "completed"
        assert result["message"]["id"] == "msg-q1"
        self.client.queue_ack.assert_called_once_with("msg-q1")

    def test_queue_status(self) -> None:
        self.client.queue_status.return_value = {
            "status": "claimed",
            "claimed_by": "user-a",
        }
        result = _call_tool(self.client, "mansio_queue_status", {"message_id": "msg-q1"})
        assert result == {"status": "claimed", "claimed_by": "user-a"}
        self.client.queue_status.assert_called_once_with("msg-q1")

    def test_dm_send(self) -> None:
        self.client.dm_send.return_value = "dm-1"
        result = _call_tool(
            self.client,
            "mansio_dm_send",
            {
                "to_user": "user-b",
                "content": "hi",
            },
        )
        assert result == {"message_id": "dm-1"}

    def test_dm_read(self) -> None:
        self.client.dm_read.return_value = [_make_msg()]
        result = _call_tool(
            self.client,
            "mansio_dm_read",
            {
                "with_user": "user-b",
            },
        )
        assert len(result) == 1

    def test_note(self) -> None:
        self.client.note_write.return_value = "note-1"
        result = _call_tool(
            self.client,
            "mansio_note",
            {
                "content": "remember this",
                "tags": ["todo"],
            },
        )
        assert result == {"message_id": "note-1"}
        self.client.note_write.assert_called_once_with("remember this", tags=["todo"])

    def test_note_read(self) -> None:
        self.client.note_read.return_value = [_make_msg(msg_type="note")]
        result = _call_tool(self.client, "mansio_note_read", {"tags": ["todo"]})
        assert len(result) == 1

    def test_memory_store(self) -> None:
        self.client.memory_store.return_value = "mem-1"
        result = _call_tool(
            self.client,
            "mansio_memory_store",
            {
                "content": "important fact",
            },
        )
        assert result == {"message_id": "mem-1"}

    def test_memory_recall(self) -> None:
        self.client.memory_recall.return_value = [_make_msg(msg_type="memory")]
        result = _call_tool(self.client, "mansio_memory_recall", {"query": "fact"})
        assert len(result) == 1

    def test_thought(self) -> None:
        self.client.thought_record.return_value = "thought-1"
        result = _call_tool(
            self.client,
            "mansio_thought",
            {
                "content": "pondering",
                "thinking_mode": "reasoning",
                "focus_area": "design",
            },
        )
        assert result == {"message_id": "thought-1"}
        self.client.thought_record.assert_called_once_with(
            "pondering", thinking_mode="reasoning", focus_area="design"
        )

    def test_thought_read(self) -> None:
        self.client.thought_read.return_value = [_make_msg(msg_type="thought")]
        result = _call_tool(self.client, "mansio_thought_read", {"limit": 3})
        assert len(result) == 1
        self.client.thought_read.assert_called_once_with(limit=3)

    def test_broadcast_list(self) -> None:
        self.client.broadcast_list.return_value = ["news", "releases"]
        result = _call_tool(self.client, "mansio_broadcast_list", {})
        assert result == ["news", "releases"]
        self.client.broadcast_list.assert_called_once_with()

    def test_broadcast_read(self) -> None:
        self.client.broadcast_read.return_value = [_make_msg()]
        result = _call_tool(self.client, "mansio_broadcast_read", {"topic": "news", "limit": 5})
        assert len(result) == 1
        self.client.broadcast_read.assert_called_once_with("news", limit=5)

    def test_check_unread(self) -> None:
        self.client.check_unread_report.return_value = UnreadReport(
            unread={"project:example/general": 2, "project:example/dev": 1},
            capped=[],
        )
        result = _call_tool(self.client, "mansio_check_unread", {})
        assert result == {
            "unread": {"project:example/general": 2, "project:example/dev": 1},
            "total_unread": 3,
            "capped": [],
        }
        self.client.check_unread_report.assert_called_once_with(include_own=False)

    def test_check_unread_include_own(self) -> None:
        self.client.check_unread_report.return_value = UnreadReport(
            unread={"project:example/general": 1}, capped=["project:example/general"]
        )
        result = _call_tool(self.client, "mansio_check_unread", {"include_own": True})
        assert result == {
            "unread": {"project:example/general": 1},
            "total_unread": 1,
            "capped": ["project:example/general"],
        }
        self.client.check_unread_report.assert_called_once_with(include_own=True)

    def test_notifications(self) -> None:
        self.client.notification_check.return_value = [_make_msg()]
        result = _call_tool(self.client, "mansio_notifications", {})
        assert len(result) == 1
        self.client.notification_check.assert_called_once_with()

    def test_user_status(self) -> None:
        self.client.user_status.return_value = UserPresence(
            user_id="user-a",
            status="online",
            last_seen="2026-01-01T00:00:00Z",
            metadata={"display_name": "Agent A"},
        )
        result = _call_tool(self.client, "mansio_user_status", {"user_id": "user-a"})
        assert result["user_id"] == "user-a"
        assert result["status"] == "online"
        assert result["metadata"]["display_name"] == "Agent A"
        self.client.user_status.assert_called_once_with(
            "user-a", timeout_seconds=120, session_id=None
        )

    def test_user_status_unknown(self) -> None:
        self.client.user_status.return_value = None
        result = _call_tool(self.client, "mansio_user_status", {"user_id": "ghost"})
        assert result is None

    def test_agents(self) -> None:
        self.client.users.return_value = [
            UserPresence(
                user_id="user-a",
                status="online",
                last_seen="2026-01-01T00:00:00Z",
                metadata={"display_name": "Agent A"},
            ),
        ]
        result = _call_tool(self.client, "mansio_agents", {})
        assert len(result) == 1
        assert result[0]["user_id"] == "user-a"
        assert result[0]["metadata"]["display_name"] == "Agent A"

    def test_heartbeat(self) -> None:
        result = _call_tool(self.client, "mansio_heartbeat", {})
        assert result == {"status": "ok"}
        # No metadata given: the client sends its auto-collected fields.
        self.client.heartbeat.assert_called_once_with()

    def test_heartbeat_with_explicit_null_clears(self) -> None:
        _call_tool(self.client, "mansio_heartbeat", {"metadata": None})
        self.client.heartbeat.assert_called_once_with(metadata=None)

    def test_heartbeat_with_metadata(self) -> None:
        result = _call_tool(self.client, "mansio_heartbeat", {"metadata": {"status": "busy"}})
        assert result == {"status": "ok"}
        self.client.heartbeat.assert_called_once_with(metadata={"status": "busy"})

    def test_channel_create(self) -> None:
        self.client.channel_create.return_value = {
            "name": "test-ch",
            "owner": "user-a",
            "visibility": "public",
            "created_at": "2026-01-01T00:00:00Z",
        }
        result = _call_tool(self.client, "mansio_channel_create", {"name": "test-ch"})
        assert result["name"] == "test-ch"
        self.client.channel_create.assert_called_once_with("test-ch", visibility="public")

    def test_channel_create_private(self) -> None:
        self.client.channel_create.return_value = {
            "name": "secret",
            "owner": "user-a",
            "visibility": "private",
            "created_at": "2026-01-01T00:00:00Z",
        }
        result = _call_tool(
            self.client,
            "mansio_channel_create",
            {"name": "secret", "visibility": "private"},
        )
        assert result["visibility"] == "private"
        self.client.channel_create.assert_called_once_with("secret", visibility="private")

    def test_channel_delete(self) -> None:
        self.client.channel_delete.return_value = 5
        result = _call_tool(self.client, "mansio_channel_delete", {"name": "old-ch"})
        assert result == {"deleted": 5}
        self.client.channel_delete.assert_called_once_with("old-ch")

    def test_channel_meta(self) -> None:
        self.client.channel_meta.return_value = ChannelMeta(
            name="ops",
            owner="alice",
            visibility="private",
            created_at="2026-01-01T00:00:00Z",
        )
        result = _call_tool(self.client, "mansio_channel_meta", {"channel": "ops"})
        assert result == {
            "name": "ops",
            "owner": "alice",
            "visibility": "private",
            "created_at": "2026-01-01T00:00:00Z",
        }
        self.client.channel_meta.assert_called_once_with("ops")

    def test_channel_meta_404_surfaces_as_api_error(self) -> None:
        self.client.channel_meta.side_effect = MansioAPIError(404, "Channel 'ops' not found")
        resp = _handle_request(
            self.client,
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "mansio_channel_meta",
                    "arguments": {"channel": "ops"},
                },
            },
        )
        assert resp is not None
        assert resp["result"]["isError"] is True
        assert "not found" in resp["result"]["content"][0]["text"]
        self.client.channel_meta.assert_called_once_with("ops")

    def test_message_delete(self) -> None:
        self.client.message_delete.return_value = True
        result = _call_tool(self.client, "mansio_message_delete", {"message_id": "msg-99"})
        assert result == {"status": "ok"}
        self.client.message_delete.assert_called_once_with("msg-99")

    def test_acl_get(self) -> None:
        self.client.acl_get.return_value = [
            _make_acl_entry(user_id="user-a", permission="admin"),
            _make_acl_entry(user_id="user-b", permission="read"),
        ]
        result = _call_tool(self.client, "mansio_acl_get", {"channel": "project:example/general"})
        assert len(result) == 2
        assert result[0]["user_id"] == "user-a"
        assert result[0]["permission"] == "admin"
        self.client.acl_get.assert_called_once_with("project:example/general")

    def test_acl_set(self) -> None:
        self.client.acl_set.return_value = 2
        result = _call_tool(
            self.client,
            "mansio_acl_set",
            {
                "channel": "project:example/general",
                "entries": [
                    {"user_id": "user-a", "permission": "admin"},
                    {"user_id": "user-b"},
                ],
            },
        )
        assert result == {"status": "ok", "count": 2}

    def test_acl_add(self) -> None:
        self.client.acl_add.return_value = _make_acl_entry(user_id="user-b", permission="write")
        result = _call_tool(
            self.client,
            "mansio_acl_add",
            {"channel": "project:example/general", "user_id": "user-b", "permission": "write"},
        )
        assert result["user_id"] == "user-b"
        assert result["permission"] == "write"
        self.client.acl_add.assert_called_once_with("project:example/general", "user-b", "write")

    def test_acl_remove(self) -> None:
        self.client.acl_remove.return_value = True
        result = _call_tool(
            self.client,
            "mansio_acl_remove",
            {"channel": "project:example/general", "user_id": "user-b"},
        )
        assert result == {"status": "ok"}
        self.client.acl_remove.assert_called_once_with("project:example/general", "user-b")

    def test_registry_lookup(self) -> None:
        self.client.registry_lookup.return_value = True
        result = _call_tool(self.client, "mansio_registry_lookup", {"user_id": "user-a"})
        assert result == {"user_id": "user-a", "found": True}
        self.client.registry_lookup.assert_called_once_with("user-a")

    def test_registry_lookup_not_found(self) -> None:
        self.client.registry_lookup.return_value = False
        result = _call_tool(self.client, "mansio_registry_lookup", {"user_id": "ghost"})
        assert result == {"user_id": "ghost", "found": False}

    def test_unknown_tool(self) -> None:
        with self.assertRaises(ValueError, msg="Unknown tool: bogus"):
            _call_tool(self.client, "bogus", {})


class TestToolDefinitions(unittest.TestCase):
    """Validate tool schema structure."""

    def test_all_tools_have_required_fields(self) -> None:
        for tool in _TOOLS:
            assert "name" in tool, f"Tool missing name: {tool}"
            assert "description" in tool, f"Tool {tool['name']} missing description"
            assert "inputSchema" in tool, f"Tool {tool['name']} missing inputSchema"
            schema = tool["inputSchema"]
            assert schema.get("type") == "object", (
                f"Tool {tool['name']} inputSchema type must be 'object'"
            )
            assert "properties" in schema, f"Tool {tool['name']} missing properties"

    def test_unique_names(self) -> None:
        names = [t["name"] for t in _TOOLS]
        assert len(names) == len(set(names)), f"Duplicate tool names: {names}"

    def test_observation_tools_present(self) -> None:
        names = {t["name"] for t in _TOOLS}
        expected = {
            "mansio_thought",
            "mansio_thought_read",
            "mansio_broadcast_list",
            "mansio_broadcast_read",
            "mansio_check_unread",
            "mansio_notifications",
            "mansio_user_status",
        }
        assert expected <= names

    def test_send_schema_has_optional_metadata(self) -> None:
        tool = next(t for t in _TOOLS if t["name"] == "mansio_send")
        schema = tool["inputSchema"]
        assert schema["properties"]["metadata"]["type"] == "object"
        assert "metadata" not in schema.get("required", [])

    def test_read_schema_has_optional_after(self) -> None:
        tool = next(t for t in _TOOLS if t["name"] == "mansio_read")
        schema = tool["inputSchema"]
        assert schema["properties"]["after"]["type"] == "string"
        assert "after" not in schema.get("required", [])

    def test_channel_meta_schema_requires_channel(self) -> None:
        tool = next(t for t in _TOOLS if t["name"] == "mansio_channel_meta")
        schema = tool["inputSchema"]
        assert list(schema["properties"]) == ["channel"]
        assert schema["required"] == ["channel"]

    def test_heartbeat_schema_has_optional_metadata(self) -> None:
        tool = next(t for t in _TOOLS if t["name"] == "mansio_heartbeat")
        schema = tool["inputSchema"]
        # null is allowed so a client can clear the stored metadata.
        assert schema["properties"]["metadata"]["type"] == ["object", "null"]
        assert "required" not in schema

    def test_check_unread_schema_has_optional_include_own(self) -> None:
        tool = next(t for t in _TOOLS if t["name"] == "mansio_check_unread")
        schema = tool["inputSchema"]
        prop = schema["properties"]["include_own"]
        assert prop["type"] == "boolean"
        assert prop["default"] is False
        assert "include_own" not in schema.get("required", [])

    def test_every_tool_is_dispatchable(self) -> None:
        assert {t["name"] for t in _TOOLS} == set(_DISPATCH)


class TestAclPermissionVocabulary(unittest.TestCase):
    """MCP ACL schemas use the shared verb/preset vocabulary."""

    @staticmethod
    def _tool(name: str) -> dict[str, Any]:
        return next(t for t in _TOOLS if t["name"] == name)

    def test_acl_add_enum_matches_shared_set(self) -> None:
        enum = self._tool("mansio_acl_add")["inputSchema"]["properties"]["permission"]["enum"]
        assert enum == sorted(ALLOWED_PERMISSIONS)

    def test_acl_set_enum_matches_shared_set(self) -> None:
        enum = self._tool("mansio_acl_set")["inputSchema"]["properties"]["entries"]["items"][
            "properties"
        ]["permission"]["enum"]
        assert enum == sorted(ALLOWED_PERMISSIONS)

    def test_descriptions_name_presets(self) -> None:
        for name in ("mansio_acl_add", "mansio_acl_set"):
            description = self._tool(name)["description"]
            assert "viewer/member/owner" in description

    def test_bogus_value_surfaces_as_api_error(self) -> None:
        client = MagicMock()
        client.acl_add.side_effect = MansioAPIError(400, "invalid permission")
        resp = _handle_request(
            client,
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "mansio_acl_add",
                    "arguments": {
                        "channel": "project:example/general",
                        "user_id": "user-a",
                        "permission": "bogus",
                    },
                },
            },
        )
        assert resp is not None
        assert resp["result"]["isError"] is True
        assert "invalid permission" in resp["result"]["content"][0]["text"]


class TestQueueToolSchemas(unittest.TestCase):
    """Queue tool schemas mirror the client method signatures."""

    CASES = [
        ("mansio_queue_publish", "queue_publish"),
        ("mansio_queue_claim", "queue_claim"),
        ("mansio_queue_ack", "queue_ack"),
        ("mansio_queue_status", "queue_status"),
    ]

    def test_queue_tools_are_dispatchable(self) -> None:
        for tool_name, _ in self.CASES:
            assert tool_name in _DISPATCH

    def test_schema_arguments_match_client_method(self) -> None:
        tools = {t["name"]: t for t in _TOOLS}
        for tool_name, method_name in self.CASES:
            parameters = inspect.signature(getattr(MansioClient, method_name)).parameters
            expected = [name for name in parameters if name != "self"]
            props = list(tools[tool_name]["inputSchema"]["properties"])
            assert props == expected, tool_name


class TestServeLoop(unittest.TestCase):
    """Integration test for the stdio serve loop."""

    @patch("mansio_client.mcp.MansioClient")
    def test_serve_processes_lines(self, mock_cls: MagicMock) -> None:
        mock_client = MagicMock()
        mock_cls.return_value = mock_client

        input_lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n",
        ]
        stdin = StringIO("".join(input_lines))
        stdout = StringIO()

        with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
            serve("http://localhost:8742", "test-agent", token="mst-xxx")

        output = stdout.getvalue().strip().split("\n")
        assert len(output) == 2

        ping_resp = json.loads(output[0])
        assert ping_resp["id"] == 1
        assert ping_resp["result"] == {}

        list_resp = json.loads(output[1])
        assert list_resp["id"] == 2
        assert "tools" in list_resp["result"]

        mock_client.close.assert_called_once()

    @patch("mansio_client.mcp.MansioClient")
    def test_serve_handles_parse_error(self, mock_cls: MagicMock) -> None:
        mock_cls.return_value = MagicMock()

        stdin = StringIO("not json\n")
        stdout = StringIO()

        with patch("sys.stdin", stdin), patch("sys.stdout", stdout):
            serve("http://localhost:8742", "test-agent")

        output = stdout.getvalue().strip()
        resp = json.loads(output)
        assert resp["error"]["code"] == -32700


class TestMain(unittest.TestCase):
    """The mansio-mcp entry point resolves settings from flags and env."""

    @patch("mansio_client.mcp.serve")
    def test_flags(self, mock_serve: MagicMock) -> None:
        argv = [
            "mansio-mcp",
            "--url",
            "http://localhost:8742",
            "--user-id",
            "flag-agent",
            "--token",
            "mst-flag",
        ]
        with patch("sys.argv", argv), patch.dict(os.environ, {}, clear=True):
            main()

        mock_serve.assert_called_once_with(
            "http://localhost:8742",
            "flag-agent",
            token="mst-flag",
            display_name=None,
            session_id=None,
        )

    @patch("mansio_client.mcp.serve")
    def test_env_fallback(self, mock_serve: MagicMock) -> None:
        env = {
            "MANSIO_URL": "http://localhost:8742",
            "MANSIO_USER_ID": "env-agent",
            "MANSIO_TOKEN": "mst-env",
            "MANSIO_DISPLAY_NAME": "Env Agent",
            "MANSIO_SESSION_ID": "env-session",
        }
        with patch("sys.argv", ["mansio-mcp"]), patch.dict(os.environ, env, clear=True):
            main()

        mock_serve.assert_called_once_with(
            "http://localhost:8742",
            "env-agent",
            token="mst-env",
            display_name="Env Agent",
            session_id="env-session",
        )

    @patch("mansio_client.mcp.serve")
    def test_flags_override_env(self, mock_serve: MagicMock) -> None:
        env = {"MANSIO_URL": "http://env:8742", "MANSIO_USER_ID": "env-agent"}
        argv = ["mansio-mcp", "--user-id", "flag-agent"]
        with patch("sys.argv", argv), patch.dict(os.environ, env, clear=True):
            main()

        mock_serve.assert_called_once_with(
            "http://env:8742", "flag-agent", token=None, display_name=None, session_id=None
        )

    @patch("mansio_client.mcp.serve")
    def test_legacy_agent_id_env(self, mock_serve: MagicMock) -> None:
        env = {
            "MANSIO_URL": "http://localhost:8742",
            "MANSIO_AGENT_ID": "legacy-agent",
        }
        with (
            patch("sys.argv", ["mansio-mcp"]),
            patch.dict(os.environ, env, clear=True),
            self.assertWarns(DeprecationWarning),
        ):
            main()

        mock_serve.assert_called_once_with(
            "http://localhost:8742", "legacy-agent", token=None, display_name=None, session_id=None
        )

    @patch("mansio_client.mcp.serve")
    def test_missing_required_settings_exits(self, mock_serve: MagicMock) -> None:
        with (
            patch("sys.argv", ["mansio-mcp"]),
            patch.dict(os.environ, {}, clear=True),
            self.assertRaises(SystemExit) as ctx,
        ):
            main()

        assert ctx.exception.code == 2
        mock_serve.assert_not_called()


class TestPresenceTools:
    """The stable presence tools stay one row per user."""

    def test_agents_collapses_sessions_preferring_online(self) -> None:
        rows = [
            UserPresence(
                user_id="alice",
                status="offline",
                last_seen="2026-01-02T00:00:00Z",
                session_id="s1",
            ),
            UserPresence(
                user_id="alice",
                status="online",
                last_seen="2026-01-01T00:00:00Z",
                session_id="s2",
            ),
            UserPresence(
                user_id="bob",
                status="offline",
                last_seen="2026-01-03T00:00:00Z",
                session_id="",
            ),
        ]

        class _Client:
            def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
                return rows

        agents = _tool_agents(cast(Any, _Client()), {"timeout_seconds": 120})

        assert [agent["user_id"] for agent in agents] == ["alice", "bob"]
        assert agents[0]["status"] == "online"
        assert set(agents[0]) == {"user_id", "status", "last_seen", "metadata", "sessions"}
        assert agents[0]["sessions"] == [
            {
                "session_id": "s1",
                "status": "offline",
                "last_seen": "2026-01-02T00:00:00Z",
                "metadata": None,
            },
            {
                "session_id": "s2",
                "status": "online",
                "last_seen": "2026-01-01T00:00:00Z",
                "metadata": None,
            },
        ]
        assert set(agents[1]) == {"user_id", "status", "last_seen", "metadata"}

    def test_agents_lists_sessions_beside_the_user_level_row(self) -> None:
        rows = [
            UserPresence(
                user_id="carol",
                status="offline",
                last_seen="2026-01-03T00:00:00Z",
                session_id="session-b",
            ),
            UserPresence(
                user_id="carol",
                status="online",
                last_seen="2026-01-02T00:00:00Z",
                session_id="session-a",
            ),
            UserPresence(
                user_id="carol",
                status="offline",
                last_seen="2026-01-01T00:00:00Z",
                session_id="",
            ),
        ]

        class _Client:
            def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
                return rows

        agents = _tool_agents(cast(Any, _Client()), {})

        assert len(agents) == 1
        assert agents[0]["status"] == "online"
        assert [session["session_id"] for session in agents[0]["sessions"]] == [
            "session-a",
            "session-b",
        ]

    def test_user_status_forwards_the_session(self) -> None:
        client = MagicMock()
        client.user_status.return_value = UserPresence(
            user_id="alice",
            status="online",
            last_seen="2026-01-01T00:00:00Z",
            session_id="s1",
        )

        _tool_user_status(client, {"user_id": "alice", "session_id": "s1"})

        client.user_status.assert_called_once_with("alice", timeout_seconds=120, session_id="s1")


class TestMcpSession(unittest.TestCase):
    """The MCP process derives the runtime session from env or the handoff."""

    def test_claude_session_variable_is_used(self) -> None:
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "claude-session"}, clear=True):
            assert resolve_mcp_session() == "claude-session"

    def test_codex_session_variables_are_used(self) -> None:
        env = {"CODEX_SESSION_ID": "codex-session", "CODEX_THREAD_ID": "codex-thread"}
        with patch.dict(os.environ, env, clear=True):
            assert resolve_mcp_session() == "codex-session"

    def test_codex_thread_id_is_the_older_fallback(self) -> None:
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "codex-thread"}, clear=True):
            assert resolve_mcp_session() == "codex-thread"

    def test_codex_handoff_is_used_when_env_is_empty(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "mansio_client.mcp.resolve_codex_session", return_value="handoff-session"
            ) as handoff,
        ):
            assert resolve_mcp_session() == "handoff-session"
        handoff.assert_called_once_with()

    def test_environment_wins_over_the_handoff(self) -> None:
        env = {"CODEX_THREAD_ID": "env-session"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch("mansio_client.mcp.resolve_codex_session") as handoff,
        ):
            assert resolve_mcp_session() == "env-session"
        handoff.assert_not_called()

    def test_a_failing_handoff_degrades_to_no_session(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("mansio_client.mcp.resolve_codex_session", side_effect=OSError("bad record")),
        ):
            assert resolve_mcp_session() is None

    def test_mansio_session_wins(self) -> None:
        env = {"MANSIO_SESSION_ID": "explicit", "CLAUDE_CODE_SESSION_ID": "claude-session"}
        with patch.dict(os.environ, env, clear=True):
            assert resolve_mcp_session() == "explicit"

    def test_explicit_argument_wins(self) -> None:
        with patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "claude-session"}, clear=True):
            assert resolve_mcp_session("tool-session") == "tool-session"

    def test_invalid_explicit_argument_raises(self) -> None:
        with self.assertRaises(ValueError):
            resolve_mcp_session("not valid")


class TestImplicitSession(unittest.TestCase):
    """The lazy resolver retries until the runtime advertises a session."""

    def test_missing_initial_value_is_retried_until_found(self) -> None:
        with patch(
            "mansio_client.mcp.resolve_mcp_session",
            side_effect=[None, "later-session", "unused"],
        ) as resolve:
            implicit = _ImplicitSession()
            assert implicit.get() is None
            assert implicit.get() == "later-session"
            assert implicit.get() == "later-session"
        assert resolve.call_count == 2

    def test_initial_value_skips_resolution(self) -> None:
        with patch("mansio_client.mcp.resolve_mcp_session") as resolve:
            implicit = _ImplicitSession("startup-session")
            assert implicit.get() == "startup-session"
        resolve.assert_not_called()


class TestCallerSession(unittest.TestCase):
    """The optional session_id on the delivery tools names the caller."""

    CALLER_TOOLS = (
        "mansio_read",
        "mansio_poll",
        "mansio_wait",
        "mansio_check_unread",
        "mansio_heartbeat",
        "mansio_dm_read",
    )

    def test_caller_tools_accept_an_optional_session_id(self) -> None:
        tools = {tool["name"]: tool for tool in _TOOLS}
        for name in self.CALLER_TOOLS:
            schema = tools[name]["inputSchema"]
            assert "session_id" in schema["properties"], name
            assert "session_id" not in schema.get("required", []), name
            assert schema["properties"]["session_id"]["type"] == "string", name

    def test_a_caller_session_switches_the_client(self) -> None:
        base = MagicMock()
        base.session_id = None
        session_client = MagicMock()
        session_client.channel_poll_batch.return_value = PollBatch(
            messages=[_make_msg()], truncated=False, next_position="msg-1"
        )
        factory = MagicMock(return_value=session_client)

        result = _call_tool(
            base,
            "mansio_poll",
            {"channel": "project:example/general", "session_id": "hook-session"},
            client_factory=factory,
        )

        factory.assert_called_once_with("hook-session")
        base.channel_poll_batch.assert_not_called()
        session_client.channel_poll_batch.assert_called_once()
        assert session_client.channel_poll_batch.call_args.args == ("project:example/general",)
        assert session_client.channel_poll_batch.call_args.kwargs["include_own"] is False
        assert result["messages"][0]["id"] == "msg-1"

    def test_implicit_session_switches_the_client(self) -> None:
        base = MagicMock()
        base.session_id = None
        session_client = MagicMock()
        session_client.channel_poll_batch.return_value = PollBatch(
            messages=[], truncated=False, next_position=""
        )
        factory = MagicMock(return_value=session_client)

        _call_tool(
            base,
            "mansio_poll",
            {"channel": "project:example/general"},
            client_factory=factory,
            implicit_session=lambda: "implicit-session",
        )

        factory.assert_called_once_with("implicit-session")
        base.channel_poll_batch.assert_not_called()

    def test_explicit_session_beats_the_implicit_one(self) -> None:
        base = MagicMock()
        base.session_id = None
        session_client = MagicMock()
        session_client.channel_poll_batch.return_value = PollBatch(
            messages=[], truncated=False, next_position=""
        )
        factory = MagicMock(return_value=session_client)
        implicit = MagicMock(return_value="implicit-session")

        _call_tool(
            base,
            "mansio_poll",
            {"channel": "project:example/general", "session_id": "hook-session"},
            client_factory=factory,
            implicit_session=implicit,
        )

        factory.assert_called_once_with("hook-session")
        implicit.assert_not_called()

    def test_no_session_uses_the_base_client(self) -> None:
        base = MagicMock()
        base.session_id = None
        base.channel_poll_batch.return_value = PollBatch(
            messages=[], truncated=False, next_position=""
        )
        factory = MagicMock()

        _call_tool(
            base, "mansio_poll", {"channel": "project:example/general"}, client_factory=factory
        )

        factory.assert_not_called()
        base.channel_poll_batch.assert_called_once()

    def test_dm_send_target_session_keeps_its_meaning(self) -> None:
        base = MagicMock()
        base.session_id = None
        base.dm_send.return_value = "dm-1"
        factory = MagicMock()

        result = _call_tool(
            base,
            "mansio_dm_send",
            {"to_user": "bob", "content": "hi", "session_id": "target-session"},
            client_factory=factory,
        )

        factory.assert_not_called()
        base.dm_send.assert_called_once_with("bob", "hi", session_id="target-session")
        assert result == {"message_id": "dm-1"}

    def test_invalid_session_is_a_parameter_error(self) -> None:
        base = MagicMock()
        factory = MagicMock()
        req = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "mansio_poll",
                "arguments": {"channel": "project:example/general", "session_id": "not valid"},
            },
        }

        resp = _handle_request(base, req, client_factory=factory)

        assert resp is not None
        assert resp["error"]["code"] == -32602
        assert "invalid session id" in resp["error"]["message"]
        factory.assert_not_called()

    def test_session_clients_reuse_the_base_on_a_match(self) -> None:
        base = MagicMock()
        base.session_id = "claude-session"
        build = MagicMock()
        pool = _SessionClients(base, build)

        assert pool.get("claude-session") is base
        build.assert_not_called()

    def test_session_clients_cache_per_session(self) -> None:
        base = MagicMock()
        base.session_id = None
        built: list[str] = []

        def build(session_id: str) -> Any:
            built.append(session_id)
            return object()

        pool = _SessionClients(base, build)
        first = pool.get("s1")
        second = pool.get("s1")
        third = pool.get("s2")

        assert first is second
        assert third is not first
        assert built == ["s1", "s2"]

    def test_two_polls_on_one_session_do_not_repeat(self) -> None:
        base = MagicMock()
        base.session_id = None

        class _StatefulClient:
            def __init__(self) -> None:
                self.delivered = False

            def channel_poll_batch(
                self,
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
                limit: int = 100,
            ) -> PollBatch:
                if self.delivered:
                    return PollBatch(messages=[], truncated=False, next_position="")
                self.delivered = True
                return PollBatch(messages=[_make_msg()], truncated=False, next_position="msg-1")

        pool = _SessionClients(base, lambda session_id: cast(MansioClient, _StatefulClient()))
        first = _call_tool(
            base,
            "mansio_poll",
            {"channel": "project:example/general", "session_id": "s1"},
            client_factory=pool.get,
        )
        second = _call_tool(
            base,
            "mansio_poll",
            {"channel": "project:example/general", "session_id": "s1"},
            client_factory=pool.get,
        )

        assert len(first["messages"]) == 1
        assert second["messages"] == []
        base.channel_poll_batch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
