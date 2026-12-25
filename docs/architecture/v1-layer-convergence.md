# Mansio v1 architecture convergence: three independently testable layers

- Status: **Draft — architecture preparation only; no runtime behavior change**
- Date: 2026-12-21 (UTC audit of repository and PR state)
- Baseline: `origin/main` at `8c1635c25ee` (after PR #597)
- Inputs reviewed: PR #603 (`v1/runtime-e2e` at `9e2560d`), PR #604
  (`research/v1-dependent-collab` at `16d2aa8`), PR #605
  (`research/v1-overlap-baseline` at `02d2e3b`), PR #606
  (`research/minimal-reliable-queue` at `7ce7e5e`)
- Related gates: `MIGRATION.md` gates 1, 2, 4, and 5; ADR 0001, 0002, 0003
- Non-interference: this change adds documentation and a static boundary test.
  It does not merge, delete, rewrite, or force-push any branch, and does not
  edit the four research/implementation PR branches.
- 2026-12-21 storage-contract correction (PR #611): L1 is a backend-neutral
  durable storage contract. SQLite WAL is the current reference implementation,
  not an architectural limit. Backend implementation and deployment topology
  are separate concerns; see `docs/architecture/storage-contract.md` and the
  bounded SQLite WAL + PostgreSQL 16 loopback contract study in
  `research/backend_contract/` (12/12 tests combined; loopback container, not a
  multi-host load test).

## 0. Purpose and non-goals

The current work has one shared durable mailbox core (SQLite WAL is the
reference backend implementation), merged runtime worker (#603) and scheduler
(#605) slices, and bounded research harnesses. The risk is architectural drift: a second queue core, direct SQL against another
layer's tables, or research comparators becoming production modules.

This document fixes three independently testable layers with explicit module
and API ownership, a compatibility-preserving migration sequence, layer-level
E2E/benchmark evidence, and an audit of branches, worktrees, and sessions.

Non-goals: no production-readiness claim, no server, no new database engine,
no model routing, no schema rewrite, and no deletion or cleanup performed by
this document.

## 1. Current baseline (verified from `origin/main`)

| Module on `origin/main@8c1635c` | Current responsibility | Namespaced state |
| --- | --- | --- |
| `src/mansio_v1/db.py` | Reference SQLite WAL backend helper: connections, `synchronous=FULL`, busy retry, owner-only `0600` files | none (`PRAGMA user_version` untouched) |
| `src/mansio_v1/mailbox.py` | Durable mailbox: enqueue, claim/lease, renew, fenced ACK, supersede, recovery, bounded reads | `mailbox_meta`, `mailbox_messages` |
| `src/mansio_v1/artifacts.py` | Immutable artifact reference contract and `LocalCas` access/lifecycle | `artifact_meta`, `artifact_refs`, `artifact_leases` |

Main already separates schema namespaces and never reads/writes
`PRAGMA user_version`. Two gaps matter for convergence:

1. `Mailbox` has no atomic release, no atomic "ACK plus enqueue successor",
   and no public fenced-transaction seam for a caller-owned effect journal.
2. Open branches work around those gaps:
   - PR #605 `scheduler.MailboxQueue` issues direct SQL against
     `mailbox_messages` (including a custom claim path and a raw-SQL release).
   - PR #603 `worker._EffectJournal` reads `mailbox_messages` directly inside
     its own transaction to check the live claim.
   - PR #604 and PR #606 contain independent research baselines on the
     reference SQLite backend; they must remain outside `src/mansio_v1` and do
     not define the product's backend or topology requirement.

The boundary test in this change (`tests/test_architecture_boundaries.py`)
encodes these rules on main: no module other than `mailbox.py` may contain the
mailbox table names; imports must follow the layer map below; production
modules must not import `research.*` comparators or `fcntl`, and must not
define/reference `FlockQueue`. When an implementation branch is merged, that
test intentionally fails until its direct table access and file+flock/research
imports are removed. The static guard scans top-level `src/mansio_v1/*.py`
modules only; nested production packages are currently out of scope and must
extend the scanner before being added.

## 2. Layer ownership

### Layer 1 — Minimal Reliable Core (backend-neutral storage contract; SQLite WAL reference)

**Owned modules**

- `src/mansio_v1/db.py`: reference SQLite WAL connection/WAL/durability/
  permissions helper. No tables and no layer imports.
- `src/mansio_v1/mailbox.py`: the **only** durable queue core and the only
  writer/reader of `mailbox_meta` and `mailbox_messages`.

**Contract/backend/topology separation:** L1 owns the backend-neutral storage
contract: atomic claim with lease, monotonic fencing, fenced ACK/release,
idempotent replay, recovery/dead-letter, and per-recipient isolation. Current
`mailbox.py` + `db.py` implement that contract on local SQLite WAL as the
simplest reference implementation. Another backend must supply equivalent
atomicity and fencing; deployment topology is a separate choice, not fixed by
the contract. `docs/architecture/storage-contract.md` defines this split, and
`research/backend_contract/` tests SQLite WAL and PostgreSQL 16 loopback against
the same six contract cases (12/12 combined). That loopback study is bounded
evidence, not a multi-host latency, failover, or production-load claim.

**Connection-policy note (M1 decision):** `mailbox.py` currently implements
its own `_connect`/WAL/bounded-retry logic instead of importing `mansio_v1.db`;
`db.py` is used by `artifacts.py` and L3 runtime-journal connections. M1 must
either converge `Mailbox` on the `db.py` helper if behavior is identical, or
document why the mailbox's dedicated fenced-transaction retry/policy remains
intentional. L2 must not import `db.py` to work around this: it calls only
public `Mailbox` APIs.

**Owned behavior and existing compatible API**

- Existing methods stay source-compatible: `enqueue`, `claim`, `renew`, `ack`,
  `supersede`, `recover_expired`, `get`, `list_messages`.
- Owns schema version `MAILBOX_SCHEMA_VERSION = 1`, metadata validation,
  `0600` file hygiene, owner/fence/revision/lease checks, idempotent replay,
  and lazy recovery. Does not touch `PRAGMA user_version`.
- Must not import `artifacts`, `envelope`, `runtime`, `worker`, or `scheduler`.

**Additive L1 APIs required before merging #603/#605** (same schema version;
no rename or removal of existing methods)

| Additive API (proposed names; final names fixed in the L1 PR) | Contract | Consumer |
| --- | --- | --- |
| `Mailbox.claim_specific(message_id, recipient, owner, *, lease_ms)` | One `BEGIN IMMEDIATE` transaction: recover eligible expired claims for `recipient`, validate the named row is `pending` for that recipient, claim it with `attempt/fence/revision` advanced like `claim`, or return `None`. Never claims a blocked task and never increments attempts for a non-claim. | L2 scheduler dependency gating |
| `Mailbox.release(claim)` | Atomic `BEGIN IMMEDIATE`: requires live lease, exact owner/fence/revision; returns the row to `pending`, clears claim fields, advances revision and fence so the released receipt cannot later ACK; rejects expired/reclaimed/stale releases. | L2 scheduler and AM-1 fairness tests |
| `Mailbox.ack_with_messages(claim, *, result=None, next_messages=())` | One `BEGIN IMMEDIATE`: validates the claim exactly as `ack` (owner/fence/revision/live lease), ACKs it, and enqueues deterministic successor messages in the same commit; idempotent replay returns the committed result; conflicting id/body rolls back the whole transaction. | L2 predecessor→successor edge; removes the non-atomic `renew → enqueue → ack` gap documented in #604/#606 |
| `Mailbox.fenced_transaction(claim)` | Package-internal context manager: starts `BEGIN IMMEDIATE`, validates the claim is still `claimed` with exact owner/fence/revision and live lease, yields the transaction connection for a caller-owned namespaced journal, commits only if validation and callback succeed. Callback must not call `Mailbox` methods recursively. | L3 `worker._EffectJournal`; eliminates direct `mailbox_messages` SQL from L3 |

Compatibility rules: original method signatures, error classes, return
shapes, and schema version stay unchanged; additive methods are exercised by
new tests alongside existing `tests/test_mailbox.py` and
`tests/test_db_schema.py`. No migration engine is introduced until a real
schema version change is needed.

### Layer 2 — Delivery, Scheduling, Dependencies, Routing, Fairness, Mailbox Semantics

**Owned modules**

- `src/mansio_v1/scheduler.py` (from #605 after refactor): task/agent specs,
  dependency gating, project routing, worker assignment, per-project
  round-robin fairness, polling loop, and `MailboxQueue` adapter.
- `src/mansio_v1/elastic.py`: additive bounded execution for logical agents.
  Async agent state machines consume structural readiness subscriptions; fixed
  DB and synchronous-work pools execute all blocking operations. It imports
  only the L2 scheduler and never imports a readiness implementation.

**Owned behavior**

- Dependency readiness is evaluated before claim; tasks with unsatisfied or
  missing dependencies remain `pending` and are never claimed, so attempts and
  fences do not inflate and all-blocked polling does not dead-letter work.
- One task per project uses a project recipient/namespace (`proj:<id>` or the
  existing project recipient); cross-project isolation is asserted by tests.
- `workers >= projects` validation, deterministic assignment order, and
  completion/drain stop condition (do not sleep the full timeout after all
  tasks are terminal).
- Fairness is a measured scheduling policy, not a core guarantee. Report
  active workers, completion Gini, and config alongside any claim; no fairness
  or performance claim is inferred from #605/#606 alone.
- **Must call only public L1 APIs** (`enqueue`, `claim_specific`, `ack_with_messages`,
  `release`, `list_messages`, `recover_expired`, `get`). It must not run SQL
  against `mailbox_*`, must not recreate claim/lease logic in `_claim_specific`
  or raw-SQL `release`, and must not keep an in-memory `_leases` map as the
  source of truth (a returned `Claim` receipt is the authority).
- `FlockQueue` and any POSIX file+flock comparator are **research/test
  comparators**, not `src/mansio_v1` production modules. Keep them in
  `research/` or test support; do not ship them alongside `MailboxQueue`.

**Compatibility**

- No table or schema is added by L2 for the current workload: task dependency
  metadata stays in the task payload/body with project routing; if a later
  indexed dependency store is justified, it must be an additive versioned L1
  extension, not a second database/queue core.
- If #605's `Task`, `AgentSpec`, `BipartiteScheduler`, and `MailboxQueue` names
  are kept, existing tests can be ported without changing their public shape.

### Layer 3 — Collaboration: Identity, Causality, Context, Artifacts, Multi-turn

**Owned modules**

- `src/mansio_v1/envelope.py` (typed message envelope: `schema_version`,
  `text`, optional `ArtifactRef`, `hop`, `revises`, `retracts`).
- `src/mansio_v1/runtime.py` (`RuntimeAdapter` protocol,
  `RuntimeCapabilities`, `SafePoint`/`SafePointPolicy`, `WakeBudget`,
  `CircuitBreaker`, `TurnRequest`/`TurnResult`).
- `src/mansio_v1/worker.py` (`AgentWorker` polling loop, effect journal
  `runtime_meta`/`runtime_effects`, deterministic replies, artifact handoff,
  replay, multi-turn hop/fencing behavior).
- `src/mansio_v1/agentabi_adapter.py` and `src/mansio_v1/rosetta.py`: optional
  runtime adapters; no mandatory dependency; no credentials persisted.
- `src/mansio_v1/artifacts.py` (already merged on main): artifact reference
  contract and `LocalCas`; owned as the stable L3 artifact module, not moved
  or renamed. `design/ARTIFACT_CONTRACT.md` remains authoritative.

**Owned behavior and boundaries**

- Identity remains the durable `agent_id` plus unique worker `owner` and
  mailbox sender/recipient fields; L3 adds no separate identity service and
  reuses ADR 0001/0002 terms. A wake hint is never delivery proof; the durable
  mailbox row and fenced ACK are.
- Causality/context: envelope hop and `revises`/`retracts` validation,
  deterministic reply ids, effect key over message id + body digest, and
  replay/flush after crash. Schema stays namespaced (`runtime_meta`,
  `runtime_effects`); L3 never reads/writes `mailbox_*` SQL directly.
- `worker._EffectJournal` must use L1 `fenced_transaction(claim)` (or the final
  equivalent) so claim validity and effect insertion share one transaction
  without duplicating mailbox schema knowledge.
- Artifacts are published/resolved only through `LocalCas` public API; no
  direct `artifact_*` SQL outside `artifacts.py`.
- Model adapters are behind `RuntimeAdapter`; deterministic CI never calls a
  network/model; live Rosetta E2E remains opt-in and gated by an explicit env
  flag, with sanitized evidence preserved.

## 3. Import and table ownership rules (enforced)

| Owner | Allowed internal imports | Owned tables | May not contain |
| --- | --- | --- | --- |
| `db.py` | none | none | any table SQL |
| `mailbox.py` | none | `mailbox_meta`, `mailbox_messages` | scheduler/worker/artifact imports |
| `artifacts.py` | `mansio_v1.db` | `artifact_meta`, `artifact_refs`, `artifact_leases` | mailbox/runtime/worker/scheduler imports |
| `envelope.py` | `mansio_v1.artifacts` | none | mailbox SQL |
| `runtime.py` | `mansio_v1.artifacts` | none | mailbox SQL |
| `agentabi_adapter.py` | `mansio_v1.runtime` | none | mailbox SQL |
| `rosetta.py` | `mansio_v1.runtime` | none | mailbox SQL |
| `worker.py` | `db` (L3 journal connection only), `mailbox`, `artifacts`, `envelope`, `runtime` | `runtime_meta`, `runtime_effects` | mailbox/artifact SQL |
| `profiling.py` | none | none | mailbox/scheduler/readiness imports; research/flock imports; enabled by default |
| `scheduler.py` | `mailbox`, `profiling` | none | `db.connect`/raw SQL; mailbox SQL; file+flock core in `src` |
| `elastic.py` | `scheduler`, `profiling` | none | readiness implementation imports; `db.connect`/raw SQL; mailbox SQL; per-agent threads/connections |
| `readiness.py` | `mailbox`, `profiling` | none | claims/ACK/release/recovery, agent execution, raw SQL, research/flock imports |

`tests/test_architecture_boundaries.py` checks the current tree and will
check newly added top-level modules when present. It is deliberately a static
test: it needs no database, network, model, or timing assumptions. It enforces
the allowlists, single table ownership, rejection of `research.*` imports from
production, and rejection of `fcntl`/`FlockQueue` in production. Nested
production packages are out of scope until the scanner in `_module_files()` is
extended. Public-export compatibility is asserted by
`tests/test_public_imports.py`, not duplicated by the boundary test.

## 4. Incremental migration plan preserving compatibility

Each step is independently revertible; no step requires rewriting an existing
branch or dropping research evidence.

1. **M0 — this draft PR (docs + static boundary test).** No runtime change.
   Reviewers agree on ownership names, additive L1 APIs, and merge order.
2. **M1 — L1 additive API PR from `main`.** Add `claim_specific`, `release`,
   `ack_with_messages`, and `fenced_transaction` to `mailbox.py`; keep
   `MAILBOX_SCHEMA_VERSION = 1`; add concurrency/fencing/idempotency tests;
   preserve existing tests and public exports. Rollback: revert the one module
   plus tests; no data migration.
3. **M2 — adapt and merge PR #603 (L3 runtime worker).** Replace direct
   `mailbox_messages` access in `worker._EffectJournal` with the L1 fenced
   transaction; keep `Envelope`, `RuntimeAdapter`, `AgentWorker`, exports, and
   docs compatible; run deterministic tests plus existing artifact/mailbox
   suites; keep live Rosetta opt-in. No model traffic in CI.
4. **M3 — refactor and merge PR #605 (L2 scheduler).** Replace direct SQL
   claim/release/done paths with L1 public APIs; remove `FlockQueue` from
   `src/mansio_v1` (move to research/test comparator); stop in-memory `_leases`
   from being authoritative; fix drain stop. Preserve `tests/test_overlap.py`
   semantics and the committed 8-agent/3-project manifest evidence.
5. **M4 — merge PR #604 and PR #606 research evidence.** They add only
   `research/` files and do not touch production modules. Preserve raw result
   JSON, logs, manifests, and `SHA256SUMS`; do not rerun or rewrite evidence
   merely to merge. They can merge before M2/M3 if owners prefer minimal risk
   first, because neither affects `src/mansio_v1` or the boundary test.
6. **M5 — follow-up cleanup only after owner confirmation.** Evaluate obsolete
   worktrees/branches/sessions listed in section 7; do not delete anything
   containing uncommitted files or unreviewed evidence.

Compatibility guarantees across all steps: no `PRAGMA user_version` writes, no
renaming/removal of current public methods or error types, no change to artifact
digest/ref semantics, no new mandatory dependency, and no change to the schema
of existing tables without a separate versioned migration PR.

## 5. Layer-specific E2E and benchmark evidence

| Layer | Deterministic gate (CI-safe) | Failure/race E2E | Research benchmark / evidence |
| --- | --- | --- | --- |
| L1 core | `tests/test_db_schema.py`, `tests/test_mailbox.py`; new tests for `claim_specific`, `release`, `ack_with_messages`, `fenced_transaction` | SIGKILL recovery, stale ACK/release rejection, lease expiry/takeover, idempotent replay, all-blocked no-attempt inflation | #606 deterministic A/B minimal queues vs `Mailbox`: 45/45 DAG trials, 567/567 verified, 9/9 crash, 9/9 stale; report no Mansio benefit on that bounded workload (do not generalize); keep in `research/` |
| L2 scheduling | `tests/test_overlap.py` (8 agents, 3 projects, 3-stage DAG; dependency order, isolation, no duplicate claims) plus no-direct-SQL boundary test | all-blocked polling, missing dependency, release/reclaim, drain stop, stale same-agent fence, cross-project isolation | #605 deterministic manifest at 8×3; model-backed run was blocked (gateway unavailable) and is explicitly not claimed; future benchmark expands workers/projects with active-worker and Gini reporting |
| L3 collaboration | `tests/test_runtime_contract.py`, `tests/test_worker.py`, artifact tests; no network/model | crash before/after effect commit and ACK, supersede during invoke, hop limit, budget/breaker, invalid output, artifact access/integrity, multi-turn reply replay | Optional `MANSIO_RUN_LIVE_ROSETTA=1` two-agent E2E and sanitized smoke manifest from #603; not a CI gate and not reproducible without tunnel/key access |

Rules for reporting: benchmark numbers are tied to commit/script hashes,
filesystem, CPU, seeds, and limits; simulated work is not model quality or
token cost; negative/equivalence findings are reported as such; no fabricated
results or production-readiness statements.

## 6. Halting conditions / open questions for review

- Should additive L1 API be one small PR or one method per PR? Recommended:
  one L1 PR for shared transaction review, but `claim_specific` + `release`
  can land separately from `ack_with_messages` if review surface is large.
- Does `release(claim)` advance `fence` and `revision`? This draft requires
  both, so a released receipt cannot later ACK; implementation PR must lock
  the exact attempt-count rule and test it.
- Is recipient-per-project (`proj:<id>`) or a separate project column the L2
  routing key? Current #605 uses project recipient; keep it until a concrete
  scale need justifies a schema addition.
- `docs/mailbox.md` currently documents the mailbox core; after M1 it must be
  updated in the same PR as the additive APIs. No new ADR number is claimed by
  this draft.

## 7. Branch, worktree, and session audit (read-only)

Audit observed at 2026-12-21T03:59Z. `git status --porcelain --untracked-files=all`
was run in every worktree; no branch was modified. **This section is a
point-in-time audit snapshot, not a live invariant:** PR tips, worktrees, and
review branches change independently. For example, PR #606 has since advanced
from `7ce7e5e` to `df8a4ee` with changes only under
`research/minqueue_baseline/` (research-only, no production-boundary impact);
re-verify current tips before acting on any cleanup or merge step.

### 7.1 Open PR branches (preserve)

| PR | Branch / tip | Diff base | Files / overlap | State observed | Action |
| --- | --- | --- | --- | --- | --- |
| #603 | `v1/runtime-e2e` `9e2560d` | `e8c6b84` (6 commits) | runtime/envelope/worker/rosetta/agentabi/tests/docs + smoke results | DRAFT; GitHub mergeable CLEAN | preserve; update journal guard after M1; do not force-push |
| #604 | `research/v1-dependent-collab` `16d2aa8` | `e8c6b84` (16 commits) | `research/collab/` only | OPEN; GitHub mergeable CLEAN | preserve; merge as evidence after owner sign-off |
| #605 | `research/v1-overlap-baseline` `02d2e3b` | `8c1635c` (9 commits) | 5 files: `src/mansio_v1/scheduler.py`, `tests/test_overlap.py`, `scripts/gen_manifest.py`, `results/manifest.json`, `results/SHA256SUMS` | DRAFT; GitHub mergeable CLEAN; model-backed run blocked | preserve; refactor L2 direct SQL/FlockQueue before merge |
| #606 | `research/minimal-reliable-queue` `7ce7e5e` | `8c1635c` (6 commits) | `research/minqueue_baseline/` only | DRAFT; GitHub mergeable CLEAN | preserve; merge as evidence; never import A/B into `src` |

Note: PR #604 worktree `/home/pding/projects/mansio-v1-collab-research` is
at local `fcf90d4` while its remote tracking/PR head is `16d2aa8` (two newer
commits: Ruff cleanup and provenance docs). Do not reset or force it; update
only through the PR owner. PR #604's remote head also differs from local
`pr604`/`origin/pr604` at `f9254e0`; treat that as a duplicate snapshot.

### 7.2 Merge order and cherry-picks (proposal only; not executed)

Recommended order: **M0 (this draft) → M1 L1 additive API → #603 after M2
adaptation → #605 after M3 refactor → #604 → #606.** Since #604/#606 add only
`research/` files and do not touch `src/`, they may alternatively merge in
parallel before #603/#605; neither changes the boundary test or production
code. Do not merge #605 as-is: its `scheduler.py` violates L2 ownership and
would fail the static boundary test. Do not merge #603 as-is if the boundary
test is on main: its `worker.py` directly names `mailbox_messages` for the
effect journal; M2 replaces that with L1 `fenced_transaction`.

No cherry-picks are recommended for normal merges; merge the reviewed PR
heads. If a linear replay is explicitly required by the owner, replay each
branch's own commits onto a **new** branch (never rewrite the original) using
these observed ranges:

| PR | First..last on branch | Replay range |
| --- | --- | --- |
| #603 | `a70c98d..9e2560d` | `a70c98d^..9e2560d` (6 commits) |
| #604 | `88c6761..16d2aa8` | `88c6761^..16d2aa8` (16 commits) |
| #605 | `c5002da..02d2e3b` | `c5002da^..02d2e3b` (9 commits) |
| #606 | `75183f0..7ce7e5e` | `75183f0^..7ce7e5e` (6 commits) |

Do **not** cherry-pick `FlockQueue`, `MinimalQueueA/B`, or
`sqlite_polling*` into `src/mansio_v1`; they are research comparators.
`pr-603-review`/`pr-603-int` (at `9e2560d`), `pr-604-review`/`pr-604-int` (at
`16d2aa8`), `pr-605-review` through `-v6` (tips `4e1d81e`..`02d2e3b`), and
`pr-606-review` (at `7ce7e5e`) are review snapshots; plus
`origin/main-review-check` at `8c1635c` (same as current main). They are
candidates for remote cleanup only after the corresponding PR is closed and
the owner confirms no review depends on them. `origin/pr604`/local `pr604` at
`f9254e0` is a duplicate #604 snapshot; same rule. `origin/research/auth-profile-20261218`
has 815 commits ahead of main and is unrelated old research; preserve.

### 7.3 Worktrees and dirty/untracked protection

| Worktree | Branch/HEAD | Status at audit | Proposed action |
| --- | --- | --- | --- |
| `/home/pding/projects/mansio-v1-main` | `research/mansio-v1-manuscript` `0356ae6` | clean | preserve manuscript work; current directory used by manuscript session |
| `/home/pding/projects/mansio-v1-runtime-e2e` | `v1/runtime-e2e` `9e2560d` | clean | preserve until #603 decision |
| `/home/pding/projects/mansio-v1-collab-research` | `research/v1-dependent-collab` `fcf90d4` | clean; 2 behind PR head | preserve; PR owner updates only |
| `/tmp/wt-overlap` | `research/v1-overlap-baseline` `02d2e3b` | clean | preserve until #605 decision |
| `/home/pding/projects/mansio-v1-minqueue` | `research/minimal-reliable-queue` `7ce7e5e` | clean | preserve until #606 decision |
| `/home/pding/projects/mansio-v1-experiments` | `research/lambda10-v1-experiments` `8df074d` | only generated `__pycache__` untracked under `research/collab/` and `src/mansio_v1/` | preserve; do not delete pycache until owner confirms; branch is already merged (#598) |
| `/home/pding/projects/mansio-v1-artifact-reduction` | `v1/artifact-reduction` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-minimal-core` | `v1/minimal-core` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-retention` | `v1/retention` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-comm-semantics` | `v1/comm-semantics` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-identity-presence` | `v1/identity-presence` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-fairness-coordination` | `research/v1-fairness-coordination` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-multimodel-coordination` | `research/v1-multimodel-coordination` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-scaling-ladder` | `research/lambda10-scaling-ladder` | clean, merged | cleanup candidate after review |
| `/home/pding/projects/mansio-v1-auth-diagnosis` | `v1/auth-diagnosis` | clean; PR #586 merged per GitHub but branch not an ancestor of main | verify before cleanup; do not force-delete |
| `/home/pding/projects/mansio-v1-p0-review` | `v1/p0-review` | clean; PR #588 merged per GitHub but branch not an ancestor of main | verify before cleanup; do not force-delete |
| `/home/pding/projects/mansio-v1-pr604-lint` | detached `16d2aa8` | clean | temporary lint worktree; cleanup candidate after #604 decision |
| `/tmp/p0review-606-v1` | detached `7ce7e5e` | clean | concurrent review snapshot; do not touch |
| `/home/pding/projects/mansio-v1-main/.claude/worktrees/docs+lambda10-research-migration` | branch locked to session pid `798846` | path missing; pid not alive at audit; worktree locked | do not touch now; owner may `git worktree unlock` then `git worktree prune` after confirming no live session |
| `/home/pding/projects/mansio-v1-arch-convergence` | `docs/v1-layer-convergence` `8c1635c` | clean (this draft) | keep for PR review |

Safe cleanup commands are proposals only and require clean status first; for
example for a confirmed merged clean worktree:

```bash
git -C <worktree> status --porcelain --untracked-files=all   # must be empty
git worktree remove <worktree>                               # no --force
git branch -d <merged-branch>                                # refuses if not merged
```

For the missing locked worktree, only after confirming pid `798846` is not a
live session: `git worktree unlock /home/pding/projects/mansio-v1-main/.claude/worktrees/docs+lambda10-research-migration`
then `git worktree prune`. Do not run either as part of this draft.

### 7.4 tmux audit (proposal only)

Observed Mansio-related sessions via `tmux list-panes -a`:

| Session | Directory / command | Assessment | Proposed action |
| --- | --- | --- | --- |
| `mansio-research-html` | `/home/pding/projects/mansio-v1-main` (`claude`) | active manuscript work | preserve |
| `mansio-runtime-swarm` | `/home/pding/projects/mansio-v1-main` (`claude`) | shares main worktree path; possibly active runtime work | preserve; do not kill without owner confirmation |
| `mansio-research-independent` | `/home/pding/projects/mansio-v1-experiments` (`claude`) | worktree has untracked pycache; branch merged | preserve until owner confirms session idle and pycache/evidence reviewed |
| `mansio-v1-p0-review` | `/home/pding/projects/mansio-v1-p0-review` (`claude`) | branch worktree merged/verified needed | preserve until owner confirms idle; then optionally `tmux kill-session -t mansio-v1-p0-review` |
| `mansio` | `/home/pding/projects/mansio` (v0 repo: bash/node) | v0 historical workspace, not v1 | preserve |

No tmux session was killed. Exact cleanup command only for a confirmed idle
session, e.g. `tmux kill-session -t mansio-v1-p0-review`; do not automate
session kills while Claude reviewers are active.

## 8. Provenance

- Main baseline tree inspected: `git show origin/main:<path>` for `db.py`,
  `mailbox.py`, `artifacts.py`, `docs/mailbox.md`, `MIGRATION.md`, ADR 0001-0003.
- PR branches inspected read-only: #603 `9e2560d`, #604 `16d2aa8`, #605
  `02d2e3b`, #606 `7ce7e5e`; PR metadata from `gh pr view` at audit time.
- Local baseline verification in this worktree: `python3 -m pytest -q` and
  `ruff check src tests` were run before adding this document/test; record the
  results in the PR body after the boundary test is added.
- No model calls, network requests, database runs, merges, pushes of existing
  branches, deletions, or force operations were performed for this audit.
