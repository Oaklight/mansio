# Mansio storage contract, backend implementations, and deployment topology

Status: **design clarification + bounded backend-portability experiment
(2026-12-21)**. This document separates three things that earlier drafts
sometimes conflated:

1. **Storage contract** — the backend-independent coordination semantics:
   atomic claim, expiring lease, monotonic fencing, idempotent ACK/replay,
   recovery of expired claims, and (for the additive L1 API) atomic
   release and ACK+successor. These are Mansio's requirements.
2. **Backend implementation** — how a store implements that contract. SQLite
   WAL is the simplest reference implementation used to validate semantics on
   one host. PostgreSQL, MySQL/InnoDB, or another transactional shared store
   can implement the same contract; the contract is not "SQLite-only".
3. **Deployment topology** — where clients and storage run: one process;
   multiple processes sharing a local file; several hosts using a remote or
   shared transactional database; replicated/leader-backed stores. Different
   topologies provide different latency, availability, clock assumptions, and
   failure behavior. A local SQLite file is a valid single-host topology, not
   a claim that Mansio cannot run multi-host.

## Storage contract (backend-neutral)

A conforming backend provides, for named messages with `(id, recipient,
sender, body)`:

- **Idempotent enqueue:** replaying the same id with identical
  recipient/sender/body is a no-op; reusing an id with different content is a
  conflict.
- **Atomic claim:** concurrent claimants for a recipient have at most one
  winner; losers do not consume an attempt or advance a fence.
- **Expiring lease:** a claim carries `owner`, `fence`, `revision`, and
  `lease_until_ms`; expiry makes the claim stale and recoverable.
- **Fencing:** ACK and release require the exact owner, fence, revision, and
  an unexpired lease. A stale same-agent claim cannot ACK/release after
  expiry, reclaim, or release. Replaying a committed ACK is idempotent and
  does not duplicate effects.
- **Recovery:** an expired claim is requeued while below `max_attempts`, then
  moves to `dead`; recovery is lazy on claim in both tested backends.
- **Additive L1 API (SQLite reference and PostgreSQL bounded scope):**
  atomic `release`, atomic ACK+successor (`ack_with_messages`), and a fenced
  transaction seam are part of the target contract. The original loopback and
  core two-host studies covered the core claim/lease/fence/ack/release/replay/
  recovery subset; the H3.6 additive study (`research/backend_contract/README.md`)
  implements and tests `release`, `ack_with_messages`, and
  `fenced_transaction` on PostgreSQL plus the SQLite reference. The H3.7
  study extends the bounded subset to `claim_specific`, `renew`, and
  `supersede` with cross-host renewal, takeover, supersession, and
  ambiguous-commit checks. Remaining query/recovery APIs (list/scan,
  explicit `recover_expired`) and schema migration are not covered.

The contract requires linearizable/transactional conditional updates for the
same message/recipient key. How that is achieved is backend-specific (for
example SQLite `BEGIN IMMEDIATE` serialization, or PostgreSQL transactions
with row/advisory locks or compare-and-swap).

## Reference backend: SQLite WAL (single-host)

The current `src/mansio_v1/mailbox.py` uses one SQLite file in WAL mode,
`synchronous=FULL`, owner-only permissions, and `BEGIN IMMEDIATE` per state
transition. It validates the contract semantics locally. Its limitation is
topological: a local SQLite WAL file is not a remote/shared multi-host
database. That limitation must be stated as **the scope of this backend and
its evidence**, not as a Mansio architectural limit.

## Alternative backend experiment: PostgreSQL (shared database)

`research/backend_contract/pg_backend.py` implements the same core contract
against PostgreSQL 16 using per-recipient transaction-scoped advisory locks,
row locks (`SELECT ... FOR UPDATE`), and ordinary SQL transactions. The same
pytest contract suite (`test_backend_contract.py`) runs against:

- `SqliteReferenceBackend` (the real `Mailbox` from `src/mansio_v1/`), and
- `PgBackend` (PostgreSQL 16.16 in a local loopback container with minimal
  resources).

Both passed all six contract tests in the bounded study (12 passed combined;
`results/contract_study.json` records the exact run). This is honest evidence
that the storage contract is portable to a shared-database backend; it is
**not** evidence of production multi-host deployment, network partition
tolerance, cross-datacenter latency, clock-skew behavior, or sustained load.
The original PostgreSQL test ran on loopback against a local container. A
later bounded two-host LAN study (`research/backend_contract/README.md`, RQ3
H3.5) ran the same core contract tests from both monolith and buttercup
against one shared PostgreSQL 16 container on monolith, plus cross-host
claim/fencing/SIGKILL/session-termination scenarios. The H3.6 additive study
extends this to `release`, `ack_with_messages`, and `fenced_transaction`
with cross-host failure injection (SIGKILL, session loss, uncertain commit,
stale fencing). The H3.7 study adds `claim_specific`, `renew`, and
`supersede` with cross-host race, lease renewal/takeover fencing,
supersession, and committed-then-SIGKILL ambiguous-commit cases. The H3.8
study adds lost-response committed `release` and FIFO `claim`, PostgreSQL
successor-advisory-lock expiry contention for `ack_with_messages`, and
cross-host release-vs-ACK mutual exclusion. The H3.9 study adds post-expiry
ACK replay, fenced-transaction replay with duplicate-key negative control,
renew-vs-ACK contention, and a bounded loopback TCP-cut fault with PostgreSQL
server and all clients on separated hosts. These remain bounded subsets:
no shared CAS/effect journal, no failover/partition/replication/clock-skew/
sustained-load evidence, and no production claim.

## Deployment topology matrix

| Topology | Reference backend | What is validated | What remains untested |
| --- | --- | --- | --- |
| One process / threads | SQLite WAL file | #606 deterministic DAG, crash/stale, fair baseline | model-scale loads, long horizon |
| Multiple local processes | SQLite WAL file | #604 crash subprocess, #608/#605 tests | multi-host, network partitions |
| Remote/shared DB (several clients, loopback) | PostgreSQL 16 experiment | core contract conformance (6 tests; 12 combined) | multi-host deployment, failover, sustained load |
| Two-host LAN shared DB (monolith + buttercup) | PostgreSQL 16 temporary container on monolith over TCP | core contract from both hosts (6+6 tests), cross-host claim race (48 claims, 1 winner/round), SIGKILL + session-termination lease reclaim, cross-host fencing, idempotent replay (`results/multihost_study.json`); H3.6 additive `ack_with_messages`/`release`/`fenced_transaction`, cross-host rollback/visibility, SIGKILL open/commit, session-loss timeout, stale fencing (`results/additive_study.json`); H3.7 `claim_specific` race (48 claims, 1 winner/round), cross-host `renew`/takeover/`supersede`, ambiguous-commit SIGKILL markers (`results/lease_study.json`); H3.8 lost-response committed `release`/FIFO `claim`, successor-lock expiry contention, release-vs-ACK race (`results/ambiguity_study.json`); H3.9 post-expiry ACK replay, fenced replay, renew-vs-ACK race, bounded loopback TCP-cut fault (`results/replay_fault_study.json`, initial harness failure preserved) | remaining query/recovery APIs and schema migration, L2/L3/CAS/journal multi-host support, network partition, packet loss/blackhole/timeout injection, failover/replication/split-brain, clock-skew injection, sustained load |
| Multi-host production topology | not provided by local SQLite | design requirements only | all production claims remain unverified |

## Requirements for a multi-host backend

Any multi-host backend must provide atomic conditional transitions for a
recipient/message key, durable commit before ACK visibility, monotonic
per-message fencing, lease time from a defined clock source (DB server clock
or bounded-skew leases), and idempotent replay handling. Deployment must
choose consistency/availability tradeoffs and test clock skew, failover,
network partitions, and contention explicitly. Until broader topology,
failure, and parity evidence exists, claims stay scoped to the single-host
SQLite reference, the loopback PostgreSQL portability study, and the bounded
two-host LAN PostgreSQL core-contract study.

## Portability gaps and multi-host experiment plan

The loopback PostgreSQL subset is a portability existence proof, not a
multi-host deployment result. Current gaps are recorded with the RQ3 H3.3
study in `research/rq3_longhorizon/README.md`:

- **Backend parity:** the H3.6 bounded subset covers `release`,
  `ack_with_messages`, and `fenced_transaction` on PostgreSQL, the H3.7
  subset adds `claim_specific`, `renew`, and `supersede`, H3.8 covers
  lost-response committed `release`/FIFO `claim`, successor-lock expiry
  contention, and release-vs-ACK mutual exclusion, and H3.9 covers
  post-expiry ACK replay, fenced replay, renew-vs-ACK contention, and a
  bounded loopback TCP-cut fault with separated server/client hosts, matching
  the SQLite reference for tested cases. Remaining query/recovery APIs
  (list/scan, explicit `recover_expired`), schema migration behavior, and
  L2/L3/CAS/effect-journal integration are still not implemented or tested on
  PostgreSQL. The PostgreSQL error-order alignment means stale old receipts
  after another owner's ACK can report `ContractStale` instead of the earlier
  `ContractInvalid`; see `research/backend_contract/README.md`.
- **Clock authority and lease semantics:** the SQLite reference uses its local
  caller clock, while `PgBackend` takes lease time from PostgreSQL server
  `clock_timestamp()` (so the two-host study did not use client clocks for
  lease decisions). A general multi-host backend still needs an explicit
  time-source contract and clock-skew/failover tests; client clock skew was
  not injected in the bounded study.
- **Network and failover faults:** dropped connections, ambiguous ACK,
  transaction retry/serialization errors, failover, replication lag,
  partition/split-brain, and fencing-epoch takeover are untested.
- **Locality of CAS and effect journal:** `LocalCas` and the worker's
  SQLite effect journal are local to one host; remote artifact handoff and
  cross-host crash/resume need shared, access-controlled storage or explicit
  cross-host fencing.
- **Concurrency and operations:** deterministic lock ordering/deadlock tests
  under real latency, auth/TLS, pooling, backup/restore, and sustained load
  are not covered.

Next bounded experiments after the H3.9 replay/fault subset: cover the
remaining query/recovery APIs and schema migration tests, test shared-ish
CAS/effect-journal boundaries, clock-skew injection, network partition,
packet loss/blackhole/timeout injection, failover/replication, and sustained
load with pre-registered stop conditions and no Lambda10/production load.
Until that evidence exists, claims remain scoped to single-host SQLite WAL,
loopback PostgreSQL, and the bounded two-host LAN core + additive/lease/
ambiguity/replay-fault contract studies; no full distributed guarantee is
claimed.
