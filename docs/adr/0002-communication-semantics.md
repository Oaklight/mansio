# ADR 0002: Typed record semantics for communication and coordination

- Status: Proposed
- Date: 2026-12-19
- Baseline: v1 `main` at `3162fa6`
- Scope: communication semantics for Mansio v1
- Implementation: none in this change; documentation only

Inputs reviewed:

- Lecture deck "105 Agents for a Few Hours", 40 slides, dated 2026-11-21.
  The deck footer states that its run designs are thought experiments, not
  reports of completed runs.
- `README.md` and `MIGRATION.md` on v1 `main`.
- P0 review `reviews/2026-12-19-p0-agentabi-coordination-review.md` (PR #588).
- Minimal artifact reference contract (PR #595) and minimal SQLite mailbox core
  (PR #594), both for v1 gate alignment.

## 1. Context

Mansio v1 is database-first. The durable database is the source of truth for
messages, task state, leases, cursors, revisions, and ACKs. Notification is a
hint, not delivery proof. There is no mandatory central application write queue
and no always-on orchestration server. Runtime adapters decide when a live
agent can be woken or injected into. Artifact references are independent of the
transport and the storage behind them.

The lecture deck describes coordination for 100,000 small agents with tools, a
scarce shared frontier model, and a large amount of candidate output. It
derives five tests (verify-to-generate ratio, fan-out and serial depth, pruning
asymmetry, oracle grade, consumer width), four record stores, three shared
pieces of plumbing, and five coordination patterns. Its numbers and scenarios
belong to the studied experiments. Mansio needs the reusable semantics: which
objects exist, which fields carry authority, how verification and scarcity are
recorded, and how these semantics fit the v1 baseline without importing an
orchestrator or model manager.

This ADR fixes those semantics. It adds no code, schema, route, adapter,
scheduler process, model client, or oracle implementation. Later changes that
implement any part of this ADR must pass the gates in `MIGRATION.md` and the P0
review findings referenced in section 10.

## 2. Decision

1. **Typed records replace free-text coordination.** Every coordination object
   is a schema-versioned record validated on write. State transitions, gating,
   routing, and verification read only typed fields. Free text is allowed only
   in bounded descriptive fields and carries no authority.
2. **Four logical stores in one durable store.** Tasks, claims, the
   verified-result store (verified results and oracle attestations), and
   escalations are separate record kinds with separate ownership rules. They live in the same
   database and transaction model as the mailbox and artifacts. Logical
   separation is required; separate services are not.
3. **Immutable evidence is content addressed; mutable coordination state is
   revised and fenced.** Claims, attestations, verified results, and migration
   records are immutable and named by the SHA-256 digest of their complete
   canonical form, including provenance, producer, and creation time.
   Identical canonical record bytes return one stored record; the same
   statement or result with different provenance is a distinct record. Tasks
   and escalations have a stable id, a monotonic revision, and a claim fence;
   every accepted transition is also an immutable record.
4. **Provenance is mandatory.** Every claim, attestation, verified result, and
   migration record names its producer, input digests, tool or oracle identity
   and version, method or parameters, and time. Missing provenance rejects the
   record.
5. **Only a registered oracle attestation creates a verified result.**
   Verification grades are profile-defined; the default v1 profile names
   deductive (a), numerical within a validated range (b), and proxy (c). The
   active profile declares which grades may satisfy task acceptance and which
   are non-promoting. A non-promoting proxy grade never promotes a result.
   Agreement, votes, confidence, and duplicate producer identity are not
   verification evidence. Proxy filters are audited on accepted and rejected
   output.
6. **All reads are bounded, and output is bounded by the consumer.** Reads
   require a predicate, a row limit, a byte limit, and a cursor. There is no
   broadcast or unbounded list operation. Tasks declare their consumer and
   admitted output width; excess candidates do not enter the consumer stream.
7. **Scarce operations pass budgets and token buckets.** Oracle calls,
   escalation submissions, frontier calls, stored bytes, and admissions check
   deployment-owned quota and rate buckets keyed by producer, subtree, run,
   oracle, and consumer. Task admission is bounded by the named oracle's
   capacity and the consumer's width, not by the number of idle agents.
   Exhaustion returns backpressure and never drops accepted work or blocks a
   worker.
8. **The five coordination patterns are declarative task-graph shapes.** P1
   bag-of-tasks, P2 verifier-gated, P3 hierarchical, P4 islands with
   migration, and P5 blackboard are expressed as relations and transitions on
   the same records. A pattern adds no store, broker, or engine.
9. **No global LLM manager.** Mansio core does not select models, route
   prompts, spawn agents, or run loops. Model help enters only through an
   escalation or oracle adapter behind a registered oracle or resolver; its
   request and response bytes are referenced by digest, and its output becomes
   coordination state only after schema validation into a record.

## 3. Records and stores

### 3.1 Common record rules

All records in v1 use one envelope with `schema_version`, `record_type`,
producer identity, creation time in integer milliseconds, and provenance where
required. Record types are closed per schema version. Unknown fields, missing
required fields, out-of-range values, and strings above their schema bound are
rejected. Deserialization never fills missing control fields with defaults.

Record digests and artifact digests are separate domains. A record digest is
`sha256:<64 lowercase hex>` over the complete canonical record JSON, including
provenance, producer, and creation time. Canonical serialization uses UTF-8
JSON with sorted object keys, compact separators, and no insignificant
whitespace. Numeric fields in canonical records use integers or decimal
strings, not binary floating point. An artifact reference carries
`sha256:<64 lowercase hex>` over the stored content bytes, as defined by the
artifact contract; it is never computed over canonical record JSON. The two
digest domains never compare equal or substitute for each other. Large or
arbitrary-precision results stay in artifacts and enter records as references.

A record body and every metadata or provenance field count against bounded row
sizes. The size of a record is not a transport detail; it is part of the
record's admission contract. The coordination record write path owns the
full-row byte check and rejects an over-size record before storage. The
mailbox layer owns its own full-row bound for message and delivery rows under
P0 review finding M-1. Neither layer relies on the other to enforce the bound
on rows it writes.

`summary`, `question`, and similar descriptive text fields are bounded and
human-facing. They are never parsed to choose an action, select an oracle,
decide a state transition, or promote a result. A natural-language answer is a
claim payload or an artifact until a validated record is created from it.

### 3.2 Task store

A task is a mutable coordination object with a stable `task_id`, a `revision`
that increases on every accepted transition, and a `fence` that increases on
every claim takeover. A task carries:

| Field group | Required content |
| --- | --- |
| Objective | Bounded typed objective and optional bounded summary |
| Inputs | Artifact references or record digests; no inline large data |
| Acceptance | Oracle id and version, expected grade, machine-checkable acceptance rule, threshold and required uncertainty |
| Dependencies | Parent task, root task and run id, and zero or more dependency references to task or verified-result records |
| Shape | One declared coordination pattern, or a run-level pattern reference |
| Consumer | Consumer id, admitted width (count per consumer cycle or explicit top-k), and delivery class |
| Budget | Budget and bucket tags used for admission accounting |
| Timing | Created and updated times, expected duration estimate or declared cost class, optional deadline, lease owner, lease deadline |
| State | Closed state set, for example pending, claimed, accepted, rejected, failed, cancelled, dead |

Invariants:

- A task is admitted only with an acceptance specification that names a
  registered oracle whose grade the active verification profile admits for
  acceptance (grade a or b in the default profile), or with an explicit
  non-verifying form whose consumer is an external experiment or human and
  whose outputs are proposals. A task cannot name a non-promoting proxy grade
  (c in the default profile) as its acceptance oracle.
- A task that depends on verified input resolves that dependency only to a
  verified-result record. A dependency on an unverified claim is permitted only
  for hypothesis-generation tasks and is marked as such.
- Claiming a task takes a single-flight lease with fencing. Expiry requeues or
  dead-letters the task according to policy. Every terminal state, including
  failure, cancellation, and dead-letter, is visible so dependent barriers can
  advance; a terminal failure never blocks a dependent forever.
- Dependency and barrier state is stored in the database. It does not depend on
  an in-memory wait, a live process, or a message being delivered.
- Work stealing is a claim operation over the same task store: an idle worker
  claims an eligible pending task from another partition or run. It does not
  need a separate broker.

### 3.3 Claim store

A claim is an immutable record asserting a candidate result, hypothesis, or
discrepancy. Its identity is the digest of its complete canonical record,
including provenance, producer, and creation time. It carries the task
reference and revision, producer, claim schema and payload, bounded statement,
evidence references (input digests and artifacts), and provenance.

Claim status is derived from linked attestations and supersession records; the
record itself is not edited. The derived states are unverified, attested,
refuted, contested, and superseded. A claim with no accepted attestation stays
unverified regardless of how many agents repeat it.

Rules:

- Repeating identical canonical record bytes produces the same digest and
  returns the existing record. The same statement with different evidence,
  method, producer, or creation time is a distinct claim record because the
  digest covers the whole record, not just the statement.
- A refutation or discrepancy claim in a shared registry records the target
  record digest and must reference an independent reproduction attempt before
  it can be published to a shared consumer. The attempt record names a
  different producer identity and provenance. Independence is declared and
  recorded, not proven by the database, so agreement between copies with
  shared causes remains uncounted as evidence.
- A producer may supersede its own claim only by a new claim that references
  the old digest and states the reason. The old claim remains readable for the
  retention period.

### 3.4 Verification evidence and verified-result store

This store is append-only. It holds oracle attestations and verified-result
records. No row is updated or deleted in place; corrections are new records
that reference the prior digest.

Verification grades are profile-defined. The default v1 profile names three
classes: a deductive proof checked by a deterministic checker, b numerical
within a validated range with an error bound, and c proxy triage. A task's
acceptance specification names the verification profile it uses. Unless
stated otherwise, the grade names a, b, and c in this ADR refer to the
default profile's classes; the promotion rules below read the profile value,
not the literal grade string.

An oracle attestation records:

- oracle id, version, profile-defined grade value (default profile: a, b, or
  c), and registration reference;
- the exact input digests and candidate result or artifact digest checked;
- the check procedure and checker version, with a dedicated proof artifact for
  a deductive grade (a in the default profile);
- verdict (accept, reject, or inconclusive), the acceptance rule evaluated,
  and the time and duration;
- for a numerical grade (b in the default profile), the method, validated input
  range, convergence criteria, and measured error bound or uncertainty;
- raw output artifact reference for audit when the oracle produces one.

A verified-result record contains the result artifact reference (digest, size,
media type, locator), result schema, task reference and revision, the accepting
attestation reference, and full provenance. It is created only when all of the
following hold in one transaction:

1. The attestation comes from a registered oracle and matches the task's
   acceptance specification.
2. The attestation verdict is accept and its input and output digests equal the
   task inputs and the result artifact digests.
3. The oracle grade is admitted for acceptance by the profile: deductive (a),
   or numerical (b) with the result inside the oracle's validated range and
   with the required uncertainty recorded.
4. No conflicting accepted attestation for the same result exists.

Attestations with verdict reject or inconclusive are retained as evidence and
are visible to the task and its audit queries. They do not create a verified
result. Proxy-grade records (c in the default profile) are stored as proxy
scores in the claim store or as non-promoting evidence; they never create a
verified result and never satisfy a task acceptance rule. A task or run that
uses proxy-grade filters declares an audit plan that samples both admitted and
rejected candidates with an oracle admitted for acceptance (grade a or b in the
default profile), records the audit results, and reports the estimated
false-negative rate.

Two valid attestations that disagree do not create a majority decision. The
claim is marked contested and requires a re-check or an escalation. A verified
result means "accepted by the named oracle under the recorded rule". The
record layer checks shape, registration, digests, range, and rule match. Trust
in an oracle implementation and its calibration belongs to deployment, not to
this record contract.

### 3.5 Escalation store

An escalation is a durable advisory request for a scarce resolver: a frontier
model served through an adapter, a specialist oracle, or a human judge. It is
not a blocking call and not a chat thread. It carries:

- escalation id, revision, state (open, answered, expired, withdrawn);
- task and claim references, root task and run id for accounting;
- trigger from a closed set emitted by tools and checks: tool failure or
  non-convergence, disagreement between valid results, measured
  out-of-distribution input, retry limit reached, or another policy-declared
  signal;
- bounded typed question, evidence digests, attempted steps, and the exact
  decision or field the resolver must return;
- budget and token bucket tags, submitter identity, timestamps, and lease or
  expiry policy;
- on resolution, a reference to the resolver identity and to the new claim,
  attestation, or result record created from the answer.

Rules:

- Self-reported confidence is not a trigger. Only a signal emitted by a tool,
  checker, or policy rule can open an escalation.
- Submission is advisory. After an accepted submission the producer continues
  or relinquishes the task; no worker waits on resolution.
- Resolution authority comes from the resulting record and its validation. The
  escalation text is not a state transition.
- Submission checks a token bucket for the producer and for the root task
  subtree, and the resolver's frontier budget. An accepted escalation is
  durable and is not lost. A refused submission returns backpressure and a
  retry time; the task continues unaffected.
- A resolved escalation that returns a natural-language answer produces no
  state until an adapter validates it into a claim record or an oracle
  attestation under the normal rules.

## 4. Content addressing and provenance

Content addressing has two jobs: deduplication of immutable evidence and stable
references between records. It is not a claim of truth. Two writers that record
identical canonical record bytes share one record. Two records with different
provenance remain distinct even if their statements match. There is no separate
producer set attached to a digest: producer identity, time, and provenance are
fields inside the canonical record, so a digest names exactly one complete
record. Result bytes are deduplicated separately by artifact digest.

The digest is always computed by the store on write from the canonical record
or artifact bytes. Producers do not supply trusted digests or sizes. An
existing record with the same digest is verified against its stored bytes and
returned; a mismatch raises an integrity error rather than overwriting the
stored copy. These rules match the artifact contract.

Provenance for a claim or verified result includes producer identity, task id
and revision, all input digests, the method or tool identity and version, the
parameters digest, the oracle or resolver identity when applicable, and the
creation time. A result without provenance is invalid and cannot be used as a
dependency or promoted. Locators such as URIs are hints for retrieval and are
never trusted for content identity; content is trusted only after digest and
size verification.

Record digests and artifact digests are separate domains, as stated in
section 3.1. A record digest names complete canonical record bytes, including
provenance. An artifact reference carries the digest of stored content bytes.
A record references artifacts by artifact reference, or by artifact digest
together with byte length and media type, so large results never appear inline
in coordination records. A bare artifact digest without byte length and media
type is not a valid reference.

## 5. Bounded reads, consumer width, and backpressure

Every read operation has a bound: a predicate, a limit on returned records, a
byte limit on the response, and a cursor or snapshot revision. An unbounded
list or a "read all" operation is not part of the contract. The mailbox core
provides point lookup (`get`) and filter lookup (`list_messages`, unbounded)
ordered by insertion; it defines no subscription cursor and no snapshot
isolation. This
ADR assigns cursor stability and per-page snapshot semantics to the future
subscription/consumption layer as its own requirement: that layer advances its
cursor with the response and must read each page from one declared revision so
a consumer sees a stable view for that page. Limits apply to the full encoded
row, including metadata and provenance, not only to the body or summary.

There is no broadcast write or fanout read. A record is addressed to a
recipient, task, run, or predicate, and each consumer advances its own cursor.
A wake or notification is a hint that a bounded read may find work; it is not
delivery and does not carry the record payload.

Each task declares its consumer and admitted width. The width is either a
count per consumer cycle or a top-k list where the ranking itself is the
product. In the second case the task declares the ranking rule and the metric
for top-k quality. Candidate records that exceed the admitted width stay with
the producing task or claim store and are not delivered to the downstream
consumer. A producer cannot increase its own width; a wider delivery requires a
new task revision from the consumer side.

Backpressure is a first-class result. When a bounded queue, consumer stream, or
row budget is full, admission returns backpressure with a retry hint. Records
that were already accepted remain durable. For the future subscription layer,
cursor advancement and inbox enqueue must commit in one transaction so a
partial-page failure cannot skip records. This restates the requirement behind
P0 review finding H-1 for v1; the mailbox core itself has no cursor, and the
v0 delivery layer where H-1 was observed is not carried into v1.

## 6. Budgets and token buckets

Two mechanisms bound scarce resources:

- A **budget** is a finite quota over a defined period or run, for example
  total oracle calls, frontier calls, stored bytes, or admissions.
- A **token bucket** bounds rate and burst for the same scopes. Capacity and
  refill rate are policy values.

Both are stored in the durable database and checked and debited in the same
transaction as the transition being admitted. Time comes from the same
injectable clock as the mailbox. The mailbox contract keeps its assumption
that this clock does not move backward for lease and expiry correctness. The
budget layer adds one own guard: it clamps a negative elapsed interval to zero
before refilling, so a backward clock step cannot create tokens or erase a
debit. That guard does not relax the mailbox's non-decreasing-clock assumption
for leases.

The minimum scopes are producer or agent identity, root task subtree, run,
oracle, and consumer. Every task and escalation records its root task and run
id so subtree accounting is possible. Chargeable operations include at least
task admission, escalation submission, oracle invocation, frontier call, and
production of records or artifact bytes. The check applies every bucket that
matches the operation. A per-agent bucket alone is not sufficient because a
single subtree can otherwise drain the shared pool.

An exhausted bucket refuses admission with backpressure. It does not drop
accepted work, block a worker, or silently discard an escalation. Existing
open escalations and accepted records remain. Retry timing is policy and is
reported to the caller.

All rates, capacities, quotas, and units are deployment policy. This ADR sets
no default numeric values. The units used for frontier and oracle resources
(calls, tokens, seconds, or cost) and the reporting of actual usage by adapters
are fixed when the first implementation is reviewed.

### Oracle and consumer admission

The scarce resource is the oracle or the consumer, not the pool of agents. A
task names its oracle and consumer, and admission checks three facts before the
task becomes claimable: the named oracle has capacity under its budget and
bucket; the consumer can accept output within its declared width; and the
task's expected duration estimate or declared cost class, converted to a
duration bound by policy, fits before its deadline. The duration input is
required on the task record (section 3.2). The estimate is advisory: the
deadline and lease remain authoritative if actual duration exceeds it. A task
that cannot finish is refused with backpressure instead of occupying a lease
or producing output for a consumer that cannot take it. Long jobs and short
jobs may be separated into different oracle pools or capacities, and idle
workers claim eligible work from the shared task store. Binning by expected
cost, work stealing, duplicate-cost avoidance, successive halving, and pool
assignment are scheduler policies over these records. They do not add a
scheduler process to the core.

## 7. Five coordination patterns

A pattern describes how tasks relate. Every pattern uses the same record
invariants: typed records, lease and fence, bounded reads, budgets, oracle
attestation, and provenance. A run may combine patterns, for example a
verifier-gated lane next to a blackboard lane. The pattern is declared on the
run or task, and switching pattern is a task graph change, not a new service.

| Pattern | Record shape | Fits when | Failure to guard |
| --- | --- | --- | --- |
| P1 bag-of-tasks | Independent tasks in one task store; workers claim and steal eligible tasks | Work can be listed or generated in advance and is independent | Stragglers covered by lease expiry and reassignment; admission caps idle work |
| P2 verifier-gated | Generation task produces claims; oracle attestation gates promotion to verified results | Verification is much cheaper than generation | Oracle saturation covered by admission tied to oracle budget and bounded pending queue |
| P3 hierarchical | Parent and child tasks with dependency edges, deadlines, and a stored barrier over child terminal states | Work splits recursively and results combine | One subtree overrunning is cut by child deadline; barriers advance on terminal failure |
| P4 islands with migration | Partition labels on tasks and claims; migration records name source island, target island, and selected record digests | Search landscape is rugged and scores are noisy | Migration rate and selection are budgeted and recorded; provenance keeps origin so collapse onto one design is measurable |
| P5 blackboard | Shared claim registry; claims visible before verification; discrepancy claims require an independent attempt | Search is open-ended and duplication is the main waste | Unchecked claims stay marked unverified and carry no authority; refutation gate filters setup errors |

Pattern-specific mechanisms from the lecture, such as successive halving,
island migration cadence, random-edit ablation, or audit sampling rates, are
policies over these records. They are not mandated by the record contract.

## 8. Frontier-model boundary

Mansio core is not a model manager. It contains no model registry, provider
configuration, prompt store, model router, agent launcher, or step loop. The
lecture's split between a local model doing inner-loop work and a shared
frontier model doing compilation and judging is one deployment. Mansio does
not encode that split and does not require a local model.

Model calls reach the coordination record layer in two ways:

- As a resolver of an escalation, behind an adapter that holds an accepted
  escalation and returns a typed answer.
- As an oracle or judge behind a registered oracle identity when the
  deployment configures it for a task acceptance rule or compile step.

For either way, the request and response bytes are artifacts referenced by
digest in provenance. The adapter reports the model identity, version,
parameters relevant to interpretation, and usage against the relevant budget.
Prose in a model answer does not become a task, claim, or verified result by
itself. An adapter or validator must produce a schema-valid record, and a
judge's verdict is an attestation under the active profile's grade rules: in
the default profile a model judge is proxy grade c unless its error is
calibrated over a declared range (numerical grade b), and never deductive
grade a without a deterministic checker.

Sparsity of frontier calls is achieved by record semantics and policy:
escalation triggers come from tools and checks, submissions pass token buckets
and budgets, and task acceptance cannot require a frontier judge per inner-loop
step unless the task explicitly declares that oracle and budget. Core does not
schedule, batch, cache, or route model calls.

## 9. Lecture assumptions and universal Mansio requirements

The deck mixes general semantics with assumptions about one experimental
setting. Only the second column is normative for Mansio.

| Topic | Lecture assumption (non-normative) | Mansio v1 requirement |
| --- | --- | --- |
| Population and time | 10^5 agents, about 3 hours, shared scarce frontier model, local model near 30B parameters | No fixed scale, model, or wall clock. Records and bounds must work across a single local SQLite database and future backends under `MIGRATION.md` |
| Frontier call budget | About 10^2 to 10^3 compile calls and 10^4 adjudications per run, about 0.1 per agent | Model calls only through registered oracle or escalation adapters, with budget and bucket checks. No numbers fixed |
| Records | Four named stores, plus an oracle scheduler and escalation bus | Four logical record roles in one durable store; no required service or scheduler process; physical layout is an implementation choice |
| "Never chat" | Informal phrase contrasting typed records with free-text chatter | Control fields are typed and validated; descriptive text is bounded and non-authoritative; no parsing of prose for decisions |
| Verification ratios | V/G around 10^-3 for Lean, 10^2 for ML-potential to DFT, unbounded for wet lab | Every task declares an acceptance oracle or is explicitly a non-verifying proposal task. The ratio guides pattern choice and admission policy, not record validation |
| Oracle grades | Deductive, numerical, proxy, with scenario-specific reliability | Profile-defined grade values with declared promotion rules; the default v1 profile names deductive (a), numerical (b), and proxy (c), requires registration and range checks, forbids proxy promotion, and mandates audit of proxy filters. Specific method validity is deployment evidence |
| OAY | Formula and thresholds below 1%, 1 to 10%, above 10% | Optional run metric reported from records: agent-hours yielding a new oracle-attested result over total agent-hours. It is a reporting definition, not a health gate in core |
| Output width | Wet lab 10^3 assays per month, beamline 10^2 per cycle, database effectively unlimited | Consumer width must be declared on tasks and enforced at delivery; values are consumer policy |
| Pruning asymmetry | False negatives below 1% at up to 10x oracle calls | Proxy pruning must record an audit plan and measured false-negative estimate; threshold and multiplier are policy |
| Scheduling | 4,000 nodes feeding about 3,000 DFT slots; bin pools by duration; successive halving | Admission is bounded by named oracle capacity, consumer width, and deadline feasibility; pools and allocation algorithms are policy, and no scheduler daemon is required |
| Pattern selection | Five named patterns for specific scenarios | All five shapes must be expressible on the same records; selection is run policy |
| Tuning parameters | 15 minute migration, 10% random audit, 10% random edits, 10 to 20% random plate, k retries | These are policy values, not schema constants or defaults |
| Evidence status | Thought experiments and worked cases; not completed runs | This ADR cites design constraints only. No empirical claim is imported from the deck |

Deployment policy values that must stay configurable: bucket rates and burst,
quotas, audit sampling rates, retry and attempt limits, lease and escalation
expiry, retention periods, oracle registry and validation ranges, consumer
widths, top-k rules, enabled escalation triggers, and pattern selection.

## 10. Relationship to existing v1 work

The mailbox core from PR #594 remains the message transport and state machine.
A mailbox message carries the sender, recipient, timing, and a reference to a
record digest, not the semantic payload that controls work. Message identity,
delivery state, and ACK answer "was this envelope delivered to a live reader".
The mailbox core has no subscription cursor; the future subscription layer owns
cursors as stated in section 5. None of these answer "is this claim
verified". Record identity and attestation answer the second question. Record
tasks do not reuse a mailbox message as their state row.

The artifact contract from PR #595 supplies the content reference shape for
result bytes. A verified result references artifacts with digest, size, and
media type; the record digest is a separate digest over canonical record
content. The optional local CAS can store result artifacts behind that
reference once gate 4 passes.

The P0 review findings are implementation preconditions for later record work:

- H-1: cursor movement and enqueue are transactional; no skipped record on
  backpressure. In the P0 prototype the cursor lived in the v0 delivery layer;
  in v1 the subscription/consumption layer owns that transaction as required
  by section 5.
- H-2: wake coverage is defined at emission, with lease renewal for slow
  emitters.
- H-3: processed and ACK mutations check the delivery owner generation or a
  fence token; stale consumers cannot complete barriers.
- M-1: byte bounds cover whole rows including metadata; outstanding delivered
  or unacked rows are bounded.
- M-2: barriers have a terminal cancellation or failure transition; dead
  members do not block dependents.
- M-3: new tables are namespaced and versioned; no v0 package imports and no
  wholesale merge of the v0 prototype.

These findings are not fixed by this ADR. Any implementation that uses the
mailbox with this record layer must resolve them under `MIGRATION.md` gate 2.
For row bounds, the record write path rejects over-size coordination records
and the mailbox owns the full-row bound for message and delivery rows.

## 11. Consequences

Benefits:

- Duplicate claims, results, and escalations deduplicate by content, which
  reduces wasted oracle and model calls.
- Every verified result has an auditable chain from inputs through provenance
  and attestation, and rejected or inconclusive checks remain visible.
- Bounded reads, widths, quotas, and buckets make load and cost predictable per
  producer, subtree, oracle, and consumer.
- The same storage and invariants support all five coordination patterns, so
  tooling and tests are shared.
- Model choice remains outside the core, so deployments with different runtimes
  or no frontier model use the same semantics.

Costs and risks:

- Typed record schemas and canonicalization need governance and versioning
  discipline.
- Agents and adapters must emit records rather than raw messages for
  coordination work.
- A misconfigured oracle registry can accept wrong results. Registration,
  version pinning, and range declaration are security-relevant configuration.
- Proxy filters still invite optimization against the proxy. The audit record
  makes this measurable but does not remove the need to run audits.
- Bounded delivery can surface backpressure to producers. This is intended and
  must be surfaced honestly rather than buffered without limit.
- Retention and provenance interact: a verified result or claim may outlive the
  artifact it points to. Retention policy must account for record references.

Rollback:

- This change is documentation only. Rejecting or reverting it returns the
  repository to the previous `main` state with no schema or runtime impact.
- A later implementation should keep each store in a namespaced, versioned
  schema so it can be disabled or removed without affecting the mailbox or
  artifact modules.

## 12. Alternatives considered

- **Free-text channels with an LLM parser at read time.** Cannot deduplicate
  content, makes control fields depend on prompt behavior, is far larger than
  the facts it carries, and lets agents act on unchecked prose. Rejected.
- **Separate services for each store or an escalation bus daemon.** Violates
  the v1 baseline against a mandatory always-on orchestrator and adds failure
  modes without semantic benefit. Rejected; logical separation in one
  transaction model is enough.
- **A global LLM manager in core.** Couples storage semantics to model
  providers, routing, and prompts, and creates a central bottleneck. Rejected;
  model access stays behind oracle and escalation adapters.
- **Store results and oracle verdicts only.** Loses the claim and refutation
  trail, makes proxy auditing impossible, and hides unverified work. Rejected.
- **Use agent confidence, votes, or duplicate agreement as verification.**
  Correlated errors and shared models make agreement weak evidence; confidence
  is not calibration. Rejected.
- **Mutate claim status in place.** Breaks auditability and creates races with
  concurrent readers. Rejected; status is derived from immutable attestations
  and supersessions.

## 13. Open questions for review

1. **Envelope schema details.** Should the canonical envelope be fixed in a
   follow-up ADR before any implementation, including timestamp units, digest
   algorithm agility, and how domain claim schemas are named and versioned?
2. **Physical layout.** Is one namespaced `records` table with a record kind
   preferred over four tables, given versioned schema ownership and the
   mailbox's namespacing rule?
3. **Attestation placement.** Should reject and inconclusive attestations live
   alongside accepted results in the verified-result store, or in a separate
   evidence table that the verified-result view reads?
4. **Retention coupling.** What happens to a verified result whose artifact or
   input record has expired? Should the reference become unresolvable, mark
   the result stale, or require renewal before expiry?
5. **Oracle trust bootstrap.** Who may register an oracle admitted for
   acceptance (grade a or b in the default profile), how are versions rotated,
   and how are validation ranges updated without rewriting historical
   attestations?
6. **Independence for refutation.** How should producer identity and runtime
   lineage be recorded so an "independent attempt" for P5 cannot be supplied
   by the same compromised or shared context? Authentication itself is outside
   this ADR.
7. **Migration selection authority.** In P4, who or what selects the migrated
   records, and should the selection ranking be recorded as a claim with
   provenance rather than implicit scheduler state?
8. **Budget units and reporting.** Should frontier and oracle usage be charged
   in calls, tokens, time, or cost, and which adapter must report actual usage
   for reconciliation against the admitted charge?
9. **Refused escalation behavior.** On bucket exhaustion, is refusal immediate
   with retry-after only, or may a policy allow replacing an older open
   escalation from the same task? This affects accounting and fairness.

## 14. Verification expectations for later implementation

This ADR has no test suite because it changes documentation only. A future
implementation that claims conformance to this ADR should demonstrate at
least:

- writing identical immutable content twice yields one record and one digest;
- a record with missing provenance or an unknown field is rejected;
- a stale revision or fenced task claim is rejected;
- a non-promoting proxy attestation (c in the default profile) cannot create a
  verified result;
- a numerical attestation (b in the default profile) outside its validated
  range cannot create a verified result;
- conflicting accepted attestations mark the claim contested without a vote;
- a read without a limit or over the byte cap is refused or bounded;
- output beyond the consumer width is not delivered to that consumer;
- an over-bucket escalation submission returns backpressure, leaves the task
  running, and does not remove accepted escalations;
- one root subtree exhausting its bucket does not block another subtree;
- a terminal task failure releases a dependent barrier;
- a frontier resolver call occurs only through an escalation or a registered
  oracle record, and its answer has no effect until validated into a record.

## 15. References

- `README.md`, `MIGRATION.md` on v1 `main`.
- Lecture deck "105 Agents for a Few Hours: What actually fits", 40 slides,
  2026-11-21. Slides 1-17 and 33-36 cover tests, records, patterns, and the
  report metric; slides 18-32 apply them to worked cases.
- `reviews/2026-12-19-p0-agentabi-coordination-review.md` (PR #588).
- `design/ARTIFACT_CONTRACT.md` (PR #595).
- `docs/mailbox.md` (PR #594).
