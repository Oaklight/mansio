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


TAG_SCHEMA_VERSION = 1
"""The only tag schema version this server accepts.

A metadata mapping opts into tagged-message semantics by including
``schema_version``. When present it must equal this value; publishing or
querying a different version is a contract error. Metadata without a
``schema_version`` keeps the legacy free-form behavior. Strict per-kind
validation applies when ``schema_version`` equals this value.
"""

TAG_KINDS: frozenset[str] = frozenset(
    {
        "task",
        "status",
        "review",
        "decision",
        "resource.request",
        "resource.result",
    }
)
"""Allowed values for ``metadata.kind`` in the v1 tag schema.

``metadata.kind`` is reserved for these routing tags when a message declares
``schema_version``. Without it, ``kind`` keeps the legacy free-form behavior,
including for these control values; strict per-kind field requirements apply
only when ``schema_version`` equals :data:`TAG_SCHEMA_VERSION`.
"""

TAG_FIELDS: tuple[str, ...] = (
    "kind",
    "project",
    "task",
    "assignee",
    "reviewer",
    "schema_version",
)
"""Optional routing tags stored under ``Message.metadata``.

A metadata mapping is validated and normalized as a v1 tag block only when it
contains ``schema_version``. In that case ``kind`` is one of
:data:`TAG_KINDS`; ``project``, ``task``, ``assignee`` and ``reviewer`` are
non-empty strings; and ``schema_version`` must equal
:data:`TAG_SCHEMA_VERSION`. Metadata without ``schema_version`` keeps the
legacy free-form behavior, including a known control ``kind``. Strict per-kind
validation applies only when ``schema_version`` is
:data:`TAG_SCHEMA_VERSION`; any other present version is rejected. All six
fields are available as equality filters on
:class:`~mansio_core.contracts.messages.QueryRequest`.
"""


def metadata_matches(
    metadata: dict | None,
    *,
    kind: str | None = None,
    project: str | None = None,
    task: str | None = None,
    assignee: str | None = None,
    reviewer: str | None = None,
    schema_version: int | None = None,
) -> bool:
    """Return True when every supplied tag filter matches *metadata*.

    Args:
        metadata: A message's metadata mapping, or ``None``.
        kind: Expected ``metadata.kind``, when filtering.
        project: Expected ``metadata.project``, when filtering.
        task: Expected ``metadata.task``, when filtering.
        assignee: Expected ``metadata.assignee``, when filtering.
        reviewer: Expected ``metadata.reviewer``, when filtering.
        schema_version: Expected ``metadata.schema_version``, when filtering.

    Returns:
        True when all non-None filters equal the corresponding metadata
        values. A filtered field that is absent does not match.
    """
    filters = {
        "kind": kind,
        "project": project,
        "task": task,
        "assignee": assignee,
        "reviewer": reviewer,
        "schema_version": schema_version,
    }
    if metadata is None:
        return all(value is None for value in filters.values())
    return all(
        expected is None or metadata.get(field) == expected for field, expected in filters.items()
    )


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
        metadata: Optional extra fields as a dict. The optional routing tags
            are described by :data:`TAG_FIELDS` and are queryable through
            :class:`~mansio_core.contracts.messages.QueryRequest`.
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
    acked_at: str | None = None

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
        type: Delivery role — ``"log"``, ``"queue"`` or ``"record"``.
    """

    name: str
    owner: str
    visibility: str  # "public" | "private"
    created_at: str
    type: str = "log"

    @property
    def delivery(self) -> str:
        """Delivery guarantee implied by :attr:`type`.

        ``log`` and ``record`` are both replayable append-only streams;
        ``queue`` is the only type with lease/ack delivery.  The difference
        between ``log`` and ``record`` is :attr:`access`, not delivery.
        """
        return "lease" if self.type == "queue" else "replay"

    @property
    def access(self) -> str:
        """Reader/writer set implied by :attr:`type`.

        ``record`` fixes both sets to the owner; every other type is governed
        by namespace defaults and ACL entries.
        """
        return "owner" if self.type == "record" else "policy"


STREAM_TYPES = ("log", "queue", "record")
SUBSCRIPTION_MODES = ("pull", "queue", "stream")


@dataclass(frozen=True, slots=True)
class Subscription:
    """One consumer position on one stream.

    Attributes:
        id: Server-generated subscription id.
        user_id: Owner.
        session_id: Runtime session, or ``""`` for the user-level row.
        stream: Stream (channel) name.
        mode: ``"pull"``, ``"queue"`` or ``"stream"``.
        filter: Query filters applied by the server, or ``None``.
        cursor: Scan high-water mark (last message id examined).
        created_at: ISO 8601 timestamp.
        updated_at: ISO 8601 timestamp.
    """

    id: str
    user_id: str
    session_id: str
    stream: str
    mode: str
    filter: dict | None
    cursor: str
    created_at: str
    updated_at: str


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


GROUP_PREFIX = "group:"
"""Prefix of an ACL grantee that names a group.

``:`` is outside the user-id grammar, so a ``group:<id>`` grantee can never
equal a user id.
"""


def group_grantee(group_id: str) -> str:
    """Return the ACL grantee string for *group_id*."""
    return f"{GROUP_PREFIX}{group_id}"


def grantee_group_id(grantee: str) -> str | None:
    """Return the group id of a ``group:<id>`` grantee, else ``None``."""
    return grantee[len(GROUP_PREFIX) :] if grantee.startswith(GROUP_PREFIX) else None


@dataclass(frozen=True, slots=True)
class ACLGroup:
    """A named set of users that can be granted channel access together.

    Attributes:
        group_id: Unique id, same grammar as a user id.
        account_id: The owning account. A group grant is accepted only on a
            channel whose owner belongs to the same account.
        name: Human-readable label.
        created_at: ISO 8601 timestamp.
        created_by: Who created the group (optional).
    """

    group_id: str
    account_id: str
    name: str = field(default="")
    created_at: str = field(default="")
    created_by: str | None = field(default=None)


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
