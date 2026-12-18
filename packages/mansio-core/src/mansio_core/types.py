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
        name: Channel name (primary key). A policy stream is named
            ``<namespace>/<stream>``; structural namespaces (``dm:``,
            ``broadcast:``, ``_system:``) keep their own grammar.
        owner: Agent ID of the channel creator.
        visibility: ``"public"`` or ``"private"``.
        created_at: ISO 8601 timestamp of channel creation.
        type: Delivery role — ``"log"``, ``"queue"`` or ``"record"``.
        namespace: Namespace the stream belongs to, or ``None`` for a
            structural channel (DM, broadcast, system).
        retention: Effective retention policy for this stream, or ``None``
            when unlimited.
    """

    name: str
    owner: str
    visibility: str  # "public" | "private"
    created_at: str
    type: str = "log"
    namespace: str | None = None
    retention: RetentionPolicy | None = None

    @property
    def stream(self) -> str | None:
        """Stream segment inside :attr:`namespace`, or ``None``."""
        if self.namespace is None:
            return None
        prefix = f"{self.namespace}/"
        return self.name[len(prefix) :] if self.name.startswith(prefix) else None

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
MAX_PATTERN_STREAMS = 500
"""Maximum visible streams a pattern selector may expand to."""
RETENTION_COMPACTIONS = ("none", "keep_latest_per_sender")
# Upper bound for RetentionPolicy.ttl_seconds (10 years). Bounding the
# value keeps TTL arithmetic within datetime range and rejects malformed
# oversized wire values before they reach stored metadata.
MAX_RETENTION_TTL_SECONDS = 10 * 365 * 24 * 60 * 60


@dataclass(frozen=True, slots=True)
class RetentionPolicy:
    """Per-stream retention and lifetime policy.

    Attributes:
        max_messages: Keep at most this many messages, removing oldest
            eligible messages first. ``None`` means unlimited.
        max_bytes: Keep newest messages whose canonical wire size (UTF-8
            bytes of :func:`message_size_bytes`) totals at most this many
            bytes, removing oldest eligible messages first. ``None`` means
            unlimited.
        compaction: Compaction rule applied before count/byte trimming.
            ``"none"`` keeps all messages; ``"keep_latest_per_sender"``
            removes older messages from the same sender.
        ttl_seconds: Ephemeral stream lifetime in seconds from
            ``ChannelMeta.created_at``. ``None`` means the stream does not
            expire. An expired stream is reclaimed lazily; a queue stream
            with an unacknowledged claim is not reclaimed until the claim is
            acknowledged or released.
    """

    max_messages: int | None = None
    max_bytes: int | None = None
    compaction: str = "none"
    ttl_seconds: int | None = None

    def __post_init__(self) -> None:
        for name in ("max_messages", "max_bytes", "ttl_seconds"):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 1
            ):
                raise ValueError(f"{name} must be a positive integer or None")
        if self.ttl_seconds is not None and self.ttl_seconds > MAX_RETENTION_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be at most {MAX_RETENTION_TTL_SECONDS}")
        if self.compaction not in RETENTION_COMPACTIONS:
            allowed = ", ".join(RETENTION_COMPACTIONS)
            raise ValueError(f"compaction must be one of: {allowed}")

    def to_dict(self) -> dict[str, int | str | None]:
        """Return the canonical wire/JSON representation."""
        return {
            "max_messages": self.max_messages,
            "max_bytes": self.max_bytes,
            "compaction": self.compaction,
            "ttl_seconds": self.ttl_seconds,
        }


def message_size_bytes(message: Message) -> int:
    """Return canonical wire size of *message* in UTF-8 bytes.

    This is the cross-backend measure used by ``max_bytes`` retention: the
    compact JSON encoding of the wire message object with sorted keys, UTF-8
    encoded. It counts the message fields, not backend storage overhead.
    """
    data: dict[str, object] = {
        "id": message.id,
        "channel": message.channel,
        "sender": message.sender,
        "msg_type": message.msg_type,
        "payload": message.payload,
        "timestamp": message.timestamp,
        "metadata": message.metadata,
    }
    for name in ("parent_id", "thread_id", "intent"):
        value = getattr(message, name)
        if value is not None:
            data[name] = value
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return len(encoded.encode("utf-8"))


NAMESPACE_TEMPLATE_RETENTION_DEFAULTS: dict[str, RetentionPolicy | None] = {
    "project": None,
    "tenant": None,
    "self": None,
}
"""Default retention supplied by each namespace template.

A namespace may carry its own default; provisioned streams and streams
created without an explicit ``retention`` inherit it.
"""

NAMESPACE_TEMPLATES: dict[str, tuple[str, ...]] = {
    "project": ("log", "queue"),
    "tenant": ("log", "queue"),
    "self": ("record",),
}
"""Allowed stream types for each namespace template.

A ``record`` stream is owner-only, so it may only live in a user-scoped
``self`` namespace.  Project and tenant namespaces are policy-scoped and
accept logs and queues.
"""

NAMESPACE_DEFAULT_STREAMS: dict[str, tuple[tuple[str, str], ...]] = {
    "project": (
        ("coordination", "log"),
        ("tasks", "queue"),
        ("reviews", "log"),
        ("decisions", "log"),
    ),
    "tenant": (
        ("roster", "log"),
        ("announcements", "log"),
        ("audit", "log"),
    ),
    "self": (
        ("notebook", "record"),
        ("memory", "record"),
    ),
}
"""Streams provisioned when a namespace of each template is created."""

PROJECT_NAMESPACE_RE = re.compile(r"^[a-z][a-z0-9-]{1,62}[a-z0-9]\Z")
STREAM_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\Z")


def is_valid_project_namespace_name(name: str) -> bool:
    """Return True if *name* is a valid bare project name.

    The canonical namespace name is ``project:<name>``; this checks the
    ``<name>`` segment only.
    """
    return PROJECT_NAMESPACE_RE.match(name) is not None and "--" not in name


def is_valid_stream_name(name: str) -> bool:
    """Return True if *name* is a valid stream segment."""
    return STREAM_NAME_RE.match(name) is not None and ".." not in name


def project_namespace_name(project_id: str) -> str:
    """Return the canonical namespace name for a project."""
    return f"project:{project_id}"


def self_namespace_name(user_id: str) -> str:
    """Return the canonical namespace name for a user's private streams."""
    return f"self:{user_id}"


def tenant_namespace_name(account_id: str) -> str:
    """Return the canonical namespace name for an account."""
    return f"tenant:{account_id}"


def namespace_stream_name(namespace: str, stream: str) -> str:
    """Return the canonical channel name for a stream in *namespace*."""
    return f"{namespace}/{stream}"


def split_namespace_stream(name: str) -> tuple[str, str] | None:
    """Split ``<namespace>/<stream>``; return ``None`` for other names.

    A policy stream has exactly one slash. A structural channel (``dm:``,
    ``broadcast:``, ``_system:``) has no slash and returns ``None``.
    """
    if name.count("/") != 1:
        return None
    namespace, stream = name.split("/", 1)
    if not namespace or not stream:
        return None
    return namespace, stream


def is_valid_namespace_name(namespace: str) -> bool:
    """Return True for a canonical namespace name (``project:``, ``self:`` or ``tenant:``)."""
    if namespace.startswith("project:"):
        return is_valid_project_namespace_name(namespace[len("project:") :])
    if namespace.startswith("self:"):
        return is_valid_user_id(namespace[len("self:") :])
    if namespace.startswith("tenant:"):
        account = namespace[len("tenant:") :]
        return (
            bool(account)
            and account == account.lower()
            and ":" not in account
            and "/" not in account
        )
    return False


@dataclass(frozen=True, slots=True)
class StreamPattern:
    """A validated subscription selector that matches namespace streams.

    The supported selectors are ``project:<project>/*``, ``tenant:<account>/*``,
    ``self:<user>/*`` and the project discovery wildcard ``project:*/*``.  A
    pattern matches whole namespaces, never raw channel names.
    """

    selector: str
    template: str
    target: str

    @property
    def wildcard(self) -> bool:
        """Whether this selector is the project discovery wildcard."""
        return self.template == "project" and self.target == "*"

    def matches_namespace(self, namespace: str | None) -> bool:
        """Return True when *namespace* is the concrete namespace this pattern addresses."""
        if namespace is None or not is_valid_namespace_name(namespace):
            return False
        if self.wildcard:
            return namespace.startswith("project:")
        return namespace == f"{self.template}:{self.target}"


def parse_stream_pattern(selector: str) -> StreamPattern:
    """Parse *selector* as a subscription pattern or raise ``ValueError``.

    Exactly one ``/`` is accepted, and the final segment must be ``*``.  The
    namespace segment is one of the three namespace templates; only the
    ``project`` template accepts ``*`` as its name.
    """
    if not isinstance(selector, str) or selector.count("/") != 1:
        raise ValueError("Pattern selector must be '<template>:<name>/*' with exactly one '/'")
    namespace, segment = selector.split("/", 1)
    if not namespace or not segment:
        raise ValueError("Pattern selector has an empty segment")
    if segment != "*":
        raise ValueError("Pattern selector must end with '/*' and allow no mid-segment wildcards")
    if namespace.count(":") != 1:
        raise ValueError("Pattern selector must name a namespace template")
    template, target = namespace.split(":", 1)
    if template not in ("project", "tenant", "self"):
        raise ValueError("Pattern selector must use 'project:', 'tenant:' or 'self:'")
    if not target:
        raise ValueError("Pattern selector has an empty namespace name")
    if target == "*":
        if template != "project":
            raise ValueError(f"'{template}:*/*' is not a valid discovery pattern")
    elif template == "project":
        if not is_valid_project_namespace_name(target):
            raise ValueError("Invalid project name in pattern selector")
    elif template == "tenant":
        candidate = f"tenant:{target}"
        if not is_valid_namespace_name(candidate):
            raise ValueError("Invalid tenant account in pattern selector")
    elif not is_valid_user_id(target):
        raise ValueError("Invalid user id in pattern selector")
    return StreamPattern(selector=selector, template=template, target=target)


def looks_like_stream_pattern(value: str) -> bool:
    """Return True when *value* is intended as a pattern (contains ``*``)."""
    return isinstance(value, str) and "*" in value


def try_parse_stream_pattern(value: str) -> StreamPattern | None:
    """Return the parsed pattern for *value*, or ``None`` when it is invalid/not one."""
    try:
        return parse_stream_pattern(value)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Namespace:
    """A policy and provisioning boundary for streams.

    Attributes:
        name: Canonical name: ``project:<name>`` (``project:mansio``),
            ``self:<user>``, or ``tenant:<account>``.
        template: ``"project"``, ``"tenant"`` or ``"self"``.
        owner: User that created the namespace, or the self owner.
        account_id: Owning account, when the namespace is account-scoped.
        created_at: ISO 8601 timestamp.
        retention: Default retention inherited by streams in this namespace
            (unless a stream overrides it), or ``None`` for unlimited.
    """

    name: str
    template: str
    owner: str | None
    account_id: str | None
    created_at: str
    retention: RetentionPolicy | None = None

    @property
    def allowed_types(self) -> tuple[str, ...]:
        """Stream types this namespace may contain."""
        return NAMESPACE_TEMPLATES[self.template]

    @property
    def default_streams(self) -> tuple[tuple[str, str], ...]:
        """``(stream, type)`` pairs provisioned at creation."""
        return NAMESPACE_DEFAULT_STREAMS[self.template]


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
