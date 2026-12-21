# Mansio v1 experiment log (living record)

- Canonical path: `docs/research/EXPERIMENT_LOG.md`
- Status: living document; append/update entries with real provenance only.
- Scope: bounded research experiments on Mansio v1; this is not a
  production-readiness claim.
- **Storage contract vs backend vs topology:** the storage contract is
  backend-independent. SQLite WAL is the simplest reference implementation;
  single-host SQLite evidence is not an architectural limit of Mansio. Backend
  implementation and deployment topology are separated below (see
  `docs/architecture/storage-contract.md`).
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
- **Design correction (2026-12-21):** SQLite WAL is the simplest reference
  implementation for validating coordination semantics, not a single-host-only
  product requirement. Keep the normative storage contract (atomic
  claim/lease/fencing/ACK/recovery), backend implementation, and deployment
  topology separate; never equate local SQLite WAL limits with Mansio
  architectural limits. Paper working title: **MANSIO: Reliable Coordination
  for Overlapping Multi-Agent Workloads** (RQ1 minimal reliable core, RQ2
  overlapping projects, RQ3 long-horizon collaboration).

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

### 2026-12-21 — Storage contract vs backend vs topology; PostgreSQL backend contract study

- **Design correction (mandatory framing):** SQLite WAL is the simplest reference
  implementation used to validate coordination semantics, **not** a
  single-host-only Mansio architectural requirement. Separate:
  (1) storage contract (atomic claim/lease/fencing/ACK/replay/recovery/release),
  (2) backend implementation (SQLite reference; PostgreSQL/other shared DB
  alternatives), and (3) deployment topology (single process, local multiprocess,
  remote/shared DB, multi-host). Local SQLite WAL limitations are evidence scope
  limits of that backend, not Mansio architectural limits.
- **Docs:** `docs/architecture/storage-contract.md` (contract/topology matrix and
  multi-host requirements); study in `research/backend_contract/`.
- **Date (UTC) / host / process:** 2026-12-21; host `pding-x1`; Linux
  6.18.68-2-lts x86_64; no sustained load; default local Python 3.14.10 with
  temporary test venv for psycopg/pytest; PostgreSQL 16.16 in an ephemeral local
  loopback Docker container (`--cpus 1 --memory 256m`, 127.0.0.1:55432, removed
  after run). No model/gateway/ANL/network calls; local loopback DB only.
- **Code commit at run:** `9ec4f6f4aa04d1ae04941163f89f25e43aa08d32`
  (`source_dirty_for_study=false`).
- **Command:**
  `MANSIO_PG_DSN='postgresql://postgres:<test-only>@127.0.0.1:55432/mansio_contract' PYTHONPATH=src:. /tmp/mansio-pg-venv/bin/python research/backend_contract/run_study.py --out research/backend_contract/results/contract_study.json`
- **Contract tests (same 6 tests parameterized over both backends):**
  idempotent enqueue/conflict; concurrent claim single winner with 8 independent
  connections; stale same-agent ACK/release fencing; live release/reclaim/fence;
  recipient isolation; max-attempt dead recovery.
- **Results:** `sqlite_only` 6 passed; `postgres_only` 6 passed; combined **12
  passed** (rc 0). PostgreSQL backend uses ordinary transactions, per-recipient
  transaction-scoped advisory locks, and `SELECT ... FOR UPDATE`; SQLite adapter
  runs real `src/mansio_v1/mailbox.py` `Mailbox`.
- **Raw artifacts:** `research/backend_contract/results/contract_study.json`
  (sha256 `a3110be064004521d378a4511944cf72731d42438e42001e5e7016c93f072e1b`);
  `research/backend_contract/SHA256SUMS` (sha256
  `fa57d752b745142b1035fcd985ba84c988d2d735869b811cb754307a69bc08ac`;
  6/6 OK). Script hashes are inside `contract_study.json`.
- **Honest limitations:** loopback container only (no multi-host deployment,
  network partition/failover/latency/clock-skew tests); contract subset
  (claim/lease/fence/ack/release/replay/recovery; PostgreSQL adapter does not
  yet implement full additive L1 APIs such as `ack_with_messages` /
  `fenced_transaction`); 6 tests; no sustained load and no production-readiness
  claim. Evidence demonstrates backend portability of the core storage contract,
  not that SQLite is the architecture or that multi-host is validated.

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

### Pending / not yet run (do not cite as results)



- **#605 bipartite scheduler** (`research/v1-overlap-baseline`): open draft.
  Historical head `02d2e3b` had independent PASS (120 tests, 16 targeted,
  Ruff clean, `results/manifest.json` sha256
  `71b924bab2a7c78cf8122baea7ae69d6ba27d91a39d08e4fb83093f6683721b6`,
  embedded `events_stable_sha256`
  `81ad55dbec42b2817b32db0d43fb5d62f8b214adbcae7463f9b496bc67640f68`).
  L1-adapted head **`9d601b499440ec53eb8e141626380d461505c587`** has a
  head-specific independent **BLOCK**: `BipartiteScheduler.run` drain
  heuristic can stop with eligible successors still queued when a previously
  idle worker runs a task longer than `drain_idle_s` (reproduced 3-task
  P1-t0→P2-t1 slow .45s→P2-t2 chain, `drain_idle_s=.2` returns only 2 results;
  `src/mansio_v1/scheduler.py:196-227`). Current PR head
  **`b96a209673a6e9a7e7453f79369c9e35f6a93892`** merges main `8dad557` and
  docs-only changes; `git diff 9d601b4..b96a209 -- src/mansio_v1/scheduler.py`
  is empty, so the drain BLOCK is inherited unchanged (reviewer reproduced at
  b96a209: 139 tests pass, Ruff clean, manifest sha256 unchanged `71b924ba...`,
  reproduction still returns only `['P1-t0','P2-t1']`). Model-backed run was
  blocked at PR time and remains not claimed. Do not merge until drain fix +
  re-review.
- **#603 runtime E2E** (`v1/runtime-e2e` current head
  `b48cd1baeab56105e1511c6252d9f8e9f2df5945`, merged main+`8dad557`): open
  draft; adapted worker journal uses `fenced_transaction` (prior adaptation
  head `a2b4e57`); independent review at b48cd1b pending; sanitized smoke
  evidence preserved under `results/runtime-e2e/`. Live Rosetta tests remain
  opt-in and are not a CI gate.
- **New model E2E experiments:** planned on **buttercup** with an independent
  repeat on **monolith**; no new model trials run on Lambda10; existing
  Lambda10 evidence under `results/` and `research/` is preserved unchanged.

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

### 2026-12-21 — L2 scheduler and L3 runtime adapted to L1 APIs (#603, #605 merged)

- **Status:** both merged to main with independent review **PASS** at exact
  heads. #605 merge `8ef791e58bf4a8e16bd48301beba98cb0bd0eabf` (PR head
  `6b4fc9ade5456d68d0e45f285b7ea3e742c817c5`); #603 merge
  `2f5597331de6d42a9e7436f70df25dc1b1464b35` (PR head
  `bb7c49755e4902156b21fdd659017ad73154afac`).
- **L2 (#605):** `src/mansio_v1/scheduler.py` now uses only public L1 APIs
  (`recover_expired`, `list_messages`, `claim_specific`, `ack`, `release`);
  `Task.claim` holds the immutable Claim receipt; `done`/`release` require the
  receipt; `FlockQueue` moved to `research/flock_comparator.py`; dependency
  blocking leaves rows untouched; round-robin fairness and busy-aware drain
  stop verified. Tests: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m
  pytest tests -o addopts="" -q` -> **140 passed**; literal `pytest tests` rc 0;
  `ruff check --no-cache src tests scripts research/flock_comparator.py` ->
  All checks passed; `git diff --check` clean; boundary tests 6 passed;
  `results/manifest.json` regenerated twice byte-identical
  (`sha256=71b924bab2a7c78cf8122baea7ae69d6ba27d91a39d08e4fb83093f6683721b6`,
  stable-events hash `81ad55dbec42...`). No model-backed scheduler E2E run.
- **L3 (#603):** `src/mansio_v1/worker.py` commits the effect journal through
  `Mailbox.fenced_transaction(claim)` (single BEGIN IMMEDIATE; no direct
  `mailbox_*` SQL in L3; `NotFound` treated as stale); `docs/runtime.md`
  updated. Tests: full suite **150 passed, 1 skipped** (skip = opt-in live);
  `ruff check --no-cache src tests scripts` -> All checks passed; boundary tests
  6 passed. Bounded live two-agent E2E on healthy public Rosetta endpoint
  (`MANSIO_ROSETTA_CONNECT_TO=rosetta.service.oaklight.top:443`, model
  `inkling-2-small`, max_tokens 512): `ok: true`, 3 turns / 4 responses, 2.648 s,
  artifacts `sha256:9d13dafc...` and `sha256:f0bdd81e...`, final hop 3 `OK`,
  no API key recorded; workdir `/tmp/mansio-l3-live-1` local/session-only
  (not committed); no Lambda10 load. The bounded buttercup + monolith smokes
  remain the earlier n=1/host records above.

### 2026-12-21 — Supplementary non-durable memory-backend contract check

- **Context:** supplemental to PR #611 / `research/backend_contract/` PostgreSQL
  study above; see `docs/architecture/storage-contract.md` and
  `docs/research/EVIDENCE_MATRIX.md`; SQLite WAL is reference implementation,
  storage contract is backend-neutral, remote/shared DB and multi-host
  topology are separate deployment choices (multi-host deployment remains
  PLANNED/unverified; the #611 PostgreSQL run is loopback only).
- **Code SHA:** study commit
  `59558ce0d6fb9fb1a3fb847f41d4f09a2275250e` on branch
  `research/storage-contract` (based on main `8ef791e`).
- **Study scope:** 8 portable coordination checks (enqueue idempotency/conflict,
  FIFO claim + fenced ACK replay, lease expiry fencing/recovery, release
  requeue + stale receipt rejection, `claim_specific` no attempt inflation,
  dead-letter threshold, wrong-owner rejection, concurrent single-winner claim)
  run against real SQLite WAL `Mailbox` and a process-local non-durable
  `MemoryMailbox` alternative backend.
- **Command:** `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m pytest
  research/storage_contract/test_contract.py -o addopts="" -q -p no:cacheprovider`
  -> **16 passed** (8 checks x 2 backends).
- **Raw artifacts/checksums:** `research/storage_contract/results/pytest.txt`
  (`d8801bae6559019a0a1679a355f602b67dbf530166df2374d6890fc2d1117341`),
  `memory_backend.py`
  (`4fbd74a1e9d40a42e4fe341d8dd09c233d052560e675a586d759747337176714`),
  `test_contract.py`
  (`a72d6d7bd281e6a580f39b85961440211d950671626e19eb131a2528083dc6c0`),
  `README.md`
  (`41b2955d532ca760f3531d3173803cfe11c939f92903cb6414befc2066a974aa`); checksum
  file `research/storage_contract/SHA256SUMS`.
- **Honest limits / blockers:** `MemoryMailbox` is non-durable and
  process-local; it proves semantic portability only, not durability or
  multi-host deployment. The PostgreSQL 16.16 loopback contract subset is
  recorded in the PR #611 entry above; remote/shared multi-host deployment,
  failover, and cross-host network/clock behavior remain **PLANNED/unverified**;
  no Lambda10 or network load.

## Change log for this file

- 2026-12-21: initial canonical log created after #606 merge; records #606
  merged evidence and integration milestones #607/#608; paper RQ rewrite and
  bounded buttercup/monolith smoke entry added in paper branch. Updated with
  merged #603/#605 L2/L3 adaptation evidence, storage-contract/backend/topology
  separation design, and the 16-pass portable contract study.

### 2026-12-21 — Paper RQ rewrite / manuscript planning (no new experiments)

- **Status:** documentation/planning only; no model/network/database runs.
- **Scope:** rewrote manuscript RQs into three systems-research questions aligned to
  L1 minimal reliable core, L2 overlapping agent–project scheduling/fairness/isolation,
  and L3 long-horizon collaboration semantics beyond queues, with hypotheses,
  existing evidence status, fair baselines, metrics, missing experiments,
  falsification criteria, and validity threats.
- **Evidence status preserved:** #606 merged evidence and negative no-benefit
  finding; #604 merged main `16f9516` (negative steady-state result preserved);
  #608 merged `8dad557`; #603/#605 open; #607 merged architecture guards;
  long-horizon/self-hosting marked PLANNED.
- **Key wording constraints added:** no exactly-once side effects (at-least-once
  before journal commit, idempotent after commit); no universal central-free
  claim (scoped local SQLite design); union oracle upper bound distinct from
  executable merged patch; B/Mansio timing asymmetry and compaction/budget
  confounds explicitly retained.
- **Location:** paper branch `research/mansio-paper-rqs` (isolated worktree
  `/home/pding/projects/mansio-v1-paper-rqs`), updating
  `docs/research/manuscript/index.html`, `methodology.html`, and this log copy;
  canonical main-branch log remains `docs/research-experiment-log` PR #609.
