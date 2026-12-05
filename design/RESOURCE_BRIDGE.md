# Resource Bridge Design

Status: proposal (docs-only; no code). Task T5
(`01a24676-0f36-7000-0867-db5255c52cc6`). Base: `origin/master` `8fe6a9d`.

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
| `kind` | string | metadata | required | required | `resource.request` or `resource.result`; already in `TAG_KINDS` (`types.py:49`). |
| `schema_version` | int | metadata | required | required | Must be `1` (`TAG_SCHEMA_VERSION`, `types.py:39`). |
| `job_id` | string | metadata | required | required | Requester-generated idempotency key, unique per `requester`. 1–128 chars `[A-Za-z0-9._-]`. |
| `requester` | string | metadata | required | required | The requesting user id. On a request/cancel it equals `sender`. A USER caller may only name itself (otherwise `forbidden`); a privileged caller may name any requester on a result. |
| `resource` | enum | metadata | required | required | `tool` \| `board` \| `hpc`. |
| `status` | enum | metadata | required | required | Request: `requested` \| `cancel`. Result: `running` \| `succeeded` \| `failed` \| `cancelled`. |
| `attempt` | int | metadata | forbidden | required for job-backed; omitted for sync (= 0) | `Job.attempts` of the run that produced the row. `manager_job_id` and `attempt` are both present or both absent. Higher attempt wins; equal-attempt terminals use the message-id tie-break (§5.6). |
| `reply_to` | string | metadata | required (`requested`); optional (`cancel`) | optional echo | Directed DM `dm:<hub>:<requester>:<session>`; see §2.3. |
| `params` | JSON object | metadata | exactly one of `params`/`params_ref` when `status=requested`; forbidden when `status=cancel` | forbidden | Inline only when ≤ 8 KiB serialized. |
| `params_ref` | string | metadata | exactly one of `params`/`params_ref` when `status=requested`; forbidden when `status=cancel` | forbidden | Opaque reference the hub resolves; for large params. |
| `result` | JSON object | metadata | forbidden | `succeeded`: exactly one; `failed`/`cancelled`: optional | Inline only when ≤ 8 KiB serialized. |
| `result_ref` | string | metadata | forbidden | `succeeded`: exactly one; `failed`/`cancelled`: optional | Opaque reference; exactly one of `result`/`result_ref` when present. |
| `correlation` | string | metadata | optional | optional | Opaque workflow/batch id; defaults to `job_id`. ≤ 128 chars. |
| `progress_done` | int | metadata | forbidden | `status=running` | Mirrors `Job.progress_done` (`model.py:97`). |
| `progress_total` | int | metadata | forbidden | `status=running` | Mirrors `Job.progress_total`. |
| `progress_unit` | string | metadata | forbidden | `status=running` | Mirrors `Job.progress_unit`. |
| `error` | string | metadata | forbidden | `failed` | Human-readable failure. |
| `manager_job_id` | string | metadata | forbidden | required for job-backed; forbidden for sync | The `Job.id` assigned by the job store (`model.py:86`). Present on `status=running` and every job-backed terminal; absent on sync results. |
| `request_msg_id` | string | metadata | forbidden | required | The `resource.request` message id (UUID-shaped), for client-side linkage. Do not use `parent_id` for this (see below). |
| `project` | string | metadata | optional | optional | Existing v1 tag; non-empty string when present. |
| `task` | string | metadata | optional | optional | Provisional `board:<project>/<entry>` (convention `01a24677-8553`). |
| `assignee` | string | metadata | optional | optional | Existing v1 tag. |

`parent_id` is a message field, not envelope metadata. It may link two
messages in the **same channel** (for example a cancel replying to the original
request). A result is published to the `reply_to` DM, a different channel;
`Bus.publish` rejects a parent from another channel (`bus.py:188-196`), so a
result MUST NOT carry `parent_id`. Use `request_msg_id` in metadata instead.

### 2.1 Why both `job_id` and `correlation`

`job_id` is the end-to-end idempotency key and the value T7 can require on
every `resource.*` message. The requester generates it before publishing, so it
exists even before a worker is assigned. `job_id` is unique only within one
`requester`; the hub passes `dedupe_key=f"resource:{requester}:{job_id}"` to the
job manager (`store.py:92`). The requester namespace prevents two requesters
that choose the same `job_id` from colliding, makes a duplicate submission
return the active job instead of stacking another one, and is the lookup key for
cancel and for a hub restart (§4.2). The 1–128 char `[A-Za-z0-9._-]` grammar
is enforced on both sides — the client builder and the server validator — from
the shared constants in `mansio_core.contracts.resources`.

`correlation` is optional and groups several jobs into one workflow (a batch, a
board entry, a retry chain). When absent, consumers use `job_id`. It is not a
second idempotency key.

`requester` is separate from the message `sender`: on a result the sender is the
hub, so the original requester needs to be named explicitly; on a cancel, the
hub compares the stored `Job.payload["requester"]` to the message sender.

### 2.2 `params` / `result` size rules

The existing wire limits are `MAX_PAYLOAD_BYTES = 256 KiB` and
`MAX_METADATA_BYTES = 16384` (`parsers.py:45`). Metadata is the envelope, so
it must also hold the routing tags; the shared resource constants live in
`mansio_core.contracts.resources`, and
`RESOURCE_JSON_MAX_BYTES = 8192` caps each inline JSON value at half the
metadata budget. `build_request`/`build_result` also reject a serialized
envelope over `MAX_METADATA_BYTES`, using the same
`json.dumps(..., ensure_ascii=False).encode()` measure as the parser, so a
builder cannot produce metadata the server rejects at parse time. Above the
value cap the sender uses `params_ref` / `result_ref` and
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

The result publisher (hub or worker) uses that exact channel; the worker
publishes with the hub's identity, so `sender` stays the hub. The requester
reads the result with
`dm_read(..., directed=True)` from the matching session. `dm_reader_allowed`
lets the first participant read from any session and the second only from the
target session (`authz.py:136`). This prevents a third party from writing a
result into the requester's session channel: only the two participants can
publish (`authz.py:297`).

Validation is kind-specific:

- On a `status=requested` request, the **second** participant is the requester
  and MUST equal the publishing `sender`; the session segment is the requester's
  waiting session. This stops a request from redirecting its result to another
  agent. On a `status=cancel` request the field is optional, but when present it
  follows the same participant rule.
- On a `resource.result`, `reply_to` is an optional echo. The **first**
  participant is the hub and MUST equal the publishing `sender`; the second is
  the `requester`. The channel is the same DM the hub publishes to.
- A result without the echo still routes to the channel stored in
  `Job.payload["reply_to"]`; the echo is for audit and client verification, not
  routing.

### 2.4 Examples

Request (metadata; body is a short Markdown summary):

```json
{
  "kind": "resource.request",
  "schema_version": 1,
  "job_id": "01a24676-0f36-7000-0867-db5255c52cc6",
  "requester": "opencode-mansio-1",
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
  "requester": "opencode-mansio-1",
  "correlation": "batch-2026-12-05",
  "resource": "hpc",
  "status": "succeeded",
  "attempt": 1,
  "manager_job_id": "9f1c2e7a4b5d",
  "reply_to": "dm:resource-hub:opencode-mansio-1:01a2175a-8221-7f82-b4a0-3868e5711761",
  "request_msg_id": "0192a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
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

**Decision: option (b). Do not extend `TAG_FIELDS`.** The resource fields
`job_id`, `requester`, `resource`, `status`, `attempt`, `params`, `result`,
`correlation`, `request_msg_id`, and `reply_to` stay in the free metadata area
and are validated by `mansio.operations`, not by the tag schema.

Cited current state:

- `TAG_FIELDS = ("kind", "project", "task", "assignee", "reviewer",
  "schema_version")` (`types.py:67`).
- `TAG_KINDS` already contains `resource.request` and `resource.result`
  (`types.py:49`).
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
| Envelope translation and notification dispatch | Resource hub (owns no job state; owns a short-lived sync cache and a notification outbox) | This design |
| Notification outbox for terminal delivery | Resource hub (durable, separate from job state) | §5.4 |
| Pending association: who waits for which job | The `resource.request` message plus `requester` / `job_id` / `reply_to` stored in the job payload | §4.1 |

### 4.1 The pending association

Mansio does not get a job table. The durable association is:

- the `resource.request` message (channel storage, with `requester`, `job_id`,
  `reply_to`, `correlation`, `params`);
- the same `requester`, `job_id`, and `reply_to` stored in the job manager's
  `Job.payload`, so the association survives a hub restart;
- `dedupe_key = f"resource:{requester}:{job_id}"` as the idempotency and lookup
  key.

When the hub enqueues, it records:

```python
job = await job_manager.enqueue(
    "resource.hpc",                     # or resource.tool / resource.board
    {
        "requester": meta.requester,
        "job_id": meta.job_id,
        "correlation": meta.correlation or meta.job_id,
        "reply_to": meta.reply_to,
        "request_msg_id": message_id,
        "params": meta.params,
    },
    lane="network",                     # hpc; "sqlite" for local tools
    priority=PRIORITY_DEFAULT,
    dedupe_key=f"resource:{meta.requester}:{meta.job_id}",
    max_attempts=3,
)
```

`JobStore.enqueue` already implements the dedupe lookup and payload versioning
(`store.py:92-164`, `PAYLOAD_VERSION` at `model.py:56`).

### 4.2 Mapping `(requester, job_id)` to `Job.id`

`Job.id` is generated inside `JobStore.enqueue` (`uuid.uuid4().hex`); the
requester cannot choose it. The hub therefore keeps both ids:

- `job_id` is the envelope/idempotency key, scoped by `requester`;
- `manager_job_id` is the store id, published in the first `running` result
  and available through `Job.to_payload()` (`model.py:111`).

The canonical lookup key is `dedupe_key = f"resource:{requester}:{job_id}"`.
`JobStore._active_for_key` already does that SQL privately (`store.py:166`);
the clean fix is a public `get_by_dedupe_key(dedupe_key)` (small, indexed
lookup). Until that exists, the hub can rebuild the map from
`JobStore.list_jobs(status="queued", ...)` and `status="running"` and read
`Job.payload["requester"]` and `Job.payload["job_id"]`. This is an open item
(§10), not a claim that the API exists today.

`JobManager.cancel` takes the store id, not the envelope id: its parameter is
named `job_id` but it is `Job.id` (`worker.py:345-352`). Every cancel or timeout
path must first resolve the envelope key, then call `cancel(job.id)`:

```python
job = await resolve_job(requester, envelope_job_id)  # get_by_dedupe_key
if job is None or job.payload.get("requester") != requester:
    raise OperationError("forbidden", "not the requester of this job")
await job_manager.cancel(job.id)                     # Job.id, not envelope job_id
```

Without that resolve step, a hub that passes the envelope `job_id` to
`JobManager.cancel` silently targets the wrong row.

## 5. Mapping

### 5.1 `resource.request` → a tool or job

The hub (and the worker it hosts) is the only component that speaks both
protocols. On a request:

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
3. Fast path (sync tool): the hub is the sole publisher. It first checks a
   short-lived result cache keyed by `(requester, job_id)`. The cache is also a
   single-flight gate: a concurrent duplicate waits for the in-flight call,
   then replays its terminal, instead of executing the tool twice. A completed
   hit republishes the cached terminal result. A miss runs the tool, stores the
   terminal result with a TTL/deadline (for example 10 minutes), then
   publishes. The cache is best-effort: after a hub restart or TTL expiry a
   queued retry re-executes, so a sync tool MUST be idempotent or the caller
   MUST use a new `job_id` for a deliberate retry. Sync results have no
   `manager_job_id` or `attempt`; an omitted `attempt` means 0.
4. Long path (job): `JobManager.enqueue(...)`; the hub publishes only the
   initial `status=running` acknowledgement with `manager_job_id` and
   `attempt`. The worker owns progress and the terminal for a running job; the
   hub owns the terminal for a row that `recover()` settles (§5.4, §5.5).

Handlers are registered by kind in `JobRegistry`; an unknown kind fails
cleanly through `UnknownJobKind` (`registry.py:20,28`), and
`default_handlers()` is empty today (`registry.py:51`). The resource hub must
register `resource.*` handlers; no Mansio change is needed.

Lane configuration matters: `JobManager` defaults to
`lanes={LANE_SQLITE: 1}` (`worker.py:233`), and `run_once` claims only
`LANE_SQLITE` (`worker.py:353-359`). An HPC job enqueued on `LANE_NETWORK`
therefore sits forever unless the hub constructs
`JobManager(lanes={LANE_SQLITE: 1, LANE_NETWORK: 1})` and calls `start()` so
the network `_lane_loop` runs (`worker.py:372-404`). Tests that use
`run_once` will not execute network jobs.

### 5.2 Progress

`JobContext.progress(done, total=..., unit=...)` writes progress at most once a
second unless the job just finished (`worker.py:153`). For the job lane, the
worker publishes a `resource.result` with `status=running`, the three progress
fields, `attempt` = `ctx.job.attempts`, `requester`, `job_id`, and (when known)
`request_msg_id`. The sync lane has no progress message.

Publish cadence should be no more than once per second or every 5–10%,
whichever is later; the wire is a notification, not a database. The store
remains the authority if a progress message is lost.

### 5.3 Cancel

A cancel is a `resource.request` with `status=cancel`, the same `requester` and
`job_id` (and `correlation`). Two checks run before the store is touched:

1. `requester == sender` on the cancel message. A third party that learned
   `job_id` from the request cannot publish a cancel as the requester.
2. The resolved `Job.payload["requester"] == requester`. The hub rejects a
   cancel from anyone else, even a caller that can publish to the channel.

The hub resolves the envelope key to the store row (§4.2) and calls
`JobManager.cancel(job.id)` (`worker.py:345-352`), which delegates to
`JobStore.request_cancel` (`store.py:348`):

- a queued job becomes `cancelled` immediately; no worker exists, so the hub
  publishes the terminal `status=cancelled` result;
- a running job gets `cancel_requested=1` and its in-process event is set; the
  handler stops at its next `JobContext.checkpoint()` (`worker.py:190`);
- the worker then finishes with `JOB_CANCELLED` and `ctx.partial_result()`
  (`worker.py:209`) and is the sole publisher of the terminal
  `status=cancelled` result.

Cancel is idempotent: a second cancel returns the current status. The hub must
not publish a second terminal for a running job after a live worker owns it.
If that worker dies before finishing, recovery settles the row `cancelled` and
the hub publishes through `on_recover` (§5.4, §5.5).

### 5.4 Result → directed DM

The lane that owns the terminal transition publishes the result to
`Job.payload["reply_to"]` (§5.1, §5.3):

- `kind=resource.result`, `schema_version=1`, `requester`, `job_id`,
  `correlation`, `resource`, `status`;
- `attempt` = the stored run's `Job.attempts` (required for job-backed; absent
  for sync, meaning 0);
- `manager_job_id` = `Job.id` for job-backed results (required; absent for
  sync);
- `result` or `result_ref`: exactly one is required for `succeeded`; a
  failed/cancelled result may carry neither (`JobStore` stores `result=None`)
  or at most one;
- `request_msg_id` = the request message id (required on a result), for
  client-side linkage. Do NOT use `parent_id`: the result is in a different
  channel and `Bus.publish` rejects a cross-channel parent (`bus.py:188-196`);
- `reply_to` as an optional echo, validated per §2.3.

The body is a human summary. The requester verifies:

1. the DM sender is the configured hub identity;
2. `requester` is its own user id and `job_id` / `correlation` match a pending
   local request;
3. `attempt` is not older than the last attempt it saw; higher attempt wins,
   and equal-attempt terminals use the message-id tie-break (§5.6);
4. the `status` transition is legal (`running` → terminal; no terminal →
   `running` within the same attempt).

**Terminal result ownership.** Every terminal result has exactly one publisher:

- the **hub** for the sync-tool lane, a queued cancel, and any job that
  `JobStore.recover` settles (a running cancel whose worker is gone, a lease
  whose attempts are exhausted, or a dead worker);
- the **worker** for a running job that reaches a terminal transition through
  `JobStore.finish`.

The hub's initial `status=running` acknowledgement is not terminal and does not
compete with the worker. The client helper mirrors this rule locally:
`ResourceManager.publish_terminal` keys its guard by `(requester, job_id)` and
stores the highest published `attempt` under a per-instance lock; it publishes
only a strictly higher attempt (an omitted sync attempt is 0) and ignores an
equal or lower attempt. That guard is per-manager-instance, not process-wide or
durable, so callers must still keep one terminal publisher per job; a second
instance, another process, or a restart is outside it.

The worker publishes only after `JobStore.finish(...)`
returns `True`; `False` means the lease moved, so the worker publishes nothing.
`finish` can downgrade `succeeded` to `failed` when hidden rows remain, so
after `True` the worker re-reads `JobStore.get(job.id)` and publishes the
**stored** `status`, `error`, and `result`, not the handler's intended status.
A single `_finish_and_notify(job, status)` wrapper must cover every `finish`
call in `JobManager._run` (unknown kind, cancel, handler exception, success),
not just the success branch. The wrapper calls `finish`; on `True` it re-reads
the row and invokes `on_finish(job, wrote)`. That hook either enqueues to the
same outbox used by recovery or, when `finish` already inserted the intent
transactionally, just wakes the dispatcher. It is not a second publish path.

For recovery, `JobStore.recover` currently settles terminal rows without
calling `finish` and returns only a count. Change it to return
`RecoveryOutcome(requeued: int, settled: list[Job])`, then add
`on_recover(settled)` to `JobManager`; `start()` and `_recovery_loop` invoke it
after every sweep. Give the manager an explicit settle control:
`settle = on_recover is not None`, passed to `recover(settle=...)`. When
`settle=False`, recovery may requeue interrupted rows but must not terminalize
`cancel_requested` or attempts-exhausted rows; a manager that cannot publish
must not settle them. When `settle=True`, the hub is the recovery publisher: it
publishes each settled row from the stored `payload`, final `status`, `result`,
`attempts`, and sets `manager_job_id = job.id` and `attempt = job.attempts`;
copy `error` only when the status is `failed`, because the envelope does not
allow `error` on `cancelled`.

The preferred durability is transactional: `finish`/`recover` insert the
notification intent in the same job-store transaction as the terminal
transition, and a dispatcher publishes from the outbox and marks the row
delivered. A crash after publish but before the mark replays a duplicate that
consumers dedupe; a crash before publish cannot lose the intent. If the outbox
is external to that transaction, the `finish`→outbox window is **at-most-once**
and the hub must state that limitation rather than claim at-least-once. The hub
must not poll-and-publish; that would race recovery.

A result is stored even if the target session is gone. `dm_reader_allowed`
still requires the **matching** session for the second participant
(`authz.py:136-153`), so a new session cannot read a directed result by
default. The stored message is readable only by the original session; a
user-level fallback (§5.6) is a separate, explicitly configured message.
A directed DM is best-effort delivery, not at-least-once work.

### 5.5 Timeout

Two independent clocks:

1. **Lease.** `DEFAULT_LEASE_SECONDS=60` (`model.py:54`). A worker that stops
   heartbeating loses the lease; `JobManager` recovery calls
   `JobStore.recover(...)` (`store.py:543`). `recover` returns a
   `RecoveryOutcome`: an interrupted row with attempts left is requeued; a row
   with `cancel_requested=1` is settled `cancelled`; a row at `max_attempts`
   is settled `failed`. `JobManager` invokes `on_recover(settled)` after
   startup recovery (`worker.py:282`) and after each recovery sweep
   (`worker.py:406-431`), with `settle = on_recover is not None`; the hub
   publishes exactly one terminal for each settled row from its stored payload,
   status, result, and attempts, copying `error` only for `failed`. A worker
   that loses its lease publishes nothing; if it later calls `finish`,
   `finish` returns `False` and recovery owns the result.
2. **Envelope deadline.** Optional `params.deadline_at` (ISO 8601, stored in
   the job payload). A hub sweeper resolves the envelope key to the store row
   (§4.2) and calls `JobManager.cancel(job.id)` when the deadline passes.
   For a queued job, `request_cancel` returns `cancelled` and the hub publishes
   `status=cancelled` (or `failed` with `error="timeout"` if the policy is to
   fail rather than cancel). For a running job with a live worker, the worker
   owns the terminal message; if that worker is dead, recovery settles the row
   and the hub publishes the terminal via `on_recover` (§5.4).
   Cancellation is cooperative; a handler stuck in a blocking call may not
   stop, in which case the lease/recover path eventually fails it. The deadline
   is not a Mansio TTL: messages persist until normal channel cleanup.

Mansio has no message TTL or scheduler; do not pretend the envelope has one.

### 5.6 Lost worker and lost requester

**Lost worker.** A worker that loses its lease raises `LeaseLost` from
`JobContext.heartbeat` / `checkpoint` (`worker.py:168,190`). `JobManager._run`
leaves the row to recovery instead of finishing it (`worker.py:441-500`), so
that worker publishes nothing. Recovery either requeues the row or settles it
as `cancelled`/`failed`; when settled, the hub's `on_recover` publishes the
terminal (§5.4). A stale worker's later `JobStore.finish` returns `False`
because the `lease_owner` or status no longer matches (`store.py:256-316`), so
its result is discarded and it still publishes nothing.

Consumers must still dedupe result messages: Mansio's `Bus.publish` has no
idempotency key (`bus.py:127`), and a retry or outbox replay can publish a
second terminal. Dedupe on `(requester, job_id)` with an omitted `attempt`
read as `0`:

1. a higher `attempt` wins;
2. within one attempt, terminal beats `running`;
3. between two terminals at the same attempt, the higher message id (UUIDv7)
   wins as a defensive tie-break; a correct publisher re-reads the stored final
   status, so a `finish` downgrade to `failed` is the status emitted;
4. an exact duplicate message id is ignored.

**Lost requester.** `_dm_unregistered_warning` already warns when a DM targets
an unregistered agent or session (`operations/messages.py:73`). The directed
result is still stored, but only the original matching session can read it
(`authz.py:136-153`); a new session cannot. If the hub is configured with a
user-level fallback, it may additionally publish a **separate** message to
`dm:<hub>:<requester>` so a new session can read it. That fallback carries the
**full result envelope** — `kind`, `schema_version`, `requester`, `job_id`,
`resource`, `status`, `attempt`, `manager_job_id`, `request_msg_id`,
`correlation`, and the same result/error as applicable — but **omits the
`reply_to` echo**: it is a user-level channel, not the directed DM, so the echo
does not apply. The fallback is optional, explicitly configured, and never
silently widens the directed result. Consumer dedupe by `(requester, job_id)`
and attempt still applies across both messages.

## 6. Validation in Operations

Validation belongs in `mansio.operations`, called from the publish use case;
the adapter only maps `OperationError` (`operations/__init__.py`). This follows
the #coordination convention: Operations calls the contracts parser; adapters
do not validate.

### 6.1 Modules and composition

- `mansio_core.contracts.resources` (new): `ResourceMeta` DTO,
  `parse_resource_metadata(kind, metadata)`, enums, size constants. Pure, no
  Bus, no adapter imports.
- `mansio.operations.resources` (new): `validate_publish(principal, dto)` and
  the `OperationError` mapping. It runs only for `resource.request` /
  `resource.result`, after `validate_control_metadata` has run.
- The existing control layer runs first: `operations.messages.publish` calls
  `validate_control_metadata` (`operations/messages.py:108`), which uses
  `KIND_REQUIRED_FIELDS` (`operations/validation.py:39`) and accepts legacy
  known kinds without `schema_version`. Extend that table with the
  unconditional resource fields rather than duplicating them:
  `resource.request` adds `requester` and `resource`; `resource.result` adds
  `requester`, `resource`, and `request_msg_id`.
- The resource validator owns the conditional fields (`status` enums,
  `reply_to`, attempt pairing, result/result_ref) and is the deliberate
  exception that rejects `resource.*` without `schema_version`, overriding the
  control layer's legacy acceptance. Other kinds keep the control layer's
  behavior; the resource validator does not re-validate them.

### 6.2 Rules

| Rule | Failure |
| --- | --- |
| `kind` is `resource.request` or `resource.result` | `bad_request` (the tag parser rejects unknown kinds when `schema_version` is present, `parsers.py:134-141`) |
| `schema_version == 1` for every `resource.*` message | `bad_request`; this resource validator deliberately overrides `validate_control_metadata`'s legacy acceptance, so a `resource.*` message without `schema_version` is rejected rather than treated as legacy free metadata |
| `job_id` present, string, 1–128 chars `[A-Za-z0-9._-]` (the whole string must match, so a trailing newline is rejected); uniqueness is per `requester`; both the client builder and the server validator enforce the grammar | `bad_request` |
| `requester` present, a valid user id; a USER caller must name itself (`forbidden` otherwise); on a request and on a cancel it equals `sender` | `bad_request` / `forbidden` |
| `resource` in `{tool, board, hpc}` | `bad_request` |
| `status` in the enum for the kind | `bad_request` |
| `attempt` if present: integer ≥ 0; forbidden on a request; `attempt` and `manager_job_id` are both present or both absent; an omitted result `attempt` means 0 (sync) | `bad_request` |
| `status=running` and every `resource=hpc` result require both `manager_job_id` and `attempt` | `bad_request` |
| `reply_to` on a `status=requested` request: required, a directed DM, second participant equals the publishing `sender`, fourth segment a valid session; on a `status=cancel` request: optional but validated the same when present | `bad_request` |
| `reply_to` echo on a result: if present, a directed DM, first participant equals the publishing `sender` (the hub), second participant equals `requester`, fourth segment a valid session | `bad_request` |
| `request_msg_id` required on a result (UUID-shaped), forbidden on a request | `bad_request` |
| `parent_id` only within the same channel; a result must not carry it | `bad_request` (and `Bus.publish` rejects a cross-channel parent, `bus.py:188-196`) |
| `params` XOR `params_ref` on a request; neither on a result | `bad_request` |
| `result` XOR `result_ref`: `succeeded` requires exactly one; `failed`/`cancelled` may omit both or carry at most one; a request forbids both | `bad_request` |
| `params` / `result` are JSON objects (not strings/arrays) | `bad_request` |
| serialized `params` or `result` ≤ 8192 bytes; total metadata ≤ 16384 bytes (the client builders pre-check this with the parser's serialized measure) | `bad_request` |
| `progress_*` only on `status=running`; `error` only on `status=failed` | `bad_request` |
| `correlation` if present: 1–128 chars | `bad_request` |
| `task` if present: `board:<project>/<entry>` (provisional) | `bad_request` |
| `assignee` / `reviewer` if present: non-empty string (existing tag rule) | `bad_request` |
| unknown keys | preserved, not rejected (`_message_tags`); a future key is forward-compatible |
| unknown `kind` with `schema_version=1` | tag parser rejects it (`parsers.py:134-141`) |
| `resource.*` published by a caller without channel publish access | `forbidden` from `authz.publish_denial` (`authz.py:297`) |
| `status=cancel` whose `requester` is not the original job requester | `forbidden` (hub-side, after resolving `Job.payload["requester"]`) |

**Composition order.** `publish` runs `validate_control_metadata` first; that
layer enforces `KIND_REQUIRED_FIELDS` and accepts legacy known kinds without
`schema_version`. The resource validator runs immediately after it, only for
`resource.*`, and is the deliberate exception that rejects the legacy form.
It does not duplicate `job_id`/`status`; those stay in
`KIND_REQUIRED_FIELDS`, and the unconditional `requester`/`resource`/
`request_msg_id` entries described in §6.1 are checked by that layer.

Operations can enforce envelope self-consistency; it cannot enforce job
ownership because it has no job store. The hub must additionally check
`Job.payload["requester"] == requester` on cancel. A third party that reads the
request learns `job_id`, but cannot become the requester: `requester == sender`
on a cancel is enforced at publish, and the hub checks the stored owner. A
`job_id` collision across requesters is not an error; the dedupe key is
requester-scoped.

Unknown `status`/`resource` values are **rejected**, not warned: they select
behavior on the hub and a typo must not silently become a no-op. Unknown
resource-prefixed keys are **preserved** so a newer hub can add fields without
a version bump; they do not affect filtering (§3).

T7 owns the general kind registry. T5 owns the `resource.*` row of that
registry; T7 must use these field names and must not add them to `TAG_FIELDS`.

### 6.3 Pseudocode

```python
def validate_publish(principal, dto) -> None:
    # Called after validate_control_metadata(); resource.* deliberately
    # overrides that layer's legacy-schema acceptance.
    kind = (dto.metadata or {}).get("kind")
    if kind not in ("resource.request", "resource.result"):
        return
    if (dto.metadata or {}).get("schema_version") != 1:
        raise OperationError("bad_request", "resource.* requires schema_version=1")
    meta = parse_resource_metadata(kind, dto.metadata)  # ContractError

    if (meta.attempt is None) != (meta.manager_job_id is None):
        raise OperationError(
            "bad_request", "attempt and manager_job_id must travel together"
        )
    if kind == "resource.result" and meta.status == "running" and meta.attempt is None:
        raise OperationError("bad_request", "a running result requires attempt")
    if kind == "resource.result" and meta.resource == "hpc" and meta.attempt is None:
        raise OperationError("bad_request", "an hpc result requires attempt")

    if not principal.is_privileged and meta.requester != principal.user_id:
        raise OperationError(
            "forbidden", "requester must be the authenticated user"
        )
    if kind == "resource.request" and meta.requester != dto.sender:
        raise OperationError("bad_request", "requester must equal sender")
    if kind == "resource.result" and dto.parent_id is not None:
        raise OperationError("bad_request", "a result must not set parent_id")
    if kind == "resource.result" and meta.request_msg_id is None:
        raise OperationError("bad_request", "a result requires request_msg_id")
    if kind == "resource.request" and meta.request_msg_id is not None:
        raise OperationError("bad_request", "request_msg_id is result-only")

    has_result = meta.result is not None
    has_ref = meta.result_ref is not None
    if kind == "resource.result" and has_result and has_ref:
        raise OperationError("bad_request", "result and result_ref are exclusive")
    if (
        kind == "resource.result"
        and meta.status == "succeeded"
        and not (has_result or has_ref)
    ):
        raise OperationError("bad_request", "a succeeded result needs result/result_ref")
    if kind == "resource.request" and (has_result or has_ref):
        raise OperationError("bad_request", "a request cannot carry result/result_ref")

    if (
        kind == "resource.request"
        and meta.status == "requested"
        and meta.reply_to is None
    ):
        raise OperationError("bad_request", "a request requires reply_to")

    if meta.reply_to is not None:
        parts = dm_participants(meta.reply_to)
        if parts is None or dm_target_session(meta.reply_to) is None:
            raise OperationError("bad_request", "reply_to must be a directed DM")
        if kind == "resource.request":
            if parts[1] != dto.sender:
                raise OperationError("bad_request", "reply_to must target the sender")
        else:  # optional result echo
            if parts[0] != dto.sender or parts[1] != meta.requester:
                raise OperationError(
                    "bad_request", "reply_to echo must be the hub-to-requester DM"
                )
```

`parse_resource_metadata` raises `ContractError`; `operations.resources` maps it
to `OperationError("bad_request", ...)`. No HTTP status appears in Operations
(`operations/__init__.py`).

### 6.4 Delivery channel and queue semantics

- Requests are published to a normal resource channel (a project channel or a
  dedicated `resources` channel). Use `queue=True` and the queue tools for
  at-least-once handling: `QueueClaimRequest` (`contracts/queue.py:13`),
  `operations.queue.claim/ack/status` (`operations/queue.py:27,61,76`), and
  `Bus.queue_claim` (`bus.py:435`). A claim is a lease, not a lock; an
  unacknowledged request is re-claimable.
- **ACL limitation.** A plain channel's publish ACL is enforced only by a
  `ChannelStore` backend. `authz._check_access` asks the backend and returns
  `True` when the backend has no channel metadata (`authz.py:282-293`), so
  NATS and Maildir treat a plain resource channel as public and any
  authenticated token can publish or claim. Use SQLite or Memory for a
  resource channel, or state explicitly that the channel is open.
- Results go to the directed DM, not the queue. A result is stored, but its
  push delivery is best-effort. A requester that needs at-least-once results
  must use its own cursor/queue, not assume a DM wakes it.
- The hub must ack a claimed request only after `JobStore.enqueue` commits; a
  crash between enqueue and ack re-delivers the request. The
  `resource:<requester>:<job_id>` key makes the second enqueue a no-op **while
  the first job is active**; after a terminal state, a re-delivery creates a
  new job. The hub must check for a terminal job or use a new `job_id` for a
  deliberate retry.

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
| `JobStore.finish` (`store.py:256`) | Terminal transition with lease-owner check; returns `False` for a stale worker and may downgrade `succeeded` to `failed`; preferred: insert the notification intent in the same transaction. |
| `JobStore.request_cancel` / `retry` (`store.py:348,379`) | Cancel (by `Job.id`) and retry. |
| `JobStore.recover` (`store.py:543`) | Interrupted-job sweep; change it to return `RecoveryOutcome(requeued, settled)` and accept `settle`; `settle=False` must not terminalize. |
| `JobStore.get` / `list_jobs` / `active_count` / `prune` (`store.py:635,658,697,834`) | Status queries and retention; the hub's source of truth. |
| `JobContext.progress/heartbeat/checkpoint` (`worker.py:153,168,190`) | Handler-side progress, lease, and cancellation gates. |
| `JobManager.enqueue/cancel/run_once` (`worker.py:317,345,353`) | Hub entry points; `cancel` takes `Job.id`, not the envelope `job_id`; `LeaseLost` handling is already correct. |
| `JobRegistry` / `Handler` / `UnknownJobKind` (`registry.py:17,20,28,51`) | Register `resource.*` handlers; unknown kinds fail cleanly. |
| `JobManager` lanes (`worker.py:233,372-404`) | Defaults to `LANE_SQLITE`; an HPC hub must add `LANE_NETWORK` and run the lane loop. |
| `JobManager.start` / `_recovery_loop` (`worker.py:282,406-431`) | Call `on_recover(settled)` after startup recovery and each sweep; pass `settle=on_recover is not None`. |
| `JobManager._run` (`worker.py:441-498`) | Calls `finish` on four paths; add one `_finish_and_notify` wrapper and `on_finish(job, wrote)` that enqueues to the shared outbox (or wakes its dispatcher when `finish` already did), then re-read the stored final status. |
| `enqueue.py` helpers and `dedupe_key` conventions (`enqueue.py:1-40`) | Precedent for a per-operation key; follow `resource:{requester}:{job_id}`. |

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
| `TAG_SCHEMA_VERSION` / `TAG_KINDS` / `TAG_FIELDS` (`types.py:39,49,67`) | The v1 block; `resource.*` kinds already exist, fields do not. |
| `_message_tags` (`parsers.py:111`) | Opt-in validation, unknown-key preservation; do not duplicate it. |
| `parse_publish` (`parsers.py:165`) | Enforces payload/metadata sizes before Operations. |
| `QueryRequest` / `parse_query` (`messages.py:37`, `parsers.py:265`) | The only equality filter surface; unchanged (§3). |
| `operations.messages.publish` (`operations/messages.py:105`) | The single place to call the resource validator. |
| `validate_control_metadata` / `KIND_REQUIRED_FIELDS` (`operations/validation.py:59,39`) | Runs first; extend the resource rows; its legacy acceptance is deliberately overridden for `resource.*`. |
| `Bus.publish` (`bus.py:127`) | No idempotency; the envelope must carry `job_id`, and consumers dedupe. |
| `operations.queue.claim/ack/status` (`operations/queue.py:27,61,76`) | At-least-once request handling. |
| `dm_participants` / `dm_target_session` / `dm_reader_allowed` (`authz.py:52,76,136`) | `reply_to` validation and directed delivery. |
| `_directed_dm_channel` (`semantic.py:32`) | Client-side construction of `dm:<sender>:<recipient>:<session>`. |
| `_RESERVED_PREFIXES` (`operations/validation.py:30`) | `dm:` is reserved; a resource channel must use a normal name. |

## 8. Guarantees and failure matrix

| Scenario | Outcome | Mitigation |
| --- | --- | --- |
| Duplicate request with the same `(requester, job_id)` while active | One job; the second enqueue returns it (`_active_for_key`, `store.py:166`) | `dedupe_key=f"resource:{requester}:{job_id}"` |
| Duplicate sync request while its cache entry is live | Cached terminal is republished; the tool is not called again | Hub cache keyed `(requester, job_id)` with a TTL; after TTL/restart a sync tool must be idempotent or the caller uses a new `job_id` |
| Concurrent duplicate sync request while the first call is in flight | The second waits on single-flight and replays the first terminal; the tool runs once | Single-flight keyed `(requester, job_id)`, not just a completed-result cache |
| Duplicate request after the first job is terminal | A new job is created (dedupe is active-only) | The hub checks for a terminal job or the caller uses a new `job_id`; document the active-only window |
| Same `job_id` from two different requesters | Two independent jobs | The requester namespace in the dedupe key |
| Non-requester cancel | Rejected | `requester == sender` at publish; hub checks `Job.payload["requester"]` |
| Hub crashes after enqueue, before ack/publish | The request is re-delivered (queue lease) | Re-enqueue is a no-op while the first job is active; after terminal, use a new `job_id` |
| Worker crashes / lease expires with attempts left | `recover()` requeues; attempts increment | `LeaseLost` prevents a stale finish; worker publishes nothing |
| Recovery settles a running job (cancel requested or attempts exhausted) | Terminal row is written without `finish`; hub `on_recover` publishes `cancelled`/`failed` | `RecoveryOutcome.settled` + `on_recover` + notification-outbox replay |
| Stale worker finishes after recovery | `finish` returns `False`; result discarded and not published (`store.py:256`) | Consumer dedupe on `(requester, job_id)`; missing attempt = 0 |
| `finish` would report `succeeded` but hidden rows remain | Stored status is downgraded to `failed` | Publisher re-reads `JobStore.get(job.id)` and emits the stored status |
| Failed/cancelled row has `result=None` | Envelope is valid with neither `result` nor `result_ref` | Exactly one is required only for `succeeded` |
| Crash after terminal transition, before publish | Transactional outbox retains the intent and replays it; external outbox is at-most-once in that window | Persist intent in the `finish`/`recover` transaction; mark delivered after publish |
| Terminal publisher after losing the lease | Publishes nothing | Worker publishes only after `finish` returns `True`; hub publishes sync, queued cancel, and recovery-settled terminals |
| Two terminals at the same attempt | Higher message id wins; the stored final status is authoritative | Defensive message-id tie-break; publishers re-read status after a `finish` downgrade |
| Cancel queued | Immediate `cancelled`; hub publishes the terminal | `request_cancel` (`store.py:348`) |
| Cancel running | Cooperative; live worker publishes at `checkpoint`; dead worker is settled by recovery and hub publishes | `cancel_requested` + `JobContext.cancelled`; `on_recover` after lease expiry |
| Result DM to an offline session | Stored, not pushed; only the original matching session can read it | `_dm_unregistered_warning`; optional separate user-level fallback that omits the `reply_to` echo |
| Malicious result DM | Only participants can publish (`authz.py:297`); requester checks sender/requester/job_id/attempt | Never trust a result without a matching pending request |
| Oversized `params`/`result` | Rejected at publish | Use `params_ref`/`result_ref`; body summary ≤ 256 KiB |
| Unknown `resource`/`status` | Rejected at publish | Enums are closed; extend via a new schema version |
| Plain resource channel on NATS/Maildir | Publish/claim ACL is not enforced (`authz.py:282-293`) | Use SQLite/Memory or document the open channel |
| Deadline passes | Queued: hub publishes `failed`/`timeout`; running with live worker: worker publishes terminal; running with dead worker: recovery settles and hub publishes | Hub sweeper plus `on_recover`; cooperative cancel may lag |

## 9. Phased test plan

**P0 — design (this PR).** No code. Review the envelope, the TAG_FIELDS
decision, and the ownership split.

**P1 — contracts and validation (no runtime).**

- `parse_resource_metadata` accepts a valid request and a valid terminal
  result; rejects missing `job_id`/`requester`, unknown `resource`, wrong
  `status` for the kind, `attempt` on a request or negative, `manager_job_id`
  without `attempt` (or the reverse), `params` on a result, `result` on a
  request, both `result` and `result_ref`, a `succeeded` result with neither,
  oversized inline JSON, and malformed `correlation`. It accepts `failed` and
  `cancelled` results with neither `result` nor `result_ref`.
- `validate_control_metadata` still accepts legacy non-resource control kinds;
  the resource validator is the deliberate exception that rejects legacy
  `resource.*`, and the extended `KIND_REQUIRED_FIELDS` supplies unconditional
  fields without duplication.
- `validate_publish` rejects `resource.*` without `schema_version=1`;
  `requester != sender` on a request/cancel; `request_msg_id` on a request;
  `parent_id` on a result; a request `reply_to` whose second participant is not
  the sender; a result `reply_to` echo whose first participant is not the hub
  or whose second is not `requester`; and a user-level `reply_to`.
- A free-text `chat` message and a non-resource v1 tag message are unaffected.
- `QueryRequest` still exposes exactly the six tag filters; `job_id`,
  `requester`, `resource`, `status`, and `attempt` are not added.
- `_message_tags` still preserves unknown keys.

**P2 — sync tool path.**

- Two identities: requester publishes a `tool` request, the hub calls
  `call_deferred`, and the result arrives only in the requester's directed
  session; a sibling session cannot read it (`dm_reader_allowed`).
- The result carries `request_msg_id` and no `parent_id`, and omits
  `manager_job_id`/`attempt` because it is sync; linking the result to its
  request works across the resource-channel/DM boundary.
- A result `reply_to` echo validates as hub-first, requester-second; a swapped
  echo is rejected.
- `call_deferred` receives the exact `params` object; an unknown tool produces
  `status=failed` with a safe error, not a crash.
- A retried sync request with the same `(requester, job_id)` while its cache
  entry is live replays the terminal result and does not call the tool twice;
  after cache expiry or a new `job_id`, re-execution is explicit.
- Two concurrent sync requests with the same key are single-flighted: one tool
  invocation, both requesters see the same terminal.
- A spoofed result from a third identity is rejected by DM authorization and
  by the requester's sender check.

**P3 — job-backed path.**

- Enqueue, `status=running` with `manager_job_id`, terminal `succeeded`; the
  worker is the terminal publisher and `finish` returning `True` is the
  trigger.
- Duplicate `(requester, job_id)` returns one `Job`; the active-only window is
  asserted.
- The same `job_id` from two requesters creates two jobs.
- A non-requester cancel is rejected at publish (`requester == sender`) and at
  the hub (`Job.payload["requester"]`).
- Cancel queued → `cancelled`, hub publishes; cancel running → flag →
  `cancelled` at checkpoint, worker publishes; `partial_result` is carried.
- Lease expiry with attempts left → `recover()` requeues; a stale `finish` is
  discarded and the worker publishes nothing.
- Worker killed and attempts exhausted → recovery settles `failed`;
  `on_recover(settled)` publishes one `failed` result to the requester.
- Running cancel with a dead worker → recovery settles `cancelled`;
  `on_recover(settled)` publishes one `cancelled` result.
- `settle=False` leaves cancel-requested/exhausted rows terminal-eligible but
  unsettled; `settle=True` with `on_recover` publishes them.
- A recovery-settled `failed`/`cancelled` row with `result=None` publishes a
  valid envelope with neither `result` nor `result_ref`.
- `finish` downgrade: a handler returns success while hidden rows remain; the
  stored status is `failed` and the published result says `failed`.
- `attempt` dedupe: a terminal at attempt 2 is not overridden by a late
  attempt 1; a higher attempt wins. Two terminals at the same attempt use the
  higher message id, and missing attempt is 0.
- A hub restart rebuilds the `(requester, job_id)` → job map and can cancel by
  `Job.id`.

**P4 — HPC lane and timeout.**

- `resource=hpc` uses the `network` lane. `JobManager` is constructed with
  `LANE_NETWORK` and `start()` runs the lane loop; `run_once` alone does not.
- Progress is throttled; `attempt` is present.
- `params.deadline_at` in the past → `failed`/`timeout` for a queued job; a
  cooperative running handler → `cancelled` from the worker.
- A lost requester session produces the warning; the directed result stays
  readable only by the original session, and a separate user-level fallback is
  a different message that omits the `reply_to` echo.
- A plain resource channel on NATS/Maildir is open to any authenticated
  publisher; on SQLite/Memory the ACL is enforced.

**P5 — conformance and docs.**

- The A7 two-identity exchange passes with one resource request and one result
  in each direction.
- Update `docs/AGENT_ENTRY.md` only if the stable 14-tool surface or A2 changes
  (it does not in this design); update the design index if one exists.
- Add the operational runbook: what to do when a job is stuck, how to retry,
  and how to read a result from a dead session.

## 10. Open questions

1. **`(requester, job_id)` lookup.** Add a public
   `JobStore.get_by_dedupe_key(f"resource:{requester}:{job_id}")`, allow
   `enqueue(id=...)`, or rebuild the map from `list_jobs` + `payload`? The
   design needs one; the first is the smallest change.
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
11. **Terminal publication hooks.** `JobManager._run` calls `finish` but
    exposes no post-finish result, and `recover` settles terminal rows without
    `finish`. Add `on_finish(job, wrote)` around every `finish` path plus
    `on_recover(settled)` for recovery, with an explicit
    `settle = on_recover is not None` control. After `finish`, re-read the
    stored row because `finish` can downgrade `succeeded` to `failed`. Both
    hooks use the same notification outbox.
12. **ACL backend.** Require a `ChannelStore` backend for resource channels, or
    document that NATS/Maildir resource channels are open to any authenticated
    token.
13. **Sync result cache and single-flight.** How long should the hub replay a
    terminal sync result before it treats the same `(requester, job_id)` as a
    new call? The design suggests 10 minutes. The same key also needs an
    in-flight single-flight gate; the tool's own idempotency is the backstop.
14. **Notification durability.** Prefer inserting the notification intent in
    the `finish`/`recover` transaction and marking it delivered after publish.
    An external outbox leaves the `finish`→outbox window at-most-once and must
    be stated as such.

## 11. Unverified and not implemented

- The sibling `llm-rosetta` and `toolregistry` APIs were read, not imported or
  run against a Mansio server. No end-to-end envelope probe exists.
- `JobStore.get_by_dedupe_key` does not exist; `_active_for_key` is private and
  takes the dedupe key only. The requester-scoped key
  `resource:<requester>:<job_id>` is a design proposal.
- `JobStore.enqueue` does not accept a caller-chosen id, and `JobStore` does
  not enforce `Job.payload["requester"]`; the hub must.
- `JobStore.recover` returns an `int` today, does not return settled `Job`
  rows, and has no `settle` flag; `RecoveryOutcome` and `settle` are proposals.
- `JobManager._run` does not expose an `on_finish(job, wrote)` hook, and
  `start()`/`_recovery_loop` do not expose `on_recover(settled)` or
  `settle=on_recover is not None`. The `_finish_and_notify` wrapper, the shared
  notification outbox, and the final-status re-read are proposed, not
  implemented.
- The sync result cache, single-flight gate, and TTL are proposed; no hub cache
  exists today.
- `attempt` is `Job.attempts`; requiring it for job-backed results, reading a
  missing attempt as 0, the equal-attempt message-id tie-break, and
  higher-attempt-wins are consumer/hub code, not implemented.
- `JobStore.finish`/`recover` do not persist notification intent; a
  transactional or external outbox is proposed. Until then, the
  finish→outbox window is at-most-once.
- `toolregistry` hub deployment, transport, authentication, and per-project
  access were not inspected. The deferred-tool path is a source reading.
- The HPC backend and scheduler were not inspected; `resource=hpc` is an
  envelope-level claim only.
- `board:<project>/<entry>` is provisional; T3 owns the final reference format.
- `bus.user_status` fallback for a deleted session was read, not tested with a
  real hub.
- The `reply_to` participant rules are verified in `authz.py`; they were not
  exercised with a hub identity end to end.
- The NATS/Maildir plain-channel ACL limitation is read from
  `authz._check_access` (`authz.py:282-293`), not tested against those backends.
- `dm_reader_allowed`'s matching-session rule is read (`authz.py:136-153`), not
  tested with a lost-and-new session.
- No code, tests, or MCP tool changes are included. The 14-tool surface is
  unchanged.

## Sources

Mansio (base `8fe6a9d`):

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
