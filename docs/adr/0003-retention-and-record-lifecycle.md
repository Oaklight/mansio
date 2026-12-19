# ADR-0003: Retention and lifecycle for typed records and coordination stores

- Status: Proposed (design only; no code in this change)
- Date: 2026-12-19
- Scope: v1 retention, record identity, provenance, and lifecycle boundaries
- Supersedes: none
- Related: `MIGRATION.md` gates 2 and 4; v0 per-stream `RetentionPolicy`
  (`max_messages`, `max_bytes`, `compaction`, `ttl_seconds`)

## Context

Mansio v1 is database-first. The durable database is the source of truth for
messages, task state, leases, cursors, revisions, and ACKs. It must work local
first (SQLite), avoid a mandatory central write queue or always-on orchestration
server, and keep artifact references independent of transport and storage.
Mansio is a general multi-tenant coordination substrate. It does not run models,
route model calls, or own a global LLM manager.

The input `agents_1e5_deck_1.pdf` is a lecture thought experiment about
`10^5` agents sharing a scarce frontier model for a few hours. It is not a
Mansio requirement specification. Its transferable constraints are:

1. agents exchange typed records, not free-text chatter;
2. work is split across task, verified-result, claim, and escalation stores;
3. records are content-addressed, carry provenance, and are read with bounds;
4. verification is an explicit oracle verdict, not agreement or self-report;
5. frontier-model calls are sparse and selected by signals, not every step;
6. coordination takes one of five shapes (bag-of-tasks, verifier-gated,
   hierarchical tree, islands with migration, blackboard);
7. scarce external capacity (oracle slots, consumer width, model budget) needs
   admission, token buckets, and budget accounting.

This ADR fixes only the retention and lifecycle design needed to host those
records without corrupting coordination state. It deliberately does not define
the full v1 wire protocol, a scheduler, or an LLM manager.

## Decision

Retention is a property of a stream record, declared per stream and optionally
refined per run/campaign. It is enforced as a soft bound over an append-only
record history: eligible records are retired, never rewritten. Identity,
provenance, and verification state are separate immutable fields, not filter
attributes. Every read is bounded. Content-addressed bodies are collected only
after no live record references them. The four deck stores are record roles
over the existing `log` / `queue` / `record` stream primitives, not new
transport types. Rate limits and budgets are durable state tables enforced at
admission; Mansio never calls a model or schedules an oracle on behalf of an
agent.

### 1. Distinguishing lecture assumptions from universal requirements

| Deck statement | Classification | Mansio design consequence |
| --- | --- | --- |
| `10^5` agents, 3 h run, ~30B local model, shared frontier model | Lecture scenario, not a default | No table may require scanning by global agent set or hold per-run state in memory. Scale is a deployment parameter. A local SQLite database is expected to serve one coordination island; cross-island scale is a backend property, not a built-in swarm service. |
| Four stores: task, verified result, claim, escalation | Transferable shape | Supported as typed record roles and standard stream sets. Mansio does not force one physical table per role; an adapter may store them in one SQLite file. |
| Verification grades (a) deductive, (b) numerical, (c) proxy | Domain/application vocabulary; the three-grade scale is a profile, not a universal enum | The record envelope carries a structured verification object with a profile-defined grade/value, verifier identity, and artifact digests. Mansio validates shape and immutability, not the truth of the verdict. A `proxy` grade can never be promoted in place to a trusted grade. |
| Frontier is compiler and judge, never a worker; sparse calls | Application architecture, not a Mansio service | Mansio stores compile requests, adjudication requests, and results. It does not call, route, or pool frontier models. Optional token buckets limit accepted requests per subject/run. |
| Escalation triggered by tool signals, not confidence; advisory and non-blocking | Transferable protocol rule | Escalation records carry a structured `trigger` and provenance, and are queued without blocking the producer. The exact trigger vocabulary belongs to the application profile; free-text confidence alone is not a valid structured trigger in the default profile. |
| Token bucket per agent and per subtree | Transferable mechanism | Durable rate-limit state keyed by subject scope; optional hierarchical scopes. Bucket state is mutable state, not an append-only stream. |
| OAY, V/G thresholds, successive halving, specific pattern-to-problem fit | Lecture metrics and methodology | Useful caller-level policy; not stored or enforced as universal Mansio fields. The substrate exposes the counts needed to compute them (agent-time is caller-supplied; verified result counts, oracle calls, duplication). |
| Consumer width (wet lab, beamline, human review) | Universal constraint expressed with lecture examples | Subscriptions, queues, and escalation-feeding streams expose explicit capacity/visibility bounds. Admission rejects or defers overflow; it never drops silently. |
| Content addressing, provenance, bounded reads | Universal requirement | First-class fields and read APIs. |

The lecture's "one shared frontier pool" is explicitly **out of scope**.
Implementing a global LLM manager, provider gateway, model scheduler, or shared
oracle runner would put model ownership and cross-tenant runtime control inside
Mansio. Those remain caller or deployment concerns.

### 2. Record envelope and invariants

Every stored record carries an immutable envelope. Fields below are normative
for v1 records; wire encoding is a separate contract.

| Field | Requirement | Notes |
| --- | --- | --- |
| `record_id` | Immutable, unique within a stream; idempotency key on write | Deterministic or caller-supplied; replay with the same id and same digest is idempotent; same id with different digest is a conflict. |
| `ns` / `stream` | Canonical address, immutable | Satisfies the v1 namespace rule: one namespace per stream, no move. |
| `record_type` | Typed name, e.g. `task`, `verified_result`, `claim`, `escalation` | Role names are profile-defined; the envelope is common. |
| `content_digest` | Hash of the record content, e.g. `sha256:...` | **Structured records** use the canonical serialization digest. **Artifacts** referenced by a record use the stored-byte digest from the artifact contract (see `design/ARTIFACT_CONTRACT.md`); the record carries the artifact digest, size, and media type. Digest is of content, not envelope; the pointer is immutable. |
| `provenance` | Producer identity, producer version/tool, parent/input digests, run/campaign, timestamp source | Required, bounded. Includes the tool or runtime that produced the record and the inputs it consumed. |
| `verification` | Status and verifier: `unverified`, `verified`, `rejected`, `disputed`; grade from profile; verifier and method digests | Set by a verifier record, not editable by the producer or a consumer. |
| `refs` | Digests and record ids this record depends on or supersedes | Includes `supersedes` for corrections; superseded records stay readable until retention retires them. |
| `budget` / `usage` (optional) | Caller-declared budget tag and measured usage counters | Accounting metadata; enforcement is a separate admission decision. |

Invariants:

- **I1 — Immutability.** A record's envelope never changes after commit.
  Corrections, re-verification, or re-ranking append a new record with a
  `supersedes` or `verifies` reference. This applies to verified results too.
- **I2 — Single writer for verification.** Only a record referencing a
  verifier identity and method may set `verified`; producers write
  `unverified`. A proxy-grade verdict cannot be mutated into a deductive or
  numerical verdict.
- **I3 — Provenance is mandatory.** No record is accepted without producer and
  content digest. Missing or oversized provenance is a validation error.
- **I4 — Agreement is not verification.** Duplicate identical digests are one
  content fact, not independent corroboration. The store records the set of
  producers that submitted a digest; it does not count copies as votes.
- **I5 — Bounded reads.** Every list/replay/poll takes an explicit bound and
  returns a continuation cursor and a `truncated` (or equivalent) flag.
  Unbounded replay of a stream is not an API.

### 3. Store roles over stream primitives

The existing v1 stream presets (`log`, `queue`, `record`) remain the storage
and access primitives. The deck's four stores are typed roles:

| Role | Primitive | Mutability | Default retention profile | Key invariant |
| --- | --- | --- | --- | --- |
| Task store | `queue` (work item) + immutable task records | Lease/ack state mutates; task definition is append-only | Terminal tasks kept by count/time for audit; pending work never expired by count/byte/TTL limits | At-least-once claim, fencing, revision. Retention never removes an unacked claim. |
| Verified-result store | `log` or `record` depending on sharing; append-only | Append-only; new record supersedes | Long or unbounded; configurable archive tier | Hashed, provenance-bearing, immutable. Verified entries are not compacted. |
| Claim registry | Mutable lease/claim rows + append-only claim events | Lease state and fence mutate; audit trail appends | Leases expire by lease TTL; audit events follow the run retention class | Fencing and revision checks belong to the claim state, not to message text. Expired claims are reclaimable, not silently deleted. |
| Escalation queue | `queue` (request) + result record | Request state machine; verdict appended | Request TTL short; resolved escalations follow run/audit retention | Advisory and non-blocking. Rate-limited admission per subject and optional subtree. Never a channel for blocking RPC. |

`record` stream semantics stay owner-only; shared results use `log` (or a
queue for work). A private notebook remains `self:<user>/...`; a project
verified store is a project namespace stream. The deck's four roles do not
require adding a fourth stream type. Whether a role is realized as a typed
record on an existing stream or as a separate standard stream is an adapter
decision, constrained by these invariants.

#### Run / campaign scope

A run/campaign scope is an optional grouping above streams and below tenant:
it carries shared spec digest, lane definitions, budget tags, checkpoints,
and a common retention/expiry horizon for run-scoped records. It is **not a
security boundary**: ACLs and tenant boundaries are still enforced by
namespace and stream rules. A run owned by an account may include only
streams in namespaces that account is allowed to write. Run rollover does not
move streams; it creates new streams or new run-tagged records.

### 4. Retention policy model

Per-stream retention keeps the v0 four fields and extends them with
lifecycle rules needed by typed records:

```json
{
  "max_messages": 1000,
  "max_bytes": 1048576,
  "compaction": "none",
  "ttl_seconds": 3600,
  "retention_class": "run",
  "archive": null
}
```

- `max_messages`, `max_bytes`: soft bounds. Oldest **eligible** records are
  retired first. Canonical size counts envelope metadata and payload, not only
  payload bytes (v0 measured the canonical wire message; v1 must include
  provenance/refs so metadata cannot bypass `max_bytes`).
- `ttl_seconds`: lifetime. For stream TTL it starts at stream creation as in
  v0; for record retention it starts from a declared `expires_at` or the
  record's commit time, whichever the profile fixes. Expired streams are
  lazily reclaimed; active claims block reclamation.
- `compaction`: `none` and safe compaction only. `keep_latest_per_sender` is
  valid for chat-like logs. It MUST NOT be applied to task, claim, verified
  result, or escalation roles, because dropping older records changes
  coordination state or evidence. Compaction may only retire records; it
  never rewrites surviving envelopes.
- `retention_class`: named profile with defaults (for example `ephemeral`,
  `run`, `durable`, `audit`). It defines which roles may appear and which
  records are protected.
- `archive`: optional locator/digest reference for archived content. Prior to
  data loss, a record may be replaced only by a tombstone that retains
  `record_id`, digest, provenance summary, and archive reference. Archive
  media and restore jobs are out of scope for this ADR.

#### Protected records

Retention MUST NOT retire:

1. a queue record with an active lease or unacknowledged claim;
2. a verified result or verification record still referenced by an active
   claim, task, escalation, subscription cursor with replay obligation, or
   another retained record's `refs` (reference protection is bounded by
   `retention_horizon`; cycles are allowed in refs but do not extend beyond
   the horizon);
3. a claim/lease audit record within its class retention;
4. a tombstone until its own retention class expires.

When protected records keep a stream above a soft bound, the stream reports
`retention_exceeded` with the blocking count. It MUST NOT break a lease or
violate I1 to meet a bound.

#### Cursor and read semantics under retention

- Cursors are positions in the stream, not indexes into a list. Retiring
  records before a subscriber's cursor MUST NOT move the cursor backwards or
  make later records appear earlier.
- Replay that crosses a retired range returns an explicit gap marker
  (`retention_gap` with oldest/latest surviving positions), not a silent
  short page. A subscriber can detect lost history and decide whether to
  re-fetch from an archive.
- `read`/history queries are bounded by both `limit` and retention window.
  Attempting to read before the retained horizon returns the gap marker, not
  an unbounded scan.
- A subscription that has been idle beyond retention receives a cursor-gap
  signal before its next page. It never receives a document that combines
  post-gap records as if no loss occurred.

### 5. Content-addressed storage and garbage collection

- Record content and referenced artifact bodies live in content-addressed
  storage. Structured record bytes are addressed by the canonical
  serialization digest; artifact bodies are addressed by the stored-byte
  digest from the artifact reference contract. The database stores the
  envelope and digests/references; bytes never travel in control messages.
- Deduplication is within a trust boundary. Two tenants submitting identical
  bytes may share physical storage only through a tenant-aware layer that
  verifies access; digest existence MUST NOT reveal cross-tenant content or
  creation time.
- GC is two-phase mark/sweep. Phase 1 marks digests reachable from retained
  envelopes, including tombstones and archive refs. Phase 2 deletes only
  unmarked digests older than a safety window and not pinned by an active
  publication/upload. A record write and a GC sweep must not race into a
  dangling reference.
- Reference counts derived by scanning are acceptable for SQLite-scale
  islands. Implementations may maintain a count table, but correctness cannot
  depend on an unbounded synchronous scan on every write; sweep runs on a
  visible schedule or explicit maintenance call.

### 6. Budgets, consumer capacity, token buckets

These mechanisms constrain scarce downstream capacity without making Mansio
a model manager.

**Budget accounting.** A run/campaign carries caller-declared budget tags and
caps in its metadata. Records may carry usage counters. Mansio can enforce
admission decisions (for example, reject a new task or escalation record that
would exceed a declared cap) using durable counters. Mansio does not measure
model tokens or oracle runtime on its own; those measurements are reported by
the producing tool with provenance and are auditable, not inherently trusted
for billing.

**Consumer width and admission.** A stream or subscription may declare a
capacity (`max_messages` per window, max concurrent leases, or a queue
high-water mark). When full, a producer receives an explicit backpressure
error or the item stays pending according to the stream type. Silent drop,
unbounded buffering, and implicit broadcast to all agents are forbidden. A
consumer that cannot keep up must not be able to pin an unbounded backlog.
Declared output width (for example `10^3` assays per month) is configuration,
not a hardcoded Mansio constant.

**Token buckets for sparse escalation.** Escalation admission uses a durable
token bucket keyed by subject scope: at minimum `(run, agent)` and
`(run, subtree)` when a tree parent is recorded. Bucket parameters are
configured by the caller/run. Semantics:

- a token grants permission to enqueue an escalation request record;
- exhaustion returns a rate-limit result with retry-after; it does not block
  the agent or its other work, and it does not sleep inside the write path;
- bucket state is a small mutable state table updated transactionally with the
  admission decision; it is not an append-only stream and is not retained for
  audit beyond an optional aggregate counter;
- limits never cause an escalation record to be silently dropped or downgraded
  into normal chatter.

The caller owns the frontier model, its prompts, and its dispatch. Mansio
stores requests and results and enforces optional rate/budget admission only.

### 7. Five coordination patterns on these primitives

All five fit without a new daemon or write queue. Retention rules above are
chosen so each pattern's failure mode is observable rather than silent.

| Pattern | Stream/record mapping | Guarded failure |
| --- | --- | --- |
| P1 bag-of-tasks | Task `queue`; unique task ids; work-stealing by claim | Stragglers and idle agents are visible via lease age and pending count; `work_stealing` is client claim behavior, not a server scheduler. |
| P2 verifier-gated | Task queue feeding verifier records; verified-result store append-only | Oracle saturation appears as queue depth and lease age; admission/backpressure limits intake. Verified records never expire while referenced. |
| P3 hierarchical tree | Task records with parent/child refs; deadline in task metadata; results aggregated in verified store | A subtree that stalls is visible by lease/deadline; re-splitting is an explicit new task record. Retention cannot delete an incomplete parent's children. |
| P4 islands with migration | Separate streams/islands; migration copies verified records and provenance to a destination stream | Excessive migration is visible through `refs` and duplicate digests across islands. Contents dedupe by digest; envelopes record migration provenance. |
| P5 blackboard | Claim registry for staked claims; verified-result log; disagreement as escalation | The board cannot fill with unchecked claims silently: unverified claims have a retention class and expiry; the refutation/correction path appends a new record. |

Pattern choice is application policy. Mansio exposes the primitives and their
counters; it does not auto-select a pattern.

### 8. Explicit non-goals

- No global LLM manager, provider adapter, model router, or shared frontier
  pool in Mansio.
- No oracle scheduler, bandit, successive-halving engine, or work
  distributor. Queue admission and counters may support these at the caller.
- No claim that Mansio can verify scientific results. Oracles are external
  verifiers identified in provenance; Mansio validates record shape and
  immutability only.
- No hard-delete of protected coordination state to satisfy a size bound, and
  no silent loss on read.
- No cross-tenant digest sharing without access checks, and no security
  guarantee from the run/campaign scope.

## Consequences

- Retention becomes a policy on immutable records with explicit protected
  exceptions. Implementers must carry envelope metadata in size accounting
  and must emit gap markers, not silent pages, after retirement.
- The four deck stores become typed roles, avoiding premature schema
  proliferation while leaving room for separate physical stores later.
- Budgets and token buckets stay advisory/admission controls; Mansio remains
  useful for deployments that have no frontier model at all.
- Some caller expectations from the lecture (fixed OAY, three verification
  grades, per-subtree token buckets) require a profile; they are not
  universal wire requirements.
- Schema versioning is required from the first implementation: adding
  retention classes or verification profiles must not rewrite existing
  records. Migration adds fields or new record types, never mutates history.

## Open questions (resolve before implementation)

1. Should `retention_class` be part of the stream retention policy or the
   record envelope? This ADR allows policy on the stream and optional
   per-record `expires_at`; the exact precedence needs review.
2. Reference protection described here can retain more than a soft bound.
   Should the first v1 implementation bound it by `retention_horizon` or
   provide an explicit pin table?
3. Which v1 backend first implements gap-aware replay: SQLite only, or the
   backend port contract first with a non-SQLite conformance test?
4. Is archive a Mansio contract at all, or should retained envelopes carry
   only an external locator and leave restore to callers?
5. For escalation admission, what is the minimal subject-scope key in v1:
   `(run, agent)` only, or also optional `(run, subtree)` parent linkage?

## Verification

This ADR changes documentation only. No runtime behavior or test suite exists
on this branch to verify. **Unverified**: implementation conformance and
retention behavior; review by the v1 maintainers is required before any code
follows.
