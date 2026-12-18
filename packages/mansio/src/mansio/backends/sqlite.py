"""SQLite message backend for mansio bus."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from mansio_core.types import (
    MAX_RETENTION_TTL_SECONDS,
    STREAM_TYPES,
    SUBSCRIPTION_MODES,
    ACLEntry,
    ACLGroup,
    ChannelMeta,
    ClaimResult,
    Message,
    Namespace,
    RetentionPolicy,
    Subscription,
    UserPresence,
    namespace_stream_name,
    permission_allows,
)

from mansio._vendor.retry import retry
from mansio._vendor.structlog import get_logger
from mansio.authz import access_allowed
from mansio.backend_ports import (
    Backend,
    ChannelStore,
    Compactable,
    Deletable,
    GroupStore,
    NamespaceStore,
    Presenceable,
    Retentionable,
    SubscriptionStore,
    retention_kept_indices,
    validate_retention_limits,
)

# ``check_access_many`` splits its IN lists so a large listing stays under
# SQLite's bound-variable limit while keeping the query count fixed.
_ACCESS_QUERY_CHUNK = 500

_CHANNEL_TYPE_PREFIXES: list[tuple[str, str]] = [
    ("dm:", "dm"),
    ("notebook:", "notebook"),
    ("memory:", "memory"),
    ("broadcast:", "broadcast"),
    ("_system:", "system"),
]


def _infer_channel_type(name: str) -> str:
    """Infer channel type from its name prefix."""
    for prefix, ctype in _CHANNEL_TYPE_PREFIXES:
        if name.startswith(prefix):
            return ctype
    return "user"


def _validate_stream_type(value: str) -> str:
    """Return *value* when it is a supported delivery type."""
    if value not in STREAM_TYPES:
        allowed = ", ".join(STREAM_TYPES)
        raise ValueError(f"channel type must be one of: {allowed}")
    return value


def _canonical_filter(filter: dict | None) -> str:
    """Serialize a subscription filter to canonical JSON, or the empty marker."""
    if not filter:
        return ""
    return json.dumps(filter, sort_keys=True, separators=(",", ":"))


def _decode_filter(value: str) -> dict | None:
    """Decode a stored subscription filter; an empty value means no filter."""
    if not value:
        return None
    decoded = json.loads(value)
    return decoded if isinstance(decoded, dict) else None


def _encode_retention(policy: RetentionPolicy | None) -> str | None:
    """Serialize a retention policy for storage, or ``None``."""
    if policy is None:
        return None
    return json.dumps(policy.to_dict(), sort_keys=True, separators=(",", ":"))


def _decode_retention(value: str | None) -> RetentionPolicy | None:
    """Decode a stored retention policy JSON; ``None`` means unlimited."""
    if not value:
        return None
    data = json.loads(value)
    if not isinstance(data, dict):
        return None
    ttl_seconds = data.get("ttl_seconds")
    if (
        isinstance(ttl_seconds, int)
        and not isinstance(ttl_seconds, bool)
        and ttl_seconds > MAX_RETENTION_TTL_SECONDS
    ):
        # Stored metadata from before the TTL bound existed: an
        # unrepresentable expiry is treated as not expiring here.
        ttl_seconds = None
    return RetentionPolicy(
        max_messages=data.get("max_messages"),
        max_bytes=data.get("max_bytes"),
        compaction=data.get("compaction", "none"),
        ttl_seconds=ttl_seconds,
    )


logger = get_logger(__name__)

# Current schema version — bump when the schema changes.
SCHEMA_VERSION = 9

_NAMESPACES_DDL = """\
CREATE TABLE IF NOT EXISTS namespaces (
    name TEXT PRIMARY KEY,
    template TEXT NOT NULL,
    owner TEXT,
    account_id TEXT,
    created_at TEXT NOT NULL,
    retention TEXT
);
CREATE TABLE IF NOT EXISTS namespace_acl (
    namespace TEXT NOT NULL REFERENCES namespaces(name) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    permission TEXT NOT NULL DEFAULT 'viewer',
    granted_at TEXT NOT NULL,
    granted_by TEXT,
    PRIMARY KEY (namespace, user_id)
);
"""

_SUBSCRIPTIONS_DDL = """\
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    stream TEXT NOT NULL,
    mode TEXT NOT NULL,
    filter TEXT NOT NULL DEFAULT '',
    cursor TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, session_id, stream, mode, filter)
);
CREATE INDEX IF NOT EXISTS idx_subscriptions_user
    ON subscriptions (user_id, session_id);
"""

_SUBSCRIPTION_CURSORS_DDL = """\
CREATE TABLE IF NOT EXISTS subscription_cursors (
    subscription_id TEXT NOT NULL REFERENCES subscriptions(id) ON DELETE CASCADE,
    stream TEXT NOT NULL,
    cursor TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (subscription_id, stream)
);
CREATE INDEX IF NOT EXISTS idx_subscription_cursors_stream
    ON subscription_cursors (stream);
"""

# Migration history only: v4 -> v5 created this table, v5 -> v6 drops it.
_LEGACY_USER_CURSORS_DDL = """\
CREATE TABLE IF NOT EXISTS user_cursors (
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL,
    cursor TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, session_id, channel)
);
"""

# Group tables are create-only and idempotent. ``SCHEMA_VERSION`` is not bumped
# for them: a bump would make an older binary refuse the database after a
# rollback (``SchemaVersionError``), whereas an older binary simply ignores
# tables it does not know. ``_SCHEMA`` runs on every start, so existing
# databases at the current version get them too.
_GROUPS_DDL = """\
CREATE TABLE IF NOT EXISTS acl_groups (
    group_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    created_by TEXT
);
CREATE TABLE IF NOT EXISTS acl_group_members (
    group_id TEXT NOT NULL REFERENCES acl_groups(group_id) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    added_at TEXT NOT NULL,
    PRIMARY KEY (group_id, user_id)
);
"""

# Stored permissions of one user on channels: the user's own entry plus every
# entry granted to a group the user belongs to. Parameters: user, user.
_EFFECTIVE_ACL_MATCH = (
    "(user_id = ? OR user_id IN "
    "(SELECT 'group:' || group_id FROM acl_group_members WHERE user_id = ?))"
)

_SCHEMA = (
    """\
CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    sender TEXT NOT NULL,
    msg_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    metadata TEXT
);
CREATE INDEX IF NOT EXISTS idx_channel_id ON messages (channel, id);
CREATE INDEX IF NOT EXISTS idx_channel_ts ON messages (channel, timestamp);
CREATE TABLE IF NOT EXISTS user_presence (
    user_id TEXT NOT NULL,
    session_id TEXT NOT NULL DEFAULT '',
    last_seen TEXT NOT NULL,
    metadata TEXT,
    PRIMARY KEY (user_id, session_id)
);
"""
    + _SUBSCRIPTIONS_DDL
    + _SUBSCRIPTION_CURSORS_DDL
    + _NAMESPACES_DDL
    + """CREATE TABLE IF NOT EXISTS channels (
    name TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    visibility TEXT NOT NULL DEFAULT 'public',
    created_at TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'log',
    namespace TEXT REFERENCES namespaces(name) ON DELETE CASCADE,
    retention TEXT
);
CREATE TABLE IF NOT EXISTS channel_acl (
    channel TEXT NOT NULL REFERENCES channels(name) ON DELETE CASCADE,
    user_id TEXT NOT NULL,
    permission TEXT NOT NULL DEFAULT 'write',
    granted_at TEXT NOT NULL,
    granted_by TEXT,
    PRIMARY KEY (channel, user_id)
);
"""
    + _GROUPS_DDL
)

_META_TABLE = """\
CREATE TABLE IF NOT EXISTS _meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


DEFAULT_PRESENCE_FLUSH_INTERVAL = 1.0
PRESENCE_FLUSH_ENV = "MANSIO_PRESENCE_FLUSH_INTERVAL"


def _presence_interval(value: float | None) -> float:
    """Resolve the presence flush interval in seconds (``0`` writes every heartbeat).

    An explicit argument wins, then ``MANSIO_PRESENCE_FLUSH_INTERVAL``, then one
    second. An unparsable or negative value falls back to the default or zero.
    """
    if value is None:
        raw = os.environ.get(PRESENCE_FLUSH_ENV)
        try:
            value = float(raw) if raw is not None else DEFAULT_PRESENCE_FLUSH_INTERVAL
        except ValueError:
            value = DEFAULT_PRESENCE_FLUSH_INTERVAL
    return max(0.0, value)


def _any_allowed(
    owner: str | None,
    visibility: str | None,
    permissions: list[str],
    user_id: str,
    required: str,
) -> bool:
    """Decide with ``access_allowed`` over every applicable stored permission.

    ``access_allowed`` takes one permission and its signature is pinned, so a
    user with several (own entry plus group entries) is allowed when any one
    of them allows. With none, the owner/visibility rules alone decide.
    """
    if not permissions:
        return access_allowed(owner, visibility, None, user_id, required)
    return any(access_allowed(owner, visibility, p, user_id, required) for p in permissions)


class SchemaVersionError(Exception):
    """Raised when the database schema version is incompatible."""


def _get_schema_version(conn: sqlite3.Connection) -> int | None:
    """Read the schema version from the _meta table.

    Returns:
        The schema version integer, or None if the _meta table
        does not exist or has no schema_version row.
    """
    try:
        row = conn.execute("SELECT value FROM _meta WHERE key = 'schema_version'").fetchone()
    except sqlite3.OperationalError:
        # _meta table doesn't exist
        return None
    return int(row[0]) if row else None


def _set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    """Write the schema version to the _meta table."""
    conn.executescript(_META_TABLE)
    conn.execute(
        "INSERT OR REPLACE INTO _meta (key, value) VALUES ('schema_version', ?)",
        (str(version),),
    )


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    """Check if a table exists in the database."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone()
    return row is not None


def backup_database(db_path: str | Path) -> Path | None:
    """Create a timestamped backup of the database file.

    Args:
        db_path: Path to the database file.

    Returns:
        Path to the backup file, or None if the source doesn't exist
        or is an in-memory database.
    """
    db_path = Path(db_path)
    if not db_path.exists() or str(db_path) == ":memory:":
        return None
    ts = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_path = db_path.with_suffix(f".db.bak.{ts}")
    shutil.copy2(str(db_path), str(backup_path))
    logger.info("Database backed up", source=str(db_path), backup=str(backup_path))
    return backup_path


def check_schema(
    conn: sqlite3.Connection,
    db_path: str,
    *,
    force_init: bool = False,
) -> str:
    """Check database schema version and decide on action.

    Args:
        conn: Open SQLite connection.
        db_path: Database file path (for logging / backup).
        force_init: If True, allow overwriting unknown schemas.

    Returns:
        One of: "fresh", "current", "legacy", "migrated".

    Raises:
        SchemaVersionError: If the schema is from a newer version
            or is unrecognized (without force_init).
    """
    stored = _get_schema_version(conn)
    has_messages = _has_table(conn, "messages")

    if stored is None and not has_messages:
        # Fresh database — no tables at all
        return "fresh"

    if stored is None and has_messages:
        # Legacy database — has data but no version tracking.
        # Stamp it with the current version (v1 is the original schema).
        _set_schema_version(conn, SCHEMA_VERSION)
        conn.commit()
        logger.info(
            "Legacy database detected, stamped with schema version",
            version=SCHEMA_VERSION,
            db=db_path,
        )
        return "legacy"

    if stored == SCHEMA_VERSION:
        return "current"

    # At this point stored is guaranteed to be int (None cases returned above)
    assert stored is not None

    if stored > SCHEMA_VERSION:
        if force_init:
            logger.warning(
                "Overriding future schema version (MANSIO_FORCE_INIT=1)",
                stored_version=stored,
                expected_version=SCHEMA_VERSION,
                db=db_path,
            )
            _set_schema_version(conn, SCHEMA_VERSION)
            conn.commit()
            return "current"
        raise SchemaVersionError(
            f"Database '{db_path}' has schema version {stored}, but this "
            f"build only supports version {SCHEMA_VERSION}. Upgrade mansio "
            f"or restore from backup."
        )

    # stored < SCHEMA_VERSION — migration needed.
    # Migration functions in _MIGRATIONS run sequentially (v1→v2, v2→v3, etc.).
    if str(db_path) != ":memory:":
        backup_database(db_path)

    # Run migrations from stored+1 to SCHEMA_VERSION
    for target_ver in range(stored + 1, SCHEMA_VERSION + 1):
        migration_fn = _MIGRATIONS.get(target_ver)
        if migration_fn is None:
            raise SchemaVersionError(
                f"No migration path from schema version {stored} to "
                f"{SCHEMA_VERSION}. Back up your data and reinstall."
            )
        logger.info("Running migration", from_version=target_ver - 1, to_version=target_ver)
        migration_fn(conn)

    _set_schema_version(conn, SCHEMA_VERSION)
    conn.commit()
    logger.info("Schema migration complete", version=SCHEMA_VERSION, db=db_path)
    return "migrated"


# ── Migration registry ──────────────────────────────────────────────


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Add channels and channel_acl tables."""
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS channels (
            name     TEXT PRIMARY KEY,
            owner    TEXT NOT NULL,
            visibility TEXT NOT NULL DEFAULT 'public',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS channel_acl (
            channel    TEXT NOT NULL REFERENCES channels(name) ON DELETE CASCADE,
            agent_id   TEXT NOT NULL,
            permission TEXT NOT NULL DEFAULT 'read',
            granted_at TEXT NOT NULL DEFAULT '',
            granted_by TEXT,
            PRIMARY KEY (channel, agent_id)
        );
    """)


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Rename agent_id -> user_id in user_presence and channel_acl tables."""
    conn.executescript("""
        ALTER TABLE agent_presence RENAME TO user_presence;
        ALTER TABLE user_presence RENAME COLUMN agent_id TO user_id;
        CREATE TABLE IF NOT EXISTS channel_acl_new (
            channel    TEXT NOT NULL REFERENCES channels(name) ON DELETE CASCADE,
            user_id    TEXT NOT NULL,
            permission TEXT NOT NULL DEFAULT 'read',
            granted_at TEXT NOT NULL DEFAULT '',
            granted_by TEXT,
            PRIMARY KEY (channel, user_id)
        );
        INSERT OR IGNORE INTO channel_acl_new
            SELECT channel, agent_id, permission, granted_at, granted_by
            FROM channel_acl;
        DROP TABLE channel_acl;
        ALTER TABLE channel_acl_new RENAME TO channel_acl;
    """)


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Add ``session_id`` to user_presence and move the key to (user, session).

    Existing rows become user-level rows with ``session_id = ''``.  The
    rewrite is one transaction: a leftover ``user_presence_new`` from an
    interrupted attempt is dropped first, and any failure rolls the whole
    migration back so the old table stays usable and a rerun can succeed.
    """
    if conn.in_transaction:
        conn.commit()
    try:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DROP TABLE IF EXISTS user_presence_new")
        conn.execute(
            """
            CREATE TABLE user_presence_new (
                user_id    TEXT NOT NULL,
                session_id TEXT NOT NULL DEFAULT '',
                last_seen  TEXT NOT NULL,
                metadata   TEXT,
                PRIMARY KEY (user_id, session_id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO user_presence_new (user_id, session_id, last_seen, metadata)
                SELECT user_id, '', last_seen, metadata FROM user_presence
            """
        )
        conn.execute("DROP TABLE user_presence")
        conn.execute("ALTER TABLE user_presence_new RENAME TO user_presence")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Add the ``user_cursors`` table.

    Create-only: no existing table or row is read or changed, so the
    migration cannot lose data and a rerun is a no-op. v5 -> v6 removes
    this table again during the subscription cutover.
    """
    conn.executescript(_LEGACY_USER_CURSORS_DDL)


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """Replace poll cursors with subscriptions and add channel stream types."""
    conn.executescript(_SUBSCRIPTIONS_DDL)
    conn.execute("DROP TABLE IF EXISTS user_cursors")
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "channels" not in tables:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(channels)").fetchall()}
    if "type" not in columns:
        conn.execute("ALTER TABLE channels ADD COLUMN type TEXT NOT NULL DEFAULT 'log'")
    conn.execute(
        "UPDATE channels SET type = 'record' WHERE name LIKE 'notebook:%' OR name LIKE 'memory:%'"
    )


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """Add namespaces and the ``channels.namespace`` column."""
    conn.executescript(_NAMESPACES_DDL)
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "channels" not in tables:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(channels)").fetchall()}
    if "namespace" not in columns:
        conn.execute(
            "ALTER TABLE channels ADD COLUMN namespace TEXT "
            "REFERENCES namespaces(name) ON DELETE CASCADE"
        )


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """Add retention JSON columns to channels and namespaces."""
    for table in ("channels", "namespaces"):
        if not _has_table(conn, table):
            continue
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if "retention" not in columns:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN retention TEXT")


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """Add the per-stream ``subscription_cursors`` table for pattern subscriptions."""
    conn.executescript(_SUBSCRIPTION_CURSORS_DDL)


_MIGRATIONS: dict[int, Callable[[sqlite3.Connection], None]] = {
    2: _migrate_v1_to_v2,
    3: _migrate_v2_to_v3,
    4: _migrate_v3_to_v4,
    5: _migrate_v4_to_v5,
    6: _migrate_v5_to_v6,
    7: _migrate_v6_to_v7,
    8: _migrate_v7_to_v8,
    9: _migrate_v8_to_v9,
}


class SQLiteBackend(
    Backend,
    Presenceable,
    SubscriptionStore,
    Retentionable,
    Compactable,
    Deletable,
    ChannelStore,
    NamespaceStore,
    GroupStore,
):
    """SQLite-backed message backend.

    Supports cross-process sharing via WAL mode.

    Args:
        db_path: Path to SQLite database file. Use ":memory:" for
            ephemeral storage (testing).
    """

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        *,
        force_init: bool = False,
        presence_flush_interval: float | None = None,
    ) -> None:
        self._db_path = str(db_path)
        self._lock = threading.Lock()
        # Presence batching: heartbeats coalesce into this map and are written
        # in one transaction at most once per interval (0 writes each one).
        self._presence_interval = _presence_interval(presence_flush_interval)
        # (user, session) -> (last_seen, metadata JSON, touch_only). A touch-only
        # entry refreshes last_seen and keeps whatever metadata is stored.
        self._presence_pending: dict[tuple[str, str], tuple[str, str | None, bool]] = {}
        self._presence_timer: threading.Timer | None = None
        self._presence_flush_count = 0
        self._closed = False
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._require_json1(self._conn)
        # Set busy_timeout BEFORE any other PRAGMA so subsequent
        # statements wait for locks instead of failing immediately.
        self._conn.execute("PRAGMA busy_timeout=5000")
        # Switching to WAL journal_mode requires an exclusive lock.
        # SQLite's busy handler does NOT cover PRAGMA journal_mode
        # mutations — the lock contention surfaces as an immediate
        # OperationalError("database is locked"). Retry with backoff
        # so multiple processes can cold-start the same DB without
        # racing each other.
        self._enable_wal()

        # Schema version check — may backup and migrate, or abort.
        result = check_schema(self._conn, self._db_path, force_init=force_init)
        if result == "fresh":
            logger.info("Initializing fresh database", db=self._db_path)
        elif result == "legacy":
            logger.info("Existing database adopted", db=self._db_path)

        self._conn.executescript(_SCHEMA)
        self._ensure_queue_columns()
        self._ensure_channel_type()
        self._ensure_message_extensions()
        if result == "fresh":
            _set_schema_version(self._conn, SCHEMA_VERSION)
        self._conn.commit()

    @staticmethod
    def _require_json1(conn: sqlite3.Connection) -> None:
        """Fail fast when the sqlite3 build lacks JSON1.

        Tag queries use ``json_extract`` on the metadata column. SQLite has
        JSON1 built in since 3.38; older builds may omit the extension. A
        clear startup error is better than a first-query ``OperationalError``.
        """
        try:
            conn.execute("SELECT json_extract('{\"tag\": 1}', '$.tag')").fetchone()
        except sqlite3.OperationalError as exc:
            raise RuntimeError(
                "SQLiteBackend requires SQLite JSON1 support (json_extract); "
                "use a Python build linked against SQLite with JSON1 enabled "
                "(built in since SQLite 3.38)"
            ) from exc

    @retry(
        max_retries=50,
        base_delay=0.05,
        backoff="linear",
        retry_on=(sqlite3.OperationalError,),
        on_retry=lambda s: (
            logger.warning("WAL journal_mode switch locked, retrying", attempt=s.attempt)
            if s.attempt % 10 == 0
            else None
        ),
    )
    def _enable_wal(self) -> None:
        """Enable WAL journal mode with automatic retry on lock contention."""
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")

    def _ensure_queue_columns(self) -> None:
        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(messages)").fetchall()}
        for col, col_type in [
            ("status", "TEXT"),
            ("claimed_by", "TEXT"),
            ("claimed_at", "TEXT"),
            ("lease_until", "TEXT"),
            ("acked_at", "TEXT"),
        ]:
            if col not in existing:
                with contextlib.suppress(sqlite3.OperationalError):
                    self._conn.execute(f"ALTER TABLE messages ADD COLUMN {col} {col_type}")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_channel_status ON messages (channel, status, id)"
        )

    def _ensure_channel_type(self) -> None:
        """Add the delivery ``type`` column to a channel table that predates it."""
        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(channels)").fetchall()}
        if "type" not in existing:
            with contextlib.suppress(sqlite3.OperationalError):
                self._conn.execute(
                    "ALTER TABLE channels ADD COLUMN type TEXT NOT NULL DEFAULT 'log'"
                )

    def _ensure_message_extensions(self) -> None:
        """Idempotent migration: add parent_id, thread_id, and intent columns."""
        existing = {row[1] for row in self._conn.execute("PRAGMA table_info(messages)").fetchall()}
        for col in ("parent_id", "thread_id", "intent"):
            if col not in existing:
                with contextlib.suppress(sqlite3.OperationalError):
                    self._conn.execute(f"ALTER TABLE messages ADD COLUMN {col} TEXT")
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_channel_thread ON messages (channel, thread_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_channel_intent ON messages (channel, intent)"
        )
        # Expression indexes for the hottest tag filters. The other tag
        # filters fall back to idx_channel_id plus a json_extract check.
        for field in ("kind", "project", "task"):
            self._conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_channel_meta_{field} "
                f"ON messages (channel, json_extract(metadata, '$.{field}'), id)"
            )

    def store(self, message: Message) -> None:
        """Persist a regular message to SQLite.

        Args:
            message: Message to store.
        """
        meta_json = json.dumps(message.metadata) if message.metadata else None
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO messages "
                "(id, channel, sender, msg_type, payload, timestamp, metadata, status, "
                "parent_id, thread_id, intent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message.id,
                    message.channel,
                    message.sender,
                    message.msg_type,
                    message.payload,
                    message.timestamp,
                    meta_json,
                    None,
                    message.parent_id,
                    message.thread_id,
                    message.intent,
                ),
            )

    def store_queue(self, message: Message) -> None:
        """Persist a message as a claimable queue item.

        Args:
            message: Message to store as a queue item.
        """
        meta_json = json.dumps(message.metadata) if message.metadata else None
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO messages "
                "(id, channel, sender, msg_type, payload, timestamp, metadata, status, "
                "parent_id, thread_id, intent) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    message.id,
                    message.channel,
                    message.sender,
                    message.msg_type,
                    message.payload,
                    message.timestamp,
                    meta_json,
                    "unclaimed",
                    message.parent_id,
                    message.thread_id,
                    message.intent,
                ),
            )

    def get_message(self, message_id: str) -> Message | None:
        """Retrieve a single message by ID."""
        with self._lock:
            cursor = self._conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,))
            row = cursor.fetchone()
            return self._row_to_message(row) if row else None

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
        """Retrieve messages from a channel.

        Args:
            channel: Channel to query.
            after: If provided, only return messages with ID > this value.
            limit: Maximum number of messages to return.
            msg_type: If provided, only return messages of this type.
            order: ``"oldest"`` returns the first *limit* messages;
                ``"newest"`` returns the last *limit* messages.  Both
                return results in chronological (ascending ID) order.
            thread_id: If provided, only return messages in this thread.
            intent: If provided, only return messages with this intent.
            offset: Number of messages to skip before returning results.
            kind: If provided, match ``metadata.kind`` exactly.
            project: If provided, match ``metadata.project`` exactly.
            task: If provided, match ``metadata.task`` exactly.
            assignee: If provided, match ``metadata.assignee`` exactly.
            reviewer: If provided, match ``metadata.reviewer`` exactly.
            schema_version: If provided, match ``metadata.schema_version``
                exactly.

        Returns:
            Messages in chronological order (oldest first).

        Notes:
            Tag filters use ``json_extract`` over the metadata column. The
            ``kind``, ``project`` and ``task`` filters have composite
            expression indexes ``(channel, json_extract(...), id)``; the
            remaining tag filters use ``idx_channel_id`` and evaluate the
            JSON expression per candidate row.
        """
        with self._lock:
            clauses = ["channel = ?"]
            params: list = [channel]
            if after:
                clauses.append("id > ?")
                params.append(after)
            if msg_type is not None:
                clauses.append("msg_type = ?")
                params.append(msg_type)
            if thread_id is not None:
                clauses.append("thread_id = ?")
                params.append(thread_id)
            if intent is not None:
                clauses.append("intent = ?")
                params.append(intent)
            for field, value in (
                ("kind", kind),
                ("project", project),
                ("task", task),
                ("assignee", assignee),
                ("reviewer", reviewer),
                ("schema_version", schema_version),
            ):
                if value is not None:
                    clauses.append(f"json_extract(metadata, '$.{field}') = ?")
                    params.append(value)
            where = " AND ".join(clauses)
            if order == "newest":
                # For newest+offset: skip `offset` most-recent rows,
                # then return next `limit` in chronological order.
                params.append(limit)
                params.append(offset)
                sql = (
                    f"SELECT * FROM ("
                    f"SELECT * FROM messages WHERE {where} "
                    f"ORDER BY id DESC LIMIT ? OFFSET ?"
                    f") sub ORDER BY id ASC"
                )
            else:
                params.append(limit)
                sql = f"SELECT * FROM messages WHERE {where} ORDER BY id ASC LIMIT ? OFFSET ?"
                params.append(offset)
            cursor = self._conn.execute(sql, params)
            return [self._row_to_message(row) for row in cursor.fetchall()]

    def list_channels_detail(self) -> list[dict]:
        """List all channels with metadata.

        Returns:
            List of dicts with keys: name, message_count, last_activity,
            sender_count, type.
        """
        with self._lock:
            cursor = self._conn.execute(
                "SELECT channel, COUNT(*) as message_count, "
                "MAX(timestamp) as last_activity, "
                "COUNT(DISTINCT sender) as sender_count "
                "FROM messages GROUP BY channel ORDER BY channel"
            )
            return [
                {
                    "name": row["channel"],
                    "message_count": row["message_count"],
                    "last_activity": row["last_activity"],
                    "sender_count": row["sender_count"],
                    "type": _infer_channel_type(row["channel"]),
                }
                for row in cursor.fetchall()
            ]

    def list_channels(self) -> list[str]:
        """List all channels that have at least one message.

        Returns:
            Sorted list of channel names.
        """
        with self._lock:
            cursor = self._conn.execute("SELECT DISTINCT channel FROM messages ORDER BY channel")
            return [row["channel"] for row in cursor.fetchall()]

    def close(self) -> None:
        """Close the SQLite database connection.

        Takes the backend lock so a statement running on another thread (a
        presence write still in flight at server shutdown) finishes first;
        closing the connection under it crashes the interpreter.
        """
        with self._lock:
            self._closed = True
            self._cancel_presence_timer()
            try:
                self._flush_presence_locked()
            except Exception as exc:  # noqa: BLE001 - presence is ephemeral; never block shutdown
                logger.warning("Presence flush on close failed", error=str(exc))
            self._conn.close()

    def message_count(self, channel: str | None = None) -> int:
        """Count messages, optionally filtered by channel.

        Args:
            channel: If provided, count only messages in this channel.

        Returns:
            Number of messages.
        """
        with self._lock:
            if channel:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE channel = ?", (channel,)
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()
            return row[0]

    def search(
        self,
        after: str | None = None,
        limit: int = 100,
        channel: str | None = None,
        sender: str | None = None,
        msg_type: str | None = None,
    ) -> list[Message]:
        """Query messages across all channels with optional filters.

        Args:
            after: Cursor for pagination (message ID).
            limit: Maximum number of messages to return.
            channel: Filter by channel name.
            sender: Filter by sender.
            msg_type: Filter by message type.

        Returns:
            Messages in chronological order (oldest first).
        """
        clauses: list[str] = []
        params: list = []
        if channel:
            clauses.append("channel = ?")
            params.append(channel)
        if sender:
            clauses.append("sender = ?")
            params.append(sender)
        if msg_type is not None:
            clauses.append("msg_type = ?")
            params.append(msg_type)
        if after:
            clauses.append("id > ?")
            params.append(after)

        where = " AND ".join(clauses) if clauses else "1=1"
        params.append(limit)
        with self._lock:
            cursor = self._conn.execute(
                f"SELECT * FROM messages WHERE {where} ORDER BY id ASC LIMIT ?",
                params,
            )
            return [self._row_to_message(row) for row in cursor.fetchall()]

    def stats(self) -> dict:
        """Return aggregate statistics for admin dashboard.

        Returns:
            Dict with total_messages, total_channels, total_senders,
            channel_breakdown, and msg_type_distribution.
        """
        with self._lock:
            total = self._conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            channels = self._conn.execute(
                "SELECT COUNT(DISTINCT channel) FROM messages"
            ).fetchone()[0]
            senders = self._conn.execute("SELECT COUNT(DISTINCT sender) FROM messages").fetchone()[
                0
            ]

            breakdown = []
            for row in self._conn.execute(
                "SELECT channel, COUNT(*) as cnt, MAX(timestamp) as last_ts, "
                "COUNT(DISTINCT sender) as scnt "
                "FROM messages GROUP BY channel ORDER BY cnt DESC"
            ).fetchall():
                breakdown.append(
                    {
                        "channel": row[0],
                        "message_count": row[1],
                        "last_message_time": row[2],
                        "sender_count": row[3],
                    }
                )

            types = []
            for row in self._conn.execute(
                "SELECT msg_type, COUNT(*) as cnt FROM messages GROUP BY msg_type ORDER BY cnt DESC"
            ).fetchall():
                types.append({"msg_type": row[0], "count": row[1]})

            return {
                "total_messages": total,
                "total_channels": channels,
                "total_senders": senders,
                "channel_breakdown": breakdown,
                "msg_type_distribution": types,
            }

    def recent_timestamps(self, seconds: int = 60) -> list[str]:
        """Return timestamps of messages from the last N seconds.

        Args:
            seconds: Time window in seconds.

        Returns:
            List of ISO 8601 timestamp strings, sorted ascending.
        """
        with self._lock:
            cutoff = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
            cursor = self._conn.execute(
                "SELECT timestamp FROM messages WHERE timestamp > ? ORDER BY timestamp ASC",
                (cutoff,),
            )
            return [row[0] for row in cursor.fetchall()]

    @staticmethod
    def _row_to_message(row: sqlite3.Row) -> Message:
        """Convert a database row to a Message instance.

        Args:
            row: SQLite row with message columns.

        Returns:
            Corresponding Message object.
        """
        meta_raw = row["metadata"]
        metadata = json.loads(meta_raw) if meta_raw else None
        # parent_id/thread_id/intent may not exist in old DBs before migration runs
        try:
            parent_id = row["parent_id"]
        except (IndexError, KeyError):
            parent_id = None
        try:
            thread_id = row["thread_id"]
        except (IndexError, KeyError):
            thread_id = None
        try:
            intent = row["intent"]
        except (IndexError, KeyError):
            intent = None
        return Message(
            id=row["id"],
            channel=row["channel"],
            sender=row["sender"],
            msg_type=row["msg_type"],
            payload=row["payload"],
            timestamp=row["timestamp"],
            metadata=metadata,
            parent_id=parent_id or None,
            thread_id=thread_id or None,
            intent=intent or None,
        )

    def queue_claim(
        self,
        channel: str,
        claimed_by: str,
        *,
        lease_seconds: int = 300,
        message_id: str | None = None,
        assignee: str | None = None,
        owner: str | None = None,
    ) -> ClaimResult | None:
        now = datetime.now(timezone.utc)
        claimed_at = now.isoformat()
        lease_until = (now + timedelta(seconds=lease_seconds)).isoformat()
        with self._lock:
            # Candidates are read and the winner updated under one lock hold,
            # so the selector (which inspects metadata) stays atomic.
            where = (
                "channel = ? AND (status = 'unclaimed' OR (status = 'claimed' AND lease_until < ?))"
            )
            params: list[str] = [channel, claimed_at]
            if message_id is not None:
                where += " AND id = ?"
                params.append(message_id)
            if assignee is not None:
                where += (
                    " AND json_extract(metadata, '$.kind') = 'task'"
                    " AND json_extract(metadata, '$.assignee') = ?"
                )
                params.append(assignee)
            if owner is not None:
                # Unassigned (no or null assignee) or assigned to the claimant.
                where += (
                    " AND (json_extract(metadata, '$.assignee') IS NULL"
                    " OR json_extract(metadata, '$.assignee') = ?)"
                )
                params.append(owner)
            cursor = self._conn.execute(
                "UPDATE messages "
                "SET status = 'claimed', claimed_by = ?, claimed_at = ?, lease_until = ? "
                f"WHERE id = (SELECT id FROM messages WHERE {where} ORDER BY id ASC LIMIT 1) "
                "RETURNING *",
                (claimed_by, claimed_at, lease_until, *params),
            )
            row = cursor.fetchone()
            self._conn.commit()
            if row is None:
                return None
            return ClaimResult(
                message=self._row_to_message(row),
                status="claimed",
                claimed_by=claimed_by,
                claimed_at=claimed_at,
                lease_until=lease_until,
            )

    def queue_ack(self, message_id: str, claimed_by: str) -> ClaimResult | None:
        acked_at = datetime.now(timezone.utc).isoformat()
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE messages SET status = 'completed', acked_at = ? "
                "WHERE id = ? AND claimed_by = ? AND status = 'claimed' "
                "RETURNING *",
                (acked_at, message_id, claimed_by),
            )
            row = cursor.fetchone()
            self._conn.commit()
            if row is None:
                return None
            return ClaimResult(
                message=self._row_to_message(row),
                status="completed",
                claimed_by=row["claimed_by"],
                claimed_at=row["claimed_at"],
                acked_at=acked_at,
            )

    def queue_status(self, message_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT status, claimed_by, claimed_at, lease_until, acked_at "
                "FROM messages WHERE id = ? AND status IS NOT NULL",
                (message_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "status": row["status"],
                "claimed_by": row["claimed_by"],
                "claimed_at": row["claimed_at"],
                "lease_until": row["lease_until"],
                "acked_at": row["acked_at"],
            }

    def release_claims(self, claimed_by: str) -> int:
        """Reset every unacknowledged claim held by *claimed_by*."""
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE messages SET status = 'unclaimed', claimed_by = NULL, "
                "claimed_at = NULL, lease_until = NULL "
                "WHERE status = 'claimed' AND claimed_by = ?",
                (claimed_by,),
            )
            self._conn.commit()
            return cursor.rowcount

    def queue_stats(self, channel: str | None = None) -> dict:
        with self._lock:
            if channel:
                rows = self._conn.execute(
                    "SELECT status, COUNT(*) FROM messages "
                    "WHERE channel = ? AND status IS NOT NULL GROUP BY status",
                    (channel,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT status, COUNT(*) FROM messages "
                    "WHERE status IS NOT NULL GROUP BY status",
                ).fetchall()
        result = {"unclaimed": 0, "claimed": 0, "completed": 0}
        for row in rows:
            if row[0] in result:
                result[row[0]] = row[1]
        return result

    def queue_retire(self, max_age_seconds: int = 86400, max_per_channel: int = 1000) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM messages WHERE status = 'completed' AND claimed_at < ?",
                (cutoff,),
            )
            deleted = cur.rowcount
            channels = self._conn.execute(
                "SELECT DISTINCT channel FROM messages WHERE status = 'completed'"
            ).fetchall()
            for (ch,) in channels:
                cur2 = self._conn.execute(
                    "DELETE FROM messages WHERE status = 'completed' AND channel = ? "
                    "AND id NOT IN ("
                    "  SELECT id FROM messages "
                    "  WHERE status = 'completed' AND channel = ? "
                    "  ORDER BY id DESC LIMIT ?"
                    ")",
                    (ch, ch, max_per_channel),
                )
                deleted += cur2.rowcount
            self._conn.commit()
        return deleted

    # ── Deletion ─────────────────────────────────────────────

    def delete_channel(self, channel: str) -> int:
        """Delete a channel and all its messages.

        Args:
            channel: Channel name to delete.

        Returns:
            Number of messages deleted.
        """
        with self._lock:
            cursor = self._conn.execute("DELETE FROM messages WHERE channel = ?", (channel,))
            self._conn.commit()
            return cursor.rowcount

    def delete_message(self, message_id: str) -> bool:
        """Delete a single message by ID.

        Args:
            message_id: ID of the message to delete.

        Returns:
            True if the message was found and deleted, False otherwise.
        """
        with self._lock:
            cursor = self._conn.execute("DELETE FROM messages WHERE id = ?", (message_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def info(self) -> dict:
        """Return backend type, config, and usage info."""
        info_dict: dict = {
            "type": "sqlite",
            "db_path": self._db_path,
            "journal_mode": "WAL",
        }
        with self._lock:
            info_dict["total_messages"] = self._conn.execute(
                "SELECT COUNT(*) FROM messages"
            ).fetchone()[0]
            info_dict["total_channels"] = self._conn.execute(
                "SELECT COUNT(DISTINCT channel) FROM messages"
            ).fetchone()[0]
            page_count = self._conn.execute("PRAGMA page_count").fetchone()[0]
            page_size = self._conn.execute("PRAGMA page_size").fetchone()[0]
            info_dict["db_size_bytes"] = page_count * page_size
            info_dict["db_size_mb"] = round(page_count * page_size / (1024 * 1024), 2)
            freelist = self._conn.execute("PRAGMA freelist_count").fetchone()[0]
            info_dict["freelist_pages"] = freelist

        if self._db_path != ":memory:" and os.path.exists(self._db_path):
            info_dict["file_size_bytes"] = os.path.getsize(self._db_path)
            info_dict["file_size_mb"] = round(os.path.getsize(self._db_path) / (1024 * 1024), 2)
            wal_path = self._db_path + "-wal"
            if os.path.exists(wal_path):
                info_dict["wal_size_bytes"] = os.path.getsize(wal_path)
                info_dict["wal_size_mb"] = round(os.path.getsize(wal_path) / (1024 * 1024), 2)

        return info_dict

    # ── Channel metadata & ACL ────────────────────────────────

    def create_channel(self, meta: ChannelMeta, acl: list[ACLEntry] | None = None) -> None:
        stream_type = _validate_stream_type(meta.type)
        # The connection context commits on success and rolls back on any
        # exception, so a failed statement cannot leave its transaction open
        # on the shared connection.
        with self._lock, self._conn:
            try:
                self._conn.execute(
                    "INSERT INTO channels "
                    "(name, owner, visibility, created_at, type, namespace, retention) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        meta.name,
                        meta.owner,
                        meta.visibility,
                        meta.created_at,
                        stream_type,
                        meta.namespace,
                        _encode_retention(meta.retention),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                # Only the channel INSERT means "already exists"; an ACL
                # failure below propagates as itself.
                raise ValueError(f"Channel '{meta.name}' already exists") from exc
            if acl:
                self._conn.executemany(
                    "INSERT OR REPLACE INTO channel_acl "
                    "(channel, user_id, permission, granted_at, granted_by) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [(e.channel, e.user_id, e.permission, e.granted_at, e.granted_by) for e in acl],
                )

    def get_channel(self, name: str) -> ChannelMeta | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT name, owner, visibility, created_at, type, namespace, retention "
                "FROM channels WHERE name = ?",
                (name,),
            ).fetchone()
            if row is None:
                return None
            return ChannelMeta(
                name=row[0],
                owner=row[1],
                visibility=row[2],
                created_at=row[3],
                type=row[4],
                namespace=row[5],
                retention=_decode_retention(row[6]),
            )

    def list_channels_meta(self, namespace: str | None = None) -> list[ChannelMeta]:
        with self._lock:
            if namespace is None:
                rows = self._conn.execute(
                    "SELECT name, owner, visibility, created_at, type, namespace, retention "
                    "FROM channels ORDER BY name"
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT name, owner, visibility, created_at, type, namespace, retention "
                    "FROM channels WHERE namespace = ? ORDER BY name",
                    (namespace,),
                ).fetchall()
            return [
                ChannelMeta(
                    name=r[0],
                    owner=r[1],
                    visibility=r[2],
                    created_at=r[3],
                    type=r[4],
                    namespace=r[5],
                    retention=_decode_retention(r[6]),
                )
                for r in rows
            ]

    def update_channel(
        self,
        name: str,
        *,
        visibility: str | None = None,
        owner: str | None = None,
        stream_type: str | None = None,
    ) -> bool:
        if stream_type is not None:
            _validate_stream_type(stream_type)
        with self._lock:
            sets: list[str] = []
            params: list[str] = []
            if visibility is not None:
                sets.append("visibility = ?")
                params.append(visibility)
            if owner is not None:
                sets.append("owner = ?")
                params.append(owner)
            if stream_type is not None:
                sets.append("type = ?")
                params.append(stream_type)
            if not sets:
                # A direct SELECT: calling get_channel() here would re-enter
                # the non-reentrant self._lock and deadlock.
                row = self._conn.execute(
                    "SELECT 1 FROM channels WHERE name = ?", (name,)
                ).fetchone()
                return row is not None
            params.append(name)
            cursor = self._conn.execute(
                f"UPDATE channels SET {', '.join(sets)} WHERE name = ?", params
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def delete_channel_meta(self, name: str) -> bool:
        with self._lock:
            # ACL entries cascade-deleted via FK
            cursor = self._conn.execute("DELETE FROM channels WHERE name = ?", (name,))
            self._conn.execute("DELETE FROM subscription_cursors WHERE stream = ?", (name,))
            self._conn.commit()
            return cursor.rowcount > 0

    def set_acl(self, channel: str, entries: list[ACLEntry]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM channel_acl WHERE channel = ?", (channel,))
            if entries:
                self._conn.executemany(
                    "INSERT INTO channel_acl "
                    "(channel, user_id, permission, granted_at, granted_by) "
                    "VALUES (?, ?, ?, ?, ?)",
                    [
                        (e.channel, e.user_id, e.permission, e.granted_at, e.granted_by)
                        for e in entries
                    ],
                )
            self._conn.commit()

    def get_acl(self, channel: str) -> list[ACLEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT channel, user_id, permission, granted_at, granted_by "
                "FROM channel_acl WHERE channel = ? ORDER BY user_id",
                (channel,),
            ).fetchall()
            return [
                ACLEntry(
                    channel=r[0],
                    user_id=r[1],
                    permission=r[2],
                    granted_at=r[3],
                    granted_by=r[4],
                )
                for r in rows
            ]

    def add_acl_entry(self, entry: ACLEntry) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO channel_acl "
                "(channel, user_id, permission, granted_at, granted_by) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.channel,
                    entry.user_id,
                    entry.permission,
                    entry.granted_at,
                    entry.granted_by,
                ),
            )
            self._conn.commit()

    def remove_acl_entry(self, channel: str, user_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM channel_acl WHERE channel = ? AND user_id = ?",
                (channel, user_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    # ── Namespaces ────────────────────────────────────────────

    def create_namespace(self, namespace: Namespace) -> None:
        stream_types = ("log", "queue", "record")
        if namespace.template not in ("project", "tenant", "self"):
            raise ValueError(f"Unknown namespace template '{namespace.template}'")
        if namespace.template == "self" and not namespace.owner:
            raise ValueError("A self namespace requires an owner")
        owner = namespace.owner or namespace.account_id or "_system"
        with self._lock, self._conn:
            try:
                self._conn.execute(
                    "INSERT INTO namespaces "
                    "(name, template, owner, account_id, created_at, retention) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        namespace.name,
                        namespace.template,
                        namespace.owner,
                        namespace.account_id,
                        namespace.created_at,
                        _encode_retention(namespace.retention),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"Namespace '{namespace.name}' already exists") from exc
            for stream, stream_type in namespace.default_streams:
                if stream_type not in stream_types:
                    raise ValueError(f"Unknown stream type '{stream_type}'")
                channel = namespace_stream_name(namespace.name, stream)
                try:
                    self._conn.execute(
                        "INSERT INTO channels "
                        "(name, owner, visibility, created_at, type, namespace, retention) "
                        "VALUES (?, ?, 'private', ?, ?, ?, ?)",
                        (
                            channel,
                            owner,
                            namespace.created_at,
                            stream_type,
                            namespace.name,
                            _encode_retention(namespace.retention),
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Channel '{channel}' already exists") from exc
                if namespace.template == "self":
                    self._conn.execute(
                        "INSERT INTO channel_acl "
                        "(channel, user_id, permission, granted_at, granted_by) "
                        "VALUES (?, ?, 'owner', ?, ?)",
                        (channel, owner, namespace.created_at, owner),
                    )

    def get_namespace(self, name: str) -> Namespace | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT name, template, owner, account_id, created_at, retention "
                "FROM namespaces WHERE name = ?",
                (name,),
            ).fetchone()
        if row is None:
            return None
        return Namespace(
            name=row[0],
            template=row[1],
            owner=row[2],
            account_id=row[3],
            created_at=row[4],
            retention=_decode_retention(row[5]),
        )

    def list_namespaces(self) -> list[Namespace]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, template, owner, account_id, created_at, retention "
                "FROM namespaces ORDER BY name"
            ).fetchall()
        return [
            Namespace(
                name=r[0],
                template=r[1],
                owner=r[2],
                account_id=r[3],
                created_at=r[4],
                retention=_decode_retention(r[5]),
            )
            for r in rows
        ]

    def delete_namespace(self, name: str) -> bool:
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT name FROM channels WHERE namespace = ?", (name,)
            ).fetchall()
            channels = [row[0] for row in rows]
            for channel in channels:
                self._conn.execute("DELETE FROM messages WHERE channel = ?", (channel,))
                self._conn.execute("DELETE FROM subscriptions WHERE stream = ?", (channel,))
                self._conn.execute("DELETE FROM subscription_cursors WHERE stream = ?", (channel,))
            self._conn.execute("DELETE FROM channels WHERE namespace = ?", (name,))
            self._conn.execute("DELETE FROM namespace_acl WHERE namespace = ?", (name,))
            cursor = self._conn.execute("DELETE FROM namespaces WHERE name = ?", (name,))
            return cursor.rowcount > 0

    def get_namespace_acl(self, namespace: str) -> list[ACLEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT namespace, user_id, permission, granted_at, granted_by "
                "FROM namespace_acl WHERE namespace = ? ORDER BY user_id",
                (namespace,),
            ).fetchall()
        return [
            ACLEntry(
                channel=r[0],
                user_id=r[1],
                permission=r[2],
                granted_at=r[3],
                granted_by=r[4],
            )
            for r in rows
        ]

    def add_namespace_acl_entry(self, entry: ACLEntry) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO namespace_acl "
                "(namespace, user_id, permission, granted_at, granted_by) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    entry.channel,
                    entry.user_id,
                    entry.permission,
                    entry.granted_at,
                    entry.granted_by,
                ),
            )
            self._conn.commit()

    def remove_namespace_acl_entry(self, namespace: str, user_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM namespace_acl WHERE namespace = ? AND user_id = ?",
                (namespace, user_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def check_namespace_access(self, namespace: str, user_id: str, required: str = "read") -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT owner FROM namespaces WHERE name = ?", (namespace,)
            ).fetchone()
            if row is None:
                return False
            if row[0] == user_id:
                return True
            permissions = [
                r[0]
                for r in self._conn.execute(
                    "SELECT permission FROM namespace_acl WHERE namespace = ? AND user_id = ?",
                    (namespace, user_id),
                ).fetchall()
            ]
        return any(permission_allows(permission, required) for permission in permissions)

    def check_access(self, channel: str, user_id: str, required: str = "read") -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT owner, visibility FROM channels WHERE name = ?", (channel,)
            ).fetchone()
            if row is None:
                return True  # unregistered channels are public
            owner, visibility = row[0], row[1]
            if access_allowed(owner, visibility, None, user_id, required):
                # Owner, unregistered, or public read/publish: no ACL row can
                # change the answer, so skip the second query.
                return True
            perms = [
                row[0]
                for row in self._conn.execute(
                    "SELECT permission FROM channel_acl "
                    f"WHERE channel = ? AND {_EFFECTIVE_ACL_MATCH}",
                    (channel, user_id, user_id),
                ).fetchall()
            ]
        return _any_allowed(owner, visibility, perms, user_id, required)

    def check_access_many(
        self, channels: Sequence[str], user_id: str, required: str = "read"
    ) -> dict[str, bool]:
        names = list(dict.fromkeys(channels))
        if not names:
            return {}
        result: dict[str, bool] = {}
        with self._lock:
            for start in range(0, len(names), _ACCESS_QUERY_CHUNK):
                chunk = names[start : start + _ACCESS_QUERY_CHUNK]
                placeholders = ",".join("?" * len(chunk))
                rows = self._conn.execute(
                    f"SELECT name, owner, visibility, type FROM channels "
                    f"WHERE name IN ({placeholders})",
                    chunk,
                ).fetchall()
                acl_rows = self._conn.execute(
                    "SELECT channel, permission FROM channel_acl "
                    f"WHERE {_EFFECTIVE_ACL_MATCH} AND channel IN ({placeholders})",
                    [user_id, user_id, *chunk],
                ).fetchall()
                meta = {row[0]: (row[1], row[2], row[3]) for row in rows}
                perms: dict[str, list[str]] = {}
                for row in acl_rows:
                    perms.setdefault(row[0], []).append(row[1])
                for name in chunk:
                    owner, visibility, stream_type = meta.get(name, (None, None, "log"))
                    if stream_type == "record":
                        result[name] = owner == user_id
                        continue
                    result[name] = _any_allowed(
                        owner, visibility, perms.get(name, []), user_id, required
                    )
        return result

    # ── Groups ────────────────────────────────────────────────

    def create_group(self, group: ACLGroup) -> None:
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO acl_groups (group_id, account_id, name, created_at, created_by) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        group.group_id,
                        group.account_id,
                        group.name,
                        group.created_at,
                        group.created_by,
                    ),
                )
                self._conn.commit()
            except sqlite3.IntegrityError as exc:
                self._conn.rollback()
                raise ValueError(f"group '{group.group_id}' already exists") from exc

    def get_group(self, group_id: str) -> ACLGroup | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT group_id, account_id, name, created_at, created_by "
                "FROM acl_groups WHERE group_id = ?",
                (group_id,),
            ).fetchone()
        return ACLGroup(*row) if row is not None else None

    def list_groups(self, account_id: str | None = None) -> list[ACLGroup]:
        sql = "SELECT group_id, account_id, name, created_at, created_by FROM acl_groups"
        params: tuple[str, ...] = ()
        if account_id is not None:
            sql += " WHERE account_id = ?"
            params = (account_id,)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY group_id", params).fetchall()
        return [ACLGroup(*row) for row in rows]

    def delete_group(self, group_id: str) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM channel_acl WHERE user_id = ?", (f"group:{group_id}",))
            self._conn.execute("DELETE FROM acl_group_members WHERE group_id = ?", (group_id,))
            cursor = self._conn.execute("DELETE FROM acl_groups WHERE group_id = ?", (group_id,))
            self._conn.commit()
            return cursor.rowcount > 0

    def count_group_acl_entries(self, group_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM channel_acl WHERE user_id = ?", (f"group:{group_id}",)
            ).fetchone()
        return int(row[0])

    def add_group_member(self, group_id: str, user_id: str) -> bool:
        with self._lock:
            if (
                self._conn.execute(
                    "SELECT 1 FROM acl_groups WHERE group_id = ?", (group_id,)
                ).fetchone()
                is None
            ):
                raise ValueError(f"group '{group_id}' not found")
            cursor = self._conn.execute(
                "INSERT OR IGNORE INTO acl_group_members (group_id, user_id, added_at) "
                "VALUES (?, ?, ?)",
                (group_id, user_id, datetime.now(timezone.utc).isoformat()),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def remove_group_member(self, group_id: str, user_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM acl_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, user_id),
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def list_group_members(self, group_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT user_id FROM acl_group_members WHERE group_id = ? ORDER BY user_id",
                (group_id,),
            ).fetchall()
        return [row[0] for row in rows]

    def list_user_groups(self, user_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT group_id FROM acl_group_members WHERE user_id = ? ORDER BY group_id",
                (user_id,),
            ).fetchall()
        return [row[0] for row in rows]

    def remove_user_from_groups(self, user_id: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM acl_group_members WHERE user_id = ?", (user_id,)
            )
            self._conn.commit()
            return cursor.rowcount

    def get_effective_permissions(self, channel: str, user_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT permission FROM channel_acl WHERE channel = ? AND {_EFFECTIVE_ACL_MATCH}",
                (channel, user_id, user_id),
            ).fetchall()
        return [row[0] for row in rows]

    # ── Subscriptions ─────────────────────────────────────────

    _SUBSCRIPTION_COLUMNS = (
        "id, user_id, session_id, stream, mode, filter, cursor, created_at, updated_at"
    )

    @staticmethod
    def _subscription_from_row(row: sqlite3.Row) -> Subscription:
        return Subscription(
            id=row[0],
            user_id=row[1],
            session_id=row[2],
            stream=row[3],
            mode=row[4],
            filter=_decode_filter(row[5]),
            cursor=row[6],
            created_at=row[7],
            updated_at=row[8],
        )

    def create_or_get_subscription(
        self,
        user_id: str,
        session_id: str,
        stream: str,
        mode: str,
        filter: dict | None,
    ) -> Subscription:
        if mode not in SUBSCRIPTION_MODES:
            allowed = ", ".join(SUBSCRIPTION_MODES)
            raise ValueError(f"subscription mode must be one of: {allowed}")
        filter_json = _canonical_filter(filter)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO subscriptions "
                "(id, user_id, session_id, stream, mode, filter, cursor, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)",
                (str(uuid.uuid4()), user_id, session_id, stream, mode, filter_json, now, now),
            )
            row = self._conn.execute(
                f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions "
                "WHERE user_id = ? AND session_id = ? AND stream = ? AND mode = ? AND filter = ?",
                (user_id, session_id, stream, mode, filter_json),
            ).fetchone()
        assert row is not None
        return self._subscription_from_row(row)

    def get_subscription(self, sub_id: str, user_id: str) -> Subscription | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions "
                "WHERE id = ? AND user_id = ?",
                (sub_id, user_id),
            ).fetchone()
        return None if row is None else self._subscription_from_row(row)

    def find_subscription(self, sub_id: str) -> Subscription | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions WHERE id = ?",
                (sub_id,),
            ).fetchone()
        return None if row is None else self._subscription_from_row(row)

    def list_subscriptions(self, user_id: str, session_id: str | None = None) -> list[Subscription]:
        with self._lock:
            if session_id is None:
                rows = self._conn.execute(
                    f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions "
                    "WHERE user_id = ? ORDER BY created_at, id",
                    (user_id,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions "
                    "WHERE user_id = ? AND session_id = ? ORDER BY created_at, id",
                    (user_id, session_id),
                ).fetchall()
        return [self._subscription_from_row(row) for row in rows]

    def advance_subscription(self, sub_id: str, user_id: str, cursor: str) -> Subscription | None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE subscriptions SET cursor = ?, updated_at = ? "
                "WHERE id = ? AND user_id = ? AND cursor < ?",
                (cursor, now, sub_id, user_id, cursor),
            )
            row = self._conn.execute(
                f"SELECT {self._SUBSCRIPTION_COLUMNS} FROM subscriptions "
                "WHERE id = ? AND user_id = ?",
                (sub_id, user_id),
            ).fetchone()
        return None if row is None else self._subscription_from_row(row)

    def delete_subscription(self, sub_id: str, user_id: str) -> bool:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM subscription_cursors WHERE subscription_id = ? "
                "AND subscription_id IN (SELECT id FROM subscriptions WHERE id = ? AND user_id = ?)",
                (sub_id, sub_id, user_id),
            )
            cursor = self._conn.execute(
                "DELETE FROM subscriptions WHERE id = ? AND user_id = ?",
                (sub_id, user_id),
            )
            return cursor.rowcount > 0

    def delete_subscriptions(self, user_id: str, session_id: str | None = None) -> int:
        with self._lock, self._conn:
            if session_id is None:
                self._conn.execute(
                    "DELETE FROM subscription_cursors WHERE subscription_id IN "
                    "(SELECT id FROM subscriptions WHERE user_id = ?)",
                    (user_id,),
                )
                cursor = self._conn.execute(
                    "DELETE FROM subscriptions WHERE user_id = ?", (user_id,)
                )
            else:
                self._conn.execute(
                    "DELETE FROM subscription_cursors WHERE subscription_id IN "
                    "(SELECT id FROM subscriptions WHERE user_id = ? AND session_id = ?)",
                    (user_id, session_id),
                )
                cursor = self._conn.execute(
                    "DELETE FROM subscriptions WHERE user_id = ? AND session_id = ?",
                    (user_id, session_id),
                )
            return cursor.rowcount

    def subscription_sessions(self, user_id: str) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT session_id FROM subscriptions "
                "WHERE user_id = ? AND session_id != '' ORDER BY session_id",
                (user_id,),
            ).fetchall()
        return [row[0] for row in rows]

    def subscription_counts_by_stream(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stream, COUNT(*) FROM subscriptions GROUP BY stream"
            ).fetchall()
        return {row[0]: int(row[1]) for row in rows}

    def get_subscription_cursors(self, subscription_id: str) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT stream, cursor FROM subscription_cursors "
                "WHERE subscription_id = ? ORDER BY stream",
                (subscription_id,),
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def advance_subscription_cursors(
        self, subscription_id: str, cursors: Mapping[str, str]
    ) -> dict[str, str]:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            for stream in sorted(cursors):
                cursor = cursors[stream]
                if not isinstance(cursor, str) or not cursor:
                    continue
                self._conn.execute(
                    "INSERT INTO subscription_cursors "
                    "(subscription_id, stream, cursor, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(subscription_id, stream) DO UPDATE SET "
                    "cursor = excluded.cursor, updated_at = excluded.updated_at "
                    "WHERE excluded.cursor > subscription_cursors.cursor",
                    (subscription_id, stream, cursor, now),
                )
            rows = self._conn.execute(
                "SELECT stream, cursor FROM subscription_cursors "
                "WHERE subscription_id = ? ORDER BY stream",
                (subscription_id,),
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def delete_subscription_cursors_for_stream(self, stream: str) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM subscription_cursors WHERE stream = ?", (stream,)
            )
            self._conn.commit()
            return cursor.rowcount

    # ── Presence ──────────────────────────────────────────────

    def heartbeat(
        self, user_id: str, metadata: dict | None = None, *, session_id: str = ""
    ) -> None:
        """Record a heartbeat for *user_id* (one row per session).

        Metadata is stored exactly, replacing the previous value: ``None``
        clears it and ``{}`` stays an empty map.
        """
        now = datetime.now(timezone.utc).isoformat()
        meta_json = json.dumps(metadata) if metadata is not None else None
        with self._lock:
            self._presence_pending[(user_id, session_id)] = (now, meta_json, False)
            self._after_presence_write_locked()

    def touch_presence(self, user_id: str, *, session_id: str = "") -> None:
        """Refresh ``last_seen`` and keep the stored metadata.

        A pending explicit heartbeat for the same row keeps its metadata and
        only gets the newer ``last_seen``; a new row is created without metadata.
        """
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            key = (user_id, session_id)
            pending = self._presence_pending.get(key)
            if pending is None:
                self._presence_pending[key] = (now, None, True)
            else:
                self._presence_pending[key] = (now, pending[1], pending[2])
            self._after_presence_write_locked()

    def _after_presence_write_locked(self) -> None:
        if self._presence_interval <= 0:
            self._flush_presence_locked()
        elif self._presence_timer is None and not self._closed:
            self._schedule_presence_flush()

    @property
    def presence_flush_count(self) -> int:
        """Number of presence transactions committed so far (for tests and metrics)."""
        return self._presence_flush_count

    def _schedule_presence_flush(self) -> None:
        timer = threading.Timer(self._presence_interval, self._presence_timer_fired)
        timer.daemon = True
        self._presence_timer = timer
        timer.start()

    def _cancel_presence_timer(self) -> None:
        timer, self._presence_timer = self._presence_timer, None
        if timer is not None:
            timer.cancel()

    def _presence_timer_fired(self) -> None:
        with self._lock:
            self._presence_timer = None
            if self._closed:
                return
            try:
                self._flush_presence_locked()
            except Exception as exc:  # noqa: BLE001 - the rows stay pending; retry next interval
                logger.warning("Presence flush failed; will retry", error=str(exc))
                self._schedule_presence_flush()

    def _flush_presence_locked(self) -> None:
        """Write every pending heartbeat in one transaction; caller holds the lock.

        On failure the transaction is rolled back and the rows stay pending, so
        the next flush retries them; the error propagates to the caller.
        """
        if not self._presence_pending:
            return
        full = [
            (user_id, session_id, last_seen, meta_json)
            for (user_id, session_id), (
                last_seen,
                meta_json,
                touch,
            ) in self._presence_pending.items()
            if not touch
        ]
        touched = [
            (user_id, session_id, last_seen, None)
            for (user_id, session_id), (last_seen, _meta, touch) in self._presence_pending.items()
            if touch
        ]
        try:
            self._conn.executemany(
                "INSERT INTO user_presence (user_id, session_id, last_seen, metadata) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, session_id) DO UPDATE SET "
                "last_seen = excluded.last_seen, metadata = excluded.metadata",
                full,
            )
            self._conn.executemany(
                "INSERT INTO user_presence (user_id, session_id, last_seen, metadata) "
                "VALUES (?, ?, ?, ?) "
                "ON CONFLICT(user_id, session_id) DO UPDATE SET last_seen = excluded.last_seen",
                touched,
            )
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        self._presence_pending.clear()
        self._presence_flush_count += 1
        self._cancel_presence_timer()

    def users(self, timeout_seconds: int = 120) -> list[UserPresence]:
        """Return all known agents with computed online/offline status."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)).isoformat()
        with self._lock:
            self._flush_presence_locked()
            rows = self._conn.execute(
                "SELECT user_id, session_id, last_seen, metadata FROM user_presence "
                "ORDER BY user_id, session_id"
            ).fetchall()
        result: list[UserPresence] = []
        for row in rows:
            status = "online" if row["last_seen"] >= cutoff else "offline"
            meta = json.loads(row["metadata"]) if row["metadata"] else None
            result.append(
                UserPresence(
                    user_id=row["user_id"],
                    status=status,
                    last_seen=row["last_seen"],
                    metadata=meta,
                    session_id=row["session_id"],
                )
            )
        return result

    def user_status(
        self, user_id: str, timeout_seconds: int = 120, *, session_id: str | None = None
    ) -> UserPresence | None:
        """Return presence for a single agent, or ``None`` if unknown.

        With no *session_id*, a user-level row wins and the newest session
        row is the fallback.
        """
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=timeout_seconds)).isoformat()
        with self._lock:
            self._flush_presence_locked()
            if session_id is not None:
                row = self._conn.execute(
                    "SELECT user_id, session_id, last_seen, metadata FROM user_presence "
                    "WHERE user_id = ? AND session_id = ?",
                    (user_id, session_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT user_id, session_id, last_seen, metadata FROM user_presence "
                    "WHERE user_id = ? "
                    "ORDER BY (session_id = '') DESC, last_seen DESC LIMIT 1",
                    (user_id,),
                ).fetchone()
        if row is None:
            return None
        status = "online" if row["last_seen"] >= cutoff else "offline"
        meta = json.loads(row["metadata"]) if row["metadata"] else None
        return UserPresence(
            user_id=row["user_id"],
            status=status,
            last_seen=row["last_seen"],
            metadata=meta,
            session_id=row["session_id"],
        )

    def delete_presence(self, user_id: str) -> int:
        """Delete every presence row of *user_id*, including sessions."""
        with self._lock:
            self._flush_presence_locked()
            cursor = self._conn.execute("DELETE FROM user_presence WHERE user_id = ?", (user_id,))
            self._conn.commit()
            return cursor.rowcount

    def delete_subscriptions_for_stream(self, stream: str) -> int:
        """Delete concrete subscriptions and pattern cursors on *stream*."""
        with self._lock:
            self._conn.execute("DELETE FROM subscription_cursors WHERE stream = ?", (stream,))
            cursor = self._conn.execute("DELETE FROM subscriptions WHERE stream = ?", (stream,))
            self._conn.commit()
            return cursor.rowcount

    def has_unacked_claims(self, channel: str) -> bool:
        """Whether *channel* has a claimed queue message not yet acked."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM messages WHERE channel = ? AND status = 'claimed' "
                "AND acked_at IS NULL LIMIT 1",
                (channel,),
            ).fetchone()
            return row is not None

    @staticmethod
    def _protected_claim_ids(rows: Sequence[sqlite3.Row]) -> set[str]:
        return {row["id"] for row in rows if row["status"] == "claimed" and row["acked_at"] is None}

    def apply_retention(
        self,
        channel: str,
        *,
        max_messages: int | None = None,
        max_bytes: int | None = None,
        keep_latest_per_sender: bool = False,
    ) -> int:
        """Enforce message-count, byte-size and compaction retention on *channel*."""
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE channel = ? ORDER BY id ASC", (channel,)
            ).fetchall()
            if not rows:
                validate_retention_limits(max_messages, max_bytes)
                return 0
            messages = [self._row_to_message(row) for row in rows]
            kept_indices = retention_kept_indices(
                messages,
                self._protected_claim_ids(rows),
                max_messages=max_messages,
                max_bytes=max_bytes,
                keep_latest_per_sender=keep_latest_per_sender,
            )
            kept_set = set(kept_indices)
            drop_ids = [messages[idx].id for idx in range(len(messages)) if idx not in kept_set]
            if not drop_ids:
                return 0
            self._conn.executemany(
                "DELETE FROM messages WHERE id = ?", [(message_id,) for message_id in drop_ids]
            )
            return len(drop_ids)

    def compact(
        self,
        channel: str,
        *,
        max_messages: int | None = None,
        keep_latest_per_sender: bool = False,
    ) -> int:
        """Compact a channel by removing old messages.

        Args:
            channel: Channel to compact.
            max_messages: If set, keep only the latest *max_messages*
                messages (after per-sender dedup if enabled).
            keep_latest_per_sender: If True, keep only the latest
                message per sender, removing older duplicates.

        Returns:
            Number of messages removed.
        """
        if max_messages is not None and max_messages < 1:
            raise ValueError("max_messages must be at least 1")
        # A DELETE opens a write transaction even when it removes no rows, so
        # the connection context is what ends it on every path.
        with self._lock, self._conn:
            total_removed = 0

            if keep_latest_per_sender:
                cursor = self._conn.execute(
                    """
                    DELETE FROM messages
                    WHERE channel = ? AND id NOT IN (
                        SELECT id FROM (
                            SELECT id, ROW_NUMBER() OVER (
                                PARTITION BY sender ORDER BY id DESC
                            ) AS rn
                            FROM messages WHERE channel = ?
                        ) WHERE rn = 1
                    )
                    """,
                    (channel, channel),
                )
                total_removed += cursor.rowcount

            if max_messages is not None:
                cursor = self._conn.execute(
                    """
                    DELETE FROM messages
                    WHERE channel = ? AND id NOT IN (
                        SELECT id FROM messages
                        WHERE channel = ?
                        ORDER BY id DESC
                        LIMIT ?
                    )
                    """,
                    (channel, channel, max_messages),
                )
                total_removed += cursor.rowcount

            return total_removed

    def __repr__(self) -> str:
        return f"SQLiteBackend({self._db_path!r})"
