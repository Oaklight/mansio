# L2 delivery/scheduling (`mansio_v1.scheduler`, `mansio_v1.elastic`)

Layer 2 sits between the L1 SQLite mailbox (`docs/mailbox.md`) and L3
collaboration/runtime (`docs/runtime.md`). It owns task/agent specs,
dependency-aware claiming, project routing, per-agent round-robin fairness,
single-flight worker loops, and a thin `MailboxQueue` adapter.

## L1 boundary

`src/mansio_v1/scheduler.py` calls only public `Mailbox` methods:
`enqueue`, `recover_expired`, `list_messages`, `claim_specific`, `ack`, and
`release`. It never issues SQL, never imports `fcntl`/`research.*`, and never
defines `FlockQueue`. Static guards in `tests/test_architecture_boundaries.py`
enforce those rules on every test run.

## Claim and fencing contract

- `MailboxQueue.claim(agent, project)` requires an explicit non-empty
  `project_id` (there is no implicit `P1`-`P3` fallback). It recovers expired
  claims only when `Mailbox.has_expired_claims` reports one, pages pending
  messages with the read-only `peek_pending`, checks readiness (all `requires`
  ids are already `acked`) with set-based `acked_ids` lookups of just those
  ids, and claims the first satisfiable message with `Mailbox.claim_specific`
  (re-validated under the write lock; a lost race moves to the next ready
  candidate). An idle poll takes no write lock and its cost does not depend
  on acked history. Tasks whose dependencies are not ready stay
  untouched (`pending`, `attempt=0`, `fence=0`); all-blocked polling neither
  inflates attempts nor dead-letters work.
- The returned `Task` carries the immutable L1 `Claim` receipt (`Task.claim`).
  `MailboxQueue.done(..., claim=receipt)` and `release(..., claim=receipt)`
  require that receipt (or raise `TypeError`); owner/message/fence mismatches
  raise `PermissionError`, and stale L1 receipts are fenced by the mailbox.
  There is no in-memory lease table acting as the source of truth.
- `BipartiteScheduler` runs one thread per unique `AgentSpec` id (duplicate ids
  are rejected), requires `workers >= projects` across the union of
  `AgentSpec.projects` (otherwise raises `ValueError`), rotates project polling
  order for fairness, and stops early once every worker has been idle for
  `drain_idle_s` instead of sleeping the full timeout.

## Bounded logical-agent execution (`mansio_v1.elastic`)

`ElasticScheduler` is the additive scale path; `BipartiteScheduler` retains the
legacy thread-per-agent behavior for compatibility. Logical agents are async
state machines keyed by stable `AgentSpec.id`, not threads. Every agent has at
most one outstanding claim/work/ACK sequence and rotates across its projects.
The caller supplies fixed `db_workers` and `work_workers`: all claim, ACK,
release, and dependency-read calls use the DB pool, synchronous functions use
the work pool, and async functions remain on the event loop. Synchronous
agents acquire a work slot before claiming and hold it through ACK/release, so
queued calls cannot consume leases while waiting for a thread. All agents also
share `max_inflight` (default `max(8, 64 * db_workers)`), acquired before claim
submission and held through dependency reads, execution, ACK, or release. This
bounds async as well as sync work so a large READY burst cannot expire leases
while waiting for the DB pool. `db()` and
`db_blocking()` expose the same bounded DB route to agent code. Each DB worker
closes its own `MailboxQueue` connection through `close_thread()` during
shutdown; work threads never open mailbox connections through this API.

The readiness object is a structural protocol, not a hard module dependency.
It provides `subscribe(agent_id, project_id)`, async `start()`/`close()`, and
thread-safe `notify()`. Each subscription provides async `wait()` and synchronous
`claim_finished(claimed=...)`. READY and RETRY are hints only and require exactly
one feedback call in `finally`, including claim errors. CLOSED and unknown
statuses fail closed: CLOSED exits without feedback or a claim; unknown statuses
raise before claiming. Successful ACK/release and stale ACK call `notify()` with
no identity so cross-project dependents clear their backoff too. Periodic scans
remain authoritative for missed hints and external producers. The readiness owner never claims, ACKs, releases,
or owns a lease.

Durability is unchanged: `MailboxQueue.claim/done/release` still perform the
dependency checks, FULL-WAL connection setup, atomic fenced ACK, and stale
rejection. No scheduler table, lease map, PRAGMA override, or raw mailbox SQL is
added. A stale ACK is contained rather than retried on the old receipt or
recorded as success; readiness is notified and healthy agents continue.
Infrastructure/fatal errors are collected and raised as `ElasticRunError` after
cleanup. Ordinary function exceptions retain the `error:<exception>` ACK outcome.
SQLite lock/busy `OperationalError` is handled separately: ACK uses at most three
attempts with the same claim receipt and outcome (safe idempotent replay), while
`PermissionError` stale fencing is terminal and never retried. A contended claim
whose `BEGIN IMMEDIATE` fails before a durable claim is a nonfatal empty attempt.
These transient retries are disclosed in `ElasticStats.lock_retries`; exhausting
the ACK budget remains fatal. Mailbox defaults, leases, fencing, recovery, WAL,
and commit semantics are unchanged.

`request_stop()` is thread-safe. Shutdown closes readiness to wake waiters,
releases a newly returned claim before user code if stop won the race, and waits
for running functions to finish their fenced ACK attempt. Agent tasks are not
cancelled to implement shutdown. A function that never returns therefore prevents
`run()` from returning; lease expiry remains the recovery mechanism for process
crashes and ambiguous infrastructure failures. Leases must cover the declared
function duration, as in the existing worker contract.

Deterministic coverage is in `tests/test_elastic.py`: N >> threads, connection
bounds and cleanup, per-agent single-flight, project rotation, cross-project
dependency outputs, synchronous dependency reads on DB threads, graceful ACK,
stop-during-claim release, exact readiness-credit feedback, CLOSED/unknown
status fail-closed behavior, stale ACK rejection with current-owner completion,
and fatal-exception release. Formal latency/CPU/RSS/thread scale evidence is
separate harness work and is not claimed by these correctness tests.

## Research comparator

`FlockQueue` (POSIX file+flock) is research/test-only and lives in
`research/flock_comparator.py`. The deterministic 8-agent/3-project manifest
(`results/manifest.json`, `results/SHA256SUMS`) is generated by
`scripts/gen_manifest.py` and is reproducible byte-for-byte.

## Evidence and limits

- Deterministic path: 17 tests in `tests/test_overlap.py` (8x3 Flock and
  MailboxQueue E2E, dependency/head-of-line/all-blocked behavior, stale
  receipt fencing, release requeue, cross-thread add, single-flight);
  full repo deterministic suite passes with ruff clean and boundary guards.
- Scope: local SQLite deterministic workload only; no model/token/network
  claims. Model-backed scheduler E2E remains gated on an approved healthy
  gateway and was not run in this deterministic change.
