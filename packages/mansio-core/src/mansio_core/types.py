"""Core types for mansio message bus."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

# Agent/user identifiers are 3-64 characters: lowercase alphanumerics and
# hyphens, starting and ending with an alphanumeric.  Token creation (admin
# API, server CLI) and the client SDK enforce this rule; channel validation
# uses it for the two segments of a ``dm:<a>:<b>`` name.
USER_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]\Z"
USER_ID_RE = re.compile(USER_ID_PATTERN)

# Session identifiers are opaque runtime handles (a Claude Code session id,
# a Codex thread id, or an operator-supplied value).  They travel in the
# ``X-Mansio-Session`` header and as the optional fourth segment of a
# directed DM channel, so the charset excludes ``:``.
SESSION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z"
SESSION_ID_RE = re.compile(SESSION_ID_PATTERN)


def is_valid_user_id(user_id: str) -> bool:
    """Return True if *user_id* matches the agent/user identifier rule."""
    return USER_ID_RE.match(user_id) is not None


def is_valid_session_id(session_id: str) -> bool:
    """Return True if *session_id* is a well-formed session identifier.

    The rule is 1-64 characters of ASCII letters, digits, ``.``, ``_`` and
    ``-``, starting with a letter or digit.  The empty string is not a
    session; callers use ``None`` or ``""`` for "no session".
    """
    return SESSION_ID_RE.match(session_id) is not None


@dataclass(frozen=True, slots=True)
class Message:
    """A message in the bus.

    Attributes:
        id: Unique message identifier (UUID v7, time-ordered).
        channel: Channel name this message belongs to.
        sender: Identifier of the sending agent.
        msg_type: Application-defined message type
            (e.g. "text", "context_sync", "notification", "artifact").
        payload: Message content. JSON string or plain text.
        timestamp: ISO 8601 timestamp of when the message was published.
        metadata: Optional extra fields as a dict.
        parent_id: ID of the message this is a reply to (optional).
        thread_id: ID of the root message of the conversation thread
            (optional). Equals parent_id for direct replies to root;
            enables flat thread queries.
        intent: Application-defined intent label (optional). Suggested
            values: ``REQUIRES_RESPONSE``, ``DIRECT_QUESTION``,
            ``FYI_ONLY``, ``PASS_FLOOR``.  Free-form string; not
            restricted to these values.
    """

    id: str
    channel: str
    sender: str
    msg_type: str
    payload: str
    timestamp: str
    metadata: dict | None = field(default=None)
    parent_id: str | None = field(default=None)
    thread_id: str | None = field(default=None)
    intent: str | None = field(default=None)

    def payload_json(self) -> dict:
        """Parse payload as JSON. Raises ValueError if not valid JSON."""
        return json.loads(self.payload)


@dataclass(frozen=True, slots=True)
class ClaimResult:
    """Result of a queue claim or ack operation."""

    message: Message
    status: str
    claimed_by: str
    claimed_at: str
    lease_until: str | None = None

    @property
    def id(self) -> str:
        """Shortcut for ``self.message.id``."""
        return self.message.id


@dataclass(frozen=True, slots=True)
class ChannelMeta:
    """Metadata for a channel.

    Attributes:
        name: Channel name (primary key).
        owner: Agent ID of the channel creator.
        visibility: ``"public"`` or ``"private"``.
        created_at: ISO 8601 timestamp of channel creation.
    """

    name: str
    owner: str
    visibility: str  # "public" | "private"
    created_at: str


@dataclass(frozen=True, slots=True)
class ACLEntry:
    """Access control entry for a channel.

    Attributes:
        channel: Channel name this entry applies to.
        user_id: Agent granted access.
        permission: Access granted — a role preset (``"viewer"``,
            ``"member"``, ``"owner"``), a single verb (``"read"``,
            ``"publish"``, ``"delete"``, ``"manage"``), or a legacy
            level (``"read"``, ``"write"``, ``"admin"``). Legacy levels
            map onto presets. See :func:`permission_allows`.
        granted_at: ISO 8601 timestamp.
        granted_by: Agent that created this entry (optional).
    """

    channel: str
    user_id: str
    permission: str = field(default="member")
    granted_at: str = field(default="")
    granted_by: str | None = field(default=None)


VERBS: frozenset[str] = frozenset({"read", "publish", "delete", "manage"})
"""Authorization verbs. ``manage`` controls a channel's ACL and visibility."""

ROLE_PRESETS: dict[str, frozenset[str]] = {
    "viewer": frozenset({"read"}),
    "member": frozenset({"read", "publish"}),
    "owner": frozenset({"read", "publish", "delete", "manage"}),
}
"""Named verb sets for common roles."""

PERMISSION_ALIASES: dict[str, str] = {
    "read": "viewer",
    "write": "member",
    "admin": "owner",
}
"""Legacy level names accepted in stored ACL entries, mapped to presets."""

REQUIRED_ALIASES: dict[str, str] = {
    "read": "read",
    "write": "publish",
    "admin": "manage",
}
"""Legacy ``check_access`` arguments mapped to verbs."""

ALLOWED_PERMISSIONS: frozenset[str] = (
    frozenset(ROLE_PRESETS) | VERBS | frozenset(PERMISSION_ALIASES)
)
"""Every permission string a stored ACL entry may use."""


def expand_permission(permission: str) -> frozenset[str]:
    """Expand a stored permission to the set of verbs it grants.

    Accepts a role preset, a single verb, or a legacy level. Unknown
    strings grant nothing.
    """
    name = PERMISSION_ALIASES.get(permission, permission)
    if name in ROLE_PRESETS:
        return ROLE_PRESETS[name]
    if name in VERBS:
        return frozenset({name})
    return frozenset()


def normalize_required(required: str) -> str:
    """Map a legacy ``check_access`` argument to its verb."""
    return REQUIRED_ALIASES.get(required, required)


def permission_allows(permission: str, required: str) -> bool:
    """Return True if *permission* grants the *required* verb.

    *required* may also be a legacy level (``"write"`` → ``"publish"``,
    ``"admin"`` → ``"manage"``).
    """
    return normalize_required(required) in expand_permission(permission)


PERMISSION_LEVELS: dict[str, int] = {"read": 0, "write": 1, "admin": 2}
"""Deprecated legacy hierarchy. Use :func:`permission_allows` instead."""


@dataclass(frozen=True, slots=True)
class UserPresence:
    """Presence record for a single agent.

    Attributes:
        user_id: Unique agent identifier.
        status: ``"online"`` or ``"offline"``.
        last_seen: ISO 8601 timestamp of last heartbeat.
        metadata: Optional extra fields (display_name, capabilities, etc.).
        session_id: The runtime session this row belongs to; ``""`` for the
            user-level row that has no session.
    """

    user_id: str
    status: str  # "online" | "offline"
    last_seen: str
    metadata: dict | None = field(default=None)
    session_id: str = field(default="")
