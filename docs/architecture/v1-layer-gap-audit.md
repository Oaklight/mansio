# Mansio v1 layer-gap audit after #603–#607

- Status: **audit inventory only; no runtime or behavior change**
- Date: 2026-12-22
- Baseline: `origin/main` at `bda25a6` (after #630, #634, #635, #636, #638, #639, #640)
- Scope: implementation and migration gaps left after #603–#607, plus the
  additive L1 API (#608) and boundary guards (#607)
- Related: `MIGRATION.md`, `docs/architecture/v1-layer-convergence.md`,
  `docs/architecture/storage-contract.md`, `docs/research/RQ2_RQ3_EVIDENCE_GAPS.md`
- Verification note: concrete contract tests for several previously untested
  invariants are in merged PR #636 (`tests/test_layer_contract_gaps.py`,
  merge commit `fd42b26`); merged PR #639 (`1259ed3`) closes the
  `fenced_transaction` callback transaction-control gap. This document records
  remaining gaps and does not claim new runtime behavior.

## 1. Merged state

All five slices are merged and present in `origin/main`:

| PR / slice | Merge commit | State |
| --- | --- | --- |
| #607 architecture convergence draft + boundary guards | `cd459f9` | merged |
| #606 minimal reliable queue baseline (research only) | `06dd0b7` | merged |
| #604 dependent collaboration baseline (research only) | `16f9516` | merged |
| #603 L3 runtime worker / two-agent handoff | `2f55973` | merged |
| #605 L2 scheduler / MailboxQueue / overlap evidence | `8ef791e` | merged |
| #608 additive L1 APIs (`claim_specific`, `release`, `ack_with_messages`, `fenced_transaction`) | `8dad557` | merged |

The migration sequence M1–M4 is substantially complete: additive L1 APIs
exist, the worker uses `fenced_transaction`, the scheduler uses public
`Mailbox` methods, `FlockQueue` remains under `research/`, and research
evidence is preserved under `research/`. M5 cleanup has not been executed.

## 2. L1 — minimal reliable core

### Open implementation/contract gaps

1. **Connection policy is still unresolved.** `src/mansio_v1/mailbox.py:391`
   implements its own `_connect` and bounded retry policy; `src/mansio_v1/db.py`
   is used by `artifacts.py` and the L3 journal. The M1 decision note in
   `docs/architecture/v1-layer-convergence.md:91` requires either convergence
   or an explicit rationale. Neither is recorded yet.
2. **No schema migration engine.** `docs/mailbox.md:61` states that schema
   migration is not implemented. Unsupported versions fail loudly rather than
   rewriting or adopting tables. This is intentional for schema v1, but it
   remains a migration gap for any future version change.
3. **`ack_with_messages` replay does not require the original successor set.**
   `src/mansio_v1/mailbox.py:849` validates only the successors supplied by the
   replay. Replaying an already committed ACK with `next_messages=()` returns
   the stored acked message even when the original commit created successors;
   replay validation therefore does not detect omitted successors. Existing
   tests cover a wrong successor and a missing different successor, not this
   omitted-set case.
4. **Backend parity remains bounded.** The SQLite reference and PostgreSQL
   studies cover the core claim/lease/fence/ACK/release/replay/recovery subset
   and additive lease/ambiguity/replay-fault cases. Query/scan APIs, explicit
   `recover_expired` parity, and schema migration behavior on PostgreSQL remain
   untested; no multi-host production or distributed guarantee is claimed.

### Closed or already covered

- Additive APIs preserve `MAILBOX_SCHEMA_VERSION = 1`; existing methods and
  error types remain compatible.
- Single table ownership, no `research.*`/`fcntl`/`FlockQueue` imports in
  production, and no `PRAGMA user_version` writes are enforced by
  `tests/test_architecture_boundaries.py`.
- Deterministic contract tests in merged PR #636 cover dead-state supersede
  rejection, existing-identical successor no-op, empty successor id rejection,
  and the original fenced-transaction callback transaction-control
  error-detection contract (now paired with prevention in #639).
- Merged PR #639 (`1259ed3`) prevents callback-issued transaction control in
  `fenced_transaction` with a SQLite authorizer denying `COMMIT`, `ROLLBACK`,
  and savepoints; callback writes are rolled back, the live outer transaction
  remains usable, and the historical research-artifact verifier accepts the
  recorded pre-fix `mailbox.py` hash without changing old results.

## 3. L2 — delivery and scheduling

### Open implementation/contract gaps

1. **`workers >= projects` validation is documented but absent.**
   `docs/architecture/v1-layer-convergence.md:139` lists the validation, while
   `BipartiteScheduler.__init__` (`src/mansio_v1/scheduler.py`) checks only
   duplicate agent ids. The current implementation accepts fewer agents than
   projects. This is a documentation/implementation mismatch; no failing test
   was added in merged PR #636 because that branch scope was tests-only.
2. **Implicit project fallback is hardcoded.** `MailboxQueue.claim`
   (`src/mansio_v1/scheduler.py:61`) uses `["P1", "P2", "P3"]` when
   `project_id` is omitted. This behavior is not part of the documented
   scheduler contract and can surprise callers using other project ids.
3. **Dependency state is payload-only and polled by scanning.**
   Readiness checks acknowledge ids through `list_messages(status="acked")`
   and parse each pending task body. There is no indexed dependency store;
   this is acceptable for the deterministic workload but a scale/query gap.
4. **Fairness is measured, not guaranteed.** Round-robin rotation exists, but
   no fairness or performance guarantee is claimed. The deterministic manifest
   is the evidence; model-backed scheduler E2E was not run (gateway blocked),
   and several scheduler tests use real sleeps rather than an injected clock.
5. **No multi-host L2 support.** Project routing, dependency readiness, and
   polling are local SQLite behavior only.

### Closed or already covered

- Public L1 API usage is enforced statically; no direct SQL against
  `mailbox_*`, no `FlockQueue` in `src`.
- Dependency gating without attempt inflation, all-blocked polling,
  head-of-line skip, stale receipt fencing, release requeue, and drain stop
  have deterministic tests.
- Merged PR #636 adds MailboxQueue project isolation, receipt
  owner/task/fence/type validation, and acked-release rejection tests.

## 4. L3 — collaboration and runtime

### Open implementation/contract gaps

1. **No background lease heartbeat.** The worker blocks in `invoke` while
   holding a lease; `docs/runtime.md` requires adapters to declare
   `invoke_timeout_ms` and callers to size `lease_ms >= timeout + 5000 ms`.
   An adapter that exceeds its declared timeout is fenced by renew/save_result,
   not renewed in the background.
2. **Budget and circuit-breaker state are process-local.** `WakeBudget` and
   `CircuitBreaker` live in worker memory; restart resets them. Persistence and
   single-flight wake scheduling remain later work.
3. **Polling only.** `wake_hint()` is a local hint, not delivery proof or a
   transport; durable delivery still requires a mailbox row and fenced ACK.
4. **Single-host storage only.** `LocalCas`, the SQLite effect journal, and
   mailbox are local files; no remote/shared CAS, shared effect journal, or
   cross-host crash/resume claim is made.
5. **Live model E2E is opt-in and non-CI.** The Rosetta two-agent smoke is
   not a CI gate and is not reproducible without tunnel/key access.
6. **Runtime schema compatibility is tested only for selected mismatches.**
   Merged PR #636 adds cases for metadata without effects, missing/invalid version,
   and missing effect columns; a full migration path is still absent.

### Closed or already covered

- Crash-safe effect journal through `Mailbox.fenced_transaction`, deterministic
  replies, artifact handoff, safe-point deferral, hop suppression, budget
  degradation, breaker recovery, lease takeover fencing, and shared-journal
  recipient scoping are covered by deterministic tests.
- Merged PR #636 adds invalid-envelope and unauthorized-artifact error ACK tests
  without invoking the adapter, plus crash-after-reply-before-done idempotent
  replay coverage.

## 5. Cross-layer migration and documentation drift

1. `docs/architecture/v1-layer-convergence.md:3` still labels the document
   **Draft — architecture preparation only** and uses baseline `8c1635c`;
   sections describing #603/#605 as open branches and M1–M4 as future steps
   are stale relative to `main`.
2. `docs/mailbox.md:3` still says **pending P0 review** even though mailbox,
   additive APIs, and boundary guards are merged; `docs/runtime.md:3` similarly
   describes the historical minimal slice status.
3. M5 worktree/branch/session cleanup was not performed; the convergence doc
   explicitly keeps those as owner-confirmed proposals only.
4. RQ2/RQ3 empirical gaps are tracked separately in
   `docs/research/RQ2_RQ3_EVIDENCE_GAPS.md`; #635 merged that audit plus the
   preregistered recovery comparison protocol. After four environment-invalid
   Buttercup starts, #640 (merged at `bda25a6`) records the remaining four
   Buttercup starts at frozen harness `7ea9689`, seed `20261221`, one replicate
   per cell: all 8/8 live starts are executed and used; `N_K_claim` and
   `N_K_handoff` are full successes; `M_K_claim` is a valid-probe failure on
   the token cap (152,176 > 150,000); `M_K_handoff` is an invalid probe on the
   turn cap (`api_turns 21 > 20` before kill); no Monolith, seed-variance, or
   Mansio-superiority claim is made. This layer-gap audit does not add
   empirical claims.

## 6. Suggested follow-up order (not executed here)

1. PR #636 (`fd42b26`) and PR #639 (`1259ed3`) are merged with the new
   contract-test coverage and callback transaction-control guard.
2. Resolve the remaining L1 contract gap deliberately: decide whether
   `ack_with_messages` replay must match the committed successor set.
3. Resolve the L2 documentation/implementation mismatch for
   `workers >= projects` and document or remove the implicit project fallback.
4. Refresh stale status text in the layer docs in a small docs-only PR (or as
   part of owner-reviewed migration closeout); do not silently rewrite
   historical evidence.
5. Keep future L1/L2/L3 multi-host, schema migration, and heartbeat work behind
   separate reviewed PRs with explicit bounded claims.
