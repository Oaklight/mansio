# Overlapping agent–project coordination model (N2)

Status: **research model with formal lambda10 outcome (2026-12-25)**.  The
implementation in `research/overlap_model/` is an opt-in guard and harness;
`src/mansio_v1` is unchanged.  The formal outcome and preserved negative
results are in `docs/research/N2_OVERLAP_OUTCOME.md`; offline unit/probe
results remain development evidence.

## 1. Scope and claim boundary

This model addresses the disclosed limitations of static membership,
process-local single-flight, unscoped cross-project `requires`, and missing
resource accounting.  It does **not** claim that overlapping membership,
multiple team membership, leases, round-robin scheduling, or dependency gating
are novel.  The bounded contribution is an explicit model, an opt-in durable
research guard, and matched/negative characterization.

Logical agent identities are not necessarily real model instances.  A worker
process may host one or more logical agents; the single-flight scope below is
the logical identity, not the OS process.

## 2. Entities and relations

- **Agents `A`**: durable logical identities.  Worker processes `W` execute
  claims for those identities.
- **Projects `P`**: independent task namespaces/DAGs.  A task has one
  `project_id`; task IDs are globally unique within a queue database.
- **Membership `M ⊆ A × P`**: active authorization edges.  Membership rows have
  an active flag and revision.  `join` activates an edge; `leave` disables
  future claims.  Leaving does not retroactively invalidate an already live,
  fenced claim, which may finish or release.  Rejoining requires a new claim.
- **Tasks and DAGs**: each project has tasks `T_p` and dependency edges
  `requires ⊆ T_p × T` (the model permits an explicitly declared cross-project
  edge; ordinary intra-project edges stay in `T_p`).  A task is ready only when
  every dependency satisfies the contract in §4.
- **Release edges and artifacts**: an edge `(producer, consumer, artifact_id)`
  is a durable declaration, not an implicit consequence of a cross-project
  `requires`.  An artifact has content, a SHA-256 digest, producer/consumer
  scope, and an optional expected digest declared by the edge.
- **Ownership**: each task has `status`, `owner`, `attempt`, `fence`,
  `revision`, `claimed_at`, and `lease_until`.  A claim receipt contains the
  task, owner, fence, revision, attempt, and lease expiry.  A separate durable
  agent-claim row binds an agent identity to at most one live task.
- **Single-flight scope**: one live claim per agent identity across **all**
  projects and worker processes.  It is not merely per project or per thread.
- **Resources**: declared capacities include per-project active-claim slots,
  the agent slot (one by single-flight), and optional named scarce resources
  such as `oracle` or `write_admission`.  A task may name one resource.  A
  capacity is checked in the claim transaction; it is not a client-side hint.

## 3. State transitions and atomicity

The task state machine is:

```
pending --claim--> claimed --ack--> acked
   ^                |
   +----release-----+
   ^                |
   +----expiry-----+       (attempt < max_attempts: pending; otherwise dead)
```

A claim transaction performs, in order:

1. recover expired claims;
2. if membership enforcement is enabled, require an active `M` edge for the
   requested `(agent, project)`;
3. if durable single-flight is enabled, require no unexpired agent-claim row;
4. select a pending task in the requested project and verify all dependencies;
5. check project and named-resource capacities;
6. update the task and insert the durable agent-claim row in the same
   `BEGIN IMMEDIATE` transaction.

A denied or busy claim returns `None` and does not consume an attempt or expose
a task payload.  There is no fallback to an in-memory membership list or a
process-local lock when durable enforcement is requested.

`done` and `release` require the exact current owner, fence, revision, and an
unexpired lease.  In durable single-flight mode they also require the matching
agent-claim row.  ACK releases the agent slot and atomically publishes any
declared release artifacts.  Expiry recovery requeues or dead-letters the task
and removes its agent-claim row.  Stale resume therefore cannot ACK or release
a newer claim.

## 4. Dependency-scope and release-edge contract

- A same-project dependency is satisfied only by an ACKed dependency in that
  same project.
- A cross-project dependency with no declared release edge remains pending and
  is never made runnable by a global ACKed-ID lookup.  It is reported as
  `undeclared_cross_project_blocked` when encountered.
- A declared edge requires the producer to be ACKed **and** its artifact to be
  present and digest-verified.  `done(..., artifacts={artifact_id: value})`
  publishes the artifact in the same transaction as the producer ACK.  Missing
  or incorrect artifacts reject the completion without committing it.
- The artifact body is not inserted into the consumer task payload.  Reading a
  released artifact requires membership in the consumer project and an exact
  declared edge; it does not grant access to the producer's private task
  payload.
- Declaring an edge after a producer was ACKed does not synthesize an artifact;
  the consumer remains blocked.

## 5. Invariants

1. **Single owner:** at most one live claim owns a task at a time.
2. **Fenced stale rejection:** owner/fence/revision/lease checks reject stale
   ACK, release, and renewal attempts.
3. **Membership-gated claim:** with enforcement enabled, a non-member cannot
   claim through the guard's public `claim` API; legitimate active members can.
4. **Cross-process single-flight:** two processes using one agent identity
   cannot concurrently hold live claims when durable single-flight is enabled.
5. **Project isolation:** claims are project-scoped; undeclared cross-project
   dependencies do not become runnable; artifact reads are consumer-scoped.
6. **Dependency ordering:** a task is claimed only after all dependencies meet
   their declared readiness contract.
7. **Resource conservation:** active claims never exceed a declared project or
   named-resource capacity.
8. **Durability/fail-closed schema:** membership, ownership, edges, artifacts,
   and capacities are SQLite-durable; an unversioned/incompatible schema is
   rejected rather than adopted.
9. **Crash recovery/liveness:** lease expiry permits requeue/dead-letter and
   release of the agent slot; a released task can be claimed again.
10. **Artifact integrity:** published content is SHA-256 verified and cannot be
    read outside its declared consumer/membership scope.

## 6. Failure model and assumptions

- **Crash-stop:** a process may die after claiming or during work.  Its lease
  expires; a later claim recovers the task and agent slot.  Side effects outside
  this database are not made exactly-once by this model.
- **Pause/stale resume:** a paused worker may resume after expiry or takeover;
  old receipts are fenced and cannot commit.
- **Membership change:** leave blocks new claims but permits an existing live
  claim to finish/release.  Membership replacement is rejected while a task is
  claimed.
- **Infrastructure failure:** SQLite lock/busy errors are bounded and surfaced;
  there is no silent fallback.  A malformed or unversioned schema fails closed.
- **Assumptions:** SQLite WAL and a coherent clock are available; logical agent
  identities are authenticated by the caller; leases cover expected work;
  no Byzantine task payload can bypass the transaction checks.  Multi-host
  shared-database semantics, external CAS durability, and real model/provider
  failure behavior are outside this bounded model.

## 7. Non-goals

No claim is made about model quality, token cost, provider fairness, universal
scheduling optimality, or novelty of known membership/lease mechanisms.  The
guard does not integrate itself into production `MailboxQueue`, execute an
external oracle, implement dynamic task spawning, or provide a multi-host
distributed transaction system.  Production integration requires a separate
coordinated change and compatibility decision.

## 8. Mapping to disclosed flaws and prior limitations

| Disclosed limitation | Model/implementation response | Verification and remaining boundary |
| --- | --- | --- |
| Static membership / D7 | Durable active `M` rows, join/leave, membership check in claim transaction | `test_membership_is_durable_and_fail_closed`; membership probe. Production mailbox remains unchanged. |
| Process-local single-flight / D8 | Durable agent-claim row, scoped to identity across projects/processes | forked-process probe; process-local control intentionally permits a second claim. |
| Unscoped cross-project `requires` | Same-project ACK rule plus explicit release-edge/artifact contract | dependency probe; undeclared edges stay blocked and private payloads are excluded. |
| No resource model | Declared project/named-resource capacities checked atomically | capacity unit test; no external oracle is simulated in the core workload. |
| Fairness/tail/CPU negative evidence | Preserve prior results and use matched controls; do not post hoc rescue | `research/rq2_matched_baseline/README.md` and `docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md` retain H3 falsified and CPU/tail evidence. |

## 9. Related work and non-novelty

The issue's related-work set includes multiple team membership (O'Leary 2011),
resource-constrained multi-project scheduling (Browning 2010), Temporal
per-tenant fairness keys/weighted round robin, Linear team-access sets, Orcha
(durable per-agent single-flight lease; unreviewed), MPAC (claim
supersession/takeover and stale-state rejection), epoch fencing/idempotent
delegation, Agensh/DeLM/ScaleMAS shared queues/stores, and AOS-Bench concurrency
findings.  These establish that overlapping membership, leases, and related
scheduling problems are known workload/operations concerns.  No first-of-kind
claim is made here.

## 10. Evidence status

Offline targeted tests cover membership, cross-process single-flight, stale
fencing/recovery, dependency scope, verified release artifacts, resource caps,
and matched smoke arms.  The frozen protocol subsequently ran on lambda10 in
coord-core slot `n2-725-41a3589a`; H_N2.1–H_N2.4 are supported there, with
60 trials and no early stop.  See `docs/research/N2_OVERLAP_OUTCOME.md` for the
raw references, hashes, preserved Python 3.10 preflight failure, and negative
fairness/performance results.  Existing negative fairness/H3, CPU, wait/tail,
and bursty results are preserved and are not rewritten.
