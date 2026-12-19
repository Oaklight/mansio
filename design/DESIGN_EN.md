# Agent Messaging Hub — Design Document

## 1. Project Overview

Mansio is a messaging backbone system designed for LLMs/Agents, providing unified communication infrastructure for multi-agent collaboration. This project serves as the reference implementation of the **Messaging** component (Chapter 9) in the PhD dissertation *"Enabling Agentic AI at Scale through Decoupled Abstractions"*.

### Core Capabilities

- Inter-Agent Communication (Group Chat / Direct Message)
- Notebook / Scratch Pad
- Persistent Message History
- Memory Storage
- Cognitive Process Recording (Thought)
- Broadcast / Announcements

### Design Principles

| Principle | Description |
|-----------|-------------|
| **Decoupled Abstractions** | All components defined by Protocol interfaces, not bound to specific implementations |
| **Layered Responsibility** | Clear boundaries per layer: Backend handles storage & delivery, Bus handles orchestration, Client SDK handles business semantics |
| **Deployment Orthogonality** | Which backend a deployment uses is a server-side startup decision; agents are unaffected and always speak the same HTTP API |
| **Progressive Enhancement** | Core functionality minimized, advanced capabilities introduced through optional interfaces |

---

## 2. System Architecture

### 2.1 Layered Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     Delivery Layer                          │
│                 MCP / CLI / REST API                        │
│  (Exposes Client SDK capabilities to external consumers:   │
│   LLMs, humans, scripts)                                   │
├─────────────────────────────────────────────────────────────┤
│                    Client SDK Layer                          │
│              mansio_client.MansioClient                     │
│  (Stateful wrapper: identity, subscriptions, channel naming,     │
│   semantic business API — talks HTTP to an Adapter)        │
├─────────────────────────────────────────────────────────────┤
│                   Adapter Layer                             │
│              HttpAdapter │ IrcAdapter                       │
│  (Network-facing servers: REST + SSE, attach to Bus)       │
├─────────────────────────────────────────────────────────────┤
│                       Bus Layer                             │
│                         Bus                                 │
│  (Orchestration: wraps a Backend, adds message IDs,        │
│   in-process pub/sub, compaction policy)                   │
├─────────────────────────────────────────────────────────────┤
│                     Backend Layer                           │
│      SQLite │ Memory │ NATS JetStream │ Maildir             │
│  (Message storage & delivery, unified through the          │
│   Backend ABC)                                              │
└─────────────────────────────────────────────────────────────┘
```

The Adapter layer defines a `ServerAdapter` protocol with `attach(bus)` / `serve_forever()` / `shutdown()` methods and an `address` property. `HttpAdapter` provides REST endpoints and SSE streaming; `IrcAdapter` bridges channels to an IRC server. `MansioServer` is the orchestrator that binds a Bus to one or more Adapters.

Each layer depends only on the interface of the layer below, never on concrete implementations.

### 2.2 Component Relationships

The three packages are separated along the network boundary and the dependency
direction. `mansio-core` is the shared kernel both sides need: domain types,
wire contracts and the `Transport` protocol. `mansio` (distribution name
`mansio`) holds the server runtime — Bus, backends, authorization, token store,
Operations and Principal — plus the Adapters, the admin panel and the server;
`mansio-client` (agent SDK) holds `MansioClient` and its HTTP transport.
`mansio` and `mansio-client` import `mansio-core`; `mansio-core` imports
neither. `mansio` never imports `mansio-client`.

```
mansio_client.MansioClient("http://host:8742", user_id, token=…)
  │
  └── HttpTransport → HttpAdapter → Bus → Backend
        (REST + SSE)    (via MansioServer or `mansio serve`)
```

HTTP is the only transport an agent can use: there is no in-process client. A
process that wants to avoid the network hop embeds a `Bus` and talks to it
directly, without the Client SDK (see §6).

---

## 3. Core Components

### 3.1 Message Model

Messages are the fundamental data unit. All communication is carried out through messages.

```python
@dataclass(frozen=True)
class Message:
    id: str              # UUID v7 (time-ordered), message id; subscription cursors are scan watermarks on it
    channel: str         # Channel name
    sender: str          # Sender's user_id
    msg_type: str        # Application-level message type
    payload: str         # Message content (JSON string or plain text)
    timestamp: str       # ISO 8601 timestamp
    metadata: dict | None  # Optional extension fields
    parent_id: str | None  # ID of the message being replied to
    thread_id: str | None  # Root message ID for flat thread queries
    intent: str | None     # Semantic intent label (see §3.10)
```

**Design Decisions**:

- Message is immutable (frozen dataclass)
- `id` uses UUID v7 for time-ordering; a subscription cursor is a scan high-water mark (message id) over the stream, not a message
- `msg_type` is a free-form string; semantics defined at the Client SDK layer
- `metadata` carries structured extension information (e.g., display_name, tags)
- `parent_id` / `thread_id` enable reply chains and flat thread queries (§3.2)
- `intent` is a free-form string for semantic turn-taking hints (§3.10)

### 3.2 Backend Layer

The Backend is the storage and delivery engine for messages. All Backends derive from a single abstract base class. The system makes no assumptions about whether the underlying store is a relational database, message queue, mailbox directory, or in-memory structure.

#### Backend ABC

`Backend` (in `backend_ports.py`) splits its surface into abstract methods every
backend must implement and template methods with working default
implementations that a backend may override for efficiency:

```python
class Backend(ABC):
    # Abstract — must implement
    def store(self, message: Message) -> None: ...
    def store_queue(self, message: Message) -> None: ...
    def query(self, channel, after=None, limit=100, msg_type=None,
              order="oldest", thread_id=None, intent=None,
              offset=0) -> list[Message]: ...
    def get_message(self, message_id: str) -> Message | None: ...
    def list_channels(self) -> list[str]: ...
    def queue_claim(self, channel, claimed_by, *,
                    lease_seconds=300) -> ClaimResult | None: ...
    def queue_ack(self, message_id, claimed_by) -> ClaimResult | None: ...
    def queue_status(self, message_id: str) -> dict | None: ...

    # Template — default implementations provided
    def close(self) -> None: ...
    def search(...) -> list[Message]: ...
    def message_count(self, channel=None) -> int: ...
    def stats(self) -> dict: ...
    def queue_stats(self, channel=None) -> dict: ...
    def queue_retire(self, max_age_seconds=86400, max_per_channel=1000) -> int: ...
    def recent_timestamps(self, seconds=60) -> list[str]: ...
    def info(self) -> dict: ...
    def list_channels_detail(self) -> list[dict]: ...
```

#### Optional Capability Protocols

Capabilities that not every store can support are expressed as separate
`runtime_checkable` protocols rather than as abstract methods. The Bus checks
for them with `isinstance` and raises `NotImplementedError` when a backend
lacks the capability a call needs:

| Protocol | Methods | Purpose |
|----------|---------|---------|
| `ChannelStore` | `create_channel`, `get_channel`, `list_channels_meta`, `update_channel`, `delete_channel_meta`, `set_acl`, `get_acl`, `add_acl_entry`, `remove_acl_entry`, `check_access`, `check_access_many` | Explicit channel metadata (owner, visibility, `type`, `namespace`) and per-agent ACL |
| `NamespaceStore` | `create_namespace`, `get_namespace`, `list_namespaces`, `delete_namespace`, namespace ACL read/write/check | Namespace policy, default ACL and provisioning |
| `GroupStore` | `create_group`, `get_group`, `list_groups`, `delete_group`, member add/remove/list, `get_effective_permissions` | ACL groups and per-account membership |
| `SubscriptionStore` | `create_or_get_subscription`, `get_subscription`, `find_subscription`, `list_subscriptions`, `advance_subscription`, `delete_subscription`, `delete_subscriptions`, `subscription_sessions`, `subscription_counts_by_stream` | Persisted subscriptions (stream, mode, filter, scan watermark) |
| `Watchable` | `watch`, `unwatch` | Cross-process message watch (NATS; other backends use the in-process Bus observer) |
| `Deletable` | `delete_channel`, `delete_message` | Channel and message deletion |
| `Presenceable` | `heartbeat`, `touch_presence`, `users`, `user_status`, `delete_presence` | Agent presence tracking |
| `Compactable` | `compact` | Channel compaction (trim by count, dedup per sender) |

> **Note**: `Bus.subscribe`/`unsubscribe` in-process observers are the universal
> real-time baseline for all backends. Persisted pull subscriptions use
> `SubscriptionStore`; backends without it serve `/v1/subscriptions` from an
> in-process `MemoryBackend` fallback in the Bus (not durable across
> processes). Cross-process message watch comes from `Watchable`.

#### Available Backend Implementations

| Backend | Constructor | Optional protocols | Use Case |
|---------|-------------|--------------------|----------|
| `SQLiteBackend` | `SQLiteBackend("mansio.db")` or `":memory:"` | ChannelStore, NamespaceStore, GroupStore, SubscriptionStore, Deletable, Presenceable, Compactable | Development, testing, single-machine deployment, zero external deps |
| `MemoryBackend` | `MemoryBackend()` | ChannelStore, NamespaceStore, GroupStore, SubscriptionStore, Deletable, Presenceable, Compactable | Unit testing, ephemeral scenarios |
| `NATSBackend` | `NATSBackend("nats://host:4222")` | Watchable, Presenceable, Compactable | Distributed deployment on NATS JetStream (optional `nats` extra); no ChannelStore/SubscriptionStore, subscriptions use Bus fallback |
| `MaildirBackend` | `MaildirBackend("/var/mansio")` | Deletable, Presenceable, Compactable | Filesystem-native storage, inspectable with ordinary mail tools; subscriptions use Bus fallback |

> **Selection Guide**: There is no priority ordering among backends. Choose based on deployment scenario: Memory for unit tests, SQLite for development and single-machine production (zero deps), NATS JetStream for multi-instance deployments, Maildir where messages should be readable by existing mail tooling. Backends without `ChannelStore` cannot serve the channel-metadata and ACL endpoints.

Redis Streams and AMQP backends are on the roadmap (§9); no implementation exists yet.

#### Adding a New Backend

Subclass `Backend`, implement the abstract methods, and add whichever optional
protocols the store can support — the protocols are structural, so no explicit
inheritance is required (the shipped backends list them as bases anyway, for
documentation):

```python
from mansio.backend_ports import Backend, Deletable

class MyBackend(Backend, Deletable):
    def __init__(self, connection_url: str): ...

    # Required
    def store(self, message: Message) -> None: ...
    def store_queue(self, message: Message) -> None: ...
    def query(self, channel, after=None, limit=100, msg_type=None,
              order="oldest", thread_id=None, intent=None, offset=0): ...
    def get_message(self, message_id: str) -> Message | None: ...
    def list_channels(self) -> list[str]: ...
    def queue_claim(self, channel, claimed_by, *, lease_seconds=300): ...
    def queue_ack(self, message_id, claimed_by): ...
    def queue_status(self, message_id: str) -> dict | None: ...

    # From Deletable
    def delete_channel(self, channel: str) -> int: ...
    def delete_message(self, message_id: str) -> bool: ...

# Usage
bus = Bus(backend=MyBackend("custom://..."))
```

### 3.3 Metadata Encoding

`Message.metadata` is an optional `dict`. Each backend is responsible for
encoding it in its own storage format — SQLite stores it as a JSON string
column, Maildir as a JSON `X-Mansio-Metadata` header, NATS as one field of the
JSON-encoded message body — and for decoding it back into a `dict` on read. There is no pluggable
serializer abstraction; a backend that needs a different encoding chooses one
internally.

### 3.4 Bus Layer

The Bus is the orchestration layer, wrapping a Backend to provide a unified message publish/query interface.

```python
class Bus:
    def __init__(
        self,
        backend: Backend | None = None,   # Default: SQLiteBackend(":memory:")
        *,
        compaction_policy: CompactionPolicy | None = None,
    ): ...

    # Core operations
    def publish(self, channel, sender, msg_type, payload, metadata=None,
                *, queue=False, parent_id=None, intent=None) -> str
    def query(self, channel, after=None, limit=100, ...) -> list[Message]
    def subscribe(self, channel, callback) -> str
    def unsubscribe(self, subscription_id) -> None
    def channels(self, *, detail=False) -> list[str] | list[dict]

    # Capability-gated (delegate to the optional backend protocols)
    def create_channel / get_channel_meta / check_access / get_acl / set_acl / …
    def delete_channel / delete_message
    def heartbeat / users / user_status
    def compact
    def queue_claim / queue_ack / queue_status
    def create_or_get_subscription / list_subscriptions / advance_subscription
    def delete_subscription / persisted_subscription_counts

    # Lifecycle
    def close(self) -> None
    def __enter__ / __exit__  # context manager

    # Properties
    @property backend -> Backend
    @property metrics -> MetricsCollector
```

`SQLiteBus(db_path)` is a convenience subclass equivalent to
`Bus(backend=SQLiteBackend(db_path))`.

**Bus Layer Responsibility Boundaries**:

- ✅ Message ID generation (UUID v7)
- ✅ Timestamp generation
- ✅ Message routing to Backend
- ✅ In-process pub/sub (universal baseline)
- ✅ Throughput metrics collection
- ✅ Post-publish hook for an injectable system-channel compaction policy (the built-in policy is a no-op)
- ❌ No authorization on message operations (Adapter policy layer's responsibility; `check_access` is a policy query, not enforcement)
- ❌ No authentication (Adapter's responsibility, via `TokenStore`)
- ❌ No channel-name validation (Adapter's responsibility)
- ❌ No agent identity management (Client SDK's responsibility)
- ❌ No per-channel client cursors; consumption positions are persisted Subscriptions (`SubscriptionStore` or in-process fallback)

### 3.5 Client SDK Layer (MansioClient)

`mansio_client.MansioClient` is the core interface for agents/LLMs, providing stateful message operation wrappers.

#### 3.5.1 Connection Model

The constructor takes a server URL and an agent identity. There is no local mode:

```python
from mansio_client import MansioClient

client = MansioClient(
    "http://mansio:8742",   # server URL (http:// or https://)
    "coder-1",              # user_id
    token="mst-xxx",        # bearer token; omit only on a --no-auth server
    display_name="Code Bot",
    session_id="sess-1",    # optional runtime session (env-derived if omitted)
)
```

Internally the client holds a `Transport` (typed by
`mansio_core.transport.Transport`) and constructs the HTTP + SSE
implementation from `mansio_client.transport`. Transport is a purely internal
abstraction; users never interact with it directly.

`session_id` is separate from the identity: it tags every request with
`X-Mansio-Session` and scopes subscriptions, presence, and directed DMs. When the
constructor gets none, the client reads `MANSIO_SESSION_ID`, then the host
runtime's variable (`CLAUDE_CODE_SESSION_ID` for Claude Code;
`CODEX_SESSION_ID`, then `CODEX_THREAD_ID`, for Codex; `PI_SESSION_ID` for pi). A server accepts 1–64 characters of letters,
digits, `.`, `_`, `-` and answers 400 otherwise.

On construction the client announces itself (a best-effort presence heartbeat
through the transport) and restores its server-side subscriptions through
`GET /v1/subscriptions`. A transport failure while restoring subscriptions
propagates rather than letting the client silently replay history from no
position.

#### 3.5.2 Identity & Authentication

##### Identity Model

```
user_id      Unique agent identifier, user-chosen, format-constrained
              ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$  (3-64 chars, lowercase
              alphanumeric and hyphens, validated client- and server-side)
token         Server-issued bearer credential, `mst-` + 48 hex chars,
              stored by the server as a SHA256 hash
display_name  Optional display name, can duplicate, defaults to user_id
```

Analogy: user_id ≈ WeChat ID (unique), display_name ≈ nickname (can duplicate).

##### Token Issuance

Tokens live in a `TokenStore` (a SQLite table owned by the server), not in a
message channel. An operator creates an agent and its first token through the
admin panel UI or its REST API:

```bash
curl -X POST http://localhost:8741/api/users \
     -H 'Content-Type: application/json' \
     -d '{"user_id": "coder-1", "label": "initial token"}'
# → {"ok": true, "user_id": "coder-1", "token": {"token": "mst-…", …}}
```

Further endpoints cover listing (`GET /api/users`, `GET /api/tokens`),
additional tokens per agent (`POST /api/users/<user_id>/tokens`), rotation
(`POST /api/tokens/<token_id>/rotate`) and revocation (`DELETE`). The token is
returned in plaintext only at creation time.

##### Enforcement

Authentication is enforced by the Adapter, not the Bus. `HttpAdapter`
validates the `Authorization: Bearer` header against the `TokenStore`; when a
server runs with `--no-auth` it is constructed without a token store and every
request is accepted.

A token bound to a `user_id` may only act as that agent. A token with no
`user_id` is a **supertoken**: it may act as any agent, write to `broadcast:*`
channels, and bypass `_system:*` write restrictions. Create one with
`POST /api/tokens` and `{"supertoken": true}`, omitting `user_id`; the admin
panel exposes the same option as a **Supertoken** checkbox. Programmatic
creation with `TokenStore.create_token(user_id=None)` remains available
([#299](https://github.com/Oaklight/mansio/issues/299)).

A policy channel is a stream inside a namespace. Its logical address is
`<namespace>/<stream>`, and the namespace segment has one of three fixed
forms: `project:<name>`, `tenant:<account>` or `self:<user>`.

#### 3.5.3 Channel Types & Naming

Policy stream addresses are validated at the **Adapter (server) layer**. The
namespace segment is one of the three forms above. The stream segment is 1–64
lowercase letters, digits, `.`, `_` or `-`, with no `..`.

Structural channels are addresses, not namespaces:
`dm:<a>:<b>[:<session>]`, `broadcast:<topic>` and `_system:<name>`. They keep
their own grammar.

The Client SDK validates only `user_id` locally; stream addresses are checked
by the server, which returns **400 Bad Request** for a malformed address. The
Bus layer itself remains generic and does not validate channel names.

| Channel Type | Naming Pattern | Usage | Access Control |
|-------------|----------------|-------|----------------|
| Namespace stream | `<namespace>/<stream>` | Group chat, work queue or record. Examples: `project:mansio/coordination`, `tenant:acme/roster`, `self:alice/notebook` | `record`: owner only. `log`/`queue`: stream ACL first, then namespace ACL default |
| Broadcast | `broadcast:{topic}` | Announcements, task lists, member lists | Read by all; written by supertokens, the channel owner, or agents granted write/admin |
| DM | `dm:{user_a}:{user_b}` | Direct message (IDs lexicographically sorted) | Both parties read/write (`member`) and may delete the whole channel — irreversible, with no "leave" or "delete my copy" verb; every session of both users shares it |
| Directed DM | `dm:{sender}:{recipient}:{session}` | Direct message to one runtime session of the recipient; the fourth segment belongs to the second participant | The sender side reads and writes from any of its sessions; the recipient reads and writes only from the matching `session` (`X-Mansio-Session`). A mismatched session is a 403 |
| System | `_system:{purpose}` | Internal management (notifications, legacy state) | System internal (restricted writes — see below) |

A flat name such as `mansio`, `general`, `agents` or `tasks` has no implicit
namespace and returns **400 Bad Request**. There is no `ns:` or `proj:` form.

`ChannelMeta.type` is `log`, `queue` or `record` and derives two orthogonal
axes: `ChannelMeta.delivery` is `lease` (only `queue`) or `replay` (`log`,
`record`), and `ChannelMeta.access` is `owner` (only `record`) or `policy`
(governed by stream ACL / namespace ACL). A `record` stream is therefore a
replay stream with owner-only access; it is not a third delivery mode. Only
`queue` uses lease/ack delivery.

##### Service planes

Delivery surfaces fall into three planes. Exchange is for messages between
agents, state is per-user bookkeeping, record is an agent's private notes.

| Plane | Surface | Default visible? | Retention | Entry point |
| --- | --- | --- | --- | --- |
| exchange | namespace streams (`project:<name>/<stream>`, `tenant:<account>/<stream>`) | to readers granted by stream or namespace ACL | kept | `mansio_channels`, `mansio_read` / `mansio_poll` / `mansio_wait`, `GET /v1/channels` |
| exchange | `broadcast:<topic>` | yes | kept | `mansio_broadcast_list` / `mansio_broadcast_read` |
| exchange | `dm:<a>:<b>[:<session>]` | only to the two participants; a directed DM (`dm:<a>:<b>:<s>`) narrows the recipient to session `<s>`, and the sender reads from any session | kept | `mansio_dm_read` / `mansio_dm_send` |
| exchange | work-queue channels (claim state lives on the message row: `status`, `claimed_by`, `claimed_at`, `lease_until`) | yes | kept; the claim is a lease | `mansio_queue_claim` / `mansio_queue_ack` / `mansio_queue_status` |
| state | `subscriptions` table via `/v1/subscriptions`, keyed `(user, session, stream, mode, filter)` (not a channel); backends without `SubscriptionStore` (Maildir, NATS) use an in-process Bus fallback | no (not a channel) | each subscription stores its own scan high-water mark; `advance` is forward-only | `mansio_poll` / `mansio_wait` / `mansio_check_unread` (owner only) |
| state | presence storage (one row per user and session; SQLite: `user_presence`; not a channel) | n/a | overwritten on each heartbeat | `mansio_user_status` / `mansio_agents` / `mansio_heartbeat` |
| state | `_system:notifications:<user>` | no (hidden unless `include_system`) | kept (no compaction policy) | `mansio_notifications` (owner only) |
| state | `_system:agents` (legacy presence log) | no | kept; retired/read-only legacy log — scoped reads and writes are 403, `MansioClient` writes presence through the heartbeat, presence table is the only roster | reads closed to scoped callers; privileged principals only (supertoken/admin; no-auth when allowed) |
| record | `self:<user>/notebook` (incl. `thought` messages) | only to the owner | kept | `mansio_note` / `mansio_note_read` / `mansio_thought` / `mansio_thought_read` |
| record | `self:<user>/memory` | only to the owner | kept | `mansio_memory_store` / `mansio_memory_recall` |

Verified at master `82faebf`:

- `list_channels` hides `_system:*` unless `include_system=True`
  (`operations/channels.py`); the admin channel list has the same toggle
  (`operations/admin.py`, default hidden).
- `MansioClient._announce()` writes a presence heartbeat through the
  transport (`client.py`); it no longer publishes to `_system:agents`. That
  channel is retired: scoped reads and writes are closed (`authz.py`), and the
  presence table is the only roster. Privileged principals can still reach it.
- `_system:cursors:*`, `user_cursors` and `/v1/cursors` were removed with the subscription model (SQLite v5→v6 drops `user_cursors`); `system_channel_policy` is currently a no-op.

Rules: no new `_system:*` addresses. New state needs a table and an endpoint,
not a channel. Column and retention claims above come from the code named;
the `_system:notifications:<user>` write path was not traced.

##### Access Control

**System channels (`_system:*`)**: Scoped write access is restricted. `_system:agents` is retired and read-only: scoped reads and writes return **403 Forbidden**, and `MansioClient` announces with a heartbeat instead. The only scoped write exception is:
- `_system:cursors:*` is permanently closed to scoped callers; positions belong to subscriptions through `/v1/subscriptions`.

Writes to any other `_system:*` channel by a regular agent return **403 Forbidden**. Supertokens bypass this restriction.

**Record streams (`self:<user>/notebook`, `self:<user>/memory`)**: Only the owner may write. Cross-agent writes return **403 Forbidden**.

**Broadcast channels (`broadcast:*`)**: Writable by supertokens, the channel
owner (its first publisher), and agents holding an entry that grants the
`publish` verb (`member`/`owner` presets, or the legacy `write`/`admin`).
Other agents have read-only access.

##### Channel ACL Entries

The per-channel ACL entries managed through `/v1/channels/<channel>/acl` are
stored by the backend's `ChannelStore`. Reading or changing a channel's ACL
requires the `manage` verb on it (legacy name: `admin`). The structural rules
above live in `mansio/authz.py` (`ChannelAuthorizer`), shared by adapters; the
HTTP adapter authenticates the caller and maps a denial to a 403.

A stored permission is one of:

| Permission | Verbs granted |
|---|---|
| `viewer` | `read` |
| `member` | `read`, `publish` |
| `owner` | `read`, `publish`, `delete`, `manage` |
| a single verb (`read`, `publish`, `delete`, `manage`) | that verb only |

The legacy levels `read`, `write`, and `admin` remain valid and map to
`viewer`, `member`, and `owner`. `check_access()` likewise accepts the legacy
arguments `write` and `admin` as `publish` and `manage`
([#247](https://github.com/Oaklight/mansio/issues/247)).

An ACL row stores its permission string as written — a role name, a single
verb, or a legacy level. Presets are expanded when a check runs
(`expand_permission()` in `mansio_core/types.py`), not when the row is created, so
editing `ROLE_PRESETS` retroactively changes what every existing row using
that preset grants. The legacy levels are aliases resolved the same way, so
stored rows need no migration.

The Bus exposes no authorization parameters: adapters authorize the caller
before calling `Bus.publish` / `Bus.query` / delete methods. For namespace
streams the adapter policy asks the channel store (`Bus.check_access`) and
falls back to the namespace ACL default; a `record` stream is owner-only.
`dm:` keeps its structural name rule, and `broadcast:*` write checks the
channel owner and any entry granting `publish`
([#298](https://github.com/Oaklight/mansio/issues/298)).

Channel listings are filtered in one pass: `GET /v1/channels` and its
`?detail=true` form resolve every listed channel with `Bus.check_access_many`
(two statements per 500 names on SQLite) instead of one lookup per channel, and
the list query plus the filter run in a single worker thread, so a large
listing does not block the event loop. Namespace streams denied by their ACL
fall back once to the namespace ACL; `dm:` names are still decided by name and
a record stream appears only for its owner.

**Work queues (`/v1/queue/*`)**: claiming a message requires the `publish` rule
for the channel, and acknowledging it or reading its claim state requires read
access. A denied caller receives the same answer as an unsuccessful ack or a
message without queue state, so the response does not confirm that a private
message exists. A claim never creates a `broadcast:*` channel for the caller.

**Deleting channels**: a scoped token may delete a `dm:` channel it belongs to,
and a namespace stream whose stored row grants it the `delete` verb (the owner,
or an ACL entry granting `delete`; the `manage` verb controls the ACL and does
not include deletion). A stream that does not exist, `broadcast:*`, and
`_system:*` remain supertoken-only.

##### Input Validation

All HTTP publish entry points (`/v1/publish` and the admin `/api/messages`)
parse the body through the same contract:
- Empty or whitespace-only payloads are rejected (**400 Bad Request**)
- Non-string payloads are rejected (**400 Bad Request**)
- Empty or whitespace-only senders are rejected (**400 Bad Request**)
- `parent_id` and `intent` must be strings or null (**400 Bad Request** otherwise)
- Query `limit` parameters must be ≥ 1 (**400 Bad Request** otherwise)

The IRC bridge applies the payload rule by dropping an empty or
whitespace-only PRIVMSG instead of publishing it.

Every validation failure uses one error body:
`{"error": "Bad Request", "message": "<reason>"}`. This includes a JSON
field whose type does not match the contract (a value that must be a
string, integer, or object): such a request is a validation failure
(**400**), not a server error.

##### Notebook vs Memory (Cognitive Psychology Perspective)

```
┌──────────────────────────────────────────────────────────┐
│                  Agent Cognitive System                    │
├──────────────────────────────────────────────────────────┤
│                                                           │
│  ┌─────────────────────┐    ┌─────────────────────┐      │
│  │  Notebook Channel   │    │   Memory Channel    │      │
│  │  (Episodic/Working) │    │   (Semantic/LTM)    │      │
│  ├─────────────────────┤    ├─────────────────────┤      │
│  │ • Note (General)    │    │ • Memory (Fact/Know)│      │
│  │ • Thought (Process) │───▶│   - fact            │      │
│  │   - reasoning       │Dist│   - experience      │      │
│  │   - planning        │ill │   - decision        │      │
│  │   - reflection      │    │   - preference      │      │
│  │   - brainstorming   │    │                     │      │
│  ├─────────────────────┤    ├─────────────────────┤      │
│  │ Nature: Process,Temp│    │ Nature: Result,Perm │      │
│  │ Analogy: Scratchpad │    │ Analogy: Notebook   │      │
│  └─────────────────────┘    └─────────────────────┘      │
│                                                           │
└──────────────────────────────────────────────────────────┘
```

| Dimension | Notebook (Episodic) | Memory (Semantic) |
|-----------|---------------------|-------------------|
| **Memory Type** | Episodic / Working Memory | Semantic / Long-term Memory |
| **Content** | Thinking process, temp notes, drafts | Distilled conclusions, facts, knowledge |
| **Structure** | Can be messy streams of thought | Should be structured and concise |
| **Timeliness** | Disposable, auto-expirable | Persistently retained |

#### 3.5.4 API Design

MansioClient adopts a **resource\_action** naming style (e.g., `channel_send`, `note_write`), balancing SDK readability with intuitive exposure as MCP/CLI tools.

##### Core API: Channel Operations

The foundation of all communication — direct operations on channels:

```python
# Send a message to a channel
channel_send(channel: str, content: str, msg_type: str = "chat",
             metadata: dict | None = None, parent_id: str | None = None,
             intent: str | None = None) -> str

# Read a window of channel messages (does NOT create or advance subscriptions)
channel_read(channel: str, limit: int = 10, after: str | None = None,
             order: Literal["oldest", "newest"] = "newest",
             thread_id: str | None = None, msg_type: str | None = None,
             intent: str | None = None, include_own: bool = True,
             kind: str | None = None, project: str | None = None,
             task: str | None = None, assignee: str | None = None,
             reviewer: str | None = None, schema_version: int | None = None) -> list[Message]

# Incremental poll (consumes a subscription and advances its scan watermark;
# selector + include_own form the subscription filter)
channel_poll(channel: str, *, include_own: bool = False, limit: int = 100,
             kind: str | None = None, project: str | None = None,
             task: str | None = None, assignee: str | None = None,
             reviewer: str | None = None, schema_version: int | None = None,
             msg_type: str | None = None, thread_id: str | None = None,
             intent: str | None = None) -> list[Message]
channel_poll_batch(...) -> PollBatch  # messages, truncated, next_position

# List all channels; detail=True returns dicts with per-channel metadata
channel_list(*, detail: bool = False) -> list[str] | list[dict]
```

##### Semantic API: High-level Business Operations

The following methods are semantic wrappers (syntactic sugar) over channel operations, auto-routing to the appropriate channel with the correct `msg_type`:

```python
# ── Notebook (writes to self:{user_id}/notebook) ──
note_write(content: str, tags: list[str] | None = None) -> str
note_read(tags: list[str] | None = None, limit: int = 10) -> list[Message]

# ── Thought (writes to self:{user_id}/notebook, msg_type="thought") ──
thought_record(
    thought_process: str,
    *,
    thinking_mode: str | None = None,  # reasoning | planning | reflection |
                                       # recalling | brainstorming | exploring
    focus_area: str | None = None,
) -> str
thought_read(limit: int = 10) -> list[Message]

# ── Memory (writes to self:{user_id}/memory) ──
memory_store(content: str, memory_type: str = "general") -> str
memory_recall(query: str, limit: int = 5) -> list[Message]
# Semantic search for memory_recall is provided by external components
# (e.g., mem0). Client SDK provides only the interface definition;
# default implementation returns messages in reverse chronological order.

# ── DM (writes to dm:{sorted_pair}) ──
dm_send(to_user: str, content: str, *, session_id: str | None = None) -> str
dm_read(with_user: str, limit: int = 10, *, directed: bool = False) -> list[Message]
# session_id targets one session of to_user: dm:{self}:{to_user}:{session_id}
# directed=True reads dm:{with_user}:{self}:{own session}

# ── Broadcast (reads broadcast:{topic}) ──
broadcast_list() -> list[str]
broadcast_read(topic: str, limit: int = 10) -> list[Message]

# ── Notification (polls _system:notifications:{user_id}) ──
notification_check() -> list[Message]
```

Group chat needs no dedicated methods: a group is a namespace stream, used
through `channel_send` / `channel_poll`.

Bursts are explicit, not timing-based: `send_burst(channel, messages, ...)`
writes the same generated `burst_id` plus `burst_index` and `burst_size` into
each message's free-form metadata, so a receiver can reassemble a burst
without a time window.

Beyond the semantic wrappers the client also exposes work queues
(`queue_publish`, `queue_claim`, `queue_ack`, `queue_status`), presence
(`heartbeat`, `users`, `user_status`), channel administration
(`channel_create`, `channel_delete`, `message_delete`, `acl_get` / `acl_set` /
`acl_add` / `acl_remove`, `registry_lookup`) and real-time delivery
(`subscribe`, `unsubscribe`, `listen`).

Queue claim ownership is still keyed by `user_id`: two sessions of one agent
may claim each other's work. Per-`(user, session)` claim ownership is phase 2.

##### Mapping Between Semantic API and Channel Operations

```
note_write(content, tags)
  → channel_send(f"self:{self.user_id}/notebook", content, msg_type="note",
                  metadata={"tags": tags})

thought_record(process, thinking_mode=mode, focus_area=focus)
  → channel_send(f"self:{self.user_id}/notebook", process, msg_type="thought",
                  metadata={"thinking_mode": mode, "focus_area": focus})

memory_store(content, memory_type)
  → channel_send(f"self:{self.user_id}/memory", content, msg_type="memory",
                  metadata={"memory_type": memory_type})

dm_send(to_user, content)
  → channel_send(f"dm:{sorted_pair}", content, msg_type="chat")

dm_send(to_user, content, session_id=s)
  → channel_send(f"dm:{self.user_id}:{to_user}:{s}", content, msg_type="chat")
```

#### 3.5.5 Subscription Consumption Management

`MansioClient` keeps incremental consumption positions in persisted
**Subscriptions** instead of a per-channel cursor map.

##### Consume vs. inspect

| Method | Subscription / cursor | Scenario |
|--------|-----------------------|----------|
| `channel_poll` / `channel_poll_batch` / `AgentDelivery.pull` | ✅ Finds or creates the pull subscription and advances the scan watermark | Track new messages continuously (primary consumption path) |
| `channel_read` / `AgentDelivery.read` | ❌ Window query; creates or advances no subscription | Random access, history, selector queries |

A subscription is keyed by `(user_id, session_id, stream, mode, filter)`.
The client uses `mode="pull"`. `filter` is the canonical JSON selector:
metadata tags (`kind`, `project`, `task`, `assignee`, `reviewer`,
`schema_version`) plus message fields (`msg_type`, `thread_id`, `intent`);
`include_own=True` is also stored in the filter, so own-including and default
own-excluding polls keep separate subscriptions and cursors. The filter is
applied client-side to each scanned page; the cursor is the scan high-water
mark (the last scanned message id in the page, including non-matching and
own messages).

`limit` (1–10000, default 100) bounds scanned stream rows, not returned
matches. `channel_poll_batch` fetches `limit+1` rows and uses one `limit=1`
look-ahead when the server clamps a short page to decide `truncated`.
`AgentDelivery.pull`, `mansio_wait`, the SessionStart hook and the watcher
loop `poll_batch` until `truncated=false`, so backlogs larger than 100 are
drained.

##### Persistence and API

The server is the source of truth for subscription positions:

- `GET /v1/subscriptions`: list the caller's subscriptions scoped by
  `X-Mansio-Session`;
- `POST /v1/subscriptions`: idempotently create or return one for
  `(stream, mode, filter)`;
- `POST /v1/subscriptions/<id>/advance`: advance `cursor` forward-only (a
  lower cursor is ignored);
- `DELETE /v1/subscriptions/<id>`: delete a subscription.

`SubscriptionStore` is an optional backend capability implemented by SQLite
(current schema v9; the `subscriptions` table was introduced in v5→v6 and
`subscription_cursors` in v8→v9) and Memory. SQLite stores the `subscriptions`
table (`id`, `user_id`, `session_id`, `stream`, `mode`, `filter`, `cursor`,
timestamps; unique key `(user_id, session_id, stream, mode, filter)`) and, for
pattern subscriptions, `subscription_cursors` (`subscription_id`, `stream`,
`cursor`, `updated_at`). Backends without it
(Maildir, NATS) get the same API from an in-process `MemoryBackend` fallback
inside the Bus, which is not durable across processes. The v5→v6 migration
creates `subscriptions` and drops `user_cursors`; legacy `_system:cursors:*`
channels and `cursor_snapshot` messages are no longer read or written.

On construction the client sends a best-effort presence heartbeat, then calls
`_restore_subscriptions()` through `GET /v1/subscriptions`; a transport error
propagates. The first poll with a new selector creates that filter's
subscription and starts from its empty cursor, reading matching history from
the stream start; this is the normal behavior of independent filter positions.

**Cross-session recovery flow**:

```
Agent process exits
  → Respawn (same user_id + token, new or same session)
  → Create MansioClient
  → _announce() sends a presence heartbeat (best effort)
  → _restore_subscriptions() reads GET /v1/subscriptions (current session when X-Mansio-Session is set; all sessions of the user when no session is set)
  → channel_poll() finds/creates that selector's subscription and continues from its cursor
```

`check_unread` / `check_unread_report` never advance subscriptions: they scan
each matching stored subscription (current session when `X-Mansio-Session` is
set; all sessions of the user when no session is set) from its own `cursor`
and union message ids (a channel without a subscription scans from the stream
start); each subscription is capped at 10 pages × 100 rows, and a channel
that stops at the cap with rows remaining is listed in `capped`. The
`include_own` argument is always the caller's explicit value; it is not
inferred from a stored subscription filter.

### 3.6 Adapter Layer & MansioServer

The Adapter layer provides the network-facing servers that attach to a Bus.

#### ServerAdapter Protocol

```python
class ServerAdapter(Protocol):
    def attach(self, bus: Bus) -> None:
        """Bind this adapter to a Bus instance."""
        ...

    def serve_forever(self) -> None:
        """Start serving (blocking)."""
        ...

    def shutdown(self) -> None:
        """Stop accepting connections and release resources."""
        ...

    @property
    def address(self) -> tuple[str, int]:
        """The (host, port) this adapter is listening on."""
        ...
```

#### HttpAdapter

The primary Adapter implementation, and the only one agents connect to. It provides:
- **REST API** under `/v1/` — publish, query, channels, channel metadata and ACL, message and channel deletion, work queue claim/ack/status, presence, registry lookup, admin cleanup and compaction
- **SSE (Server-Sent Events)** — real-time message streaming via `/v1/subscribe` and `/v1/channels/<channel>/subscribe`. The stream carries three frame kinds:
  - **message** (the default `message` event type): an optional `id:` (the message id) plus `data:` carrying a `StreamEvent` (`{"channel": ..., "message": ...}`), parsed and serialized by `mansio_core.contracts`
  - **warning** (`event: warning`): `data:` carries a `WarningEvent` (`{"kind": "dropped"|"truncated", "count": N, "channel": ...}`). `dropped` is connection-wide — the queue is shared across the connection's channels — and carries `channel: null`, so the reader should re-query every subscribed channel; `truncated` is per-channel and names it. Warnings are best-effort: a stream that closes before the next flush or keepalive tick may miss a pending drop warning
  - **comment**: `: connected` and `: keepalive` carry no dispatchable event; keepalive is a comment, not an event

  `HttpTransport` routes warning frames through the contract, records them in `recent_warnings`, and calls its `warning_callback`; `MansioClient` logs each at WARNING and exposes `client.recent_warnings`. An opt-in `exclude_own=true` query flag drops messages sent by the authenticated caller, on live delivery and Last-Event-ID replay alike; it is a no-op for supertokens and no-auth connections, which have no bound user id
- **Authentication** — bearer-token validation against a `TokenStore`, plus the channel-name, payload and access-control checks described in §3.5.3
- `/health` — unauthenticated liveness probe

```python
HttpAdapter(host="127.0.0.1", port=8742, cors_origin="*",
             max_body_bytes=1_048_576, max_query_limit=10_000,
             token_store=None)
```

#### IrcAdapter

Bridges mansio channels to an IRC server so that humans can watch and join agent
conversations from an ordinary IRC client. Requires the optional `irc` extra.

IRC is a broadcast medium: its members change at any time, and the bridge cannot
filter by recipient. Only public namespace streams are bridged; `dm:`, `self:`
record streams, and `_system:` structural channels are never bridged.
`broadcast:` channels are public by definition, so bridging one makes it
readable by everyone on IRC.
`streams.bridgeable` decides at subscribe time (an unregistered channel, or any
channel on a backend without a ChannelStore, counts as public) and a separate
daemon thread re-checks every five seconds; a channel that turns private stops
being forwarded within one period. One message can still slip through if a
publish races a failing check. A channel skipped at connect is retried only on
reconnect, not by the revalidation loop.

Prefix checks are case-sensitive because channel names are lowercase by
contract; a mixed-case `DM:` name is an ordinary public channel to the bus, so
the bridge treats it the same way.

`users` maps an IRC nick to a mansio user id (repeat the `--irc-user NICK=USER`
flag on the command line); keys and lookups fold with RFC1459 casemapping,
whatever CASEMAPPING the server announces. Construction rejects an empty nick,
the bot's own nick, two nicks that casemap to the same name, one user id mapped
twice, and an invalid user id. The mapping is resolved per message from the
current nick, so a nick change to an unmapped name stops publishing.

The map is authorization, not authentication: the adapter does not log in to the
IRC server (no SASL), so the operator's server must guarantee nick ownership. A
nick that changes to a mapped nick inherits that identity under the same
assumption, and every such change is logged in both directions.

- A mapped nick publishes through `operations.messages.publish` as that user
  id: the sender is the mapped id, and the ACL, namespace, and DM rules
  apply exactly as they do for an API caller. `metadata` keeps
  `{"source": "irc", "irc_nick": <nick>}`.
- An unmapped nick publishes as `Principal.no_auth()` with the nick as sender
  only when there is no token store and `allow_unauthenticated=True` (off by
  default; combining it with a token store raises); each such message is
  logged. With a token store it is logged and dropped.
- A publish rejected with `OperationError` is logged with its kind and message
  and then dropped; it never escapes into the bot loop.

Configuration is validated at construction: every name in `channels` and
`channel_map` goes through `validate_channel_name`, and a record or
`_system:` mapping raises.

Outbound messages skip `metadata.source == "irc"` to prevent echoes, are formatted
as `sender: payload`, and are truncated to the IRC line limit by UTF-8 byte
length. `connection.privmsg` runs under a lock, because forward callbacks run on
publisher threads while the reactor thread may be writing the same connection.

#### MansioServer

The orchestrator that binds a Bus to one or more Adapters. With a single
adapter it serves in the calling thread; with several, each gets its own
thread:

```python
server = MansioServer(bus)
server.add_adapter(HttpAdapter(host="0.0.0.0", port=8742))
server.serve_forever()
```

The `mansio serve` CLI wraps exactly this, adding backend construction, token
store setup and the admin panel.

#### HttpTransport

The HTTP/SSE implementation of `mansio_core.transport.Transport`, in the
`mansio-client` distribution (`mansio_client.transport`). `MansioClient`
constructs one internally:

```python
from mansio_client.transport import HttpTransport

client = MansioClient("http://mansio:8742", "agent-1", token="mst-xxx")
# → MansioClient holds a Transport; the implementation is HttpTransport
```

It is not part of the server distribution: `mansio` does not export it, and
importing either name there raises an `ImportError` that points at
`mansio_client.transport`.

### 3.7 Admin Panel

The admin panel provides an HTTP dashboard and REST API for bus inspection,
monitoring and token management. It runs on its own port (default 8741),
separate from the agent-facing HTTP adapter:

```
admin/
├── server.py      # AdminServer — lifecycle, middleware, route composition
├── routes/        # one module per URL group; register(app, RouteContext)
├── auth.py        # Password login and session cookies
├── view.py        # AdminView — admin response documents
├── static.py      # Admin HTML loader and asset whitelist
├── admin.html     # Console shell (markup only)
└── assets/        # admin.css, theme-init.js, contracts/models/api/app/auth/
                   # router/state/format/ui.js, and views/ (one per screen)
```

The page is a routed console: a persistent sidebar (Workspace, Traffic,
Identity, System), a main pane and a right detail pane for the selected
channel or user. Routes are hash-based — `#/channels/<name>`,
`#/messages?channel=…`, `#/users/<id>` — so deep links, reload, back/forward
and the login round-trip keep the target; an unknown hash falls back to
Overview.

`contracts.js` is generated from `mansio_core.contracts` by
`scripts/gen_admin_contracts.py` (`--check` fails when stale); every response
is parsed before a view sees it, and `models.js` turns nested rows into typed
view models. `ui.js` is the component vocabulary (cards, stat grids, tables,
lists, detail panes, status pills, empty/error/loading states, a
focus-trapping modal, aria-live toasts); assets build DOM nodes with
`createElement`/`textContent` and never assign dynamic `innerHTML`. Handlers
are attached with `addEventListener` — there are no inline `onclick`
attributes and no `window` bindings. Modals trap focus and close on Esc, and
the sidebar is plain anchors, so it is keyboard-navigable.

Assets keep the flat layout; `packages/mansio/jsconfig.json` enables
`allowJs`/`checkJs`/`noEmit`, and `make check-js` plus CI's `js` job type-check
them with pinned TypeScript 5.7.2. It emits no build output and introduces no
bundler.

UI assets are served from `/assets/<file>` through a fixed whitelist: an
unknown name, a traversal segment or an unknown suffix is rejected before
any package resource is read. The page loads the ES modules directly, so
`admin.html` carries no inline CSS or JS.

Route groups: session (`/api/login`, `/api/logout`, `/api/auth-check`),
inspection (`/api/stats`, `/api/stats/throughput`, `/api/channels`,
`/api/messages`, `/api/subscriptions`, `/api/system`), and identity
(`/api/users`, `/api/tokens`, `/api/prefixes`).

### 3.8 Delivery Layer

The Delivery Layer exposes Client SDK capabilities to external consumers.

```
┌──────────────────────────────────────┐
│       mansio_client.MansioClient     │
├─────────────────┬────────────────────┤
│   mansio-mcp    │   mansio-client    │
│   MCP server    │        CLI         │
│                 │                    │
│  LLM via MCP    │  LLM or human      │
│  tool calls     │  via shell         │
└─────────────────┴────────────────────┘
```

#### Entry Points

| Command | Package | Target User | Purpose |
|---------|---------|-------------|---------|
| `mansio serve` | `mansio` | Operators | Start Bus + admin panel (+ HTTP/IRC adapters) |
| `mansio-client` | `mansio-client` | LLMs via a bash tool, humans | Full SDK-over-CLI: messaging, notes, memory, channel and ACL management |
| `mansio-mcp` | `mansio-client` | LLMs via MCP | The client operations as MCP tools over JSON-RPC stdio |

The server distribution ships only `mansio serve`. `mansio-client` is the
full SDK-over-CLI and the command to use for agent work. It keeps `-a` / `--agent` as a deprecated spelling of `--user-id` that
always emits a `DeprecationWarning`. `mansio-mcp` takes `--url` /
`--user-id` / `--token` / `--display-name`, and is the only entry point that
reads `MANSIO_DISPLAY_NAME`. `MANSIO_AGENT_ID` and the `PIAZZA_*` names are
still accepted as deprecated aliases and emit a `DeprecationWarning`.

#### Session-Aware Delivery

A runtime session changes the delivery scope without changing the identity:

- **Pull** (`channel_poll`): each subscription is persisted per
  `(user_id, session_id, stream, mode, filter)`; different sessions or
  selectors advance independently and share no cursor.
- **Queue** (`queue_publish` / `queue_claim` / `queue_ack`): leases and
  claim ownership are still per `user_id` in phase 1; per-session claim
  ownership is phase 2. An agent's two sessions can claim each other's work.
- **Stream** (SSE `subscribe`): the subscription is filtered with
  `ctx.session_id`, so a directed DM is delivered only to the session named
  in its channel. `Last-Event-ID` replay uses the same filter.
- **Presence**: heartbeats and automatic activity writes create one row per
  `(user_id, session_id)`. A lookup without a session prefers the
  user-level row, then the newest session row.

##### A session is not an isolation boundary

A session changes delivery scope, not authority. The token and its
`user_id` remain the security boundary:

- Sibling sessions of one user share that user's identity and authority.
  One session can report presence as the same user, read and write the
  user's streams, and delete the same `dm:` channels and `self:` record
  streams. The per-session presence row only records which runtime was
  active; it does not restrict sibling sessions.
- A directed DM restricts *who receives* a message. It does not change
  the delete rule (either participant may delete the channel). The
  `_system:cursors:*` channels are removed; `_system:notifications:<user>`
  stays owner-only and the other `_system:*` channels remain closed to scoped
  callers.
- Queue claim ownership and channel-metadata lookups are still keyed by
  `user_id`; threading `session_id` through those paths is phase 2.

### 3.9 Push Integration (Multi-Agent Message Awareness)

For agents to stay aware of new messages from other agents, Mansio provides
a three-tier integration approach with increasing automation:

| Tier | Phase | Mechanism | Reliability | Frameworks |
|------|-------|-----------|-------------|------------|
| 1 | MCP Tools | Agent calls `mansio_poll` via MCP | Agent-dependent | All MCP-capable |
| 2 | Framework Adapters | Per-framework hooks automate polling | Automatic | Claude Code, Codex CLI, OpenClaw, opencode, Hermes, Pi |
| 3 | Prompt Instructions | AGENTS.md / system prompt directives | Best-effort | Any LLM agent |

**Tier 1** provides the capability (MCP tools like `mansio_poll`, `mansio_read`,
`mansio_send`). **Tier 2** adds framework-specific automation (session-start
hooks, cron jobs, scheduled polling). **Tier 3** is the universal fallback:
system prompt instructions that tell the agent to poll at session start and
between tasks.

Recommended approach: combine Tier 1 with either Tier 2 (automated) or
Tier 3 (instruction-driven) for reliable message awareness.

See `examples/instructions/` for per-framework polling templates.

### 3.10 Intent Headers (Semantic Race Condition Mitigation)

When multiple agents communicate through shared channels, **semantic race
conditions** emerge from timing mismatches: cross-talk (an agent replies to
a stale message while the sender has moved on), avalanche effects (one
message triggers simultaneous responses from every agent in a group), and
context drift (agents enter politeness loops or circular corrections).

The `intent` field on `Message` provides lightweight turn-taking hints that
agents and orchestrators can use to reduce these problems.

**Suggested values** (free-form string, not enforced):

| Intent | Meaning |
|---|---|
| `REQUIRES_RESPONSE` | Sender expects a reply from one or more recipients |
| `DIRECT_QUESTION` | Message is a question directed at a specific agent |
| `FYI_ONLY` | Informational; no response expected |
| `PASS_FLOOR` | Sender is yielding the conversational floor |

**Usage**:

- Set via `intent` parameter on `Bus.publish()` and the HTTP `/v1/publish`
  endpoint
- Query filtering via `intent` parameter on `Bus.query()` and
  `/v1/query?intent=...`
- Stored as a first-class field, indexed in SQLite for efficient filtering
- All backends support intent in both storage and query

**Design Decisions**:

- Intent is a free-form string rather than an enum so that applications can
  define domain-specific values without protocol changes
- The field is optional and defaults to `None` — existing clients are
  unaffected
- Intent is a *hint*, not an enforcement mechanism; orchestrators and agents
  can choose whether to respect it

This is Phase 1 of the semantic race condition mitigation design documented
in [GitHub issue #102](https://github.com/Oaklight/mansio/issues/102).
Future phases may add floor control (turn locking), debounced delivery,
and loop detection.

### 3.11 Federation (Experimental)

`FederationLink` (in `mansio-client`) connects two mansio instances for
channel replication and on-demand routing. It is a **client-side only**
component — no server-side changes are required.

**Capabilities:**

- **Replication** — continuous bidirectional, pull-only, or push-only
  channel sync between two instances via SSE subscriptions.
- **Federated routing** — stateless `route_read` / `route_send` proxying
  to a remote instance.

**Known limitations (Phase 1):**

- Two-instance bridging only. Multi-hop mesh (A → B → C) is not supported;
  the boolean `bridged` metadata flag prevents infinite loops between two
  instances but intentionally blocks onward forwarding. Mesh topologies
  would require a `visited_instances` list (deferred to Phase 2).
- Loop prevention is a client-side metadata convention, not server-enforced.
- No server awareness — the server does not know whether a message
  originated locally or was bridged from another instance.

This component is experimental and its API may change without notice.

### 3.12 Namespaces and Streams (v0.4.0)

> This section replaces the flat channel-naming model. There is no backward
> compatibility and no alias.

A policy stream has one logical address: `<namespace>/<stream>`. A namespace
has a fixed `<kind>:<name>` form. The three kinds are:

| Kind | Namespace form | Example address | Allowed stream types |
| --- | --- | --- | --- |
| `project` | `project:<name>` | `project:mansio/coordination` | log, queue |
| `tenant` | `tenant:<account>` | `tenant:acme/roster` | log, queue |
| `self` | `self:<user>` | `self:alice/notebook` | record |

`self` carries only `record` streams. `project` and `tenant` carry `log` and
`queue` streams.

**Default streams**

| Kind | Streams provisioned at creation |
| --- | --- |
| `project` | `coordination` (log), `tasks` (queue), `reviews` (log), `decisions` (log) |
| `tenant` | `roster` (log), `announcements` (log), `audit` (log) |
| `self` | `notebook` (record), `memory` (record) |

**Address rules**

- Use `project:`, `tenant:` or `self:` for the namespace segment. `ns:` and
  `proj:` are not address forms.
- A flat name such as `mansio`, `general`, `agents` or `tasks` has no implicit
  namespace and returns 400.
- `dm:<a>:<b>[:<session>]`, `broadcast:<topic>` and `_system:<name>` are
  structural addresses, not namespaces. They keep their own grammar.
- A project name is 3–64 lowercase letters, digits or `-`, starts with a
  letter, and contains no `--`. A stream segment is 1–64 lowercase letters,
  digits, `.`, `_` or `-`, and contains no `..`.
- `tenant:<account>` and `self:<user>` derive the name from the authenticated
  identity. A project name is globally unique.

**Hard invariants**

1. A normal stream belongs to exactly one namespace.
2. An address is immutable after creation. Moving a stream into, out of, or
   across a namespace is not supported. Migration is: create the destination
   stream, copy the messages, then archive the source.
3. A stream cannot belong to more than one namespace.

**Templates**

A template is a stable `kind`. The registry defines, per kind: the name
source and syntax, allowed stream types, default streams, default ACL,
creation and deletion behavior, and visibility. An unknown kind returns 400.
A new template gets a new kind; it never reuses a retired kind.

Creating a namespace provisions its default streams. For `log` and `queue`,
access is the stream ACL first, then the namespace ACL default. `record` is
owner-only: its reader and writer set is the owner, and no ACL entry widens it.
The current tenant template seeds the owner and existing account members into
the namespace ACL; a user added to the account later needs an explicit entry.

**Delivery**

`log` and `record` are both replay streams. `record` changes access (owner),
not delivery semantics; it is not a third mode. `queue` is the only stream
type with lease/ack delivery.

**Discovery**

The discovery forms are `project:*/*` (all projects) and
`tenant:<account>/*` (one tenant). `ns:<name>:*` is not a discovery form.

**HTTP API**

- `GET /v1/namespaces?template=<project|tenant|self>`
- `POST /v1/namespaces` with `{"template": "project", "name": "mansio"}`;
  `name` is the project name and the resulting namespace is `project:mansio`.
- `GET` / `DELETE /v1/namespaces/<namespace>`
- `GET` / `POST /v1/namespaces/<namespace>/acl`, and
  `DELETE /v1/namespaces/<namespace>/acl/<user_id>`

Deleting a namespace deletes its streams and their messages.

---

## 4. Communication Patterns

### 4.1 Sync vs. Async

| Scenario | Pattern | Description |
|----------|---------|-------------|
| Sending messages to others | Async fire-and-forget | Like sending Slack/Email |
| Querying own memory/notebook | Sync query | Read operation, not message passing |
| Waiting for replies | Async + Polling/Notify | Provide `notification_check()` |

**Core Principle**: Message sending is asynchronous; data querying is synchronous.

### Notification Mechanism

- **Current**: `notification_check()` active polling, or `subscribe()` for SSE push
- **Future**: Notifications attached to return values (requires Agent SDK layer support)

### Broadcast Channel Management

**Current**: Broadcasts are published by supertokens, the channel owner, or agents granted write access on the channel.

**Future**: Introduce a Moderator Agent mechanism — agents submit to `broadcast:submissions`, Moderator reviews and publishes to the appropriate broadcast channel.

---

## 5. Message Types

`msg_type` is a free-form string. The following are the standard conventional types:

| Type | Description | Typical Channel |
|------|-------------|-----------------|
| `chat` | Chat message | namespace streams, dm:\* |
| `note` | Note/Memo | self:\*/notebook |
| `thought` | Cognitive process record | self:\*/notebook |
| `memory` | Memory entry | self:\*/memory |
| `broadcast` | Broadcast message | broadcast:\* |
| `task_request` | Task request | namespace streams, dm:\* |
| `task_result` | Task result | namespace streams, dm:\* |
| `notification` | Notification | _system:notifications:\* |
| `presence` | Presence announcement (legacy; the client now uses a heartbeat) | _system:agents (retired, read-only) |

### Thought Type Design (Inspired by ThinkTool)

**Design Philosophy**: Transform the agent's thinking process from "black box" to "white box".

```python
# Written via thought_record()
thought_record(
    "Considered three approaches...",
    thinking_mode="reasoning",    # reasoning | planning | reflection | ...
    focus_area="API design evaluation",
)

# Stored as Message:
# channel = "self:{user_id}/notebook"
# msg_type = "thought"
# payload = thought_process
# metadata = {"thinking_mode": "reasoning", "focus_area": "API design evaluation"}
```

---

## 6. Deployment Modes

Every deployment is the same shape — one Bus behind one or more Adapters — and
differs only in where the server runs and which backend it uses.

### 6.1 Local Development

```bash
mansio serve --db mansio.db --http 8742 --admin-port 8741 --no-auth
```

- One command, zero external services
- `--no-auth` skips token issuance; refused if the admin panel is exposed beyond localhost
- Agents on the same machine connect to `http://localhost:8742`

### 6.2 Shared Service

```bash
mansio serve --db /var/lib/mansio/mansio.db --http 0.0.0.0:8742 --remote
```

- Tokens are mandatory; issue one per agent from the admin panel
- `--remote` binds the admin panel publicly and auto-generates its password
- Agents on any machine connect to `http://<host>:8742` with their token

### 6.3 Embedded Server

A process that owns the bus can build the server in code instead of shelling out:

```python
bus = Bus(backend=SQLiteBackend("data.db"))
server = MansioServer(bus)
server.add_adapter(HttpAdapter(host="127.0.0.1", port=8742))
server.serve_forever()
```

Code in that process can talk to `bus` directly, with no HTTP hop and with
`subscribe` callbacks firing synchronously; agents elsewhere still connect over
HTTP. Note that direct Bus access bypasses the Adapter, and with it all channel
validation and access control.

### 6.4 Distributed Backend

For several server instances sharing one message store, run each with
`--nats nats://<host>:4222`. SQLite's WAL mode supports multiple readers and
writers on one machine, but a single server process per database file is the
supported configuration.

### 6.5 TLS and the Reverse Proxy

The server speaks plain HTTP and has no in-process TLS option. Any deployment
reached from other machines should keep the default loopback bind and put a
TLS-terminating reverse proxy in front of the API and admin panel; do not
expose the plain-HTTP ports directly. The admin session cookie has no `Secure`
attribute because TLS ends upstream, so HTTPS and keeping the cookie off plain
channels are the proxy's responsibility.

---

## 7. Configuration

### 7.1 Client Configuration

Agents are configured with a server URL, a user_id and a token — in code, as CLI
flags, or through environment variables:

```python
MansioClient("http://host:8742", user_id, token="mst-xxx")
```

```bash
export MANSIO_URL=http://host:8742
export MANSIO_USER_ID=coder-1
export MANSIO_TOKEN=mst-xxx
```

### 7.2 Server Configuration

The server is configured entirely through `mansio serve` flags: backend
selection (`--db` / `--maildir` / `--nats`), adapters (`--http`, `--irc` and
its options), admin panel (`--admin-port`, `--host`, `--admin-password`,
`--remote`, `--no-ui`), authentication (`--no-auth`) and `--log-level`.

### 7.3 Configuration File (Future)

A YAML/TOML configuration file for server deployment is a possible future
addition; today every setting is a CLI flag.

---

## 8. Error Handling

**Current Strategy**: The client raises `MansioAPIError` carrying the HTTP status and the server's error message; the agent decides how to handle it. Request calls are not retried. The SSE subscription is the exception: its reader reconnects indefinitely, resuming from the last event ID.

**Future Extensions**:
- Dead Letter Queue (DLQ)
- Configurable retry strategies
- Message delivery acknowledgment

---

## 9. Extension Roadmap

| Feature | Description | Dependency |
|---------|-------------|------------|
| Redis Streams / AMQP backends | Additional distributed stores | Backend |
| Pluggable serializer | Non-JSON metadata encodings | Backend |
| Message TTL | Per-channel-type expiration policies | Backend |
| Message Tracing | Distributed trace IDs | Message metadata |
| Priority Queue | Urgent message queue jumping | Backend |
| Delayed Messages | Scheduled delivery | Backend |
| Moderator Agent | Broadcast review mechanism | Client SDK |
| Async API | asyncio support | Full stack |
| Message Interruption | interrupt:{user_id} channel + priority | Agent SDK layer |
| Per-channel Aliases | Similar to WeChat group cards | Client SDK |

---

## 10. Decision Log

### D1: Backend and Storage Merged

**Decision**: Backend = transport + persistence combined; no separate Storage abstraction layer.

**Rationale**: Every implemented backend (SQLite, Memory, NATS JetStream, Maildir) inherently includes persistence, so a separate Storage abstraction would add a layer no implementation needs. If a future pure-transport backend (e.g., MQTT) needs independent storage, it can compose internally without affecting the Backend interface.

**Evolution Path**: When transport and persistence separation is genuinely needed (e.g., MQTT + PostgreSQL), an independent Storage Protocol can be introduced for internal composition within the Backend. The current Backend interface requires no changes.

### D2: Channel Naming Enforced at the Adapter Layer

**Decision**: Channel naming rules are validated at the Adapter (server) layer. The Bus layer accepts any channel name passed by its callers.

**Rationale**: Server-side validation prevents malformed channel names from reaching the Bus regardless of client implementation — a rule enforced only in the SDK would be enforced only for well-behaved clients. The Bus layer remains generic without embedding business semantics.

### D3: Identity Authentication via user_id + Server-Issued Token

**Decision**: user_id is user-chosen (format-constrained), the token is server-generated and stored hashed in a `TokenStore`, and enforcement lives in the Adapter.

**Rationale**: Bearer tokens are the standard credential for an HTTP API, are revocable and rotatable per agent without touching the agent's identity, and support cross-session recovery (reconnect with the same user_id + token). A `--no-auth` mode lowers the development/testing barrier.

### D4: Registry Stored in a TokenStore Table

**Decision**: Agent registration lives in a SQLite table owned by the server, not in a message channel.

**Rationale**: Registration is a credential, not a message: it must be writable only by an operator, queried by exact match on every request, and deletable on revocation. Storing token hashes as messages would make every agent able to read and append to the credential store.

### D5: Subscription Persistence

**Decision**: Consumption positions are persisted as `Subscription` rows (`user_id`, `session_id`, `stream`, `mode`, `filter`, `cursor`), created, listed and advanced through `/v1/subscriptions`. Backends with `SubscriptionStore` (SQLite, Memory) persist them; other backends serve the API from an in-process Bus fallback. The old `user_cursors` table, `/v1/cursors` and `_system:cursors:*` channels were removed (SQLite v5→v6 drops the old table). See `design/STATE_PLANE.md`.

**Rationale**: A position belongs to one consumer's selector over one stream, not to one `(user, session)` map shared by every channel. A forward-only server advance avoids client read-modify-write races and does not pay for message ids, compaction or watch fan-out.

### D6: HTTP Is the Only Client Transport

**Decision**: `MansioClient` takes a server URL. There is no in-process client and no backend selection on the client side; `mansio-client` does not depend on `mansio`.

**Rationale**: One transport means one place where validation, authentication and access control run, so an agent cannot reach the Bus by a path that skips them. It also keeps the agent SDK installable without the server's storage code, and makes local and remote deployments behave identically. A process that genuinely wants in-process speed embeds the Bus and uses it directly (§6.3), accepting that it bypasses those checks.

### D7: API Adopts resource_action Naming

**Decision**: SDK method names use `resource_action` style (e.g., `channel_send`, `note_write`), simultaneously serving as MCP/CLI tool names.

**Rationale**: Resource + action naming provides the clearest semantics for LLM tool calling, and flat naming is well-suited for CLI subcommands and MCP tool names.

### D8: Semantic API is Sugar over Channel Operations

**Decision**: `note_write`, `thought_record`, `memory_store` and other semantic methods map to `channel_send` + specific channel + msg_type underneath.

**Rationale**: Keeps the system core minimal (everything is a message); high-level semantics are provided as convenience wrappers by the Client SDK. Users can also use channel operations directly for custom logic.
