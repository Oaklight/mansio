# Backend-neutral storage contract study (SQLite reference + PostgreSQL)

Status: **bounded deterministic experiment completed; not production multi-host evidence.**

This study separates the Mansio L1 **storage contract** (atomic claim, lease,
fence, idempotent ACK/replay, recovery, release) from the **backend
implementation** and **deployment topology**. SQLite WAL is the simplest
reference backend; PostgreSQL is tested here as an alternative shared-database
backend implementing the same contract. See `docs/architecture/storage-contract.md`.

## Files

- `contract_core.py`: backend-neutral `LeaseClaim`, error types, `Backend` protocol.
- `sqlite_backend.py`: adapter over real `src/mansio_v1/mailbox.py` `Mailbox`.
- `pg_backend.py`: PostgreSQL experiment using transaction advisory lock per
  recipient + `SELECT ... FOR UPDATE` + SQL transactions; no SQLite code.
- `test_backend_contract.py`: 6 contract tests parameterized over both
  backends: idempotent enqueue/conflict; concurrent claim single winner (8
  independent connections); stale same-agent ack/release fencing; live
  release/reclaim/fence; recipient isolation; max-attempt dead recovery.
- `run_study.py`: bounded runner recording host/commit/version/hashes/results
  to `results/contract_study.json`.

## Bounded run

PostgreSQL 16.16 was started in a temporary local loopback container
(`--cpus 1 --memory 256m`, port 55432, ephemeral database `mansio_contract`),
then the same tests were run for SQLite only, PostgreSQL only, and combined.
The exact command and environment are recorded in `results/contract_study.json`.

Limitations: loopback container only (no multi-host network/latency/failover),
6 contract tests, no sustained load, no full additive L1 API parity on the
PostgreSQL adapter (core claim/lease/fence/ack/release/replay/recovery
subset), no model/ANL calls. Do not cite as production readiness.
