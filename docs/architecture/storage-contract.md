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
- **Additive L1 API (SQLite reference and Postgres contract scope):**
  atomic `release` and atomic ACK+successor (`ack_with_messages`), plus a
  fenced transaction seam, are part of the target contract; the bounded
  backend-portability study covers the core claim/lease/fence/ack/release/
  replay/recovery subset. Remote/shared support for the remaining additive
  APIs is future work and is not claimed here.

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
The PostgreSQL test ran on loopback against a local container, not across
hosts.

## Deployment topology matrix

| Topology | Reference backend | What is validated | What remains untested |
| --- | --- | --- | --- |
| One process / threads | SQLite WAL file | #606 deterministic DAG, crash/stale, fair baseline | model-scale loads, long horizon |
| Multiple local processes | SQLite WAL file | #604 crash subprocess, #608/#605 tests | multi-host, network partitions |
| Remote/shared DB (several clients, loopback) | PostgreSQL 16 experiment | core contract conformance (6 tests; 12 combined) | multi-host deployment, latency, failover, sustained load |
| Multi-host production topology | not provided by local SQLite | design requirements only | all production claims remain unverified |

## Requirements for a multi-host backend

Any multi-host backend must provide atomic conditional transitions for a
recipient/message key, durable commit before ACK visibility, monotonic
per-message fencing, lease time from a defined clock source (DB server clock
or bounded-skew leases), and idempotent replay handling. Deployment must
choose consistency/availability tradeoffs and test clock skew, failover,
network partitions, and contention explicitly. Until such a topology is
tested, claims stay scoped to the single-host reference results and the
bounded loopback backend-portability experiment.

## Portability gaps and multi-host experiment plan

The loopback PostgreSQL subset is a portability existence proof, not a
multi-host deployment result. Current gaps are recorded with the RQ3 H3.3
study in `research/rq3_longhorizon/README.md`:

- **Backend parity:** additive L1 APIs (`ack_with_messages`,
  `fenced_transaction`), query/iteration APIs used by L2/L3, and schema
  migration behavior are not yet implemented or tested on PostgreSQL.
- **Clock authority and lease semantics:** lease expiry currently uses the
  caller's clock; multi-host requires a defined time source or bounded-skew
  lease protocol with clock-skew tests.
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

Next bounded experiment (after the loopback subset): complete the additive L1
contract on `PgBackend` and rerun the contract suite with injected connection
loss and retry faults; then move PostgreSQL and CAS stand-ins to separate
hosts over real TCP, run 2+ worker hosts through crash/restart, stale-claim
reclaim, clock skew, and network partition with pre-registered stop conditions
and no Lambda10/production load; measure duplicate effects, correctness,
latency, and lease anomalies. Until that evidence exists, claims remain
scoped to single-host SQLite WAL and loopback PostgreSQL semantics; no
distributed guarantee is claimed.
