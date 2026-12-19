"""MCP (Model Context Protocol) server for mansio.

Implements JSON-RPC 2.0 over stdio, exposing mansio client operations
as MCP tools. Zero external dependencies — uses ``MansioClient`` from
the mansio-client package as the underlying transport.

Usage::

    mansio-mcp --url http://localhost:8742 --user-id my-agent --token mst-xxx

The server reads JSON-RPC requests from stdin and writes responses to
stdout, one JSON object per line.
"""

from __future__ import annotations

import json
import math
import sys
from collections.abc import Callable
from typing import Any

from mansio_core.types import (
    ALLOWED_PERMISSIONS,
    ACLEntry,
    ChannelMeta,
    ClaimResult,
    Message,
    UserPresence,
)

from mansio_client import MansioClient
from mansio_client.channel_address import resolve_send_channel
from mansio_client.codex_session import resolve_codex_session
from mansio_client.delivery import DEFAULT_WAIT_SECONDS, AgentDelivery
from mansio_client.env import resolve_session_id, validate_session_id
from mansio_client.subscriptions import DEFAULT_POLL_LIMIT

# ── Protocol Constants ────────────────────────────────────────────

_JSONRPC = "2.0"
_MCP_PROTOCOL_VERSION = "2024-11-05"

_PERMISSION_VALUES: list[str] = sorted(ALLOWED_PERMISSIONS)
_PERMISSION_DESCRIPTION = (
    "Permission: the presets viewer/member/owner expand to the verbs "
    "read/publish/delete/manage; the legacy levels write and admin map to "
    "member and owner (default: read)."
)

# Optional per-call session on the delivery tools. It always means the
# *caller's* session; `mansio_dm_send` and `mansio_user_status` use their own
# `session_id` for the *target* and must keep that meaning.
_CALLER_SESSION_ARG: dict[str, Any] = {
    "type": "string",
    "description": (
        "Caller's own runtime session id. Claude Code and Codex advertise it "
        "automatically; pass this only to override the runtime-provided value."
    ),
}

_SERVER_INFO = {
    "name": "mansio-mcp",
    "version": "0.1.0",
}

_SERVER_CAPABILITIES = {
    "tools": {"listChanged": False},
}


# ── Tool Definitions ──────────────────────────────────────────────

_TOOLS: list[dict[str, Any]] = [
    {
        "name": "mansio_channels",
        "description": "List available channels on the mansio server.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "detail": {
                    "type": "boolean",
                    "description": "If true, return metadata (message_count, last_activity) per channel.",
                    "default": False,
                },
                "include_system": {
                    "type": "boolean",
                    "description": "If true, include internal _system:* channels.",
                    "default": False,
                },
            },
        },
    },
    {
        "name": "mansio_send",
        "description": "Send a message to a channel.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Target channel name."},
                "content": {"type": "string", "description": "Message content."},
                "msg_type": {
                    "type": "string",
                    "description": "Message type (default: chat).",
                    "default": "chat",
                },
                "metadata": {
                    "type": "object",
                    "description": "Optional structured metadata attached to the message.",
                },
                "parent_id": {
                    "type": "string",
                    "description": "ID of the message being replied to (threading).",
                },
                "intent": {
                    "type": "string",
                    "description": (
                        "Application intent label, e.g. REQUIRES_RESPONSE, "
                        "DIRECT_QUESTION, FYI_ONLY, PASS_FLOOR."
                    ),
                },
            },
            "required": ["channel", "content"],
        },
    },
    {
        "name": "mansio_read",
        "description": (
            "Read a window of a channel without advancing any subscription: "
            "choose a limit, an order, an optional after position, or a "
            "selector. Use mansio_poll to consume messages and move a cursor."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Channel to read from."},
                "limit": {
                    "type": "integer",
                    "description": "Max messages to return (default: 10).",
                    "default": 10,
                },
                "after": {
                    "type": "string",
                    "description": "Return messages after this message ID (cursor).",
                },
                "order": {
                    "type": "string",
                    "enum": ["oldest", "newest"],
                    "description": "Sort order (default: newest).",
                    "default": "newest",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Filter to messages in this thread.",
                },
                "intent": {
                    "type": "string",
                    "description": "Filter to messages carrying this intent label.",
                },
                "msg_type": {
                    "type": "string",
                    "description": "Filter to this message type.",
                },
                "include_own": {
                    "type": "boolean",
                    "description": "Include messages this agent sent (default: false).",
                    "default": False,
                },
                "kind": {
                    "type": "string",
                    "description": (
                        "Filter to metadata.kind (task, status, review, decision, "
                        "resource.request, resource.result)."
                    ),
                },
                "project": {
                    "type": "string",
                    "description": "Filter to metadata.project.",
                },
                "task": {
                    "type": "string",
                    "description": "Filter to metadata.task.",
                },
                "assignee": {
                    "type": "string",
                    "description": "Filter to metadata.assignee.",
                },
                "reviewer": {
                    "type": "string",
                    "description": "Filter to metadata.reviewer.",
                },
                "schema_version": {
                    "type": "integer",
                    "description": "Filter to metadata.schema_version.",
                },
                "session_id": _CALLER_SESSION_ARG,
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_poll",
        "description": (
            "Consume messages since this agent's last poll and advance the "
            "subscription. Returns {messages, truncated}; limit bounds stream "
            "rows scanned (filters may return fewer messages), and "
            "truncated=true means more rows remain after this page. Each "
            "selector has its own pull subscription. Use mansio_read for a "
            "window query that never advances."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Channel to poll."},
                "limit": {
                    "type": "integer",
                    "description": (
                        "Max stream rows to scan per poll (default: 100; "
                        "filters may return fewer messages)."
                    ),
                    "default": 100,
                    "minimum": 1,
                    "maximum": 10000,
                },
                "include_own": {
                    "type": "boolean",
                    "description": "Include messages this agent sent (default: false).",
                    "default": False,
                },
                "msg_type": {
                    "type": "string",
                    "description": "Filter to this message type.",
                },
                "thread_id": {
                    "type": "string",
                    "description": "Filter to messages in this thread.",
                },
                "intent": {
                    "type": "string",
                    "description": "Filter to messages carrying this intent label.",
                },
                "kind": {
                    "type": "string",
                    "description": (
                        "Filter to metadata.kind (task, status, review, decision, "
                        "resource.request, resource.result)."
                    ),
                },
                "project": {
                    "type": "string",
                    "description": "Filter to metadata.project.",
                },
                "task": {"type": "string", "description": "Filter to metadata.task."},
                "assignee": {
                    "type": "string",
                    "description": "Filter to metadata.assignee.",
                },
                "reviewer": {
                    "type": "string",
                    "description": "Filter to metadata.reviewer.",
                },
                "schema_version": {
                    "type": "integer",
                    "description": "Filter to metadata.schema_version.",
                },
                "session_id": _CALLER_SESSION_ARG,
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_wait",
        "description": (
            "Wait for new messages on a channel until they arrive or the timeout "
            "expires. Uses the same pull subscription as mansio_poll; use "
            "mansio_read for an ad-hoc tag query. Blocks the MCP server for up "
            "to timeout_seconds (default: 30; maximum: 120); a larger request "
            "is rejected."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Channel to wait on."},
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Maximum seconds to wait (default: 30; maximum: 120).",
                    "default": 30,
                    "maximum": 120,
                },
                "include_own": {
                    "type": "boolean",
                    "description": "Include messages this agent sent (default: false).",
                    "default": False,
                },
                "session_id": _CALLER_SESSION_ARG,
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_queue_publish",
        "description": "Publish a task to a work-queue channel; the message can be claimed with a lease.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Work-queue channel."},
                "content": {"type": "string", "description": "Task content."},
                "msg_type": {
                    "type": "string",
                    "description": "Message type (default: task).",
                    "default": "task",
                },
                "metadata": {
                    "type": "object",
                    "description": "Optional structured metadata for the task.",
                },
            },
            "required": ["channel", "content"],
        },
    },
    {
        "name": "mansio_queue_claim",
        "description": "Claim the oldest unclaimed or lease-expired message from a work-queue channel; the claim is lease-based. Optionally claim one message by id or only tasks assigned to you. You only ever receive tasks that are unassigned or assigned to you.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "Work-queue channel."},
                "lease_seconds": {
                    "type": "integer",
                    "description": "Lease duration for the claim (default: 300).",
                    "default": 300,
                },
                "message_id": {
                    "type": "string",
                    "description": "Claim only this message (must be in the channel and claimable). A message assigned to another user is refused.",
                },
                "assignee": {
                    "type": "string",
                    "description": "Claim only a task whose metadata.assignee equals this value. Must be your own user id, or the call is rejected.",
                },
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_queue_ack",
        "description": "Acknowledge a claimed work-queue message as completed.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "ID of the claimed message.",
                },
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "mansio_queue_status",
        "description": "Return the claim state of a work-queue message, or null if it has none.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "ID of the work-queue message.",
                },
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "mansio_dm_send",
        "description": "Send a direct message to another agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "to_user": {"type": "string", "description": "Recipient user ID."},
                "content": {"type": "string", "description": "Message content."},
                "session_id": {
                    "type": "string",
                    "description": (
                        "Optional recipient session; directs the DM at that "
                        "session instead of every session of the recipient."
                    ),
                },
            },
            "required": ["to_user", "content"],
        },
    },
    {
        "name": "mansio_dm_read",
        "description": "Read direct messages with another agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "with_user": {
                    "type": "string",
                    "description": "The other user's ID.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max messages to return (default: 10).",
                    "default": 10,
                },
                "directed": {
                    "type": "boolean",
                    "description": (
                        "Read the channel addressed to this client's session "
                        "rather than the user-level DM channel."
                    ),
                    "default": False,
                },
                "session_id": _CALLER_SESSION_ARG,
            },
            "required": ["with_user"],
        },
    },
    {
        "name": "mansio_note",
        "description": "Write a note to the agent's private notebook.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Note content."},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tags for categorization.",
                },
            },
            "required": ["content"],
        },
    },
    {
        "name": "mansio_note_read",
        "description": "Read notes from the agent's private notebook.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Filter by tags.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max notes to return (default: 10).",
                    "default": 10,
                },
            },
        },
    },
    {
        "name": "mansio_memory_store",
        "description": "Store a memory for later recall.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Memory content."},
                "memory_type": {
                    "type": "string",
                    "description": "Category (default: general).",
                    "default": "general",
                },
            },
            "required": ["content"],
        },
    },
    {
        "name": "mansio_memory_recall",
        "description": "Recall stored memories matching a query.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "limit": {
                    "type": "integer",
                    "description": "Max results (default: 5).",
                    "default": 5,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "mansio_thought",
        "description": "Record a thought in the agent's private notebook.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "Thought content."},
                "thinking_mode": {
                    "type": "string",
                    "description": "Mode, e.g. reasoning, planning, reflection.",
                },
                "focus_area": {
                    "type": "string",
                    "description": "What the thought is about.",
                },
            },
            "required": ["content"],
        },
    },
    {
        "name": "mansio_thought_read",
        "description": "Read recent thoughts from the agent's private notebook.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max thoughts to return (default: 10).",
                    "default": 10,
                },
            },
        },
    },
    {
        "name": "mansio_broadcast_list",
        "description": "List broadcast topics available on the server.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mansio_broadcast_read",
        "description": "Read messages from a broadcast topic.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "Broadcast topic name."},
                "limit": {
                    "type": "integer",
                    "description": "Max messages to return (default: 10).",
                    "default": 10,
                },
            },
            "required": ["topic"],
        },
    },
    {
        "name": "mansio_check_unread",
        "description": (
            "Count unread messages per channel without advancing subscriptions. "
            "The capped list names channels whose count hit the page limit, so "
            "their count is a lower bound."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_own": {
                    "type": "boolean",
                    "description": "Count messages this agent sent (default: false).",
                    "default": False,
                },
                "session_id": _CALLER_SESSION_ARG,
            },
        },
    },
    {
        "name": "mansio_notifications",
        "description": "Poll for new notifications addressed to this agent.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "mansio_user_status",
        "description": "Get presence for a single agent.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {"type": "string", "description": "Agent to look up."},
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Active within this window (default: 120).",
                    "default": 120,
                },
                "session_id": {
                    "type": "string",
                    "description": (
                        "Optional session row to select; without it the "
                        "server returns the user-level or newest session row."
                    ),
                },
            },
            "required": ["user_id"],
        },
    },
    {
        "name": "mansio_agents",
        "description": "List agents with recent presence on the server.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Consider agents active within this window (default: 120).",
                    "default": 120,
                },
            },
        },
    },
    {
        "name": "mansio_heartbeat",
        "description": "Send a heartbeat to indicate this agent is alive.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "metadata": {
                    "type": ["object", "null"],
                    "description": (
                        "Optional presence metadata, merged over the auto-collected "
                        "runtime/cwd/pid/host/tmux fields (your keys win). Omit it to send "
                        "just those fields; null clears the stored metadata."
                    ),
                },
                "session_id": _CALLER_SESSION_ARG,
            },
        },
    },
    {
        "name": "mansio_channel_create",
        "description": "Create a new channel.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Channel name to create.",
                },
                "visibility": {
                    "type": "string",
                    "description": "Channel visibility (default: public).",
                    "enum": ["public", "private"],
                    "default": "public",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "mansio_channel_delete",
        "description": "Delete a channel and all its messages.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Channel name to delete.",
                },
            },
            "required": ["name"],
        },
    },
    {
        "name": "mansio_channel_meta",
        "description": (
            "Return a channel's metadata: owner, visibility, and created_at. "
            "A 404 means the channel does not exist or you may not read it; "
            "the server deliberately makes those indistinguishable."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Channel name.",
                },
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_message_delete",
        "description": "Delete a single message by ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "ID of the message to delete.",
                },
            },
            "required": ["message_id"],
        },
    },
    {
        "name": "mansio_acl_get",
        "description": "Get ACL entries for a channel.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Channel name.",
                },
            },
            "required": ["channel"],
        },
    },
    {
        "name": "mansio_acl_set",
        "description": (
            "Replace all ACL entries for a channel. Permissions accept the "
            "presets viewer/member/owner, the verbs read/publish/delete/manage, "
            "or the legacy levels write/admin."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Channel name.",
                },
                "entries": {
                    "type": "array",
                    "description": "List of ACL entries ({user_id, permission}).",
                    "items": {
                        "type": "object",
                        "properties": {
                            "user_id": {"type": "string"},
                            "permission": {
                                "type": "string",
                                "description": _PERMISSION_DESCRIPTION,
                                "enum": _PERMISSION_VALUES,
                                "default": "read",
                            },
                        },
                        "required": ["user_id"],
                    },
                },
            },
            "required": ["channel", "entries"],
        },
    },
    {
        "name": "mansio_acl_add",
        "description": (
            "Add an ACL entry for a user on a channel. Permissions accept the "
            "presets viewer/member/owner, the verbs read/publish/delete/manage, "
            "or the legacy levels write/admin."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Channel name.",
                },
                "user_id": {
                    "type": "string",
                    "description": "User to grant access.",
                },
                "permission": {
                    "type": "string",
                    "description": _PERMISSION_DESCRIPTION,
                    "enum": _PERMISSION_VALUES,
                    "default": "read",
                },
            },
            "required": ["channel", "user_id"],
        },
    },
    {
        "name": "mansio_acl_remove",
        "description": "Remove a user's ACL entry from a channel.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "channel": {
                    "type": "string",
                    "description": "Channel name.",
                },
                "user_id": {
                    "type": "string",
                    "description": "User to remove.",
                },
            },
            "required": ["channel", "user_id"],
        },
    },
    {
        "name": "mansio_registry_lookup",
        "description": "Check if a user is registered on the server.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "string",
                    "description": "User ID to look up.",
                },
            },
            "required": ["user_id"],
        },
    },
]


# ── Message Serialization ─────────────────────────────────────────


def _msg_to_dict(msg: Message) -> dict[str, Any]:
    """Convert a Message to a plain dict for JSON output."""
    d: dict[str, Any] = {
        "id": msg.id,
        "channel": msg.channel,
        "sender": msg.sender,
        "msg_type": msg.msg_type,
        "payload": msg.payload,
        "timestamp": msg.timestamp,
    }
    if msg.metadata is not None:
        d["metadata"] = msg.metadata
    if msg.parent_id is not None:
        d["parent_id"] = msg.parent_id
    if msg.thread_id is not None:
        d["thread_id"] = msg.thread_id
    if msg.intent is not None:
        d["intent"] = msg.intent
    return d


# ── Tool Dispatch ─────────────────────────────────────────────────


# ── Tool Handlers ─────────────────────────────────────────────────


def _tool_channels(client: MansioClient, args: dict[str, Any]) -> Any:
    return AgentDelivery(client).channels(
        detail=args.get("detail", False), include_system=args.get("include_system", False)
    )


def _tool_send(client: MansioClient, args: dict[str, Any]) -> Any:
    channel = resolve_send_channel(client, args["channel"])
    msg_id = client.channel_send(
        channel,
        args["content"],
        msg_type=args.get("msg_type", "chat"),
        metadata=args.get("metadata"),
        parent_id=args.get("parent_id"),
        intent=args.get("intent"),
    )
    return {"message_id": msg_id}


def _tool_read(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = AgentDelivery(client).read(
        args["channel"],
        limit=args.get("limit", 10),
        after=args.get("after"),
        order=args.get("order", "newest"),
        thread_id=args.get("thread_id"),
        intent=args.get("intent"),
        msg_type=args.get("msg_type"),
        include_own=args.get("include_own", False),
        kind=args.get("kind"),
        project=args.get("project"),
        task=args.get("task"),
        assignee=args.get("assignee"),
        reviewer=args.get("reviewer"),
        schema_version=args.get("schema_version"),
    )
    return [_msg_to_dict(m) for m in msgs]


def _tool_poll(client: MansioClient, args: dict[str, Any]) -> Any:
    batch = AgentDelivery(client).poll_batch(
        args["channel"],
        include_own=args.get("include_own", False),
        limit=args.get("limit", DEFAULT_POLL_LIMIT),
        msg_type=args.get("msg_type"),
        thread_id=args.get("thread_id"),
        intent=args.get("intent"),
        kind=args.get("kind"),
        project=args.get("project"),
        task=args.get("task"),
        assignee=args.get("assignee"),
        reviewer=args.get("reviewer"),
        schema_version=args.get("schema_version"),
    )
    return {
        "messages": [_msg_to_dict(message) for message in batch.messages],
        "truncated": batch.truncated,
    }


def _tool_wait(client: MansioClient, args: dict[str, Any]) -> Any:
    """Block on the delivery pull loop until messages arrive or time runs out."""
    result = AgentDelivery(client).wait(
        args["channel"],
        args.get("timeout_seconds", DEFAULT_WAIT_SECONDS),
        include_own=args.get("include_own", False),
    )
    return {"messages": [_msg_to_dict(m) for m in result.messages], "timed_out": result.timed_out}


def _claim_result_to_dict(result: ClaimResult) -> dict[str, Any]:
    d: dict[str, Any] = {
        "message": _msg_to_dict(result.message),
        "status": result.status,
        "claimed_by": result.claimed_by,
        "claimed_at": result.claimed_at,
    }
    if result.lease_until is not None:
        d["lease_until"] = result.lease_until
    if result.acked_at is not None:
        d["acked_at"] = result.acked_at
    return d


def _tool_queue_publish(client: MansioClient, args: dict[str, Any]) -> Any:
    msg_id = AgentDelivery(client).queue_publish(
        args["channel"],
        args["content"],
        msg_type=args.get("msg_type", "task"),
        metadata=args.get("metadata"),
    )
    return {"message_id": msg_id}


def _tool_queue_claim(client: MansioClient, args: dict[str, Any]) -> Any:
    result = AgentDelivery(client).queue_claim(
        args["channel"],
        lease_seconds=args.get("lease_seconds", 300),
        message_id=args.get("message_id"),
        assignee=args.get("assignee"),
    )
    if result is None:
        return None
    return _claim_result_to_dict(result)


def _tool_queue_ack(client: MansioClient, args: dict[str, Any]) -> Any:
    result = AgentDelivery(client).queue_ack(args["message_id"])
    if result is None:
        return None
    return _claim_result_to_dict(result)


def _tool_queue_status(client: MansioClient, args: dict[str, Any]) -> Any:
    return AgentDelivery(client).queue_status(args["message_id"])


def _tool_dm_send(client: MansioClient, args: dict[str, Any]) -> Any:
    return {
        "message_id": client.dm_send(
            args["to_user"], args["content"], session_id=args.get("session_id")
        )
    }


def _tool_dm_read(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = client.dm_read(
        args["with_user"], limit=args.get("limit", 10), directed=args.get("directed", False)
    )
    return [_msg_to_dict(m) for m in msgs]


def _tool_note(client: MansioClient, args: dict[str, Any]) -> Any:
    return {"message_id": client.note_write(args["content"], tags=args.get("tags"))}


def _tool_note_read(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = client.note_read(tags=args.get("tags"), limit=args.get("limit", 10))
    return [_msg_to_dict(m) for m in msgs]


def _tool_memory_store(client: MansioClient, args: dict[str, Any]) -> Any:
    msg_id = client.memory_store(args["content"], memory_type=args.get("memory_type", "general"))
    return {"message_id": msg_id}


def _tool_memory_recall(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = client.memory_recall(args["query"], limit=args.get("limit", 5))
    return [_msg_to_dict(m) for m in msgs]


def _tool_thought(client: MansioClient, args: dict[str, Any]) -> Any:
    msg_id = client.thought_record(
        args["content"],
        thinking_mode=args.get("thinking_mode"),
        focus_area=args.get("focus_area"),
    )
    return {"message_id": msg_id}


def _tool_thought_read(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = client.thought_read(limit=args.get("limit", 10))
    return [_msg_to_dict(m) for m in msgs]


def _tool_broadcast_list(client: MansioClient, args: dict[str, Any]) -> Any:
    return client.broadcast_list()


def _tool_broadcast_read(client: MansioClient, args: dict[str, Any]) -> Any:
    msgs = client.broadcast_read(args["topic"], limit=args.get("limit", 10))
    return [_msg_to_dict(m) for m in msgs]


def _tool_check_unread(client: MansioClient, args: dict[str, Any]) -> Any:
    report = AgentDelivery(client).check_unread_report(include_own=args.get("include_own", False))
    return {
        "unread": report.unread,
        "total_unread": sum(report.unread.values()),
        "capped": report.capped,
    }


def _tool_notifications(client: MansioClient, args: dict[str, Any]) -> Any:
    return [_msg_to_dict(m) for m in client.notification_check()]


def _best_presence(rows: list[UserPresence]) -> UserPresence:
    """Pick one row for a user: online first, then the newest ``last_seen``."""
    return max(rows, key=lambda agent: (agent.status == "online", agent.last_seen))


def _tool_user_status(client: MansioClient, args: dict[str, Any]) -> Any:
    presence = client.user_status(
        args["user_id"],
        timeout_seconds=args.get("timeout_seconds", 120),
        session_id=args.get("session_id"),
    )
    if presence is None:
        return None
    return {
        "user_id": presence.user_id,
        "status": presence.status,
        "last_seen": presence.last_seen,
        "metadata": presence.metadata,
    }


def _agent_sessions(rows: list[UserPresence]) -> list[dict[str, Any]]:
    """Return the session rows for one user, sorted by session id.

    The user-level row (``session_id == ""``) is not a runtime session and
    is omitted; it is already the entry's own status and last_seen.
    """
    return [
        {
            "session_id": row.session_id,
            "status": row.status,
            "last_seen": row.last_seen,
            "metadata": row.metadata,
        }
        for row in sorted(rows, key=lambda row: row.session_id)
        if row.session_id
    ]


def _tool_agents(client: MansioClient, args: dict[str, Any]) -> Any:
    agents = client.users(timeout_seconds=args.get("timeout_seconds", 120))
    # Presence is stored per (user, session); the stable tool surface stays
    # one entry per user, so collapse the rows deterministically.
    by_user: dict[str, list[UserPresence]] = {}
    for agent in agents:
        by_user.setdefault(agent.user_id, []).append(agent)
    entries: list[dict[str, Any]] = []
    for user_id in sorted(by_user):
        rows = by_user[user_id]
        best = _best_presence(rows)
        entry: dict[str, Any] = {
            "user_id": best.user_id,
            "status": best.status,
            "last_seen": best.last_seen,
            "metadata": best.metadata,
        }
        sessions = _agent_sessions(rows)
        if sessions:
            entry["sessions"] = sessions
        entries.append(entry)
    return entries


def _tool_heartbeat(client: MansioClient, args: dict[str, Any]) -> Any:
    # Omitted metadata sends the auto-collected fields; a given object is merged
    # over them (its keys win); an explicit null clears the stored metadata.
    if "metadata" in args:
        client.heartbeat(metadata=args["metadata"])
    else:
        client.heartbeat()
    return {"status": "ok"}


def _acl_to_dict(entry: ACLEntry) -> dict[str, Any]:
    d: dict[str, Any] = {
        "channel": entry.channel,
        "user_id": entry.user_id,
        "permission": entry.permission,
    }
    if entry.granted_at:
        d["granted_at"] = entry.granted_at
    if entry.granted_by is not None:
        d["granted_by"] = entry.granted_by
    return d


def _tool_channel_create(client: MansioClient, args: dict[str, Any]) -> Any:
    result = client.channel_create(args["name"], visibility=args.get("visibility", "public"))
    return result


def _tool_channel_delete(client: MansioClient, args: dict[str, Any]) -> Any:
    count = client.channel_delete(args["name"])
    return {"deleted": count}


def _channel_meta_to_dict(meta: ChannelMeta) -> dict[str, Any]:
    return {
        "name": meta.name,
        "owner": meta.owner,
        "visibility": meta.visibility,
        "created_at": meta.created_at,
    }


def _tool_channel_meta(client: MansioClient, args: dict[str, Any]) -> Any:
    return _channel_meta_to_dict(client.channel_meta(args["channel"]))


def _tool_message_delete(client: MansioClient, args: dict[str, Any]) -> Any:
    client.message_delete(args["message_id"])
    return {"status": "ok"}


def _tool_acl_get(client: MansioClient, args: dict[str, Any]) -> Any:
    entries = client.acl_get(args["channel"])
    return [_acl_to_dict(e) for e in entries]


def _tool_acl_set(client: MansioClient, args: dict[str, Any]) -> Any:
    entries = [
        ACLEntry(
            channel=args["channel"],
            user_id=e["user_id"],
            permission=e.get("permission", "read"),
        )
        for e in args["entries"]
    ]
    count = client.acl_set(args["channel"], entries)
    return {"status": "ok", "count": count}


def _tool_acl_add(client: MansioClient, args: dict[str, Any]) -> Any:
    entry = client.acl_add(args["channel"], args["user_id"], args.get("permission", "read"))
    return _acl_to_dict(entry)


def _tool_acl_remove(client: MansioClient, args: dict[str, Any]) -> Any:
    client.acl_remove(args["channel"], args["user_id"])
    return {"status": "ok"}


def _tool_registry_lookup(client: MansioClient, args: dict[str, Any]) -> Any:
    found = client.registry_lookup(args["user_id"])
    return {"user_id": args["user_id"], "found": found}


_DISPATCH: dict[str, Callable[[MansioClient, dict[str, Any]], Any]] = {
    "mansio_channels": _tool_channels,
    "mansio_send": _tool_send,
    "mansio_read": _tool_read,
    "mansio_poll": _tool_poll,
    "mansio_wait": _tool_wait,
    "mansio_queue_publish": _tool_queue_publish,
    "mansio_queue_claim": _tool_queue_claim,
    "mansio_queue_ack": _tool_queue_ack,
    "mansio_queue_status": _tool_queue_status,
    "mansio_dm_send": _tool_dm_send,
    "mansio_dm_read": _tool_dm_read,
    "mansio_note": _tool_note,
    "mansio_note_read": _tool_note_read,
    "mansio_memory_store": _tool_memory_store,
    "mansio_memory_recall": _tool_memory_recall,
    "mansio_thought": _tool_thought,
    "mansio_thought_read": _tool_thought_read,
    "mansio_broadcast_list": _tool_broadcast_list,
    "mansio_broadcast_read": _tool_broadcast_read,
    "mansio_check_unread": _tool_check_unread,
    "mansio_notifications": _tool_notifications,
    "mansio_user_status": _tool_user_status,
    "mansio_agents": _tool_agents,
    "mansio_heartbeat": _tool_heartbeat,
    "mansio_channel_create": _tool_channel_create,
    "mansio_channel_delete": _tool_channel_delete,
    "mansio_channel_meta": _tool_channel_meta,
    "mansio_message_delete": _tool_message_delete,
    "mansio_acl_get": _tool_acl_get,
    "mansio_acl_set": _tool_acl_set,
    "mansio_acl_add": _tool_acl_add,
    "mansio_acl_remove": _tool_acl_remove,
    "mansio_registry_lookup": _tool_registry_lookup,
}


_CALLER_SESSION_TOOLS = frozenset(
    {
        "mansio_read",
        "mansio_poll",
        "mansio_wait",
        "mansio_check_unread",
        "mansio_heartbeat",
        "mansio_dm_read",
    }
)


def _caller_session_id(args: dict[str, Any]) -> str | None:
    """Return the validated caller-session argument, if present."""
    value = args.get("session_id")
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("session_id must be a string")
    return validate_session_id(value)


class _SessionClients:
    """Clients for explicit caller sessions, created on demand."""

    def __init__(self, base: MansioClient, build: Callable[[str], MansioClient]) -> None:
        self._base = base
        self._build = build
        self._clients: dict[str, MansioClient] = {}

    def get(self, session_id: str) -> MansioClient:
        """Return the client for *session_id*, reusing the base on a match."""
        if session_id == self._base.session_id:
            return self._base
        client = self._clients.get(session_id)
        if client is None:
            client = self._build(session_id)
            self._clients[session_id] = client
        return client

    def close(self) -> None:
        """Close every client this pool created; the base stays open."""
        for client in self._clients.values():
            client.close()
        self._clients.clear()


def _call_tool(
    client: MansioClient,
    name: str,
    args: dict[str, Any],
    *,
    client_factory: Callable[[str], MansioClient] | None = None,
    implicit_session: Callable[[], str | None] | None = None,
) -> Any:
    """Execute a tool and return its result.

    Args:
        client: Base client.
        name: Tool name.
        args: Tool arguments.
        client_factory: Builds a client for an explicit caller session. Only
            the delivery tools in `_CALLER_SESSION_TOOLS` consult it; the
            target semantics of `mansio_dm_send` and `mansio_user_status`
            keep their own `session_id` meaning.
        implicit_session: Resolves the runtime session when the caller did
            not pass one. It is consulted lazily because Codex starts the
            MCP child before its SessionStart hook has written the handoff.

    Returns:
        Tool result (serializable).

    Raises:
        ValueError: If the tool name is unknown, or `session_id` is not a
            valid session id.
    """
    handler = _DISPATCH.get(name)
    if handler is None:
        raise ValueError(f"Unknown tool: {name}")
    if name in _CALLER_SESSION_TOOLS:
        session_id = _caller_session_id(args)
        if session_id is None and implicit_session is not None:
            session_id = implicit_session()
        if session_id is not None and client_factory is not None:
            client = client_factory(session_id)
    return handler(client, args)


# ── JSON-RPC Helpers ──────────────────────────────────────────────


def _ok(req_id: Any, result: Any) -> dict[str, Any]:
    """Build a JSON-RPC success response."""
    return {"jsonrpc": _JSONRPC, "id": req_id, "result": result}


def _error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    """Build a JSON-RPC error response."""
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": _JSONRPC, "id": req_id, "error": err}


# Standard JSON-RPC error codes
_PARSE_ERROR = -32700
_INVALID_REQUEST = -32600
_METHOD_NOT_FOUND = -32601
_INVALID_PARAMS = -32602
_INTERNAL_ERROR = -32603


# ── Request Handling ──────────────────────────────────────────────


def _handle_request(
    client: MansioClient,
    req: dict[str, Any],
    *,
    client_factory: Callable[[str], MansioClient] | None = None,
    implicit_session: Callable[[], str | None] | None = None,
) -> dict[str, Any] | None:
    """Process a single JSON-RPC request.

    Args:
        client: Base MansioClient.
        req: Parsed JSON-RPC request dict.
        client_factory: Builds a client for a caller-supplied session; see
            :func:`_call_tool`.
        implicit_session: Lazily resolves the runtime session; see
            :func:`_call_tool`.

    Returns:
        Response dict, or None for notifications.
    """
    req_id = req.get("id")
    method = req.get("method", "")
    params = req.get("params", {})

    if method == "initialize":
        return _ok(
            req_id,
            {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": _SERVER_CAPABILITIES,
                "serverInfo": _SERVER_INFO,
            },
        )

    if method == "notifications/initialized":
        # Client acknowledgment — no response needed
        return None

    if method == "ping":
        return _ok(req_id, {})

    if method == "tools/list":
        return _ok(req_id, {"tools": _TOOLS})

    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments", {})
        try:
            result = _call_tool(
                client,
                tool_name,
                tool_args,
                client_factory=client_factory,
                implicit_session=implicit_session,
            )
            return _ok(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(result, ensure_ascii=False),
                        },
                    ],
                },
            )
        except ValueError as exc:
            return _error(req_id, _INVALID_PARAMS, str(exc))
        except Exception as exc:
            text = str(exc)
            retry_after = getattr(exc, "retry_after", None)
            if isinstance(retry_after, (int, float)):
                text = f"{text} (retry after {math.ceil(retry_after)}s)"
            return _ok(
                req_id,
                {
                    "content": [
                        {"type": "text", "text": text},
                    ],
                    "isError": True,
                },
            )

    return _error(req_id, _METHOD_NOT_FOUND, f"Unknown method: {method}")


# ── Main Loop ─────────────────────────────────────────────────────


def resolve_mcp_session(session_id: str | None = None) -> str | None:
    """Resolve the runtime session for the MCP process.

    An explicit ``--session-id`` or ``MANSIO_SESSION_ID`` wins.  Otherwise
    the runtime-neutral environment variables are consulted in order:
    ``CLAUDE_CODE_SESSION_ID``, ``CODEX_SESSION_ID``, then the older
    ``CODEX_THREAD_ID``.  Claude Code passes its variable to the MCP child.

    Codex CLI 0.162.1 trims the MCP child environment and passes none of
    those variables, so the final fallback reads the handoff record written
    by the SessionStart hook (see :mod:`mansio_client.codex_session`).  The
    record is matched to this process's ancestor chain, so two Codex
    sessions in one workspace never share it.  No match means user-level
    behavior; pass ``session_id`` explicitly to override.

    Reading the handoff record is best effort and total: a damaged or
    unreadable record degrades to no session instead of stopping the MCP
    server (an invalid *explicit* id still raises, since that is a caller
    error).
    """
    if session_id is not None:
        return validate_session_id(session_id)
    resolved = resolve_session_id()
    if resolved:
        return resolved
    try:
        return resolve_codex_session()
    except Exception:  # noqa: BLE001 - a bad handoff must never kill mansio-mcp
        return None


class _ImplicitSession:
    """Resolve the runtime session lazily and cache it once advertised.

    Codex starts the MCP child before the SessionStart hook has written the
    handoff record.  Resolving at startup can therefore miss it; resolving
    again on the first delivery tool call finds it.  A miss is not cached.
    """

    def __init__(self, initial: str | None = None) -> None:
        self._value = initial

    def get(self) -> str | None:
        """Return the cached session, or resolve again while still unknown."""
        if self._value is None:
            self._value = resolve_mcp_session()
        return self._value


def serve(
    url: str,
    user_id: str,
    *,
    token: str | None = None,
    display_name: str | None = None,
    session_id: str | None = None,
) -> None:
    """Run the MCP server, reading from stdin and writing to stdout.

    Args:
        url: Mansio server URL.
        user_id: Agent ID to connect as.
        token: Optional API token.
        display_name: Optional display name.
        session_id: Optional runtime session. When omitted, the runtime
            environment and the Codex SessionStart handoff are consulted;
            see :func:`resolve_mcp_session`.
    """
    session_id = resolve_mcp_session(session_id)
    implicit = _ImplicitSession(session_id)
    base = MansioClient(
        url,
        user_id,
        token=token,
        display_name=display_name,
        session_id=session_id,
        derive_session_id=False,
    )
    sessions = _SessionClients(
        base,
        lambda session: MansioClient(
            url,
            user_id,
            token=token,
            display_name=display_name,
            session_id=session,
            derive_session_id=False,
        ),
    )

    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue

            try:
                req = json.loads(line)
            except json.JSONDecodeError as exc:
                resp = _error(None, _PARSE_ERROR, f"Parse error: {exc}")
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue

            # TODO: JSON-RPC batch requests (arrays) are not yet supported.
            # Most MCP clients send one request at a time, so this is fine for v1.
            if not isinstance(req, dict):
                resp = _error(None, _INVALID_REQUEST, "Request must be a JSON object")
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
                continue

            resp = _handle_request(
                base,
                req,
                client_factory=sessions.get,
                implicit_session=implicit.get,
            )
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    finally:
        sessions.close()
        base.close()


def main() -> None:
    """CLI entry point for mansio-mcp.

    Connection settings come from flags, falling back to the ``MANSIO_URL``,
    ``MANSIO_USER_ID``, ``MANSIO_TOKEN``, and ``MANSIO_DISPLAY_NAME``
    environment variables (matching ``mansio-client`` and the adapter
    examples, which configure the server purely through the environment).
    """
    import argparse

    from mansio_client.env import env_or

    parser = argparse.ArgumentParser(description="Mansio MCP server (stdin/stdout JSON-RPC)")
    parser.add_argument(
        "--url",
        default=env_or("MANSIO_URL"),
        help="Mansio server URL (or MANSIO_URL env)",
    )
    parser.add_argument(
        "--user-id",
        default=env_or("MANSIO_USER_ID"),
        help="Agent user ID (or MANSIO_USER_ID env)",
    )
    parser.add_argument(
        "--token",
        default=env_or("MANSIO_TOKEN"),
        help="API token (or MANSIO_TOKEN env)",
    )
    parser.add_argument(
        "--display-name",
        default=env_or("MANSIO_DISPLAY_NAME"),
        help="Display name (or MANSIO_DISPLAY_NAME env)",
    )
    parser.add_argument(
        "--session-id",
        default=env_or("MANSIO_SESSION_ID"),
        help=(
            "Runtime session. Defaults to MANSIO_SESSION_ID, then "
            "CLAUDE_CODE_SESSION_ID or CODEX_* when present, then the Codex "
            "SessionStart handoff. Pass this to override"
        ),
    )
    args = parser.parse_args()

    missing = [
        flag for flag, value in (("--url", args.url), ("--user-id", args.user_id)) if not value
    ]
    if missing:
        parser.error(
            f"the following arguments are required: {', '.join(missing)} "
            "(or set MANSIO_URL and MANSIO_USER_ID)"
        )

    serve(
        args.url,
        args.user_id,
        token=args.token,
        display_name=args.display_name,
        session_id=args.session_id,
    )


if __name__ == "__main__":
    main()
