# Resource Bridge Design

Status: proposal (docs-only; no code). Task T5
(`01a24676-0f36-7000-0867-db5255c52cc6`). Base: `origin/master` `c9e99d8`.

This document defines the `resource.request` / `resource.result` envelope that
carries a tool, board, or HPC job through Mansio without re-implementing job
state. It is an envelope and ownership design, not an implementation plan for
the job manager.

**Verification legend.** `[verified]` means the statement was read in source at
the commit named below. `[unverified]` is an assumption or an API that exists
only in a sibling checkout. The sibling APIs were read at:

- `llm-rosetta` `18656f4083` (`packages/llm-rosetta-gateway/.../jobs/`)
- `toolregistry` `dc4dc8d` (`src/toolregistry/llm/discovery.py`)

Neither sibling is a released dependency of Mansio; treat their symbols as
design inputs, not as a stable Mansio contract.

## 1. Goal and non-goals

**Goal.** One message pair that lets an agent ask a trusted hub to run a
tool/board/HPC operation and receive progress, cancellation, and a result,
while the hub keeps authoritative job state.

**Non-goals.**

- No new Mansio table or backend. Mansio stores messages and delivers them;
  it does not store job state.
- No change to the 14 stable MCP tools (`docs/AGENT_ENTRY.md` A2).
- No change to the v1 tag schema (`TAG_FIELDS` / `TAG_KINDS`); see §3.
- No scheduler, artifact store, or worker implementation in Mansio.
- No claim that the hub, HPC transport, or board backend is implemented here.

## 2. The envelope

Both kinds live under `metadata` (the convention in #coordination,
`01a24677-8553`: the message body stays Markdown; `params`/`result` are JSON
only in `resource.*` metadata). `msg_type` is `resource` (free-form, not part
of the contract).

| Field | Type | Where | Request | Result | Notes |
| --- | --- | --- | --- | --- | --- |
| `kind` | string | metadata | required | required | `resource.request` or `resource.result`; already in `TAG_KINDS` (`types.py:48`). |
| `schema_version` | int | metadata | required | required | Must be `1` (`TAG_SCHEMA_VERSION`, `types.py:39`). |
| `job_id` | string | metadata | required | required | Requester-generated idempotency key. 1–128 chars `[A-Za-z0-9._-]`. |
| `resource` | enum | metadata | required | required | `tool` \| `board` \| `hpc`. |
| `status` | enum | metadata | required | required | Request: `requested` \| `cancel`. Result: `running` \| `succeeded` \| `failed` \| `cancelled`. |
| `reply_to` | string | metadata | required | optional echo | Directed DM `dm:<hub>:<requester>:<session>`; see §2.3. |
| `params` | JSON object | metadata | exactly one of `params`/`params_ref` | forbidden | Inline only when ≤ 8 KiB serialized. |
| `params_ref` | string | metadata | exactly one of `params`/`params_ref` | forbidden | Opaque reference the hub resolves; for large params. |
| `result` | JSON object | metadata | forbidden | terminal result only | Inline only when ≤ 8 KiB serialized. |
| `result_ref` | string | metadata | forbidden | terminal result only | Opaque reference; exactly one of `result`/`result_ref`. |
| `correlation` | string | metadata | optional | optional | Opaque workflow/batch id; defaults to `job_id`. ≤ 128 chars. |
| `progress_done` | int | metadata | forbidden | `status=running` | Mirrors `Job.progress_done` (`model.py:97`). |
| `progress_total` | int | metadata | forbidden | `status=running` | Mirrors `Job.progress_total`. |
| `progress_unit` | string | metadata | forbidden | `status=running` | Mirrors `Job.progress_unit`. |
| `error` | string | metadata | forbidden | `failed` | Human-readable failure. |
| `manager_job_id` | string | metadata | forbidden | optional | The `Job.id` assigned by the job store; informational (`model.py:86`). |
| `project` | string | metadata | optional | optional | Existing v1 tag; non-empty string when present. |
| `task` | string | metadata | optional | optional | Provisional `board:<project>/<entry>` (convention `01a24677-8553`). |
| `assignee` | string | metadata | optional | optional | Existing v1 tag. |
| `parent_id` | string | message field | optional | recommended | The request message id; `Bus.publish` computes `thread_id` (`bus.py:127`). |

### 2.1 Why both `job_id` and `correlation`

`job_id` is the end-to-end idempotency key and the value T7 can require on
every `resource.*` message. The requester generates it before publishing, so it
exists even before a worker is assigned. The hub passes it to the job manager as
`dedupe_key=f"resource:{job_id}"` (`store.py:92`), which makes a duplicate
submission return the active job instead of stacking another one.

`correlation` is optional and groups several jobs into one workflow (a batch, a
board entry, a retry chain). When absent, consumers use `job_id`. It is not a
second idempotency key.

### 2.2 `params` / `result` size rules

The existing wire limits are `MAX_PAYLOAD_BYTES = 256 KiB` and
`MAX_METADATA_BYTES = 16384` (`parsers.py:41,43`). Metadata is the envelope, so
it must also hold the routing tags; a new contract constant
`RESOURCE_JSON_MAX_BYTES = 8192` caps each inline JSON value at half the
metadata budget. Above the cap the sender uses `params_ref` / `result_ref` and
puts only a human summary in the message body. The body remains Markdown; it is
never parsed as the authoritative result.

`result_ref` is an opaque string in v1. Recommended forms are
`message:<mansio-message-id>`, `board:<project>/<entry>`, and
`artifact:<https-uri>`. A `mansio:` URI cannot go in a board link because the
board normalizer accepts only `http(s)` (T3 finding in #coordination); a
`result_ref` is metadata, not a board link, so this restriction does not apply.

### 2.3 `reply_to` is a directed DM

A directed DM is `dm:<sender-side>:<target>:<target-session>`; the fourth
segment belongs to the **second** participant (`authz.py:76`,
`semantic.py:32`). For a result to be visible only to the requester's waiting
session, the requester must be second:

```
reply_to = dm:<hub-user-id>:<requester-user-id>:<requester-session-id>
```

The hub publishes results to that exact channel; the requester reads it with
`dm_read(..., directed=True)` from the matching session. `dm_reader_allowed`
lets the first participant read from any session and the second only from the
target session (`authz.py:136`). This prevents a third party from writing a
result into the requester's session channel: only the two participants can
publish (`authz.py:297`).

Validation must reject a `reply_to` whose second participant is not the
publishing sender, so a request cannot redirect its result to another agent.

### 2.4 Examples

Request (metadata; body is a short Markdown summary):

```json
{
  "kind": "resource.request",
  "schema_version": 1,
  "job_id": "01a24676-0f36-7000-0867-db5255c52cc6",
  "correlation": "batch-2026-12-05",
  "resource": "hpc",
  "status": "requested",
  "reply_to": "dm:resource-hub:opencode-mansio-1:01a2175a-8221-7f82-b4a0-3868e5711761",
  "params": {"profile": "a100", "command": "train", "dataset": "s3://example/x"},
  "project": "mansio",
  "task": "board:mansio/T5"
}
```

Terminal result:

```json
{
  "kind": "resource.result",
  "schema_version": 1,
  "job_id": "01a24676-0f36-7000-0867-db5255c52cc6",
  "correlation": "batch-2026-12-05",
  "resource": "hpc",
  "status": "succeeded",
  "manager_job_id": "9f1c2e7a4b5d",
  "result": {"artifact": "s3://example/out/model.bin", "bytes": 123456},
  "project": "mansio",
  "task": "board:mansio/T5"
}
```

A progress update uses the same result kind with `status: "running"` and
`progress_done` / `progress_total` / `progress_unit`. `resource.result` is the
only result/update kind; `status` disambiguates progress from a terminal
result. This keeps `TAG_KINDS` unchanged.

## 3. TAG_FIELDS decision

**Decision: option (b). Do not extend `TAG_FIELDS`.** The six resource fields
`job_id`, `resource`, `status`, `params`, `result`, `correlation` (and
`reply_to`) stay in the free metadata area and are validated by
`mansio.operations`, not by the tag schema.

Cited current state:

- `TAG_FIELDS = ("kind", "project", "task", "assignee", "reviewer",
  "schema_version")` (`types.py:65`).
- `TAG_KINDS` already contains `resource.request` and `resource.result`
  (`types.py:48`).
- `_message_tags` validates only when `schema_version` is present; unknown keys
  are preserved (`parsers.py:111-158`).
- `QueryRequest` exposes equality filters only for the six tag fields
  (`messages.py:37`; `parse_query` at `parsers.py:265`).

Why not extend:

1. **`params` and `result` are payloads, not tags.** They are JSON objects up
   to 8 KiB inline; query-string equality over a 16 KiB metadata object is the
   wrong index. Extending `TAG_FIELDS` would force them through the scalar
   string validator in `_message_tags` (`parsers.py:144-159`).
2. **A v1 mutation is a compatibility risk.** Existing v1 messages may already
   use `status` or `job_id` as free keys. Adding validation rules to v1 would
   retroactively reject them. Any new filter surface should be a v2 tag block
   (`schema_version=2`), not a silent change to v1.
3. **Job state queries belong to the job manager.** `JobStore.get`,
   `JobStore.list_jobs`, and `JobStore.active_count` already answer "what is
   queued/running/finished" (`store.py:635,658,697`). Mansio needs only to store
   the request and deliver the result.
4. **T5 must not pre-empt T7.** T7 owns the kind registry and its validation;
   T5 fixes the field names and their semantics. T7 should validate these keys
   in Operations and must not add them to `TAG_FIELDS` on its own.

Consequences:

- `GET /v1/query` can still filter `kind=resource.request`, `project`, `task`,
  `assignee`, `reviewer`, and `schema_version`; it cannot filter `job_id`,
  `resource`, or `status`.
- A consumer that needs "pending jobs for this resource" reads the resource
  channel and filters in memory, or asks the hub (`JobStore.list_jobs`). The
  hub is the authority.
- Old servers that do not know the new keys preserve them as unknown metadata
  (`_message_tags`), so an envelope is not lost across a mixed-version fleet;
  only the new validation and result handling are absent.

Future extension: if server-side filtering is required, add a v2 tag block with
new `QueryRequest` fields, or a dedicated resource query endpoint. Do not widen
v1.

## 4. State ownership

| Concern | Owner | Evidence |
| --- | --- | --- |
| Durable job state: status, attempts, lease, progress, result, cancel flag | `llm_rosetta_gateway.jobs` (`JobStore`, `JobManager`) | `store.py:73`, `model.py:83`, `worker.py:214` |
| Message storage, cursors, queue claim/ack, directed DM delivery | Mansio `Bus` + backend | `bus.py:127,435`; `operations/queue.py:27` |
| Envelope translation between Mansio messages and tool/job calls | Resource hub (stateless adapter) | This design |
| Pending association: who waits for which job | The `resource.request` message plus `job_id` / `reply_to` stored in the job payload | §4.1 |

### 4.1 The pending association

Mansio does not get a job table. The durable association is:

- the `resource.request` message (channel storage, with `job_id`, `reply_to`,
  `correlation`, `params`);
- the same `job_id` and `reply_to` stored in the job manager's
  `Job.payload`, so the association survives a hub restart;
- `dedupe_key = f"resource:{job_id}"` as the idempotency key.

When the hub enqueues, it records:

```python
job = await job_manager.enqueue(
    "resource.hpc",                     # or resource.tool / resource.board
    {
        "job_id": meta.job_id,
        "correlation": meta.correlation or meta.job_id,
        "reply_to": meta.reply_to,
        "request_msg_id": message_id,
        "params": meta.params,
    },
    lane="network",                     # hpc; "sqlite" for local tools
    priority=PRIORITY_DEFAULT,
    dedupe_key=f"resource:{meta.job_id}",
    max_attempts=3,
)
```

`JobStore.enqueue` already implements the dedupe lookup and payload versioning
(`store.py:92-164`, `PAYLOAD_VERSION` at `model.py:56`).

### 4.2 Mapping `job_id` to `Job.id`

`Job.id` is generated inside `JobStore.enqueue` (`uuid.uuid4().hex`); the
requester cannot choose it. The hub therefore keeps both ids:

- `job_id` is the envelope/idempotency key;
- `manager_job_id` is the store id, published in the first `running` result
  and available through `Job.to_payload()` (`model.py:111`).

For cancel after a hub restart, the hub must resolve `job_id` to a `Job`.
`JobStore._active_for_key` already does that SQL privately (`store.py:166`);
the clean fix is a public `get_by_dedupe_key(dedupe_key)` (small, indexed
lookup). Until that exists, the hub can rebuild the map from
`JobStore.list_jobs(status="queued", ...)` and `status="running"` and read
`Job.payload["job_id"]`. This is an open item (§10), not a claim that the API
exists today.

## 5. Mapping

### 5.1 `resource.request` → a tool or job

The hub is the only component that speaks both protocols. On a request:

1. Validate the envelope (§6); reject `status=cancel` to the cancel path.
2. Resolve the target:
   - `resource=tool`: use `discover_tools` with the exact tool name, then
     `call_deferred(_target_tool, **params)`; both are in
     `toolregistry/llm/discovery.py` (`TOOL_DISCOVERY_NAME` at line 74,
     `TOOL_CALL_DEFERRED_NAME` at line 75, `call_deferred` at line 738).
   - `resource=board`: call the board tool through the same deferred path; the
     board entry follows the provisional `board:<project>/<entry>` convention.
   - `resource=hpc`: enqueue on the `network` lane (`LANE_NETWORK`,
     `model.py` lane constants) with a handler registered in `JobRegistry`.
3. Fast path (sync tool): publish the terminal `resource.result` immediately.
4. Long path (job): `JobManager.enqueue(...)`, publish a `status=running`
   result with `manager_job_id`, and let the worker publish the terminal
   result.

Handlers are registered by kind in `JobRegistry`; an unknown kind fails
cleanly through `UnknownJobKind` (`registry.py:28,39`), and
`default_handlers()` is empty today (`registry.py:51`). The resource hub must
register `resource.*` handlers; no Mansio change is needed.

### 5.2 Progress

`JobContext.progress(done, total=..., unit=...)` writes progress at most once a
second unless the job just finished (`worker.py:153`). The hub publishes a
`resource.result` with `status=running` and the three progress fields. Publish
cadence should be no more than once per second or every 5–10%, whichever is
later; the wire is a notification, not a database. The store remains the
authority if a progress message is lost.

### 5.3 Cancel

A cancel is a `resource.request` with `status=cancel` and the same `job_id`
(and `correlation`). The hub calls `JobManager.cancel(job_id)`
(`worker.py:345`), which delegates to `JobStore.request_cancel` (`store.py:348`):

- a queued job becomes `cancelled` immediately;
- a running job gets `cancel_requested=1` and its in-process event is set; the
  handler stops at its next `JobContext.checkpoint()` (`worker.py:190`);
- the worker then finishes with `JOB_CANCELLED` and `ctx.partial_result()`
  (`worker.py:209`).

The hub publishes the terminal `status=cancelled` result (including
`partial_result` if the job reports it). Cancel is idempotent: a second cancel
returns the current status.

### 5.4 Result → directed DM

The hub publishes the result to `Job.payload["reply_to"]` with:

- `kind=resource.result`, `schema_version=1`, `job_id`, `correlation`,
  `resource`, `status`;
- `manager_job_id` when known;
- `result` or `result_ref` for terminal states;
- `parent_id` = the request message id when the hub has it.

The body is a human summary. The requester verifies:

1. the DM sender is the configured hub identity;
2. `job_id` / `correlation` match a pending local request;
3. the `status` transition is legal (`running` → terminal; no terminal →
   `running`).

A result is stored even if the target session is gone; it is readable later
with `dm_read(..., directed=True)` or a cursor read. It is not a queued task: a
directed DM is best-effort delivery, not at-least-once work.

### 5.5 Timeout

Two independent clocks:

1. **Lease.** `DEFAULT_LEASE_SECONDS=60` (`model.py:54`). A worker that stops
   heartbeating loses the lease; `JobManager` recovery calls
   `JobStore.recover(...)` (`store.py:543`), which requeues an interrupted run
   until `max_attempts` is exhausted, then marks it failed.
2. **Envelope deadline.** Optional `params.deadline_at` (ISO 8601, stored in
   the job payload). A hub sweeper calls `JobManager.cancel(job_id)` when the
   deadline passes and publishes `status=failed` with `error="timeout"` (or
   `status=cancelled` if the handler acknowledges the cancel). Cancellation is
   cooperative; a handler stuck in a blocking call may not stop. The deadline
   is not a Mansio TTL: messages persist until normal channel cleanup.

Mansio has no message TTL or scheduler; do not pretend the envelope has one.

### 5.6 Lost worker and lost requester

**Lost worker.** A worker that loses its lease raises `LeaseLost` from
`JobContext.heartbeat` / `checkpoint` (`worker.py:168,190`). `JobManager._run`
leaves the row to recovery instead of finishing it (`worker.py:441-500`). A
stale worker's `JobStore.finish` returns `False` because the `lease_owner` or
status no longer matches (`store.py:256-316`), so its result is discarded.
Consumers must still dedupe result messages: Mansio's `Bus.publish` has no
idempotency key (`bus.py:127`), and a retry can publish a second terminal
result. Dedupe on `(job_id, status, attempt)` or the message id; a later
terminal status wins only if its `attempt` is not older.

**Lost requester.** `_dm_unregistered_warning` already warns when a DM targets
an unregistered agent or session (`operations/messages.py:69`).
The result is still stored. If the hub is configured with a user-level
fallback, it may additionally publish `dm:<hub>:<requester>` so a new session
can read it without the original session id. The fallback is optional and must
be explicit; never silently widen a directed result to a broadcast.

## 6. Validation in Operations

Validation belongs in `mansio.operations`, called from the publish use case;
the adapter only maps `OperationError` (`operations/__init__.py`). This follows
the #coordination convention: Operations calls the contracts parser; adapters
do not validate.

### 6.1 Modules

- `mansio_core.contracts.resources` (new): `ResourceMeta` DTO,
  `parse_resource_metadata(kind, metadata)`, enums, size constants. Pure, no
  Bus, no adapter imports.
- `mansio.operations.resources` (new): `validate_publish(principal, dto)` and
  the `OperationError` mapping. Called from
  `operations.messages.publish` (`messages.py:101`) after channel/sender
  checks and before `bus.publish`.
- `operations.messages.publish` no-ops for `metadata.kind` outside
  `resource.request|resource.result`; legacy and other tagged messages keep
  their current behavior.

### 6.2 Rules

| Rule | Failure |
| --- | --- |
| `kind` is `resource.request` or `resource.result` | `bad_request` (the tag parser rejects unknown kinds when `schema_version` is present, `parsers.py:134-141`) |
| `schema_version == 1` for every `resource.*` message | `bad_request`; a `resource.*` message without `schema_version` is rejected rather than treated as legacy free metadata (fail closed for control messages) |
| `job_id` present, string, 1–128 chars `[A-Za-z0-9._-]` | `bad_request` |
| `resource` in `{tool, board, hpc}` | `bad_request` |
| `status` in the enum for the kind | `bad_request` |
| `reply_to` present on a request; a directed DM; second participant equals the publishing sender; fourth segment a valid session | `bad_request` |
| `params` XOR `params_ref` on a request; neither on a result | `bad_request` |
| `result` XOR `result_ref` on a terminal result; neither on a request | `bad_request` |
| `params` / `result` are JSON objects (not strings/arrays) | `bad_request` |
| serialized `params` or `result` ≤ 8192 bytes; total metadata ≤ 16384 bytes | `bad_request` |
| `progress_*` only on `status=running`; `error` only on `status=failed` | `bad_request` |
| `correlation` if present: 1–128 chars | `bad_request` |
| `task` if present: `board:<project>/<entry>` (provisional) | `bad_request` |
| `assignee` / `reviewer` if present: non-empty string (existing tag rule) | `bad_request` |
| unknown keys | preserved, not rejected (`_message_tags`); a future key is forward-compatible |
| unknown `kind` with `schema_version=1` | tag parser rejects it (`parsers.py:134-141`) |
| `resource.*` published by a caller without channel publish access | `forbidden` from `authz.publish_denial` (`authz.py:297`) |

Unknown `status`/`resource` values are **rejected**, not warned: they select
behavior on the hub and a typo must not silently become a no-op. Unknown
resource-prefixed keys are **preserved** so a newer hub can add fields without
a version bump; they do not affect filtering (§3).

T7 owns the general kind registry. T5 owns the `resource.*` row of that
registry; T7 must use these field names and must not add them to `TAG_FIELDS`.

### 6.3 Pseudocode

```python
def validate_publish(principal, dto) -> None:
    kind = (dto.metadata or {}).get("kind")
    if kind not in ("resource.request", "resource.result"):
        return
    if (dto.metadata or {}).get("schema_version") != 1:
        raise OperationError("bad_request", "resource.* requires schema_version=1")
    meta = parse_resource_metadata(kind, dto.metadata)  # ContractError
    if meta.reply_to is not None:
        parts = dm_participants(meta.reply_to)
        if parts is None or parts[1] != dto.sender:
            raise OperationError("bad_request", "reply_to must target the sender")
        if dm_target_session(meta.reply_to) is None:
            raise OperationError("bad_request", "reply_to must be session-scoped")
```

`parse_resource_metadata` raises `ContractError`; `operations.resources` maps it
to `OperationError("bad_request", ...)`. No HTTP status appears in Operations
(`operations/__init__.py`).

### 6.4 Delivery channel and queue semantics

- Requests are published to a normal resource channel (a project channel or a
  dedicated `resources` channel). Use `queue=True` and the queue tools for
  at-least-once handling: `QueueClaimRequest` (`contracts/queue.py:13`),
  `operations.queue.claim/ack/status` (`operations/queue.py:27,42,57`), and
  `Bus.queue_claim` (`bus.py:435`). A claim is a lease, not a lock; an
  unacknowledged request is re-claimable.
- Results go to the directed DM, not the queue. A result is stored, but its
  push delivery is best-effort. A requester that needs at-least-once results
  must use its own cursor/queue, not assume a DM wakes it.
- The hub must ack a claimed request only after `JobStore.enqueue` commits; a
  crash between enqueue and ack re-delivers the request, and the `job_id`
  dedupe key makes the second enqueue a no-op.

## 7. Reuse of existing components

### 7.1 llm-rosetta job manager (`llm_rosetta_gateway.jobs`)

| Symbol | Use |
| --- | --- |
| `Job` (`model.py:83`) | The durable record: `id`, `kind`, `payload`, `lane`, `status`, `priority`, `attempts`, `progress_*`, `result`, `error`, `cancel_requested`. |
| `JOB_QUEUED/RUNNING/SUCCEEDED/FAILED/CANCELLED`, `ACTIVE_STATES`, `TERMINAL_STATES` (`model.py:23-40`) | Map to envelope status; never invent a parallel state machine. |
| `DEFAULT_LEASE_SECONDS = 60` (`model.py:54`) | Worker lease; timeout/recovery input. |
| `PAYLOAD_VERSION = 1` (`model.py:56`) | Payload carries the envelope's job fields. |
| `Job.to_payload()` (`model.py:111`) | Admin/API view; source for `manager_job_id`, progress, result. |
| `JobStore.enqueue(..., dedupe_key=...)` (`store.py:92`) | Idempotent submission; returns the active job for a duplicate. |
| `JobStore.claim` (`store.py:178`) | Leased execution; never claim-resolve manually. |
| `JobStore.heartbeat` / `set_progress` (`store.py:208,224`) | Lease and progress. |
| `JobStore.finish` (`store.py:256`) | Terminal transition with lease-owner check; a stale finish is discarded. |
| `JobStore.request_cancel` / `retry` / `recover` (`store.py:348,379,543`) | Cancel, retry, and interrupted-job recovery. |
| `JobStore.get` / `list_jobs` / `active_count` / `prune` (`store.py:635,658,697,834`) | Status queries and retention; the hub's source of truth. |
| `JobContext.progress/heartbeat/checkpoint` (`worker.py:153,168,190`) | Handler-side progress, lease, and cancellation gates. |
| `JobManager.enqueue/cancel/run_once` (`worker.py:317,345,353`) | Hub entry points; `LeaseLost` handling is already correct. |
| `JobRegistry` / `Handler` / `UnknownJobKind` (`registry.py:28,39,51`) | Register `resource.*` handlers; unknown kinds fail cleanly. |
| `enqueue.py` helpers and `dedupe_key` conventions (`enqueue.py:1-40`) | Precedent for a per-operation key; follow `resource:{job_id}`. |

### 7.2 toolregistry deferred tools

| Symbol | Use |
| --- | --- |
| `TOOL_DISCOVERY_NAME = "discover_tools"` (`discovery.py:74`) | Resolve a tool by exact name, then BM25. |
| `TOOL_CALL_DEFERRED_NAME = "call_deferred"` (`discovery.py:75`) | Invoke a deferred tool with `_target_tool` + kwargs. |
| `INFRASTRUCTURE_TOOLS` (`discovery.py:77`) | The two infrastructure tools are not themselves callable targets. |
| `ToolDiscoveryTool.discover` (`discovery.py:447`) | Exact-name match returns the full schema; fuzzy search otherwise. |
| `ToolDiscoveryTool.call_deferred` (`discovery.py:738`) | Normalizes `/`, `-`, `_` and case; checks `metadata.defer`; delegates to `_invoke_raw` (permissions, backend, logging). |
| `metadata.defer` | The flag that makes a tool discoverable but not directly exposed; the hub should only call deferred tools through `call_deferred`. |

### 7.3 Mansio contracts and operations

| Symbol | Use |
| --- | --- |
| `TAG_SCHEMA_VERSION` / `TAG_KINDS` / `TAG_FIELDS` (`types.py:39,48,65`) | The v1 block; `resource.*` kinds already exist, fields do not. |
| `_message_tags` (`parsers.py:111`) | Opt-in validation, unknown-key preservation; do not duplicate it. |
| `parse_publish` (`parsers.py:164`) | Enforces payload/metadata sizes before Operations. |
| `QueryRequest` / `parse_query` (`messages.py:37`, `parsers.py:265`) | The only equality filter surface; unchanged (§3). |
| `operations.messages.publish` (`messages.py:101`) | The single place to call the resource validator. |
| `Bus.publish` (`bus.py:127`) | No idempotency; the envelope must carry `job_id`, and consumers dedupe. |
| `operations.queue.claim/ack/status` (`operations/queue.py:27,42,57`) | At-least-once request handling. |
| `dm_participants` / `dm_target_session` / `dm_reader_allowed` (`authz.py:52,76,136`) | `reply_to` validation and directed delivery. |
| `_directed_dm_channel` (`semantic.py:32`) | Client-side construction of `dm:<sender>:<recipient>:<session>`. |
| `_RESERVED_PREFIXES` (`operations/validation.py:27`) | `dm:` is reserved; a resource channel must use a normal name. |

## 8. Guarantees and failure matrix

| Scenario | Outcome | Mitigation |
| --- | --- | --- |
| Duplicate request with the same `job_id` while active | One job; the second enqueue returns it (`_active_for_key`, `store.py:166`) | `dedupe_key=f"resource:{job_id}"` |
| Duplicate request after the first job is terminal | A new job is created (dedupe is active-only) | The hub returns the stored terminal result if it retains one, or the caller uses a new `job_id`; document the active-only window |
| Hub crashes after enqueue, before ack/publish | The request is re-delivered (queue lease) | Re-enqueue is a no-op through `dedupe_key`; the hub republishes `running` |
| Worker crashes / lease expires | `recover()` requeues; attempts increment | `max_attempts` → failed; `LeaseLost` prevents a stale finish |
| Stale worker finishes after recovery | `finish` returns `False`; result discarded (`store.py:256`) | Consumer dedupe on `(job_id, attempt, status)` |
| Cancel queued | Immediate `cancelled` | `request_cancel` (`store.py:348`) |
| Cancel running | Cooperative; stops at `checkpoint` | `cancel_requested` + `JobContext.cancelled`; deadline sweeper as a backstop |
| Result DM to an offline session | Stored, not pushed | `_dm_unregistered_warning`; optional user-level fallback; read later |
| Malicious result DM | Only participants can publish (`authz.py:297`); requester still checks sender/job_id | Never trust a result without a matching pending request |
| Oversized `params`/`result` | Rejected at publish | Use `params_ref`/`result_ref`; body summary ≤ 256 KiB |
| Unknown `resource`/`status` | Rejected at publish | Enums are closed; extend via a new schema version |
| Deadline passes | `failed`/`timeout` or `cancelled` | Hub sweeper; cooperative cancel may lag |

## 9. Phased test plan

**P0 — design (this PR).** No code. Review the envelope, the TAG_FIELDS
decision, and the ownership split.

**P1 — contracts and validation (no runtime).**

- `parse_resource_metadata` accepts a valid request and a valid terminal
  result; rejects missing `job_id`, unknown `resource`, wrong `status` for the
  kind, `params` on a result, `result` on a request, both `result` and
  `result_ref`, oversized inline JSON, and malformed `correlation`.
- `validate_publish` rejects `resource.*` without `schema_version=1`, a
  `reply_to` whose second participant is not the sender, and a user-level
  `reply_to`.
- A free-text `chat` message and a non-resource v1 tag message are unaffected.
- `QueryRequest` still exposes exactly the six tag filters; `job_id`,
  `resource`, and `status` are not added.
- `_message_tags` still preserves unknown keys.

**P2 — sync tool path.**

- Two identities: requester publishes a `tool` request, the hub calls
  `call_deferred`, and the result arrives only in the requester's directed
  session; a sibling session cannot read it (`dm_reader_allowed`).
- `call_deferred` receives the exact `params` object; an unknown tool produces
  `status=failed` with a safe error, not a crash.
- A spoofed result from a third identity is rejected by DM authorization and
  by the requester's sender check.

**P3 — job-backed path.**

- Enqueue, `status=running` with `manager_job_id`, terminal `succeeded`.
- Duplicate `job_id` returns one `Job`; the active-only window is asserted.
- Cancel queued → `cancelled`; cancel running → flag → `cancelled` at
  checkpoint; `partial_result` is carried.
- Lease expiry → `recover()` requeues; a stale `finish` is discarded.
- `max_attempts` exhaustion → `failed`.
- A hub restart rebuilds the `job_id` → job map and can cancel.

**P4 — HPC lane and timeout.**

- `resource=hpc` uses the `network` lane; progress is throttled.
- `params.deadline_at` in the past → `failed`/`timeout`; a cooperative handler
  → `cancelled`.
- A lost requester session produces the warning and does not lose the stored
  result.

**P5 — conformance and docs.**

- The A7 two-identity exchange passes with one resource request and one result
  in each direction.
- Update `docs/AGENT_ENTRY.md` only if the stable 14-tool surface or A2 changes
  (it does not in this design); update the design index if one exists.
- Add the operational runbook: what to do when a job is stuck, how to retry,
  and how to read a result from a dead session.

## 10. Open questions

1. **`job_id` lookup.** Add a public `JobStore.get_by_dedupe_key`, allow
   `enqueue(id=...)`, or rebuild the map from `list_jobs` + `payload["job_id"]`?
   The design needs one; the first is the smallest change.
2. **Inline limits.** Is 8 KiB per JSON value right, or should large
   `params`/`result` always use a ref? The 16 KiB metadata cap is the hard
   constraint, not a preference.
3. **Result delivery guarantee.** Is a directed DM enough, or should the result
   also be published to a per-requester queue for at-least-once? The design
   recommends DM + stored history, with an optional queue for critical jobs.
4. **Hub identity discovery.** How does a requester learn the hub's user id for
   `reply_to`? A configured env value or a well-known identity? Do not infer it
   from the channel.
5. **HPC transport/auth.** The HPC backend, scheduler, and credential path were
   not inspected. Marked unverified.
6. **Board ref format.** `board:<project>/<entry>` is provisional pending T3;
   do not stabilize it before T3.
7. **Progress cadence.** Who throttles: `JobContext.progress` (store) or the
   hub (wire)? The design suggests store-side throttle plus a hub-side wire
   throttle.
8. **Multiple hubs.** If two hubs serve one resource channel, `job_id` dedupe is
   per store; cross-store coordination is out of scope.
9. **Retention.** How long is a pending association kept? `JobStore.prune`
   keeps 200 terminal jobs (`store.py:834`); resource requests follow normal
   channel cleanup.
10. **`status=requested` vs `pending`.** Pick one before T7 freezes the
    registry. This design uses `requested` and `cancel` for requests.

## 11. Unverified and not implemented

- The sibling `llm-rosetta` and `toolregistry` APIs were read, not imported or
  run against a Mansio server. No end-to-end envelope probe exists.
- `JobStore.get_by_dedupe_key` does not exist; `_active_for_key` is private.
- `JobStore.enqueue` does not accept a caller-chosen id.
- `toolregistry` hub deployment, transport, authentication, and per-project
  access were not inspected. The deferred-tool path is a source reading.
- The HPC backend and scheduler were not inspected; `resource=hpc` is an
  envelope-level claim only.
- `board:<project>/<entry>` is provisional; T3 owns the final reference format.
- `bus.user_status` fallback for a deleted session was read, not tested with a
  real hub.
- The `reply_to` second-participant rule is verified in `authz.py`; it was not
  exercised with a hub identity end to end.
- No code, tests, or MCP tool changes are included. The 14-tool surface is
  unchanged.

## Sources

Mansio (base `c9e99d8`):

- `packages/mansio-core/src/mansio_core/types.py` — `TAG_SCHEMA_VERSION`,
  `TAG_KINDS`, `TAG_FIELDS`, `metadata_matches`.
- `packages/mansio-core/src/mansio_core/contracts/parsers.py` — sizes,
  `_message_tags`, `parse_publish`, `parse_query`.
- `packages/mansio-core/src/mansio_core/contracts/messages.py` —
  `PublishRequest`, `QueryRequest`.
- `packages/mansio-core/src/mansio_core/contracts/queue.py` — queue requests.
- `packages/mansio/src/mansio/operations/messages.py` — publish/query.
- `packages/mansio/src/mansio/operations/queue.py` — claim/ack/status.
- `packages/mansio/src/mansio/operations/validation.py` — reserved prefixes.
- `packages/mansio/src/mansio/authz.py` — `dm_participants`,
  `dm_target_session`, `dm_reader_allowed`, `publish_denial`.
- `packages/mansio/src/mansio/bus.py` — `publish`, `queue_claim`/`ack`/`status`.
- `packages/mansio-client/src/mansio_client/semantic.py` — directed DM.
- `docs/AGENT_ENTRY.md` — A1 identity, A4 delivery, A7 conformance.

Sibling repositories:

- `llm-rosetta` `18656f4083` —
  `packages/llm-rosetta-gateway/src/llm_rosetta_gateway/jobs/model.py`,
  `store.py`, `worker.py`, `registry.py`, `enqueue.py`.
- `toolregistry` `dc4dc8d` — `src/toolregistry/llm/discovery.py`.

Conventions:

- #coordination `01a24677-8553` — v1 tag fields, `schema_version=1` opt-in,
  `task` reference, validation in Operations.
- T3 `design/BOARD_BRIDGE.md` (PR #466) — board reference and hub facts.
