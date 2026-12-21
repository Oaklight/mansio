# Storage-contract portability study (reference SQLite vs memory backend)

Status: bounded deterministic semantics study; **no remote/shared DB or
multi-host deployment executed**. Companion design:
`docs/architecture/storage-contract.md`.

## Question

Are Mansio's claim/lease/fencing/ACK/recovery semantics tied to SQLite WAL, or
can the same normative storage contract be implemented by another backend?
(No claim of durability or multi-host operation from this study.)

## What is tested

`test_contract.py` runs 8 portable contract checks, parametrized over two
backends (16 test invocations total):

- `sqlite_wal`: real `src/mansio_v1/mailbox.py` `Mailbox` with SQLite WAL and
  injected integer-ms clock.
- `memory`: `memory_backend.MemoryMailbox`, a lock+dict in-process backend with
  matching `enqueue`, `claim`, `claim_specific`, `ack`, `release`,
  `recover_expired`, `get`, `list_messages` signatures and error classes.

Checks: enqueue idempotency/conflict; FIFO claim + fenced ACK replay; lease
expiry fencing/recovery; release requeue + stale receipt rejection;
`claim_specific` no-attempt-inflation; dead-letter threshold; wrong-owner
rejection; concurrent single-winner claim.

Out of scope for the memory backend: `fenced_transaction` callback seam,
durability after process death, cross-process/cross-host deployment, and
`ack_with_messages` (those are tested for SQLite in
`tests/test_mailbox_extensions.py` and remain required contract features for a
future shared/remote backend).

## Command and result

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m pytest \
  research/storage_contract/test_contract.py -o addopts="" -q -p no:cacheprovider
```

Result: **16 passed** (8 checks × 2 backends). Raw pytest output is committed
at `research/storage_contract/results/pytest.txt` with hashes in
`research/storage_contract/SHA256SUMS`.

## Honest limits / next evidence needed

- Environment has no PostgreSQL server or Python PostgreSQL driver, and no
  remote/shared database was provisioned; remote/shared and multi-host
  topologies remain **PLANNED / unverified**.
- `MemoryMailbox` is non-durable and process-local; it proves semantic
  portability only.
- A future backend study must add PostgreSQL (or equivalent) with
  `UPDATE ... WHERE fence/owner/revision/lease` conditional claims, unique-id
  conflict tests, failover/network-partition tests, and server-side clock
  authority before any multi-host claim.
