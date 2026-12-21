# Mansio v1 storage contract, backends, and deployment topology

Status: **normative design separation; SQLite WAL is the simplest reference
implementation, not a single-host architectural limit.**

Mansio's reliability claims are about coordination semantics — atomic claim,
lease, monotonic fencing, fenced ACK/release, recovery, and idempotency — not
about SQLite WAL as a product boundary. Any production design must keep three
concerns separate:

## 1. Normative storage contract (semantics)

A storage backend MUST provide, per message/task row, a linearizable state
machine with states `pending -> claimed -> acked | pending | dead` and:

1. **Atomic claim** (`claim`, `claim_specific`): at most one live claimant per
   row; a successful claim increments `attempt`, `fence`, and `revision` and
   installs `(owner, claimed_at_ms, lease_until_ms)` in one atomic operation.
   Non-claims (missing/wrong recipient/non-pending)` MUST NOT mutate
   `attempt`/`fence`/`revision`.
2. **Lease and recovery**: a claim is live only while `now < lease_until_ms`.
   Expired claims are recovered lazily on claim or by `recover_expired`:
   requeue to `pending` while `attempt < max_attempts`, else `dead`; recovery
   clears claim fields and advances `revision` without changing `fence`
   (stale claimant remains fenced by the previous fence/owner mismatch).
3. **Monotonic generation fencing**: `fence` increases on each claim, release,
   and supersede and never decreases. `ack`/`release`/`renew` require exact
   `owner`, `fence`, `revision`, and a live lease; otherwise they fail with a
   stable stale/revision/transition error. A released or reclaimed receipt can
   never later ACK.
4. **Atomic release / ACK with successors**: `release(claim)` returns a live
   claim to `pending`, clears claim fields, advances `revision` and `fence`,
   and preserves `attempt`. `ack_with_messages(claim, next_messages)` commits
   the ACK and deterministic successor enqueues in one atomic operation;
   conflicting ids/bodies roll back the whole operation and replay is
   idempotent.
5. **Fenced transaction seam**: a caller-owned namespaced journal may write
   only inside a transaction that validates the live claim before the callback
   and again before commit; callback failure or lease expiry rolls back all
   writes.
6. **Visibility/durability tiers**: durable ACK means committed to stable
   storage before acknowledgement. Weaker/ephemeral implementations may be used
   for semantics study but MUST be labelled non-durable and MUST NOT back
   reliability claims.

## 2. Backend implementations (measured vs planned)

| Backend | Status | Semantics evidence | Durability / topology |
| --- | --- | --- | --- |
| SQLite WAL `Mailbox` (`src/mansio_v1/mailbox.py`) | **Reference implementation** | 16 portable contract checks + 16 L1 extension tests; core/labs suites green | Local durable file, single host; WAL file must stay on local non-NFS storage; not a distributed backend |
| In-process `MemoryMailbox` (`research/storage_contract/memory_backend.py`) | **Study-only alternative** | Same portable contract suite (16 passed total across both backends) | Non-durable and process-local; proves semantics are not inherently SQLite-specific; no crash/durability/multi-host claim |
| Remote/shared SQL database (e.g. PostgreSQL, CockroachDB) | **Unverified / planned** | No server/client library available in this environment; no test run | Requires transactional conditional updates (`UPDATE ... WHERE fence=? AND owner=? AND revision=? AND lease_until_ms > now`) and unique message-id constraints; single primary vs Consensus/replicated options are backend choices |
| Shared filesystem SQLite (NFS/SMB) | **Rejected for WAL** | Known lock/WAL semantics hazards; not tested/used | Not supported for active WAL per storage policy; would need a different safe contract implementation |

The portable contract tests live in
`research/storage_contract/test_contract.py` and run the same 8 checks against
both the reference SQLite `Mailbox` and `MemoryMailbox`:
`enqueue` idempotency/conflict, FIFO claim + fenced ACK replay, lease expiry
fencing/recovery, release requeue + stale receipt rejection, `claim_specific`
no-attempt-inflation, dead-letter threshold, wrong-owner rejection, and
concurrent single-winner claim. See `research/storage_contract/README.md`.

## 3. Deployment topologies (separate from backend)

| Topology | Status | Requirements / limits |
| --- | --- | --- |
| Single-host local SQLite WAL | **Tested reference** | Simplest validation of coordination semantics; one host/process group; local filesystem; no NFS WAL |
| Single-host client/process fan-out via shared backend server | Semantics plausible; not yet benchmarked | Any backend exposing the contract over a serialized service; server is a single failure domain unless backend is durable/replicated |
| Multi-host via shared/remote SQL service | **Planned / unverified** | Network partition semantics, retry timeouts, lease-clock assumptions, and server failover must be tested; contract tests are backend-portable but topology E2E is missing |
| Multi-host via replicated/consensus store | **Planned / unverified** | Requires linearizable compare-and-swap/fencing; clock authority for leases must be server-side or monotonic; no evidence yet |

**Honest non-claims:** SQLite WAL's local-file limitation is a property of the
reference backend/topology, not an architectural limit of Mansio's contract.
Conversely, the in-memory backend study does not demonstrate multi-host or
crash-durable behavior. Neither remote/shared-DB nor multi-host deployment is
claimed as validated until an end-to-end topology test is committed with raw
provenance. The three-layer boundary in
`docs/architecture/v1-layer-convergence.md` still applies: L2/L3 call the
contract API, never backend SQL directly.
