# MANSIO experiment log (living record)

- Canonical path: `docs/research/EXPERIMENT_LOG.md`
- Status: living document; append/update entries with real provenance only.
- Scope: bounded research experiments on Mansio v1; this is not a
  production-readiness claim.
- **Storage contract vs backend vs topology:** the storage contract is
  backend-independent. SQLite WAL is the simplest reference implementation;
  single-host SQLite evidence is not an architectural limit of Mansio. Backend
  implementation and deployment topology are separated (see
  `docs/architecture/storage-contract.md`, PR #611).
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
- **Raw artifacts:** `research/minqueue_baseline/results/dag.json`
  (`a72255e6f85f33fac821c7f8d69524055dcbf6c600715e2a2b9f87699acd91cb`),
  `crash.json` (`684b6c7102df6e819dc7c59a1ef1e1d9603e81b61a0b6c5e2fd558dafb810b17`),
  `stale.json` (`2915bd34c6e7c6b9610cf934f4c860f7e109aa94f9ec3e4b11a194bf3fdab581`),
  `summary.json` (`69d76b2e3a53801296259420e31d4f096c02c8ad9aa2bdbab45da286deb14b7a`);
  checksum file `research/minqueue_baseline/SHA256SUMS` (SHA-256 of the checksum
  file: `85985a27a61410126257ced3896998f0170e2a25404abd326d7355d6ad94e189`,
  11/11 OK). Hostname observed at the run shell: `pding-x1`; raw JSON
  provenance records platform/kernel/arch (Linux 6.18.68-2-lts x86_64) and
  btrfs `/var/tmp`, not hostname; review PASS comment:
  `https://github.com/Oaklight/mansio/pull/606#issuecomment-7909057303`.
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

### 2026-12-21 — Storage contract vs backend vs topology; PostgreSQL contract study (PR #611 open)

- **Design correction:** SQLite WAL is the simplest reference implementation used
  to validate coordination semantics, **not** a single-host-only Mansio
  architectural requirement. Separate (1) storage contract, (2) backend
  implementation (SQLite reference; PostgreSQL/other shared DB), and
  (3) deployment topology (single host, remote/shared DB, multi-host).
- **Dates/host/toolchain:** 2026-12-21; host `pding-x1`; Linux 6.18.68-2-lts
  x86_64; Python 3.14.10; PostgreSQL 16.16 in ephemeral local loopback Docker
  container (`--cpus 1 --memory 256m`, 127.0.0.1:55432, removed after run);
  temporary test venv for psycopg/pytest. No model/gateway/ANL/network calls;
  local loopback DB only; no sustained load.
- **Code commit at run:** `9ec4f6f4aa04d1ae04941163f89f25e43aa08d32`
  (`source_dirty_for_study=false`); study branch
  `research/storage-contract-backend`, PR #611 (open).
- **Command:** `MANSIO_PG_DSN='postgresql://postgres:<test-only>@127.0.0.1:55432/mansio_contract' PYTHONPATH=src:. /tmp/mansio-pg-venv/bin/python research/backend_contract/run_study.py --out research/backend_contract/results/contract_study.json`
- **Contract tests (6 tests x 2 backends):** idempotent enqueue/conflict;
  concurrent claim single winner with 8 independent connections; stale
  same-agent ACK/release fencing; live release/reclaim/fence; recipient
  isolation; max-attempt dead recovery. PostgreSQL uses ordinary transactions,
  per-recipient transaction-scoped advisory locks, and `SELECT ... FOR UPDATE`;
  SQLite adapter runs real `src/mansio_v1/mailbox.py` `Mailbox`.
- **Results:** `sqlite_only` 6 passed; `postgres_only` 6 passed; combined **12
  passed** (rc 0). Raw artifacts: `research/backend_contract/results/contract_study.json`
  sha256 `a3110be064004521d378a4511944cf72731d42438e42001e5e7016c93f072e1b`;
  `research/backend_contract/SHA256SUMS` sha256
  `fa57d752b745142b1035fcd985ba84c988d2d735869b811cb754307a69bc08ac` (6/6 OK);
  script hashes inside JSON.
- **Honest limitations:** loopback container only; no multi-host deployment,
  partition/failover/latency/clock-skew tests; core contract subset (no
  `ack_with_messages`/`fenced_transaction` parity on PostgreSQL); 6 tests;
  no production-readiness or general portability claim. Evidence shows core
  contract backend portability on loopback; multi-host remains PLANNED.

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

### 2026-12-21 — Dependent collaboration evidence (#604, merged)

- **#604 dependent collaboration** (`research/v1-dependent-collab` head
  `16d2aa8`; merged main `16f951697c4c8b21a31943784828bafe2f95e025`):
  research-only; fresh-worktree check reported 20/20
  `research/collab/SHA256SUMS` OK (`SHA256SUMS` sha256 `62030b98...`,
  `summary.json` sha256 `d4d7b0e6...`), 13 collab tests passed; core 96/96
  oracle-verified, models 47/48, fault521 8/8, crash 10/12 oracle success
  (0 duplicates), stale rejected 4/4 with naive accepted 2/2. Negative
  fair-baseline finding: both protocols 100%, tokens within 0.79%, wall p50
  within 14.1% (inconsistent sign, <20% materiality) → no Mansio benefit on
  this bounded workload. Independent review PASS; merged to main.

### 2026-12-21 — Runtime worker, scheduler, and log merges (#603/#605/#609)

- **#603 runtime E2E** (`v1/runtime-e2e`, reviewed head
  `bb7c49755e4902156b21fdd659017ad73154afac`, merged main
  `2f5597331de6d42a9e7436f70df25dc1b1464b35`): merged; independent review
  PASS at bb7c497 (150 passed, 1 skipped, ruff clean); adapted worker journal
  uses `fenced_transaction`; sanitized smoke evidence preserved under
  `results/runtime-e2e/`. Live Rosetta tests remain opt-in and are not a CI
  gate.
- **#605 bipartite scheduler** (`research/v1-overlap-baseline`, PR head
  `6b4fc9ade5456d68d0e45f285b7ea3e742c817c5`, merged main
  `8ef791e58bf4`): historical head `02d2e3b` had independent PASS (120 tests,
  `results/manifest.json` sha256
  `71b924bab2a7c78cf8122baea7ae69d6ba27d91a39d08e4fb83093f6683721b6`,
  `events_stable_sha256`
  `81ad55dbec42b2817b32db0d43fb5d62f8b214adbcae7463f9b496bc67640f68`).
  L1-adapted heads `9d601b4` and `b96a209` had a head-specific **BLOCK**:
  `BipartiteScheduler.run` drain heuristic could stop with eligible successors
  still queued when a previously idle worker ran a task longer than
  `drain_idle_s` (reproduced 3-task P1-t0→P2-t1 slow .45s→P2-t2 chain with
  `drain_idle_s=.2` returning only 2 results). Fix `d572901`/head `6b4fc9a`
  marks the worker busy immediately after claim; independent review at
  `6b4fc9a` PASS on the blocking drain bug, L1/L2 boundary, tests (140
  passed), deterministic E2E, and manifest integrity (slow-task reproduction
  returns all 3 tasks). Ruff cleanliness under newer ruff 0.17.8 defaults was
  unconfirmed (rule-set drift, non-blocking). Model-backed run was blocked at
  PR time and remains not claimed.
- **#609 canonical log** merged main
  `9190dc14736b64298bfe3cbc8f115048d0773da2`; log copy here carries the
  design-correction follow-up.

### Planned / not yet run (do not cite as completed)

- **Multi-host topology + full shared-DB L1 parity (PLANNED):** bounded
  loopback PostgreSQL 16 core-contract study is recorded above (PR #611, open;
  6 tests/backend, 12 combined); still planned are multi-host deployment with
  network partitions, clock skew, lease expiry/takeover, reconnect/failover,
  and PostgreSQL parity for all additive L1 APIs (`ack_with_messages`,
  `fenced_transaction`). SQLite local WAL restrictions are
  implementation/topology limits, not Mansio architectural limits.
- **Long-horizon / self-hosting study (PLANNED):** multi-project (≥3
  projects), 8+ agents, multi-hour tasks; pre-registered protocol, review
  criteria, failure injection, and stop conditions.
- **Full model E2E matrix (PLANNED):** bounded buttercup + independent monolith
  smoke is recorded separately above (n=1/protocol/host, not matrix evidence);
  full model trials remain planned on buttercup with independent monolith
  repeat; no new Lambda10 model load; existing Lambda10 evidence preserved.

### 2026-12-21 — Bounded live smoke on buttercup + independent monolith repeat (new; not #604 matrix)

- **Status:** one small live smoke per host, not a full matrix/ranking experiment;
  no Lambda10 load; API keys removed and scanned absent; raw artifacts local.
- **Hosts/gateway:** buttercup Linux 7.3.4+deb13-amd64 x86_64, 16 CPU, tmpfs;
  monolith Linux 7.2.15-arch1-1 x86_64, 12 CPU, tmpfs. Both reached Rosetta
  HTTPS public endpoint directly; `/health` HTTP 200 `ready=true`, gateway
  `0.14.2.dev5`. Buttercup `/v1/models` capture failed (count 0, status null)
  while chat succeeded — no inventory claim from buttercup; monolith saw 45 IDs.
- **Code/script provenance:** PR604 harness copy at repo head `16d2aa8`;
  Buttercup `collab_harness_buttercup.py` sha256
  `893574c0ace8efeb804325672a488a7ed7b6f4f36c1b6a538536c906ce2f0edb`
  (original `collab_harness.py` sha256 `5722f0a1...`, only host FS guard
  relaxed for local tmpfs); Monolith `collab_harness_monolith.py` sha256
  `153e7faf0c599c5d8adb278ebb8eb433e392ee958f7e3f90d92e1fab22989cfc`.
- **Parameters:** `core` suite, protocols `mansio_v1` + `sqlite_polling`,
  2 agents, 1 job, 3 stages, seed `20261220`, `max_tokens=256`,
  temperature 0, reasoning low, concurrency 1/1, max RPM 30, max TPM 10000,
  call timeout 30 s, max attempts 2.
- **Results (per host):** 2/2 trials complete; oracle 1/1 each; 3 calls /
  395 tokens per trial (prompt 142, completion 253, reasoning 229); HTTP 200
  3/3 each; 0 retries/failures/duplicates. Wall per single trial per protocol:
  buttercup Mansio 1788.313 ms vs sqlite_polling 1339.929 ms; monolith
  1345.992 ms vs 1318.716 ms. **n=1 per protocol per host — not comparative
  model/latency evidence.** Cost unavailable (`cost_usd=null`).
- **Raw artifacts (local copies, hashes verified 2026-12-21):**
  `/home/pding/.local/share/mansio-research/20261221/buttercup-core-20261221.json`
  sha256 `023b5c13e7cb7edda70b739fd9cb2cbcec8fd32501f57a25b16bff7f52b62294`;
  `/home/pding/.local/share/mansio-research/20261221/monolith-core-20261221.json`
  sha256 `a92c17ef1fa1912f03865fb86724809581e0eaa2f2e6c2770dea8b5a8fbd36a6`.
  Remote temp paths reported by run session (`/tmp/mansio-buttercup-20261221/core.json`,
  `/tmp/mansio-monolith-20261221/core.json`) are not present on this host.
- **Caveats/blockers:** patched FS guard only for local tmpfs; not part of
  PR #604 committed matrix; one job/seed/2 agents/2 protocols; no model/token
  ranking or full-matrix claim; local artifacts only (not yet committed).

### 2026-12-21 — Design correction: storage contract vs backend vs topology; paper title/RQs

- **Status:** documentation/design correction; bounded backend-portability study follow-up in PR #611 (actual loopback PostgreSQL 16 core-contract tests); no model/ANL/Lambda10 run.
- **Decision:** SQLite WAL is the simplest reference implementation used to
  validate coordination semantics, **not** a single-host-only product
  requirement. Separate three axes:
  1. **Storage contract** — backend-neutral atomic claim/lease/fencing/ACK/
     recovery, atomic release/ACK+successor/fenced transaction, stale-fence
     rejection, crash/replay semantics, idempotent committed effect/ACK/reply
     replay.
  2. **Backend implementation** — SQLite WAL reference; bounded loopback
     PostgreSQL 16 experiment passed the same 6 core contract tests (PR #611,
     open, 12 combined). Full additive L1 API parity and other backends remain
     untested.
  3. **Deployment topology** — single-node local SQLite is the current tested
     topology; multi-host shared-DB/replicated topology is PLANNED and untested
     (network partitions, clock skew, lease expiry/takeover, failover/reconnect).
- **Non-claim:** local SQLite WAL restrictions are implementation/topology
  limits, not architectural limits of Mansio. Core contract loopback
  portability is now bounded evidence (PR #611); multi-host topology, full
  additive API parity, scale, and production behavior remain untested. Earlier
  deterministic results remain scoped to the SQLite reference and named
  host/filesystem.
- **Paper updates:** title changed to *MANSIO: Reliable Coordination for
  Overlapping Multi-Agent Workloads*; RQs aligned as RQ1 minimal reliable core,
  RQ2 overlapping projects, RQ3 long-horizon collaboration; evidence matrix
  split by backend/topology axis and updated for merged #603/#605/#609;
  bounded loopback backend contract study recorded as open PR #611 evidence;
  multi-host topology remains PLANNED.
- **Location:** paper branch `research/mansio-paper-rqs` (PR #610); canonical
  main log updated via follow-up docs PR.

## Change log for this file

- 2026-12-21: initial canonical log created after #606 merge; records #606
  merged evidence and integration milestones #607/#608; paper RQ rewrite and
  bounded buttercup/monolith smoke entry added in paper branch; design
  correction separating contract/backend/topology added.

### 2026-12-21 — Paper RQ rewrite / manuscript planning (no new experiments)

- **Status:** documentation/planning only; no model/network/database runs.
- **Scope:** rewrote manuscript RQs into three systems-research questions aligned to
  L1 minimal reliable core, L2 overlapping agent–project scheduling/fairness/isolation,
  and L3 long-horizon collaboration semantics beyond queues, with hypotheses,
  existing evidence status, fair baselines, metrics, missing experiments,
  falsification criteria, and validity threats.
- **Evidence status preserved:** #606 merged evidence and negative no-benefit
  finding; #604 merged main `16f9516` (negative steady-state result preserved);
  #608 merged `8dad557`; #603 merged `2f55973`; #605 merged `8ef791e`;
  #607 merged architecture guards; #609 log merged `9190dc1`; bounded loopback
  PostgreSQL 16 core-contract study is open PR #611 evidence; long-horizon/
  self-hosting and multi-host topology remain PLANNED.
- **Key wording constraints added:** no exactly-once side effects (at-least-once
  before journal commit, idempotent after commit); no universal central-free
  claim (scoped local SQLite design); union oracle upper bound distinct from
  executable merged patch; B/Mansio timing asymmetry and compaction/budget
  confounds explicitly retained.
- **Location:** paper branch `research/mansio-paper-rqs` (isolated worktree
  `/home/pding/projects/mansio-v1-paper-rqs`), updating
  `docs/research/manuscript/index.html`, `methodology.html`, and this log copy.
  Canonical log is on main (`docs/research/EXPERIMENT_LOG.md`, #609
  `9190dc1`); design-correction follow-up requested via peer PR.
