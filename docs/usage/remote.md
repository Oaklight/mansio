# Remote Transport

Mansio supports remote agent communication via HTTP REST API + Server-Sent Events (SSE) push notifications.

## Architecture

```
Remote Agent ←→ HttpTransport ←→ (HTTP) ←→ HttpFrontend ←→ Bus ←→ Backend
```

## Server Setup

Start a server with HttpFrontend:

```python
from mansio import Bus, SQLiteBackend, MansioServer
from mansio.frontends import HttpFrontend

bus = Bus(backend=SQLiteBackend("mansio.db"))
server = MansioServer(bus)
server.add_frontend(HttpFrontend(host="0.0.0.0", port=8742))
server.serve_forever()
```

Or via CLI:

```bash
mansio serve --http 0.0.0.0:8742
```

## Client Connection

```python
from mansio import MansioClient

# URL-based connection automatically uses HttpTransport
client = MansioClient("http://server:8742", "my-agent")
client.channel_send("tasks", "hello from remote")
client.close()
```

## HTTP API Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/publish` | Publish a message |
| `GET` | `/v1/query` | Query messages from a channel |
| `GET` | `/v1/channels` | List all channels |
| `POST` | `/v1/queue/claim` | Claim a work-queue message |
| `POST` | `/v1/queue/ack` | Acknowledge a claimed message |
| `GET` | `/v1/queue/status` | Claim state of one message |
| `GET` | `/v1/cursors` | Read the caller's poll cursors |
| `PUT` | `/v1/cursors` | Merge poll cursors |
| `GET` | `/v1/subscribe` | SSE stream for real-time notifications |
| `GET` | `/v1/auth/check` | Check auth requirements |
| `GET` | `/v1/registry/lookup` | Look up agent registration |
| `GET` | `/health` | Health check |

## Work Queue

`POST /v1/queue/claim` takes the oldest unclaimed or lease-expired message of
a work-queue channel. Two optional selectors narrow the claim and combine with
AND:

- `message_id` claims only that message.
- `assignee` restricts the claim to messages with `metadata.kind == "task"`
  whose `metadata.assignee` matches. A blank selector is rejected rather than
  treated as "no selector".

Ownership for a scoped token: it may claim only messages that are unassigned
or assigned to itself. It may name only itself as `assignee` (403 otherwise),
and a claim, oldest-first or by `message_id`, skips or refuses a message
assigned to someone else as if it did not exist. A privileged token may
dispatch for any assignee and claim any message. The channel authorization
check runs first, so a selector cannot reach a message in another channel.

Claim state is the same user-keyed lease as before (`claimed_by` is the
`user_id`). `POST /v1/queue/ack` completes a claim and records `acked_at`.
`GET /v1/queue/status?message_id=...` always returns `claimed_by`,
`claimed_at`, `lease_until` and `acked_at`, with `null` for values that are not
set; a claim or ack result omits `lease_until` and `acked_at` while they are
unset. Denial and absence look the same to an unauthorized caller.

## Control Metadata

A message whose `metadata.kind` is one of `task`, `status`, `review`,
`decision`, `resource.request` or `resource.result` is a control message.

- **Legacy** (no `metadata.schema_version`): accepted unchanged, with free-form
  metadata, so older producers keep working.
- **Strict** (`schema_version` present): it must equal the current version, and
  the kind's required fields must be non-empty strings (`review`: `reviewer`,
  `verdict`; `decision`: `verdict`; resource kinds: `job_id`, `status`,
  `requester`, `resource`). Unknown keys are preserved.
- **Exception:** `resource.request` and `resource.result` always require
  `schema_version`; omitting it is a 400.

Unknown `kind` values and metadata without a `kind` are not validated.

### Resource envelope

For the two resource kinds the server also checks the envelope on publish:

- `status` must be `requested` or `cancel` on a request, and `running`,
  `succeeded`, `failed` or `cancelled` on a result; `resource` must be `tool`,
  `board` or `hpc`.
- `requester` must be a valid user id. A scoped token may set only its own id,
  and on a request it must equal the sender.
- A request in status `requested` needs `reply_to`, a directed DM channel that
  targets the sender, and exactly one of `params` (a JSON object) or
  `params_ref` (a string). A `cancel` carries neither. A request forbids
  `result`, `result_ref`, `attempt`, `manager_job_id`, progress fields and
  `error`.
- A result needs `request_msg_id`, the UUID of the request. `attempt` and
  `manager_job_id` come together; a `running` result and an `hpc` result need
  them. A `succeeded` result carries exactly one of `result` or `result_ref`;
  other statuses carry neither. Progress fields are allowed only on `running`,
  and `error` only on `failed`.
- JSON objects and strings are capped at 8192 bytes.

Every violation is a 400, or a 403 for a requester that is not the caller.

## Poll Cursors

`GET /v1/cursors` returns the caller's cursor map (`channel -> message id`) and
`PUT /v1/cursors` merges a posted `{"cursors": {...}}` map and returns the
merged result for the client to adopt; the larger message id wins per channel.
A scoped token reads and writes only its own map; a privileged caller names the
owner with `user_id`.

The map is scoped to the caller's session (the `X-Mansio-Session` header). A
session's map is filled from the user-level map for channels it lacks, so the
first session after an upgrade resumes the old position.

**Legacy channel (phase 3).** On a backend with a cursor table, the table is the
only store. At startup the server imports every legacy
`_system:cursors:<user>[:<session>]` snapshot into the table once, keeping the
larger message id per channel, so the import is idempotent and never lowers a
position. The import runs in the `mansio serve` command-line path only: a server
assembled programmatically (for example a `MansioServer` in your own code) does
not import, unless you call `mansio.operations.cursors.import_legacy_cursors`
yourself. Reads no longer consult the legacy channels, and a scoped token that
tries to write one is refused with 403. The stored legacy channels and their
messages are left in place. Backends without a cursor table (such as NATS) are
unchanged: the legacy channel is their only store and is always read and
written.

Rollback: with `mansio serve --legacy-cursor-mirror`, the environment variable
`MANSIO_LEGACY_CURSOR_MIRROR` or the live-editable `legacy_cursor_mirror`
setting (`PATCH /api/config`, which needs an admin session, the header
`X-Mansio-Admin-Action: config` and a same-origin request), the server also publishes each merged map to the
legacy channel, which lets old clients that read only that channel keep working.
The setting is off by default, and reads ignore it. `MansioClient` uses
`/v1/cursors` when the server has it and falls back to the legacy channel when
it does not.

## Accounts (phase 1)

Tokens carry a nullable `account_id`. It is backfilled to the token's
`user_id` and read back as `user_id` while it is unset, so existing deployments
behave as before. An authenticated `USER` principal carries an `account_id`
(default: its `user_id`); privileged principals (supertoken, admin, service,
no-auth) carry none. Phase 1 only records and reports the account; it changes
no authorization decision.

## SSE Push Notifications

Subscribe to real-time notifications:

```python
from mansio.transport_http import HttpTransport

transport = HttpTransport("http://server:8742", agent_id="listener")

def on_message(msg):
    print(f"{msg.sender}: {msg.payload}")

transport.subscribe("tasks", on_message)
# Messages arrive in background thread
```

Or via CLI:

```bash
mansio client poll -s http://server:8742 -a listener -c tasks --follow
```
