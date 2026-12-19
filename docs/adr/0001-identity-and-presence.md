# ADR 0001: Identity and presence for Mansio v1

- Status: Proposed
- Date: 2026-12-19
- Scope: v1 identity, sessions, presence, record attribution, trust boundaries, and bounded budgets
- Related: [README.md](../../README.md), [MIGRATION.md](../../MIGRATION.md)
- External input: `105 Agents for a Few Hours` tutorial deck (November 2026,
  40 slides). The deck is lecture material; slide 36 labels its run designs as
  thought experiments, not reports of completed runs.

## Context

Mansio v1 is database-first. The durable database is the source of truth for
messages, task state, leases, cursors, revisions, and ACKs. There is no mandatory
central application write queue or always-on orchestration server. Runtime
adapters decide when it is safe to wake or inject into a live agent; a
notification is a hint, not delivery proof.

The v0 identity model established `Account -> Agent -> Session` plus account
keys and admin users, and presence as mutable per-`(user, session)` state rather
than an append-only channel. v1 must restate those boundaries without importing
v0 code, and must make them work for typed coordination records rather than
free-text chat.

The external deck adds constraints for large multi-agent work: typed records
over chatter; separate task, verified-result, claim, and escalation roles;
content addressing and provenance; bounded reads; explicit verification grades
under a declared profile;
sparse frontier-model calls; five coordination patterns; and rate, budget, and
consumer-capacity limits. Some of those are universal platform requirements.
Others are assumptions of one lecture scenario. This ADR separates them and
scopes the identity and presence contract; it does not design a global model
manager.

## Decision

1. Identity is `Account -> Agent -> Session`, with credentials separate from
   identities. An optional account-scoped `run_id` is an attribution and budget
   label, not a security principal.
2. A session is a runtime incarnation of an agent with a monotonic generation.
   Session takeover increments the generation and fences the previous binding.
3. Presence is bounded, mutable, per-session state in the state plane. It is a
   liveness hint only. It is never an authorization fact, delivery proof, lease,
   ACK, verification grade, budget, or capacity reservation.
4. Every control-relevant record carries a server-derived producer identity and
   bounded provenance. Immutable payloads are content-addressed; mutable state
   is addressed by stable ID plus revision, lease, or generation. Every read is
   bounded.
5. The four record roles are logical roles with distinct invariants, not a
   requirement for four physical stores. Verification is an attestation by a
   verifier identity with a declared oracle method and profile-defined grade; a
   producer cannot make its own claim verified by setting a field.
6. Token buckets and consumer admission are keyed by authenticated scope.
   Account and agent ceilings cannot be bypassed by creating sessions, agents in
   the same account, runs, or subtrees. Limits apply to Mansio operations and
   record admission, not to model-provider billing.
7. Escalation records are advisory and pulled by consumers. Mansio does not
   select models, store model credentials, compile prompts, route inference,
   schedule a frontier pool, or enforce provider token spend. No global LLM
   manager is implemented or required.
8. The five coordination patterns are compositions of the same primitives. No
   pattern is a server mode, and none requires presence to be authoritative.

## 1. Scope and non-goals

In scope:

- Identity entities, credential-to-principal rules, and session generations.
- The presence state contract: writes, expiry, reads, privacy, and explicit
  non-authorities.
- The common attribution and provenance envelope for typed records.
- Identity and presence implications for task, claim, verified-result, and
  escalation roles.
- Budget, token-bucket, and consumer-capacity scoping.
- How the five coordination patterns compose without a global orchestrator.
- Which deck claims are lecture assumptions and which become v1 requirements.

Out of scope:

- Runtime code, schema, endpoints, or migrations. Implementation follows the
  gates in `MIGRATION.md` and needs separate PRs with tests.
- A global LLM manager: model choice, prompt compilation, model credentials,
  provider billing, inference routing, central dispatch to frontier models, or
  a global token-spend controller.
- Message transport, queue lease algorithms, ACL policy syntax, and artifact
  store implementation beyond the identity and fence fields named here.
- OAY, successive halving, pruning thresholds, and experiment-selection policy
  as platform contracts. Provenance may let an application compute such
  metrics; the platform does not define them.
- Wholesale import of v0 modules.

## 2. Identity model

| Entity | Meaning | Identity and cardinality | Not |
| --- | --- | --- | --- |
| Account | Policy and budget tenant | Immutable `account_id`; one account owns many agents, records, credentials, and quotas | A messaging actor; a display name |
| Agent | Durable actor that produces records and claims work | Immutable `agent_id`; belongs to exactly one account | A session, process, model, or host |
| Session | Runtime incarnation of one agent | Opaque `session_id` unique within the agent, with monotonic `generation` | A separate security principal; an authorization grant |
| Admin user | Human operator for the admin surface | Stable `admin_user_id`, account-scoped or root | A record producer unless also acting through an agent credential |
| Account key | Machine credential for provisioning agents in one account | Credential ID; scope limited to agent-token management | A messaging identity; a record producer |
| Credential | Secret material that authenticates an agent or account key | Hashed at rest; `credential_id` is safe to record | An identity; a value that appears in records or logs |
| Run/campaign | Optional grouping label for tasks, results, and budgets | Opaque account-scoped `run_id`; may be absent | An ACL subject, credential, or security boundary |

Rules:

- IDs are immutable, opaque, and never reused for another entity. Display names
  and paths are mutable labels and never participate in authorization.
- v1 contracts name the durable actor `agent_id`; legacy `user_id` aliases are
  not part of the new contract.
- An agent belongs to one account. Moving or merging agents is an explicit
  administrative operation, not an alias or an implicit side effect.
- The server derives producer `account_id`, `agent_id`, and credential identity
  from the authenticated credential. A request body cannot select another
  account or agent as producer; a mismatch is rejected. Account keys and
  unlinked admin users cannot write records as agents.
- Credential validation keys on an indexed credential digest. It must not scan
  all credentials per request.
- Revocation and account or agent disable take effect on the next authenticated
  request; active streams revalidate. Disabling an account blocks all of its
  agents and account keys. Deleting a login does not delete durable records.
- Disable and revocation win over not-yet-committed writes: the authorization
  check and the mutation share one transaction or commit boundary, so no write
  from a disabled principal commits after the disable commit. A write already
  committed before disable stays durable. A disabled principal cannot renew a
  lease or ACK; its unexpired claims become recoverable by takeover or normal
  lease expiry, never by presence.
- A session registration binds an agent credential to a session ID and a
  server-issued generation. Reusing a live session ID requires an explicit
  takeover that increments the generation and fences the prior binding. Writes
  to session-owned state include the generation and are rejected when stale.
  Agent-owned tasks and claims use their own lease generation or fence; bare IDs
  are never sufficient to mutate state.
- An agent may have several concurrent sessions. They share the agent identity
  and account ceiling. Single-flight delivery and lease fencing prevent
  duplicate work; presence does not arbitrate between sessions.
- `run_id`, when present, must belong to the same account as the producer. It
  groups provenance and optional budget attribution only. Authorization,
  ownership, and verification never depend on `run_id`.

## 3. Typed records, attribution, and provenance

Every control-relevant record uses a typed schema with these common properties:

- `schema_version` and a closed control `kind`. Unknown control kinds or schema
  versions are rejected. Free text may exist as bounded data in messages, notes,
  or summaries, but it is never parsed as authority and cannot set identity,
  ACL, lease, verification, or budget fields.
- A server-derived producer block: `account_id`, `agent_id`, optional
  `session_id` and `run_id`, and `credential_id`. The server supplies the
  timestamp; clients do not author it.
- A bounded provenance block: producing tool or component and version, input
  record references or digests, configuration or environment digest where
  relevant, parent or derived-from references, and oracle or verifier fields
  when the record carries an attestation.
- Provenance is attributable evidence, not a truth guarantee. Authentication
  proves who wrote a record and which credential they used. It does not prove
  the tool ran correctly or that the result is correct.

Mutable state and immutable content have different identity rules:

- Identity rows, presence, tasks, claims, leases, cursors, and ACKs are mutable
  state. They use stable IDs plus revision, lease generation, or session
  generation. They are not addressed by a hash of their current fields.
- Structured immutable records, including attestations and verified-result
  records, are named by `sha256:<hex>` over their canonical serialization. The
  record schema's encoder owns that canonical form: UTF-8 JSON with sorted
  object keys, compact separators, no insignificant whitespace, and integers or
  decimal strings instead of binary floats. The digest identifies the canonical
  record bytes; it is not an artifact digest.
- Artifact and blob content is named by `sha256:<hex>` over the exact stored
  bytes, with byte length and media type from the artifact reference. The
  artifact publisher or CAS owns this digest and derives it by hashing actual
  content; consumers verify the exact bytes they read. Record digests and
  stored-byte artifact digests are never compared or substituted for one
  another.
- Deduplication by content address stays inside one account, or uses a shared
  store that cannot expose cross-account existence or content. Hash equality
  never grants read access.
- Large content is referenced by artifact digest and streamed or fetched
  separately. It is not inlined into control records or unbounded responses.
  Consumers verify stored-byte digest and length and treat mismatches as errors.

Reads are bounded by contract:

- Every list or query has a server-enforced maximum page size and response byte
  cap, with cursor pagination and indexed filters. Clients cannot request an
  unbounded scan.
- There is no broadcast read of all accounts, all agents, or all records. A
  subscription declares finite capacity and receives backpressure; it is not an
  excuse for an unbounded push.

## 4. Presence

Presence is mutable state in the state plane, not an append-only log and not a
message channel.

A presence row is keyed by `(account_id, agent_id, session_id)` and carries the
session generation, server-clock `last_seen_at` and `expires_at`, an optional
closed-enum activity hint, and optional bounded metadata. A separate durable
session identity record may outlive presence for attribution; expiry of
presence does not erase the historical session ID from old records.

Write rules:

- Only the authenticated session may write its own presence. `account_id`,
  `agent_id`, and generation are checked against the credential and session
  registration; a stale generation or revoked credential is rejected.
- A heartbeat is an idempotent snapshot upsert. The server owns time; a client
  timestamp cannot extend expiry or move `last_seen_at` backwards. Metadata is
  replaced per snapshot, and an omitted or null metadata field clears it so
  stale values do not persist.
- Metadata is bounded and schema-validated. It may carry runtime name and
  version, a display name, and opt-in runtime hints such as working directory,
  PID, host, or terminal multiplexer target. It must not carry credentials,
  environment dumps, command lines, file contents, or arbitrary large blobs.
- Heartbeats are rate-limited by the session and agent token buckets and may be
  coalesced. A dropped or rejected heartbeat ages the session toward expiry; it
  never causes an unsafe state transition.
- Expiry is computed from `expires_at` on read. A sweep may delete expired rows
  but is not required for correctness. Explicit session close, agent
  deprovision, account disable, and credential revocation make presence absent
  immediately.

Read rules:

- Presence reads are allowed only within the caller's authorized account and
  scope. There is no global roster. A cross-account request is denied.
- List responses are bounded and limited to declared fields. Directory paths,
  host, and PID metadata are returned only where the caller is authorized and
  the producer opted in.
- Freshness is reported from server time. The returned state means "observed
  within the TTL", not "idle", "reachable", or "will accept work".
- Presence changes are not durably logged per heartbeat. Any future change
  notification is a bounded hint, not a record of truth.

Presence is explicitly not:

- authorization or identity proof;
- delivery, processing, or ACK proof;
- a task claim, lease, lock, or fencing token;
- a verification grade or evidence that work is correct;
- a budget balance, quota reservation, or consumer-capacity slot;
- a requirement for participation. Headless, batch, and human-driven agents may
  never send a heartbeat and still authenticate, claim, and produce records.

Runtime adapters may use a fresh presence row to find a candidate session for a
wake. They still probe the runtime capability or safe point before injecting
text, and they record the result of delivery separately. Claim expiry and ACK
validity never depend on presence.

## 5. Record roles and their identity invariants

The deck's four stores are adopted as four logical record roles. They may share
one database or backend; physical separation is an implementation choice. The
invariants below are mandatory.

| Role | Identity and mutability | Authority and verification | Presence interaction |
| --- | --- | --- | --- |
| Task queue | Mutable task entity with stable `task_id`, revision, state, deadline | Claim owner, lease, and fence authorize state changes; stale owner or revision is rejected | Presence may suggest a worker; claim expiry and takeover use the lease clock only |
| Claim registry | Unique claim key within an account; mutable lease over an append-only claim event | Holder, lease, generation, and fence decide ownership; conflicts expose bounded existing claim metadata to authorized callers | Never released or renewed because presence expired or appeared |
| Verified-result store | Append-only immutable result plus content digest and provenance | Verifier identity is server-derived; attestation names the profile's grade (the default profile uses `a` deductive proof, `b` validated numerical with error bar, and `c` proxy triage), the oracle method and version, scope, and subject digest | Presence is irrelevant to acceptance; a fresh session is not evidence |
| Escalation queue | Advisory mutable request with requester identity, task or claim references, trigger, and evidence digests | Any authorized agent can request escalation for its own work; consumers pull and publish answers as new attributed records | Presence is not capacity and does not reserve a frontier call |

Additional rules:

- A producer cannot write an attestation under another verifier's identity.
  Self-verification may be recorded only with an explicit marker and policy
  flag; it is not equivalent to an independent check. Distinct verifier IDs are
  necessary for independence but do not prove independence: provenance may show
  shared tools, data, or model versions, and domain policy decides whether that
  counts as corroboration.
- A proxy or triage grade (`c` in the default profile) is labeled as triage.
  It never satisfies a query or consumer that requires verified grade `a` or
  `b`. A later proof or validated measurement is appended as a new result that
  supersedes the old one with a reason; it does not overwrite history.
- Escalation triggers are closed typed signals, such as tool failure,
  disagreement between independent attempts, a measured out-of-distribution
  condition, repeated retries without a verified result, or bucket exhaustion.
  Self-reported confidence alone is not a trigger.
- An escalation answer is not verified truth. It is a new record attributed to
  its author and is accepted only by the same verification rules as any other
  result. The queue grants no authority and holds no model credentials.

## 6. Sparse frontier calls, budgets, and consumer constraints

Mansio provides record storage, identity, rate limits, admission control, and
advisory queues. It is not a global LLM manager:

- It does not store provider or model credentials, choose a model, compile a
  prompt, call a model, route inference, schedule a shared frontier capacity
  pool, or enforce provider token billing.
- If a model acts as a judge or worker, it participates as an authorized agent
  or service principal under a normal credential, or its output is published by
  such a principal. Any authorized human or service consumer may pull an
  escalation; a model is not required.
- Escalation is non-blocking from the requester's side. The requester posts
  bounded references and continues or parks; it never holds a lease or waits
  synchronously on a frontier call. A late answer arrives as a new record.

Budgets and token buckets are scoped to authenticated identity:

- Account ceiling: hard upper bound across all agents, credentials, sessions,
  and runs in the account. Adding identities or sessions cannot raise it.
- Agent bucket: per-agent write, read, heartbeat, and escalation admission.
- Session bucket: short-lived fairness and write-amplification protection. It is
  not a security boundary because a new session can be created; the agent and
  account ceilings absorb that.
- Optional run or subtree bucket: attribution over an application-defined
  campaign or task ancestry. It is derived from domain records, never from an
  ACL claim, and is always capped by the account and agent ceilings.

Bucket refill rates, burst sizes, record-size caps, page caps, presence TTL and
metadata cap, and retention windows are configuration values. The deck's
numbers are not defaults. Each implementation PR sets finite values, injects
them in tests, and documents them; zero or unlimited must not be an implicit
default.

Consumer constraints:

- Each queue or result role declares a consumer class and finite admission
  limits such as in-flight cap, accepted count or bytes per window, maximum
  record size, and retention.
- When capacity is exhausted, producers receive explicit backpressure or
  refusal with a retry hint. Already accepted records remain durable and
  readable. The store never silently drops or overwrites them.
- Deciding that a ranked shortlist is the product, choosing top-k, narrowing
  the search, or selecting an experiment is application policy. Mansio enforces
  the declared bounds; it does not set the science objective.
- Exhausted buckets degrade advisory work to "pending or refused with retry",
  never to dropped accepted work. Security or identity mutations fail closed.
- Model call or token spend is metered by the model caller or gateway. If an
  application needs a spend record, it stores an attributed usage record with
  provenance; Mansio does not police the model provider.

## 7. Five coordination patterns

All five patterns use the same identity, record, lease, budget, and presence
primitives. No mode flag or central orchestrator selects a pattern.

| Pattern | Composition on v1 primitives | Identity and presence consequence |
| --- | --- | --- |
| P1 bag-of-tasks | Task queue with claims and leases; workers take expired or released claims | Workers are agents; presence can hint availability; work stealing is a fenced claim, not a presence action |
| P2 verifier-gated | Task or proposal records plus verified-result attestations by verifier principals; oracle consumers pull work | Producer and verifier identities are distinct fields; oracle capacity is a consumer admission limit, not presence |
| P3 hierarchical tree | Parent and child task records with deadlines; subtree budget and escalation keys from task ancestry | Budgets roll up to the account ceiling; no barrier or wait depends on presence |
| P4 islands with migration | Independent agents or runs; best candidates migrate as immutable content-addressed records with provenance | Migration preserves source identity and provenance; islands are not separate security tenants unless separate accounts |
| P5 blackboard | Append-only claim, result, and refutation records in an account scope; bounded reads | No free-text authority; a refutation passes independent verifier review before it becomes a discrepancy record |

A run may combine patterns, for example P1 plus P2, without changing identity or
schema semantics. The platform must not require one global scheduler, one global
claim table owner, or one frontier pool.

## 8. Lecture assumptions versus universal Mansio requirements

| Topic | Lecture assumption | Universal v1 requirement | Decision here |
| --- | --- | --- | --- |
| Scale and models | `10^5` agents, `~30B` local models, a few hours, one shared scarce frontier model (slides 1-2) | Identity, bounds, and reads must not assume an agent count, model size, homogeneity, or existence of a frontier model | No deck-derived defaults; sizes are configuration and capacity tests |
| Evidence status | Run designs are thought experiments (slide 36) | Do not turn illustrative numbers into contracts or SLOs | Deck is design input only; no metric from it becomes an SLA |
| Typed records and four stores | Four separate stores: task queue, verified-result store, claim registry, escalation queue (slide 11) | Control data needs typed records with distinct invariants, content addressing, provenance, and bounded reads | Adopt four logical roles; physical store split is deployment choice |
| Content addressing and provenance | Content addressing and provenance on every record (slide 11) | Immutable content can be integrity-addressed; mutable state cannot; attribution must be server-derived | Immutable content is digested; mutable state uses IDs and fences; provenance is attributable, not proof |
| Oracle verification | A trustworthy checker exists and has grades a, b, c; proxy can fail at scale (slides 2, 6-7) | Not every task has an oracle; agreement is not verification; unverified and proxy results must remain distinguishable | Optional verifier attestation with profile-defined grade; no mandatory oracle; proxy grade (`c` in the default profile) never counts as verified |
| Frontier role | Frontier model compiles and judges; local models run the inner loop (slides 9-10) | Platform must not manage models or require a frontier tier; escalation is advisory and sparse | No global LLM manager; escalation records and consumers only |
| Search policy and metrics | Pruning rates, successive halving, OAY, pilot scaling, expected information gain (slides 3-5, 13-14, 18-23, 33) | Workflow policy belongs to applications; provenance must allow audit | Out of platform contract; applications compute policy and metrics |
| Coordination patterns | Five recurring shapes (slides 15-16) | Primitives must compose; no single required orchestration shape | All five map to shared primitives; no mode switch |
| Budgets and consumers | Pool sizes and output widths from the lecture scenarios (slides 8, 10, 12) | Every shared resource needs finite, authenticated, non-bypassable bounds and explicit backpressure | Scope buckets and admission by account/agent/session/run; rates configurable |
| Participants and presence | Workers are model-in-loop agents that stay busy unless idle | Mansio also serves scripts, headless batch jobs, and humans; identity exists without presence | Presence is an optional hint; absence is not failure or revocation |

## 9. Failure and security behavior

- A stale session generation, revoked credential, or disabled account cannot
  update presence, claim work, or ACK state.
- An expired presence row reads as absent and never releases a lease, completes
  a task, or frees a budget slot.
- A failed or rate-limited heartbeat only ages presence; it does not alter task
  or verification state.
- An exhausted bucket returns backpressure or a pending advisory state; it does
  not discard accepted records or partial writes.
- Oversized metadata, payload, or page requests are rejected, not truncated
  silently.
- Missing or mismatched content digests fail the read. Cross-account content
  reads are denied regardless of digest equality.
- A failed or absent oracle leaves the result unverified. A proxy score never
  becomes proof because an agent reported high confidence.
- Secrets never appear in records, provenance, logs, or error text; only
  credential IDs do.

## 10. Acceptance criteria for implementation PRs

Implementation PRs under `MIGRATION.md` gates must add deterministic tests for:

1. Producer identity is derived from the credential; body-supplied account or
   agent identity is rejected, and credential secrets never appear in output.
2. Cross-account presence and record reads are denied, and every list or query
   enforces its page and byte caps.
3. Stale session generation writes are rejected; takeover fences the old
   session; expired presence never changes a claim or lease.
4. Presence heartbeats create no message, claim, ACK, or audit row, and
   metadata replacement clears omitted fields.
5. New sessions or runs cannot exceed account and agent bucket ceilings;
   exhausted buckets return explicit backpressure and preserve accepted records.
6. Producer and verifier identity fields cannot be forged; a proxy/triage grade
   (`c` in the default profile) never satisfies a verified-tier requirement.
7. Mutable task state is not content-addressed; immutable results deduplicate
   within an account without cross-account access or existence leakage.
8. Consumer admission limits produce backpressure without silent loss.
9. Escalation posting is non-blocking, rate-limited per agent and subtree, and
   an answer is accepted only as a new attributed record requiring verification.
10. P1 through P5 can be exercised as compositions of the same primitives with
    no server pattern mode or central model manager.

## 11. Open questions

- Exact initial values for TTLs, caps, bucket rates, and retention; these are
  configuration decisions in implementation PRs, not part of this ADR.
- Whether operators need streaming presence-change hints. If so, a separate ADR
  must keep them bounded and non-durable; this ADR defines only bounded reads.
- How domain policy expresses verifier independence beyond distinct verifier
  identity and provenance.
- Whether a future storage optimization should share immutable content across
  accounts without creating an existence oracle. Default is account isolation.
- Scope of admin UI identities and any external identity provider in later v1
  slices; the account, admin-user, and account-key roles here remain the model.

## Consequences and rollback

This is a docs-only decision. It defines boundaries for later schema and API
PRs and changes no runtime behavior. Reverting the ADR restores the prior
unstated baseline; adopted invariants belong to the implementation PRs that
pass the migration gates and their tests.
