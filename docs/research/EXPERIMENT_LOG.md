# Mansio v1 experiment log (living record)

- Canonical path: `docs/research/EXPERIMENT_LOG.md`
- Status: living document; append/update entries with real provenance only.
- Scope: bounded research experiments on Mansio v1; this is not a
  production-readiness claim.
- Related: `docs/architecture/v1-layer-convergence.md`, `MIGRATION.md`,
  `research/`, `results/`, `docs/research/manuscript/` (manuscript branch).

## Required fields for every entry

Every experiment entry must record, or explicitly mark unavailable:

- **Date (UTC)** and **host/CPU/filesystem/process constraints**
- **Code SHA** (commit at run + whether source was dirty)
- **Exact command(s)** and script SHA-256 / config
- **Seeds** and parameter matrix
- **Raw artifact paths** + checksums (`SHA256SUMS` or equivalent)
- **Result summary** linked to raw JSON
- **Negative results / no-benefit findings** stated as such
- **Blockers** (for example gateway unavailable, no site approval)
- **Comparison caveats** (timing asymmetry, simulated work, assignment
  imbalance, single CPU, no model/token load)
- **Safety**: no secrets/API keys in records; no Lambda10 model load without
  site/owner approval; new model E2E experiments move to buttercup with an
  independent repeat on monolith; preserve existing Lambda10 evidence.

## Entries

### 2026-12-21 — Minimal reliable SQLite queue A/B vs Mansio Mailbox (#606)

- **Status:** merged in PR #606, merge commit
  `06dd0b72e4b5ad89ddcc0c74f7cbe94e57f06e3e`; PR head
  `28a970bb196b8046511b9a083a2d4c987dff7f47`; independent re-review at that
  head returned **PASS**.
- **Question / predeclared hypotheses:** H1 correctness, H2 performance
  (negative/inconclusive allowed), H3 faults, H4 complexity. A = minimal
  single-table queue; B = A + dependency/project isolation; comparator =
  real `src/mansio_v1/mailbox.py` `Mailbox`. Optional POSIX file+flock C was
  not implemented.
- **Date (UTC):** 2026-12-21 final rerun; code commit at run
  `5f097362cbc536591bd89ae99e389d63ebbfe97f`, `source_dirty=false`.
- **Host/toolchain:** Linux 6.18.68 x86_64, Python 3.14.10, SQLite 3.55.0;
  local **btrfs** (not Lambda10 ext4), 1 CPU (`taskset -c 0`), `nice -n 19`;
  no explicit ulimit caps applied (inherited/unlimited rlimits recorded:
  CPU/AS/FSIZE `[-1,-1]`, NOFILE `[524288,524288]`). No model calls, tokens,
  gateway traffic, network, or sustained load.
- **Seeds/matrix:** seeds `20261220,20261221,20261222`; configs
  `(workers,projects) = (1,1),(2,1),(4,1),(8,1),(8,3)`; protocols A, B,
  Mansio. Normal lease 5000 ms, crash lease 2000 ms, stale lease 1000 ms,
  poll 5 ms, simulated work 2 ms, timeout 30 s.
- **Commands (from merged `research/minqueue_baseline/README.md`):**
  - `PYTHONPATH=src:. python3 research/minqueue_baseline/run_matrix.py --out research/minqueue_baseline/results --seeds 20261220,20261221,20261222 --workers 1,2,4,8 --projects-multi 3 --work-ms 2 --poll-ms 5 --lease-ms 5000 --crash-lease-ms 2000 --stale-lease-ms 1000 --timeout-s 30`
  - `PYTHONPATH=src:. python3 research/minqueue_baseline/analyze.py --results research/minqueue_baseline/results`
  - local tests: `PYTHONPATH=src:. python3 -m pytest research/minqueue_baseline/tests/test_minqueue.py -q` (18 passed)
- **Raw artifacts:** `research/minqueue_baseline/results/dag.json`,
  `crash.json`, `stale.json`, `summary.json`; checksum file
  `research/minqueue_baseline/SHA256SUMS` (SHA-256 of the checksum file:
  `85985a27a61410126257ced3896998f0170e2a25404abd326d7355d6ad94e189`);
  11/11 entries verified in independent review.
- **Results (exact from committed JSON/README):**
  - DAG: 45/45 trials pass; **567/567 tasks verified**; 0 wrong, 0 duplicate
    effects, 0 incomplete, 0 errors, 0 live threads.
  - Crash (2-stage DAG, SIGKILL): 9/9 trials; **18/18 tasks verified**;
    recovery claim p50 **2054.2 ms** / p95 **3023.0 ms** (includes 2000 ms
    lease and local fsync/scheduling; not protocol speed).
  - Stale: 9/9 trials pass; expired release before reclaim rejected 9/9;
    stale ack/release rejected 9/9; duplicate effects 0.
  - Matched effects: A − Mansio wall median **−1.37 ms** (bootstrap 95% CI
    −1.81 to −0.21); B − Mansio median **−4.23 ms** (CI −4.91 to −2.56).
    Rerun magnitudes vary with scheduler/IO noise; independent review rerun
    showed CIs spanning zero for some comparisons.
- **Negative / no-benefit finding:** no Mansio benefit demonstrated on this
  bounded deterministic workload; A/B match or are modestly faster in tiny
  absolute milliseconds. Do not generalize to real models, ANL, network, or
  production.
- **Comparison caveats:** deterministic 2 ms simulated work (no LLM prompts,
  token budgets, or SWE hidden tests); single process with threads for DAG;
  1 CPU/btrfs; 3 seeds; effective active workers at 8w/1p = 3; A is not
  project-isolated and A−Mansio is not assignment-matched at 8w/3p;
  **B pre-enqueues tasks during setup outside timed region while A/Mansio
  enqueue successors in timed `complete()`** (and Mansio calls extra `get()`
  for replay detection), so B−Mansio is not a pure queue comparison; Mailbox
  release used non-atomic pre-check + `supersede` at run time; A/Mansio
  ACK→successor enqueue was two steps (crash between not injected). L1 PR
  #608 adds atomic `release` / `ack_with_messages` to address these API gaps.
- **Blockers:** model-backed trials not run (no gateway/network load; no
  site approval needed/requested for deterministic-only run).

### 2026-12-21 — Architecture convergence and L1 core (integration milestones)

- **PR #607** merged at `cd459f93e5a852f8031ed251b15fe35b2d6ce0ac`:
  `docs/architecture/v1-layer-convergence.md` and static boundary tests.
  Independent review: BLOCK at `f467e64`, PASS at `5ae6737`; tests 110 passed.
- **PR #608** (L1 reliable-core additive API, branch `v1/l1-reliable-core`):
  reviewed head `1cf8e26cfb99a287e746310243e696eb681f4eb6`, merged main
  `8dad557` (independent review PASS at `1cf8e26`; 122 tests passed; ruff clean
  on changed files and binary ruff src tests clean). Adds `claim_specific`,
  `release`, `ack_with_messages`, `fenced_transaction`, `OutgoingMessage`;
  schema v1 unchanged. No new model experiments in this change.

### Pending / not yet run (do not cite as results)

- **#604 dependent collaboration** (`research/v1-dependent-collab` at
  `16d2aa8`): open PR, research-only; raw artifacts remain under
  `research/collab/results/` in the branch until merged. Evidence
  preservation/merge review in progress; no new numbers copied here until
  merged.
- **#605 bipartite scheduler** (`research/v1-overlap-baseline` at `02d2e3b`):
  open draft; deterministic 8-agent/3-project manifest in branch. L2 refactor
  to L1 public APIs required before merge; model-backed run was blocked
  (gateway tunnel refused at time of PR) and is not claimed.
- **#603 runtime E2E** (`v1/runtime-e2e` at `9e2560d`): open draft; sanitized
  smoke evidence under `results/runtime-e2e/` in the branch; L3 adaptation to
  `fenced_transaction` required before merge. Live Rosetta tests remain
  opt-in and are not a CI gate.
- **New model E2E experiments:** planned on **buttercup** with an independent
  repeat on **monolith**; no new model trials run on Lambda10; existing
  Lambda10 evidence under `results/` and `research/` is preserved unchanged.

## Change log for this file

- 2026-12-21: initial canonical log created after #606 merge; records #606
  merged evidence and integration milestones #607/#608.
