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
- `test_additive_contract.py`, `additive_client.py`, `run_additive_study.py`:
  H3.6 additive subset (`release`, `ack_with_messages`, `fenced_transaction`)
  and cross-host failure study.
- `test_lease_revision_contract.py`, `lease_client.py`, `run_lease_study.py`:
  H3.7 `claim_specific`, `renew`, and `supersede` parity plus cross-host
  lease/takeover/supersession/ambiguous-commit study.
- `tests/`: pure orchestration/validator tests for the cross-host studies.
- `results/`: raw JSON artifacts and `SHA256SUMS` manifest.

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

### Live results (clean commit `048d12dc57a527da3719c08847458cf70306cd38`)

Raw result: `results/multihost_study.json` sha256
`559e9bbee3a4b4a5c8df269e3439bc6ad55294034db289984ff13a4303aaedae`;
`SHA256SUMS` includes all scripts, tests, and result files and verifies
10/10. Controller ran from `pding-x1`; remote checkouts at the same commit on
both hosts reported `remote_dirty=false`; resource-limited PostgreSQL 16
container on `oaklight.monolith` bound to `192.168.99.1:55433` was queried by
both hosts over LAN TCP. Post-cleanup checks recorded `container_absent=true`,
`host_a_work_root_absent=true`, and `host_b_work_root_absent=true`. Password
was not recorded (`password_recorded=false`, scan clean).

| Scenario | Result | Observed |
| --- | --- | --- |
| SQLite reference on monolith | PASS | 6/6 tests passed independently (local file only) |
| SQLite reference on buttercup | PASS | 6/6 tests passed independently (local file only) |
| PostgreSQL contract from monolith | PASS | 6/6 tests passed against shared remote DB |
| PostgreSQL contract from buttercup | PASS | 6/6 tests passed against shared remote DB |
| Cross-host claim race (3 rounds) | PASS | 8 claimers/host x 2 hosts = 16/round (48 claims); exactly 1 winner and ACK per round (fence=1, attempt=1); after both host clients finished, both hosts observed `acked` and matching result |
| Cross-host SIGKILL holder reclaim (3 rounds) | PASS | holder claim on monolith (fence=1, attempt=1) killed with signal (`process_gone=true`); buttercup reclaimed after lease expiry (fence=2, attempt=2; reclaim-claim poll wait 356.9–466.0 ms from its own start until claim); stale receipt ACK/release rejected `ContractStale` before ACK and `ContractInvalid` after ACK; ACK result preserved under replay; final result matched on both hosts |
| Cross-host session termination reclaim (3 rounds) | PASS | buttercup terminated monolith holder backend session via `pg_terminate_backend` (`terminated=true`; holder observed `connection_lost`); buttercup reclaimed (fence=2, attempt=2; reclaim-claim poll wait 468.8–490.2 ms); same stale/replay/final assertions passed |

All 7/7 scenarios passed; summary records 3 SIGKILL injections and 3
`pg_terminate_backend` injections, no secret in JSON, and no failed assertion
preserved in the final run. During harness validation, an earlier attempt with
unsynchronized final-state reads exposed a harness race (the loser host could
read the transient `claimed` state before the winner's cross-host ACK commit);
the harness now reads final status from both hosts after both clients finish
and includes a unit test for that case. That was a harness timing bug, not a
contract failure.

**Caveats:** all 3 claim-race winners were on host A, which also hosts the
PostgreSQL container; the race validates single-winner correctness and
cross-host visibility, not cross-host latency fairness. A loser host could
observe transient inline state before the winner's ACK commit; final status
is therefore read from both hosts after both clients finish, and the validator
enforces both final rows. Holder kill checks retry briefly to avoid a zombie
false negative; the SIGKILL holder also has a bounded sleep fallback so it
cannot remain orphaned indefinitely if a start fails.

**What this does and does not establish:** it adds bounded evidence that the
existing PostgreSQL core-contract backend works when two separate hosts share
one external PostgreSQL 16 server over real LAN TCP, including cross-host
atomic claim, fencing, lease-expiry reclaim after SIGKILL/session termination,
and idempotent replay. It does **not** extend `PgBackend` to full additive L1
APIs or to L2/L3/CAS/effect-journal multi-host support, does not test network
partitions, failover, replication, split-brain, clock-skew injection, sustained
load, or production operations, and does not replace SQLite local reference
evidence or imply network-filesystem SQLite WAL.

## RQ3 H3.6 — additive L1 contract parity and cross-host failure study (SQLite local vs PostgreSQL remote)

### Audit and smallest extension chosen

Current `src/mansio_v1/mailbox.py` already implements additive L1 APIs
(`release`, `ack_with_messages`, `fenced_transaction`, `OutgoingMessage`), but
the PostgreSQL backend and backend-neutral contract stayed at the core subset.
The smallest valuable extension is therefore:

- `contract_core.py`: add `OutgoingMessage` and protocol methods
  `ack_with_messages(...)` and `fenced_transaction(...)`.
- `pg_backend.py`: implement atomic ACK+deterministic successors (per-message
  advisory locks in sorted order, conflict rollback, idempotent replay),
  live-claim fenced transaction with validation before and after the callback
  via server `clock_timestamp()`, and error ordering aligned with the SQLite
  `Mailbox` reference (lease expiry -> fence/owner -> status -> revision).
  `get`/`status` now wrap explicit transactions so a read cannot leave an
  implicit transaction that turns later writes into rolled-back savepoints.
- `sqlite_backend.py`: delegate `ack_with_messages`, `fenced_transaction`, and
  `release` to the real SQLite `Mailbox`, mapping `MailboxError` classes to
  contract errors.
- `test_additive_contract.py`: 6 parameterized tests (SQLite reference and
  PostgreSQL) covering atomic successor enqueue/replay, conflict rollback,
  stale fence with no successor insert, release fencing, fenced-transaction
  commit/rollback/lease-expiry recheck, and draft validation.
- `additive_client.py` + `run_additive_study.py`: bounded two-host study using
  one temporary PostgreSQL 16 container on monolith over LAN TCP, local SQLite
  only for the local-reference suites, and controlled failure injection.

**Tradeoff / behavior change:** aligning PostgreSQL error ordering with the
SQLite reference means a stale old receipt after another owner's ACK can now
report `ContractStale` (fence/owner mismatch) instead of the earlier
`ContractInvalid`. Historical PR #619 raw results remain recorded as observed
under the earlier code; its validator now accepts either rejection class after
ACK so it stays reproducible. Remaining additive APIs (`claim_specific`,
`supersede`, `renew`, explicit recovery scans, `list_messages`), schema
migrations, L2/L3 integration, and CAS/effect-journal multi-host support are
still not implemented/tested on PostgreSQL.

### Predeclared expectations and failure injection

1. Both the 6-test additive suite on SQLite local (both hosts) and PostgreSQL
   remote (both hosts) pass.
2. Cross-host `ack_with_messages`: ACK + successor become visible atomically
   to the other host; replay is idempotent; conflicting replay is rejected
   with `ContractConflict`; a conflict in a later successor rolls back the ACK
   and all successor inserts.
3. Cross-host `release`: live release moves to `pending` with fence/revision
   increment; stale receipt `ack_with_messages`/`release`/`ack` are rejected
   with `ContractStale` and insert no successor before/after reclaim.
4. Cross-host `fenced_transaction`: commit is visible on the other host;
   callback exception rolls back; lease expiry during callback rolls back and
   fences; SIGKILL while open rolls back and reclaims; commit then SIGKILL
   leaves exactly one visible journal row and is observable/idempotent.
5. Uncertain commit is tested for both outcomes: (a) client SIGKILL immediately
   after a committed `ack_with_messages` / fenced write before output (other
   host observes committed state; same replay idempotent; conflicting replay
   rejected); (b) `pg_terminate_backend` from the other host while a fenced
   transaction is open (connection lost before commit, journal rolled back,
   lease expiry reclaim with fence increment, stale receipt rejected).
   Arbitrary asynchronous commit timing is not claimed.
6. Explicit boundary: no network partition, failover, replication,
   split-brain, NFS SQLite WAL, sustained load, L2/L3/CAS/journal multi-host
   support, or full distributed guarantee is claimed.

### Live result (clean commit `f475f5478b28f1cb10dbce599013e1bfc09b3722`)

Raw result: `results/additive_study.json` sha256
`b78f85a390e40b331803e9c6cc8f4c58543c1b024074f070439d655490168f3d`.
Controller ran from `pding-x1`; both remote checkouts at the same commit had
`remote_dirty=false`; temporary PostgreSQL 16.16 container (`postgres:16-alpine`,
`--cpus 1 --memory 256m`) on monolith bound to `192.168.99.1:55433`; cleanup
checks `container_absent=true`, `host_a_work_root_absent=true`,
`host_b_work_root_absent=true`; `password_recorded=false`, secret scan clean.

| Scenario | Result | Observed |
| --- | --- | --- |
| SQLite additive suite (monolith) | PASS | 6/6 tests on local file only |
| SQLite additive suite (buttercup) | PASS | 6/6 tests on local file only |
| PostgreSQL additive suite (monolith) | PASS | 6/6 tests against shared remote DB |
| PostgreSQL additive suite (buttercup) | PASS | 6/6 tests against shared remote DB |
| Cross-host `ack_with_messages` (3 rounds) | PASS | normal ACK + successor visible both hosts; idempotent replay; conflicting replay `ContractConflict`; multi-draft conflict rolled back ACK, first new successor, and existing row unchanged |
| Cross-host `release` + stale fencing (3 rounds) | PASS | release -> pending fence2/rev3; stale receipt `ack_with_messages`/`release`/`ack` all `ContractStale` with no successor; reclaim fence3/attempt2/rev4; reclaimer `ack_with_messages` commits; both hosts final acked + successor pending |
| Cross-host `fenced_transaction` (3 rounds) | PASS | commit visible cross-host count 1; callback exception rollback count 0; lease expiry inside callback -> `ContractStale`, rollback, reclaim fence2/attempt2; SIGKILL while open -> uncommitted row invisible before/after kill (0/0), reclaim, stale rejected; commit-then-SIGKILL (lost response) -> journal count 1 on both hosts, ack after succeeds |
| Uncertain commit `ack_with_messages` (3 rounds) | PASS | SIGKILL immediately after committed ACK+successor before client output; other host observes `acked` + successor pending; replay idempotent; conflicting replay `ContractConflict` |
| Timeout before commit / session loss (3 rounds) | PASS | open fenced transaction journal row invisible (0); `pg_terminate_backend` from buttercup -> holder reports `AdminShutdown`/connection_lost; journal remains 0; reclaim fence2/attempt2; stale `ack_with_messages`/`release`/`ack` all `ContractStale`; new ACK+successor commits; both hosts final acked + successor pending |

All 9/9 scenarios passed. Summary records 9 SIGKILL injections (3 open
fenced-transaction kills, 3 fenced commit-crash, 3 ACK commit-crash) and 3
`pg_terminate_backend` injections; each failure scenario ran 3 rounds; cleanup
and secret checks passed. No failed assertion was suppressed: an earlier run
exposed a shared-PostgreSQL test-isolation bug (global `caller_journal` rows
crossed test runs); the test now uses unique per-run prefixes and the final
clean run passed.

**What this establishes / does not:** bounded evidence that the additive L1
subset (`ack_with_messages`, `release`, `fenced_transaction`) works on both
local SQLite reference and shared remote PostgreSQL over LAN TCP, including
atomic rollback, cross-host visibility, stale fencing, crash/session-loss
recovery, and both committed/uncommitted uncertain-commit outcomes. It does
not establish full L1 API parity, L2/L3/CAS/effect-journal multi-host
integration, network partition/failover/replication/split-brain behavior,
clock-skew injection, sustained load, or production readiness.

## RQ1/RQ3 H3.7 — predeclared cross-host lease-maintenance and revision-supersession study

Status: **predeclared before implementation/live; bounded live result recorded below.**

### Gap selected

Merged #619/#621 cover the core contract and the additive subset `release`,
`ack_with_messages`, and `fenced_transaction`. The evidence matrix and
`docs/architecture/storage-contract.md` still list the remaining mutating L1
APIs as untested on PostgreSQL: `claim_specific`, `renew`, and `supersede`.
This study chooses the smallest next bounded extension: implement those three
mutating APIs on the PostgreSQL experiment backend and SQLite reference
adapter, test contract parity, and exercise lease renewal, takeover fencing,
supersession, and ambiguous commit across the two hosts.

Not covered here: `list_messages`/scan queries, explicit `recover_expired`,
schema migrations, L2/L3/CAS/effect-journal multi-host integration, network
partitions/failover/replication/split-brain, clock-skew injection, sustained
load, or production readiness.

### Predeclared hypotheses

1. **H3.7a (contract parity):** SQLite WAL local reference and PostgreSQL
   remote backend pass the same six `claim_specific` / `renew` / `supersede`
   contract tests with matching state transitions and rejection classes.
2. **H3.7b (renewal fencing):** a live `renew` extends the lease and advances
   only `revision`; the pre-renew receipt is rejected for `renew`, `ack`,
   `release`, and `ack_with_messages`; expiry/takeover fences the old receipt
   even when the same owner id reclaims.
3. **H3.7c (supersession fencing):** `supersede` requires
   `expected_revision`, replaces the body, reopens the message, advances
   `revision` and `fence`, resets `attempt` and claim fields, and fences the
   previous holder; wrong-revision and terminal-state calls reject without
   mutation.
4. **H3.7d (cross-host race and ambiguous commit):** concurrent
   `claim_specific` from both hosts has exactly one winner and leaves an older
   decoy message untouched. A committed `renew` or `supersede` followed
   immediately by `SIGKILL` before client output is visible from the other
   host; retrying the old receipt/expected revision is rejected instead of
   duplicating a mutation; state observed from the shared backend permits
   normal recovery.
5. **H3.7e (negative/equivalence):** no performance, availability, or
   superiority claim is made. If all invariants hold, the result is bounded
   parity/equivalence only; any failure or unexpected rejection class is a
   preserved negative finding.

### Fair baseline

The baseline is the real local SQLite WAL `Mailbox` reference on each host
(`SqliteReferenceBackend`) exercised by the same test suite and equivalent
state checks. The PostgreSQL candidate uses one temporary shared PostgreSQL 16
container over LAN TCP. SQLite is never shared over a network filesystem. No
latency superiority is claimed; timing values are descriptive only.

### Workload, seeds, and provenance

- Seeds: `20261224`, `20261225`, `20261226` (one deterministic round per seed;
  seeds set message/recipient identifiers and operation order only; no random
  outcome oracle).
- Cross-host failure scenarios: `claim_specific` race (8 claimers per host x 2
  hosts = 16 claimers per round), cross-host `renew`, expiry/takeover
  `renew`, ambiguous-commit `renew`, cross-host `supersede`, and
  ambiguous-commit `supersede`.
- Fixed resources: `oaklight.monolith` (PG server + client) and
  `oaklight.buttercup` (client only); one `postgres:16-alpine` container bound
  to `192.168.99.1:55433` with `--cpus 1 --memory 256m`; temporary per-host
  `psycopg[binary]==3.3.10` and `pytest==9.2.0` venvs; unique remote `/tmp`
  roots removed in `finally`.
- Budget/stop conditions: 3 rounds per cross-host scenario, lease durations
  1200–8000 ms, per-command timeouts ≤45 s, no sustained load, no Lambda10,
  no model calls. Abort/preserve failure if a host is unreachable, the image
  is missing, PG does not become ready, source is dirty, or cleanup/secret
  checks fail. Any failed assertion is preserved; only a documented harness
  bug may trigger a rerun with both attempts retained.
- Result artifact: `research/backend_contract/results/lease_study.json`, with
  `script_sha256` for every study file, remote pinned commit and
  `remote_dirty=false`, cleanup presence checks, secret scan refusal, and a
  `SHA256SUMS` manifest updated after the run. The controller refuses to write
  JSON if the ephemeral PostgreSQL password appears.
- Predeclared negative criteria: study fails or is reported negative if any
  backend suite fails; any stale pre-renew/pre-supersede/takeover receipt is
  accepted; `renew` changes `fence`/`attempt` or fails to extend the lease;
  `supersede` mutates on a wrong expected revision; a race has not exactly one
  winner or touches the decoy; either ambiguous-commit scenario loses the
  committed state or applies a duplicate mutation; cleanup or secret checks
  fail; or any result is hidden/overridden after seeing it.

### Live result (clean commit `70020e8e2792a08d25025900d1c5959a542d604d`)

Raw result: `results/lease_study.json` sha256
`e1d5c4575f8fc2876aafc78fa5ac6833aaa96ee7f00c817703dcfa7f13398a21`;
`SHA256SUMS` verifies 20/20 files. Controller ran from `pding-x1`; both
remote checkouts at the same commit reported `remote_dirty=false`; temporary
PostgreSQL 16.16 container on monolith bound to `192.168.99.1:55433`
(`--cpus 1 --memory 256m`); cleanup checks `container_absent=true`,
`host_a_work_root_absent=true`, `host_b_work_root_absent=true`;
`password_recorded=false`, secret scan clean. Remote hosts were monolith
(Linux 7.2.15, Python 3.14.10, psycopg 3.3.10) and buttercup (Linux 7.3.4,
Python 3.13.5, psycopg 3.3.10). Recorded reference source hash:
`src/mansio_v1/mailbox.py` sha256
`358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.

**Review fix before this final run:** an earlier clean run at `e584761`
(result sha256 `77636ab7...`) passed 10/10, but independent review found a
PostgreSQL clock-ordering bug: `PgBackend.renew` (and pre-existing `ack`,
`release`, `ack_with_messages`, `fenced_transaction`) read the server clock
before waiting on row locks, so a lease that expired while a transaction held
the row could still be renewed/ACKed after the wait. The SQLite reference
reads its clock after acquiring the write lock. Commit `70020e8` reads
PostgreSQL `clock_timestamp()` after row-lock acquisition and revalidates
`ack_with_messages` after successor advisory locks; the test suite now holds a
row across lease expiry while a blocked `renew`/`ack` waits and asserts
`ContractStale`. That commit also adds the SQLite reference source hash/dirty
gate, aligns the suite command timeout budget to the predeclaration, enforces
the predeclared 8-claimers/host budget, adds dead-status/input-validation
coverage, and lets the SQLite adapter use reconstructed field-only receipts.
The earlier run is superseded and remains in git history; the final clean
rerun at `70020e8` passed 10/10.

Implementation notes: `PgBackend` implements `claim_specific`, `renew`, and
`supersede`; lazy recovery increments `revision` to match the SQLite
reference; `get` exposes `body`, `sender`, `claim_owner`, and `lease_until_ms`
for cross-host assertions. `SqliteReferenceBackend` delegates to the real
`Mailbox`, maps errors, and reconstructs `MailboxClaim` from field-only
receipts. `test_lease_revision_contract.py` has 6 parameterized tests (SQLite
local + PostgreSQL) plus the blocked-clock regression inside the expiry test.

| Scenario | Result | Observed |
| --- | --- | --- |
| SQLite lease suite (monolith) | PASS | 6/6 tests on local file only (3.89 s) |
| SQLite lease suite (buttercup) | PASS | 6/6 tests on local file only (4.14 s) |
| PostgreSQL lease suite (monolith) | PASS | 6/6 tests against shared remote DB (4.83 s) |
| PostgreSQL lease suite (buttercup) | PASS | 6/6 tests against shared remote DB (5.35 s) |
| Cross-host `claim_specific` race (3 seeds) | PASS | 16 claimers/round (8/host, 48 claims total); exactly 1 winner and ACK per round (fence=1, attempt=1, revision=2 then acked revision=3); decoy pending untouched on both hosts |
| Cross-host `renew` (3 seeds) | PASS | claim rev2/lease +4000 -> cross-host renew rev3/lease extended by observed 4472–4520 ms; both hosts observe same lease/revision; pre-renew receipt rejected `ContractStale` for renew/ack/release/ack_with_messages with no successor; renewed receipt ACK commits rev4 + successor pending |
| Expiry/takeover `renew` (3 seeds) | PASS | same-owner `claim_specific` reclaim after expiry returns fence2/attempt2/rev4; old receipt all four operations rejected `ContractStale`; renew on reclaim -> rev5, both hosts observe lease; ACK commits rev6 + successor pending |
| Ambiguous-commit `renew` (3 seeds) | PASS | 3/3 SIGKILL markers written after commit before kill; both hosts observe claimed rev3 and extended lease; retry with old receipt rejected `ContractStale` without advancing revision; receipt reconstructed from observed state ACKs to rev4 + successor pending |
| Cross-host `supersede` (3 seeds) | PASS | wrong expected_revision rejected `ContractStale` with no mutation; supersede from other host updates body to v2, status pending, fence2/attempt0/rev3 on both hosts; old holder renew/ack/release/ack_with_messages rejected `ContractStale` with no successor; `claim_specific` gets fence3/attempt1/rev4; ACK commits rev5 + successor pending |
| Ambiguous-commit `supersede` (3 seeds) | PASS | 3/3 SIGKILL markers; both hosts observe pending v2 fence1/attempt0/rev2; retry with old expected_revision rejected `ContractStale` without duplicate mutation; `claim_specific` gets fence2/attempt1/rev3; ACK commits rev4 + successor pending |

All 10/10 scenarios passed: 4 suites (6 tests each) plus 6 cross-host
scenarios x 3 seeds; 48 `claim_specific` race claims; 6 SIGKILL injections
with 6 verified commit-before-kill markers; no failed assertion suppressed.
No failed invariant was observed in the final clean run.

### Reproduce

```bash
PYTHONPATH=src:. python3 -m pytest \
  research/backend_contract/test_lease_revision_contract.py \
  research/backend_contract/tests/test_lease_helpers.py -q
PYTHONPATH=src:. python3 -m research.backend_contract.run_lease_study \
  --out research/backend_contract/results/lease_study.json \
  --host-a oaklight.monolith --host-a-ip 192.168.99.1 \
  --host-b oaklight.buttercup --host-b-ip 192.168.99.2 \
  --pg-port 55433 --seeds 20261224,20261225,20261226 \
  --claimers-per-host 8
```

PostgreSQL contract tests skip without `MANSIO_PG_DSN`; the controller starts
and removes its own temporary container and pinned remote checkouts.

**Caveats / negative-equivalence result:** this is bounded contract
parity/equivalence only. All three claim-race winners (host A owners `A-7`,
`A-0`, `A-5`) were on host A, which also hosts the PostgreSQL container; the
race validates single-winner and decoy-isolation correctness, not cross-host
latency fairness. `lease_wait_ms` is measured inside the reclaim client after
`connect_backend()` (observed 591.9–782.8 ms for a 1200 ms lease), so it
excludes SSH, Python startup, and database connection setup and starts after
the initial claim command has returned; no latency claim is made. No network
partition, failover, replication, split-brain, clock-skew injection, sustained
load, list/scan/recovery-scan query API, schema migration, or
L2/L3/CAS/effect-journal multi-host support is tested or claimed. The result
adds no performance or availability superiority claim.

## RQ1/RQ3 H3.8 — predeclared cross-host ambiguous-commit and contention study for claim, release, and ack_with_messages

Status: **predeclared before implementation/live; bounded live result recorded below.**

### Gap selected

Merged #621 exercised live/stale `release`, committed-then-SIGKILL
`ack_with_messages`, and open/commit `fenced_transaction`; merged #622 added
`renew`/`supersede` ambiguous commit, blocked-row expiry regression, and a
revalidation fix for `ack_with_messages` waiting on successor advisory locks.
The remaining explicit uncertain-commit/atomicity gaps are:

- committed `release` with lost response (SIGKILL after commit before output);
- committed FIFO `claim` with lost response and recovery from observed state;
- cross-host concurrent `release` versus `ack_with_messages` on one live
  receipt (mutual exclusion and coherent final state);
- live PostgreSQL contention where `ack_with_messages` blocks on a successor
  advisory lock across the trigger lease expiry (explicit regression for the
  #622 revalidation fix);
- blocked-row expiry for `release` and `ack_with_messages` on both backends.

Not covered here: query/recovery APIs, schema migration, L2/L3/CAS/effect
journal multi-host integration, partitions, failover, replication,
split-brain, clock-skew injection, sustained load, or production readiness.

### Predeclared hypotheses

1. **H3.8a (lost-response release):** a release committed before SIGKILL and
   lost to the caller is visible on both hosts as `pending` with fence 2,
   revision 3, attempt 1, cleared owner/lease; old-receipt `release`/`ack`/
   `ack_with_messages`/`renew` all fail with `ContractStale` and no successor;
   the row is not double-mutated; a fresh claim yields fence 3 / attempt 2 /
   revision 4 and can ACK+successor.
2. **H3.8b (lost-response claim):** a FIFO claim committed before SIGKILL and
   lost to the caller is visible on both hosts as `claimed` with fence 1 /
   attempt 1 / revision 2 and a server-clock lease; a second claim returns
   none without mutating attempts/fences; a field-only receipt reconstructed
   from observed state completes `ack_with_messages` and one successor.
3. **H3.8c (successor-lock expiry regression):** while one host holds the
   successor advisory lock and the trigger lease expires, a blocked
   `ack_with_messages` rejects `ContractStale`, inserts no successor, and
   leaves the trigger unfinalized; after expiry a same-recipient reclaim gets
   fence 2 / attempt 2 / revision 4 and a new receipt commits ACK+successor.
4. **H3.8d (release vs ACK+successor race):** concurrent cross-host `release`
   and `ack_with_messages` on one live receipt produce exactly one winner.
   Release-wins yields pending/fence 2/attempt 1/revision 3 with no successor
   and loser `ContractStale`; ACK-wins yields acked/fence 1/attempt 1/revision
   3 with one pending successor and loser `ContractInvalid`; no mixed/torn
   state is observed on either host.
5. **H3.8e (negative/equivalence):** bounded parity/equivalence only; no
   performance, availability, or superiority claim. Any failed assertion or
   unexpected error class is preserved as a negative finding.

### Fair baseline, seeds, budget, and provenance

- **Baseline:** real local SQLite WAL `Mailbox` reference on each host through
  `SqliteReferenceBackend`, exercised by the same new contract tests where
  applicable. PostgreSQL is one temporary shared container over LAN TCP;
  SQLite is never shared over a network filesystem. No latency superiority is
  claimed.
- **Seeds:** `20261227`, `20261228`, `20261229` (one deterministic round per
  seed; seeds select identifiers and release/ACK host direction only).
- **Contract tests (`test_ambiguity_contract.py`):** 4 tests; expected
  SQLite `3 passed, 1 skipped` (the raw PostgreSQL advisory-lock test skips),
  PostgreSQL `4 passed`.
- **Cross-host scenarios (3 seeds each):** `release` ambiguous commit,
  `claim` ambiguous commit, successor-advisory-lock expiry contention, and
  release-vs-`ack_with_messages` race (one release and one ACK per round,
  synchronized on PostgreSQL server clock +4000 ms).
- **Resources/stops:** `oaklight.monolith` (PG server + client) and
  `oaklight.buttercup` (client only); one `postgres:16-alpine` container bound
  to `192.168.99.1:55433` with `--cpus 1 --memory 256m`; temporary per-host
  `psycopg[binary]==3.3.10`/`pytest==9.2.0` venvs; unique remote
  `/tmp/mansio-rq3-ambiguity-*` roots removed in `finally`; 1200–8000 ms
  leases; successor lock held until a waiter is observed and the 3000 ms
  trigger lease has expired plus ≥300 ms (bounded 8 s waiter / 15 s hold
  safety timeouts); per-command timeouts ≤45 s; no Lambda10, model calls, or
  sustained load.
  Abort/preserve failure on unreachable host, missing image, PG readiness
  failure, dirty study source, cleanup failure, or secret scan failure.
- **Artifact/hashes:** `research/backend_contract/results/ambiguity_study.json`
  with pinned remote commit, `remote_dirty=false`, script hashes, SQLite
  reference `src/mansio_v1/mailbox.py` hash, cleanup/secret checks, and
  `SHA256SUMS` updated after the run. Controller refuses to write JSON if the
  ephemeral password appears.
- **Negative criteria:** study fails or is reported negative if a suite count
  mismatches; lost-response release/claim state is missing or duplicated on
  either host; stale old receipts are accepted or insert successors; blocked
  `ack_with_messages` commits after lease expiry or leaves a successor; race
  has zero/two winners, wrong loser class, or torn state; cleanup or secret
  checks fail; or any failure is hidden/suppressed after observation.

### Live result (clean commit `1961c1e4e7ea83a32c7c241eaf48ba99371494ac`)

Raw result: `results/ambiguity_study.json` sha256
`6e40e56e3710eeae68844d7343454cef1b4fdc782d193589cd8e5e841f73f833`;
`SHA256SUMS` verifies 25/25 files. Controller ran from `pding-x1`; both
remote checkouts at the same commit reported `remote_dirty=false`; temporary
PostgreSQL 16.16 container on monolith bound to `192.168.99.1:55433`
(`--cpus 1 --memory 256m`); cleanup checks `container_absent=true`,
`host_a_work_root_absent=true`, `host_b_work_root_absent=true`;
`password_recorded=false`, secret scan clean. Reference source hash:
`src/mansio_v1/mailbox.py` sha256
`358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.

| Scenario | Result | Observed |
| --- | --- | --- |
| SQLite ambiguity suite (monolith) | PASS | 3 passed, 1 skipped (PG-only advisory test skipped), 4 deselected (2.72 s) |
| SQLite ambiguity suite (buttercup) | PASS | 3 passed, 1 skipped, 4 deselected (2.94 s) |
| PostgreSQL ambiguity suite (monolith) | PASS | 4 passed, 4 deselected (4.41 s) |
| PostgreSQL ambiguity suite (buttercup) | PASS | 4 passed, 4 deselected (4.86 s) |
| Release ambiguous commit (3 seeds) | PASS | 3/3 SIGKILL markers after commit; both hosts observe pending/payload/fence2/attempt1/revision3 with cleared owner/lease; old receipt renew/ack/release/ack_with_messages all `ContractStale`, no successor, no double mutation; fresh claim fence3/attempt2/revision4; ACK -> acked revision5 + successor pending |
| Claim ambiguous commit (3 seeds) | PASS | 3/3 SIGKILL markers after commit; both hosts observe claimed/payload/fence1/attempt1/revision2 with future server lease; second claim returns `no_claim`; field-only receipt reconstructed from observed state ACKs -> acked revision3 + successor pending |
| Successor advisory-lock contention (3 seeds) | PASS | holder event `successor_lock_held`, waiter observed true and expired_while_holding true all 3; blocked `ack_with_messages` rejected `ContractStale` with no successor and trigger unchanged (claimed/fence1/attempt1/revision2); reclaim-specific fence2/attempt2/revision4; ACK -> acked revision5 + successor pending |
| Release vs `ack_with_messages` race (3 seeds) | PASS | exactly one winner per round, synchronized on server clock +4000 ms; winners were `ack_with_messages`, `release`, `ack_with_messages` (mixed); release-wins -> pending/fence2/attempt1/revision3/no successor and ACK loser `ContractStale`; ACK-wins -> acked/revision3/fence1/attempt1/one successor and release loser `ContractInvalid`; both hosts coherent, no mixed state |

All 8/8 scenarios passed: 4 suites plus 4 cross-host scenarios x 3 seeds;
6 SIGKILL injections with 6 verified commit-before-kill markers; no failed
assertion was suppressed. No failed invariant was observed in the final
clean run.

### Reproduce

```bash
PYTHONPATH=src:. python3 -m pytest \
  research/backend_contract/test_ambiguity_contract.py \
  research/backend_contract/tests/test_ambiguity_helpers.py -q
PYTHONPATH=src:. python3 -m research.backend_contract.run_ambiguity_study \
  --out research/backend_contract/results/ambiguity_study.json \
  --host-a oaklight.monolith --host-a-ip 192.168.99.1 \
  --host-b oaklight.buttercup --host-b-ip 192.168.99.2 \
  --pg-port 55433 --seeds 20261227,20261228,20261229
```

PostgreSQL contract tests skip without `MANSIO_PG_DSN`; the controller starts
and removes its own temporary container and pinned remote checkouts.

**Caveats / negative-equivalence result:** bounded contract
parity/equivalence only; no performance, availability, fairness, or
superiority claim. Lost-response cases inject SIGKILL only after commit and
before client output; pre-commit aborts are not part of this study (the #621
fenced-transaction timeout case covers a bounded pre-commit abort). The
release-vs-ACK race had n=3 per seed set with mixed winners; that is
mutual-exclusion/coherence evidence, not a latency or probability model. No
network partition, failover, replication, split-brain, clock-skew injection,
sustained load, list/scan/recovery-scan query API, schema migration, or
L2/L3/CAS/effect-journal multi-host support is tested or claimed. No network
filesystem SQLite WAL or full distributed guarantee is implied.

## RQ1/RQ3 H3.9 — predeclared ambiguous-commit replay, fencing races, and bounded TCP-cut study with separated server/client hosts

Status: **predeclared before implementation/live; bounded live result recorded below.**

### Gap selected beyond #621/#622/#624

Merged #621 tested committed-then-SIGKILL `ack_with_messages` with immediate
idempotent replay, #622 covered lease/supersession replay, and #624 covered
lost-response `release`/FIFO `claim`, successor-lock expiry contention, and
release-vs-ACK mutual exclusion. H3.9 targets the remaining replay and
separation gaps:

- idempotent ACK/ACK+successor replay **after the original lease has expired**
  following a lost response, plus conflicting/missing replay and stale
  `release`/`renew` rejection;
- replay of a committed `fenced_transaction` after lost response with both
  application-idempotent upsert and plain unique-key insert (negative
  conflict) semantics;
- `claim_specific` max-attempt dead-letter parity;
- concurrent `renew` versus `ack_with_messages` on one live receipt;
- a bounded **TCP connection cut** before commit via a separate client-host
  proxy process during an open fenced transaction;
- explicit host/process separation: PostgreSQL server container on
  `oaklight.monolith`; all PostgreSQL client processes on
  `oaklight.buttercup` over LAN TCP; controller on `pding-x1`; no PostgreSQL
  client process on the server host. SQLite reference processes run locally
  on each host only as the independent semantic baseline.

Not covered here: query/recovery APIs, schema migration, L2/L3/CAS/effect
journal multi-host integration, network partitions, packet loss/blackhole or
timeout injection, firewall/NAT mutation, server crash/failover/replication/
split-brain, clock-skew injection, sustained load, or production readiness.

### Predeclared hypotheses

1. **H3.9a (post-expiry ACK replay):** after a committed `ack_with_messages`
   loses its response and the original lease expires, replaying the same
   receipt/successors is idempotent, leaves the stored result and single
   successor unchanged, rejects conflicting successor replay with
   `ContractConflict` and missing-successor replay with `ContractInvalid`,
   and rejects old-receipt `release`/`renew` without mutation.
2. **H3.9b (fenced replay):** after a committed fenced transaction loses its
   response, replaying it with an application-idempotent upsert leaves
   exactly one journal row; replaying a plain duplicate key fails and rolls
   back without changing the row; the original claim remains usable for
   `ack_with_messages`.
3. **H3.9c (claim/renew/ACK fencing parity):** `claim_specific` dead-letters
   at the attempt limit on both backends; concurrent `renew` vs
   `ack_with_messages` has exactly one winner, with renew-wins implying
   revision/lease advance and ACK loser `ContractStale`, and ACK-wins implying
   acked state with renew loser `ContractInvalid`; final state is coherent on
   the shared backend.
4. **H3.9d (bounded TCP cut):** killing a separate client-host TCP proxy
   process while a fenced transaction holds a journal write and row lock
   causes the holder to observe connection loss, the server to roll back the
   journal row, and a later `claim_specific` reclaim after lease expiry to
   advance fence/attempt and complete ACK+successor; stale old receipt
   operations reject with no successor.
5. **H3.9e (negative/equivalence):** SQLite WAL reference is an independent
   implementation baseline, not a shared multi-host or fault-topology
   baseline; bounded parity/equivalence only, with no performance,
   availability, partition-tolerance, or superiority claim. Any failed
   assertion, unexpected error class, cleanup/secret failure, or negative
   finding is preserved.

### Independent baseline, seeds, budget, and provenance

- **Independent baseline:** `SqliteReferenceBackend` over the real
  `src/mansio_v1/mailbox.py` `Mailbox`, run as separate local-file processes
  on monolith and buttercup. It is a different implementation and no
  PostgreSQL state is shared with it. It is not a cross-host topology
  comparator; cross-host fault scenarios are PostgreSQL-only and no
  network-filesystem SQLite WAL is attempted.
- **Seeds:** `20261230`, `20261231`, `20270101` (one deterministic round per
  seed; seeds select identifiers and race direction only).
- **Contract tests (`test_replay_fencing_contract.py`):** 4 tests, expected
  SQLite 4 passed and PostgreSQL 4 passed.
- **Cross-host scenarios (3 seeds each, all PostgreSQL client processes on
  buttercup against server on monolith):** post-expiry ACK replay after lost
  response, fenced replay after lost commit, renew-vs-ACK race (server-clock
  synchronized +4000 ms), and TCP-proxy cut during open fenced transaction.
- **Resources/stops:** one `postgres:16-alpine` container on monolith bound to
  `192.168.99.1:55433` with `--cpus 1 --memory 256m`; temporary per-host
  `psycopg[binary]==3.3.10`/`pytest==9.2.0` venvs; unique remote
  `/tmp/mansio-rq3-replay-*` roots removed in `finally`; leases 1200–15000 ms;
  TCP proxy listens only on buttercup loopback `127.0.0.1:55440` and forwards
  to monolith; per-command timeouts ≤45 s; no Lambda10, model calls, or
  sustained load. Abort/preserve failure on unreachable host, missing image,
  PG readiness failure, dirty study source, cleanup failure, or secret leak.
- **Network fault limits:** only one abrupt loopback-proxy process kill
  closing one open fenced-transaction connection is injected. No packet
  loss/corruption, blackhole, timeout/retry, firewall/NAT mutation, partition,
  split-brain, server crash/failover/replication, or concurrent multi-cut is
  tested or claimed.
- **Artifact/hashes:** `research/backend_contract/results/replay_fault_study.json`
  with pinned remote commits, `remote_dirty=false`, host/client role metadata,
  seeds, script/reference hashes, cleanup and secret checks, and
  `SHA256SUMS` updated after the run. Controller refuses to write JSON if the
  ephemeral password appears.
- **Negative criteria:** study fails or is reported negative if suite counts
  mismatch; post-expiry replay is not idempotent, duplicates successors, or
  accepts conflicting/missing replay as success; stale release/renew mutates;
  fenced replay duplicates or overwrites the journal row or succeeds on a
  plain duplicate key; renew-vs-ACK has zero/two winners, wrong loser class,
  or torn state; TCP cut leaves a committed journal row, fails to report
  connection loss, or blocks reclaim/fencing; cleanup/secret checks fail; or
  any failure is hidden/suppressed after observation.

### Live result (clean commit `18edf54d4e7f6b5a138def5eef3e5077f299d596`)

Raw result: `results/replay_fault_study.json` sha256
`fa53c9088666d25e9d028278a9e676c93ee0f17a644cf73077768177182d0bfd`;
`SHA256SUMS` verifies 31/31 files. Controller ran from `pding-x1`;
PostgreSQL server process ran in one temporary container on monolith bound to
`192.168.99.1:55433` (`--cpus 1 --memory 256m`); all PostgreSQL client
processes ran as separate SSH-launched processes on buttercup over LAN TCP;
no PostgreSQL client process ran on monolith. Both remote checkouts reported
`remote_dirty=false`; cleanup checks `container_absent=true`,
`host_a_work_root_absent=true`, `host_b_work_root_absent=true`;
`password_recorded=false`.  Secret-check wording: the automated controller
guard refuses to write the JSON if the ephemeral password substring appears
and records `password_recorded=false`; it is not a general-purpose secret
scanner, though the committed result artifacts were inspected clean.
Reference source hash: `src/mansio_v1/mailbox.py` sha256
`358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.

**Preserved negative/harness evidence:** an initial clean run at commit
`d308a2f` is retained as `results/replay_fault_study_initial_failure.json`
sha256 `93c0cbdd8c7735033a3e29cafab5152ba36d69bcb40bd41ff2bc7137710b9039`.
It passed 6/7 scenarios, failing the TCP-cut stale-operations validation
because the harness called stale-receipt operations before the 4000 ms lease
had expired; `renew` legitimately succeeded (revision 2 -> 3), which shifted
later revisions and caused the validator's stale/reclaim assertions to fail.
That was a harness-ordering bug, not a PostgreSQL contract failure. The fixed
live flow waits with `--margin-ms 100` so `server_now_ms >= lease_until_ms +
100` before stale operations; the validator's ordering check is
`server_now_ms > lease_until_ms` (the live data exceed the stronger +100 ms
margin). Both the failed and clean artifacts are committed.

| Scenario | Result | Observed |
| --- | --- | --- |
| SQLite replay suite (monolith) | PASS | 4 passed, 4 deselected (1.08 s; local independent baseline) |
| SQLite replay suite (buttercup) | PASS | 4 passed, 4 deselected (1.11 s; local independent baseline) |
| PostgreSQL replay suite (buttercup client) | PASS | 4 passed, 4 deselected (2.32 s; server remote on monolith) |
| Post-expiry ACK replay after lost response (3 seeds) | PASS | 3/3 SIGKILL commit-before-kill markers; committed row observed after crash; replay after server clock exceeded lease + 100 ms was idempotent with unchanged result and one pending successor; conflicting replay `ContractConflict`; missing-successor replay `ContractInvalid` with no insert; old-receipt release/renew `ContractInvalid`; row/successor unchanged |
| Fenced transaction lost-commit replay (3 seeds) | PASS | 3/3 SIGKILL markers after committed fenced write; one journal row visible; upsert replay committed with same row; plain duplicate-key replay rejected (`UniqueViolation`), row unchanged; original claim ACKed with successor at revision 3 |
| Renew vs `ack_with_messages` race (3 seeds) | PASS | one winner per server-clock-synchronized round (`+4000 ms`); winners `renew`, `ack_with_messages`, `ack_with_messages`; renew-wins -> ACK loser `ContractStale`, revision 3/lease extended, no successor, recovered ACK -> revision 4 + successor; ACK-wins -> renew loser `ContractInvalid`, acked revision 3 + successor |
| Bounded TCP-proxy cut in fenced transaction (3 seeds) | PASS | 3/3 loopback proxy kills (proxy exited nonzero) while holder held row lock/journal insert; holder reported `connection_lost` (`OperationalError: server closed the connection unexpectedly`); journal rows 0; trigger remained claimed/fence1/attempt1/revision2; stale operations performed only after server-clock lease expiry all `ContractStale` with no successor; reclaim-specific fence2/attempt2/revision4; ACK -> revision5 + successor pending |

All 7/7 scenarios passed in the clean run: 3 suites plus 4 cross-host
scenarios x 3 seeds; 6 SIGKILL injections with 6 verified markers; 3/3 TCP-cut
rounds. No failed invariant in the clean run; the initial harness-ordering
failure is preserved above rather than hidden.

### Reproduce

```bash
PYTHONPATH=src:. python3 -m pytest \
  research/backend_contract/test_replay_fencing_contract.py \
  research/backend_contract/tests/test_replay_helpers.py -q
PYTHONPATH=src:. python3 -m research.backend_contract.run_replay_study \
  --out /tmp/mansio-h39-replay-repro.json \
  --host-a oaklight.monolith --host-a-ip 192.168.99.1 \
  --host-b oaklight.buttercup --host-b-ip 192.168.99.2 \
  --pg-port 55433 --proxy-port 55440 \
  --seeds 20261230,20261231,20270101
```

Using a temporary `--out` avoids overwriting the committed evidence; copy a
reviewed rerun into `results/` only as a separately recorded artifact.  The
controller starts and removes its own temporary container and pinned remote
checkouts.  The proxy listens only on buttercup loopback `127.0.0.1:55440` and
forwards to monolith; the controller kills it by PID for the fault round.

Local PostgreSQL contract-test strategy: `test_replay_fencing_contract.py`
skips its PostgreSQL parameter without `MANSIO_PG_DSN`.  CI (`verify.yml`)
runs the replay helper and contract tests against a local
`postgres:16-alpine` service with `MANSIO_PG_DSN` set; that is single-container
CI contract coverage, not the cross-host monolith/buttercup TCP/proxy study,
which still requires the two SSH hosts and is not run in CI.

Validator/provenance notes (scripts and results left unchanged so recorded
`script_sha256` values and `SHA256SUMS` remain valid): the TCP-cut validator
checks `server_now_ms > lease_until_ms` while the live flow waits for the
stronger lease + 100 ms margin; the renew-wins validator checks that the row
lease equals the renewed receipt lease and revision 3 (the live rows show the
lease extension; a separate strict `new_lease > old_lease` assertion is not
encoded); missing-image is detected and recorded as a setup error and the
runner proceeds through cleanup rather than early-aborting (no successful
study result is claimed; `all_ok=false`); a redundant ack-wins compatibility
check is harmless; and the 150 ms lease tests are timing-sensitive under heavy
load.  The predeclared abort/preserve language is therefore implemented as
preserve/record failure rather than early abort for the missing-image path.

**Caveats / negative-equivalence result:** bounded contract
parity/equivalence only; no performance, availability, fairness, partition
tolerance, or superiority claim. The SQLite reference is an independent
local-file semantic baseline, not a shared multi-host or fault-topology
comparator. Network fault injection is exactly one abrupt loopback-proxy
process kill closing one open fenced-transaction connection; no packet
loss/corruption, blackhole/timeout/retry, firewall/NAT mutation, partition,
split-brain, server crash/failover/replication, or concurrent multi-cut was
tested. Lost-response SIGKILL is after commit before client output; no
pre-commit abort is claimed. Race n=3 seeds; no probability or latency model.
No network filesystem SQLite WAL, query/recovery/schema APIs,
L2/L3/CAS/effect-journal multi-host support, sustained load, or production
readiness is claimed or tested.

