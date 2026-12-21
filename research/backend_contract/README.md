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

## RQ3 H3.5 — bounded two-host shared-PostgreSQL contract study (predeclared)

### Audit of existing code and topology constraints

- **SQLite WAL reference is local-only.** `src/mansio_v1/mailbox.py` opens one
  local SQLite file with WAL/FULL and `BEGIN IMMEDIATE`; sharing that file over
  NFS/network filesystem is neither tested nor supported here. SQLite results
  remain single-host evidence.
- **PostgreSQL backend is a core-contract experiment only.** `pg_backend.py`
  supports enqueue, claim with server-clock lease expiry, fencing ACK/release,
  idempotent replay, recipient isolation, and max-attempt recovery using
  per-recipient advisory locks and `SELECT ... FOR UPDATE`. It does **not**
  implement additive L1 APIs (`ack_with_messages`, `fenced_transaction`),
  list/iteration queries, schema migrations, L2 scheduler integration, L3
  worker/effect-journal integration, or shared CAS. A full multi-host
  Mansio runtime is therefore not supported or claimed by this study.
- **Available topology:** `oaklight.monolith` (LAN `192.168.99.1`, Python
  3.14.10, PostgreSQL client installed temporarily in a temp venv) and
  `oaklight.buttercup` (LAN `192.168.99.2`, Python 3.13.5), both reachable via
  SSH; a temporary shared PostgreSQL 16 container runs on monolith bound only
  to `192.168.99.1:55433`, resource-limited (`--cpus 1 --memory 256m`), then
  is removed. No running PostgreSQL/port-55433 job was present; coordinated
  with the RQ2 reviewer session. No network-filesystem SQLite WAL, no Lambda10
  load, and no firewall/partition mutation are used.
- **Secrets:** PostgreSQL password is generated per run and passed only
  through process stdin/environment; raw results record `password_recorded:
  false` and the runner refuses to write JSON if the secret appears. Remote
  temp roots and the container are cleaned up in `finally`.

### Predeclared expectations (bounded)

1. **H3.5a (remote shared backend conformance):** the existing 6-test contract
   suite passes from both monolith and buttercup against the same remote
   PostgreSQL container, and local SQLite reference tests also pass
   independently on each host (no shared SQLite).
2. **H3.5b (cross-host atomic claim):** concurrent claimers on both hosts
   (8 threads per host) produce exactly one winner and one ACK for a message;
   both hosts observe the same final ACK state/result.
3. **H3.5c (cross-host failure injection):** after `SIGKILL` of a holder on
   monolith, and separately after `pg_terminate_backend` of a holder session
   initiated from buttercup, buttercup reclaims after server-clock lease
   expiry with incremented fence/attempt; the old receipt's ACK/release are
   rejected across hosts (`ContractStale` before ACK, `ContractInvalid` after
   ACK); same-claim ACK replay is idempotent and does not overwrite the result.
4. **Scope boundary:** results are limited to this core contract over one
   shared PostgreSQL container on a LAN. They do not establish full additive
   L1 parity, L2/L3 multi-host portability, CAS/journal distribution, network
   partition/failover/replication/split-brain behavior, clock-skew injection,
   or production/distributed guarantees; any failed assertion is preserved.

### Files and reproduce command

- `multihost_client.py`: remote host client commands (`contract-suite`,
  `claim-race`, holder, reclaim-claim, stale-ops, ack-receipt, replay-ack,
  terminate-backend, status) with env-only password and redacted errors.
- `run_multihost_study.py`: controller that prepares pinned-commit checkouts
  and temp `psycopg[binary]`/`pytest` venvs on both hosts, starts/cleans the
  PostgreSQL container, synchronizes cross-host races on server clock, injects
  failures, validates scenario invariants, and writes raw JSON.
- `tests/test_multihost_helpers.py`: pure validation tests (no network).

```bash
PYTHONPATH=src:. python -m pytest research/backend_contract/tests/test_multihost_helpers.py -q
PYTHONPATH=src:. python -m research.backend_contract.run_multihost_study \
  --out research/backend_contract/results/multihost_study.json \
  --host-a oaklight.monolith --host-a-ip 192.168.99.1 \
  --host-b oaklight.buttercup --host-b-ip 192.168.99.2 \
  --pg-port 55433 --rounds 3 --claimers-per-host 8
```

Live results, failure/negative findings, and SHA-256 hashes follow after the
clean-commit run.
