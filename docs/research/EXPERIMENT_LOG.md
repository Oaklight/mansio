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
- Related: `docs/architecture/v1-layer-convergence.md`,
  `docs/architecture/storage-contract.md`, `docs/research/EVIDENCE_MATRIX.md`,
  `MIGRATION.md`, `research/`, `results/`, `docs/research/manuscript/` (manuscript branch).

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
- **Code commit at run:** initial run `9ec4f6f4aa04d1ae04941163f89f25e43aa08d32`
  (`source_dirty_for_study=false`); documented final artifact is the clean
  rerun at `102c5ef1389098421576f1d6562b9e2766c535b6` (see raw artifacts).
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
- **Raw artifacts (final rerun after lint fix at commit
  `102c5ef1389098421576f1d6562b9e2766c535b6`, `source_dirty_for_study=false`,
  same 12/6/6 passed):** `research/backend_contract/results/contract_study.json`
  (sha256 `0095946a5e0c13dc15f8d2af07a89019ce4372eadc2f5cf9aa66b0acd367305d`);
  `research/backend_contract/SHA256SUMS` (sha256
  `ddaf4430293680ce4ef9e17886ea9265f5c0853614d729f076151040bbb252ae`;
  6/6 OK). Script hashes are inside `contract_study.json`; earlier run at
  `9ec4f6f` produced `a3110be0...` and was superseded by this clean rerun.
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

### 2026-12-21 — RQ2/RQ3 merged evidence audit (#593, #598-#601; docs only)

- **Status:** 已验证 (provenance/checksum audit; no new experiments).
- **Code baseline:** `origin/main` at
  `2f6988dbfd984ae5005326be0dca2fee95710a19`; clean detached worktree
  `/tmp/wt-rq23-verify`.
- **Checks:** `pytest tests -q` -> 168 passed, 1 skipped; lambda10
  `results/lambda10-v1/SHA256SUMS` 36/36 OK; `research/multimodel/results/SHA256SUMS`
  5/5 OK; collab 20/20; minqueue 11/11; backend 6/6. Fairness probe script
  `22ad61fd3cb23ad3090b64595b26179d8ad689272020a212da061ccc814fb71c`
  matches all four `research/fairness/results/probe-*.json` `script_sha256`
  and source commits `754e348`/`f3dc915` with `source_dirty=false`; README line
  `cd4a4d68...` was pre-normalization and is corrected to the committed hash.
- **RQ2 fairness (#598/#599/#600):** R3 apparent unfairness was spawn/timing
  artifact; real SQLite busy-backoff defect fixed in `f3dc915` (zero-task
  workers at 8 consumers 33/64 baseline -> 0/64 fix; 5 ms/task, 8 repeats).
  R4 24-cell ladder: 72/72 trials per tree, 0 duplicates/redelivery; Gini
  examples 1000/8 0.3728->0.0410, 300/32 0.8825->0.1804, 1000/32
  0.8061->0.1037 (100/2 0->0.0200 not monotone); mid-concurrency throughput
  improves (1000/8 847.8->1055.2 msg/s), 32-consumer 1-CPU wall/lock wait worse
  (1000/32 1272.8->2031.0 ms; 32652.9->56063.0 ms). Bounded L1 multi-consumer
  on lambda10 ext4, not L2 overlapping Agent×Project fairness; site-owner
  approval unconfirmed; retry policy is SQLite backend behavior, not contract
  fairness guarantee.
- **RQ3 multi-role/multi-model (#598/#600/#601):** #601 23 arms, 414/414 tasks
  verified, 846/846 calls, 190,228 matrix tokens + 20 probes/984 tokens;
  all arms 100% verified, teams add calls/tokens/latency (worker-only inkling
  18 calls/2684 tokens/149.1 tok-verified vs team4 72/15139/841.1 vs mixed
  full/1183.1; lowest worker-only 105.3); #600 R6 12 configs/24 trials,
  144/144 verified, 126 calls/63,716 tokens, plan_preserved 24/24, 1 retry;
  mixed 369-500 tok-verified vs cheapest homogeneous 284.75-298.42; #598 R5
  10/10 valid plans, 0 dup/redelivery, 5797 tokens. n=1/one-run, easy tasks,
  gateway degraded, cost null, aliases recorded; one turn per role, not
  long-horizon/multi-turn.
- **RQ3 design boundary (#593):** ADR 0002 typed records/escalation not chat
  thread is docs only; four stores/verification grades/escalation adapters/
  token buckets not implemented. Current L3 tests cover envelope/hops/revises/
  retracts, safe points, effect journal, artifacts, 3-turn two-agent handoff.
- **Not cited / still missing at #613 audit time:** no RQ2 L2 overlapping
  fairness experiment was completed then (worktree
  `research/v1-fairness-overlap` was not implemented/run); subsequently PR #614
  merged at `6b2ef06` records one bounded deterministic 8x3 overlap-fairness
  experiment (negative Mansio fairness result). Still missing at audit time:
  multi-turn long-horizon study (later merged as #615), multi-host topology,
  full PG cluster; PG loopback is not multi-host; SQLite limits are
  backend/topology scope, not architecture.
- **Paper:** focused update in `Oaklight/mansio-paper` PR #4 based on merged
  master `3e8fa3f`; exact hashes in its `docs/RQ_EVIDENCE_MATRIX.md`.

### Planned / not yet run (do not cite as completed)

- **#605 model-backed scheduler E2E:** deterministic L2 scheduler merged in
  #605 (`8ef791e`); model-backed scheduler E2E remains planned and not claimed.
- **Multi-host topology + full shared-DB L1 API parity (PLANNED):** bounded
  loopback PostgreSQL 16 core-contract study is recorded above (PR #611,
  merged `bc90857`; 6 tests/backend, 12 combined); still planned are
  multi-host deployment with network partitions, clock skew, lease
  expiry/takeover, reconnect/failover, sustained load, and PostgreSQL parity
  for all additive L1 APIs (`ack_with_messages`, `fenced_transaction`).
- **Long-horizon / self-hosting study (PLANNED):** multi-project (≥3
  projects), 8+ agents, multi-hour tasks; pre-registered protocol, review
  criteria, failure injection, and stop conditions.
- **New model E2E experiments:** full matrix planned on **buttercup** with an
  independent repeat on **monolith** (bounded n=1 smoke recorded above is not
  matrix evidence); no new model trials run on Lambda10; existing Lambda10
  evidence under `results/` and `research/` is preserved unchanged.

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
- **L2 (#605):** `src/mansio_v1/scheduler.py` uses only public L1 APIs
  (`recover_expired`, `list_messages`, `claim_specific`, `ack`, `release`);
  `Task.claim` holds the immutable Claim receipt; `done`/`release` require the
  receipt; `FlockQueue` moved to `research/flock_comparator.py`; dependency
  blocking leaves rows untouched; round-robin fairness and busy-aware drain
  stop verified. Tests: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m
  pytest tests -o addopts="" -q` -> **140 passed**; literal `pytest tests` rc 0;
  `ruff` clean; boundary tests 6 passed; deterministic manifest
  `sha256=71b924bab2a7c78cf8122baea7ae69d6ba27d91a39d08e4fb83093f6683721b6`.
  No model-backed scheduler E2E run.
- **L3 (#603):** `src/mansio_v1/worker.py` commits the effect journal through
  `Mailbox.fenced_transaction(claim)` (no direct `mailbox_*` SQL in L3;
  `NotFound` treated as stale); `docs/runtime.md` updated. Tests: **150 passed,
  1 skipped** (skip = opt-in live); `ruff` clean; boundary tests 6 passed.
  Bounded live two-agent E2E on healthy public Rosetta endpoint
  (`MANSIO_ROSETTA_CONNECT_TO=rosetta.service.oaklight.top:443`, model
  `inkling-2-small`, max_tokens 512): `ok: true`, 3 turns / 4 responses,
  2.648 s, artifacts `sha256:9d13dafc...` and `sha256:f0bdd81e...`, final hop 3
  `OK`, no API key recorded; workdir `/tmp/mansio-l3-live-1` session-only (not
  committed); no Lambda10 load.

### 2026-12-21 — RQ2/H2.2 controlled overlap fairness (8 agents x 3 projects; PR #614 merged `6b2ef06`)

- **Status:** merged main `6b2ef06` (PR #614; final head `7ccfc10`, run code
  tree `99f8be840e34e30b6e64570054c686b54611ad41`, `source_dirty=false` on all
  three runs; branch `research/v1-fairness-overlap`; includes provenance/timing
  fixes `f2f0b41`/`5dddd47`; earlier `0adc18a` run superseded). No model calls,
  token/gateway load, Lambda10 load, or production/runtime change.
- **Questions/hypotheses:** RQ2 overlap fairness/isolation. H2.1: isolated
  dependency-aware protocols verify all tasks with 0 cross-project claims,
  definite dependency violations, duplicates/dead letters; H2.2 (predeclared
  against unisolated global queue) assignment-aware round-robin improves
  Gini/Jain/zero-work/starvation/p95 wait; H2.3 overhead trade-off measured.
  Negative/noisy outcomes preserved.
- **Hosts/toolchain/process:** `pding-x1` Linux 6.18.68-2-lts x86_64, Python
  3.14.10, SQLite 3.55.0, 22 CPU, `/tmp` tmpfs; `buttercup` Linux
  7.3.4+deb13-amd64 x86_64, Python 3.13.5, SQLite 3.46.1, 16 CPU, tmpfs;
  `monolith` Linux 7.2.15-arch1-1 x86_64, Python 3.14.10, SQLite 3.54.1,
  12 CPU, tmpfs. All used `taskset -c 0 nice -n 19` (raw `cpu_affinity=[0]`,
  `process_nice=19`), fresh temp DB per trial, and a warmup barrier completing
  worker-local queue initialization before the timed region (startup recorded
  separately). Raw JSON records host/platform/fs, source commit/dirty flag,
  command argv, script SHA-256 (including `fair_sqlite.py`), protocol order,
  per-trial config/metrics/events, and per-task expected/outcome oracle values.
- **Workload/seeds/protocols:** 8 agents x 3 projects; each agent in 2 projects
  (pair counts 3/3/2; project member counts 5/6/5); 3 projects x 8 chains x 4
  dependent stages = 96 tasks (32/project); seed-shuffled pre-enqueue; 10 ms
  simulated work + deterministic hash oracle; seeds
  `20261221,20261222,20261223,20261224,20261225` (5). Protocols through real
  `BipartiteScheduler`: `minimal_global` (single-table deps/lease/fence,
  ignores project request), `minimal_project` (#606 `MinimalQueueB` adapter),
  `fair_sqlite` (independent shared-table lease/fence/revision/deps/project
  baseline), `mansio` (real `MailboxQueue` + Mailbox WAL). `lease_ms=5000`,
  `max_attempts=3`, `timeout_s=20`, `drain_idle_s=0.2`; no faults injected.
- **Commands:**
  - Local: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 python3 research/overlap_fairness/run_matrix.py --out research/overlap_fairness/results/fairness.json --seeds 20261221,20261222,20261223,20261224,20261225 --protocols minimal_global,minimal_project,fair_sqlite,mansio --agents 8 --projects 3 --chains 8 --stages 4 --work-ms 10 --lease-ms 5000 --timeout-s 20`
  - Analysis: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 research/overlap_fairness/analyze.py --in <raw.json> --out <summary.json>`
  - Tests: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3 -m pytest research/overlap_fairness/tests/test_overlap_fairness.py -q` -> **13 passed**; full repo `python3 -m pytest -o addopts='' -q` -> **168 passed, 1 skipped**; `ruff check research/overlap_fairness` clean.
  - Remote (buttercup `/tmp/mansio-rq2-fairness-OBfBBW`, monolith
    `/tmp/mansio-rq2-fairness-JCyxzp`): `git init` + pinned `git fetch
    --depth=1 origin 99f8be840e34e30b6e64570054c686b54611ad41` + checkout
    FETCH_HEAD, identical run_matrix args to `$base/fairness.json`, copy JSON
    back, remove temp dir. buttercup rc=0 (8.4 s), monolith rc=0 (7.6 s);
    local rc=0 (7.6 s); 20 trials each. No secret/API data.
- **Metrics/timing definitions:** membership cross-project claim = actual
  project outside agent's allowed projects; requested-project mismatch =
  requested vs actual project (reported separately). Dependency violation =
  successor claim *returned* before dependency ACK call even started; return
  timestamp intervals that overlap within the ACK window are counted
  separately as `dependency_order_overlaps`, not violations. Waiting =
  claim-return minus max dependency ACK-return (roots ready at post-warmup
  timed start), zero-clamped; post-return timestamps, so ACK commit cost is not
  charged as successor wait. Claim-return includes protocol claim-path
  execution. Starvation = max gap without verified completion from timed start;
  zero-work agent gets wall duration. Seed-level trials are the inferential
  unit; n=5 bootstrap median intervals are descriptive.
- **Results (seed-level medians; all hosts/protocols 480/480 verified, 5/5
  trials all-verified, 0 missing/wrong/unknown, 0 duplicates, 0 done errors, 0
  dead letters, 0 redelivered, 0 definite dependency violations; buttercup
  return-overlaps: fair_sqlite 1, minimal_global 2; all other cells 0):**
  - `pding-x1`: minimal_global Jain 0.9948/Gini 0.0391, wait95 73.14 ms,
    starvation_max 12.24 ms, 268.67 tasks/s, CPU 25.11 ms, 150 membership
    leaks, 314 request mismatches; minimal_project 0.9931/0.0417, 70.91 ms,
    12.45 ms, 268.63 tasks/s, CPU 24.02 ms, 0/0; fair_sqlite 0.9948/0.0391,
    65.99 ms, 12.21 ms, 262.70 tasks/s, CPU 23.25 ms, 0/0; mansio
    0.9948/0.0391, 73.33 ms, 14.12 ms, 259.20 tasks/s, CPU 115.18 ms, 0/0.
  - `buttercup`: minimal_global 0.9948/0.0391, wait95 84.42 ms, starve 17.71
    ms, 259.53 tasks/s, CPU 98.93 ms, 173/324 leaks/mismatches; minimal_project
    0.9931/0.0417, 77.39 ms, 15.20 ms, 252.28 tasks/s, CPU 102.82 ms, 0/0;
    fair_sqlite 0.9931/0.0443, 72.82 ms, 18.01 ms, 254.41 tasks/s, CPU
    106.48 ms, 0/0; mansio 0.9914/0.0495, 83.33 ms, 23.62 ms, 238.30 tasks/s,
    CPU 263.38 ms, 0/0.
  - `monolith`: minimal_global 0.9948/0.0391, wait95 74.22 ms, starve 12.61
    ms, 269.74 tasks/s, CPU 29.51 ms, 150/309 leaks/mismatches;
    minimal_project 0.9948/0.0391, 71.39 ms, 12.47 ms, 268.86 tasks/s, CPU
    28.28 ms, 0/0; fair_sqlite 0.9931/0.0443, 64.57 ms, 12.45 ms, 262.72
    tasks/s, CPU 28.35 ms, 0/0; mansio 0.9931/0.0443, 68.82 ms, 14.80 ms,
    255.11 tasks/s, CPU 143.01 ms, 0/0. Zero-work agents = 0 everywhere;
    per-agent verified counts 10-14.
  - **Negative finding / falsification:** H2.1 holds for isolated protocols
    (minimal_global leaks as expected). H2.2 is falsified for Mansio
    superiority on this bounded workload: paired median Jain/Gini deltas vs
    minimal_project were zero or mixed (unpaired local medians slightly favor
    Mansio 0.9948/0.0391 vs 0.9931/0.0417; buttercup/monolith equal or baseline
    favored) and vs fair_sqlite Mansio was equal/worse; Mansio had higher median wait95 and
    starvation than fair_sqlite on all hosts, higher median starvation than
    minimal_project on all hosts (buttercup starvation_max +8.68 ms
    [3.66,34.07]), lower verified throughput on all hosts, and much higher CPU
    (paired local +92.03 ms [88.90,94.70]; buttercup +157.39 [145.02,171.12];
    monolith +114.79 [112.00,116.19] vs minimal_project). Against
    minimal_global (predeclared H2.2 comparator), Mansio was not fairer on
    Jain/Gini/starvation (wait95 mixed: monolith -5.62 ms [-15.75,5.11],
    local +0.19 [-14.25,4.50], buttercup +3.42 [-10.72,15.56]); minimal_global
    remains non-compliant on isolation. H2.3 overhead trade-off favors
    minimal/fair baselines at matched correctness/isolation. Host tails:
    buttercup Mansio starvation_max 23.6/48.6/40.5 ms on 3 seeds and
    fair_sqlite 28.1 ms on one; monolith Mansio 32.7 ms on one; no universal
    fairness or multi-host claim.
- **Raw artifacts (committed in branch; SHA-256):**
  `research/overlap_fairness/results/fairness.json` `6cc7d3a19e4436efb7937950f9f3e20f17c29a8f0418566a6c478b9f53bdb001`;
  `summary.json` `8b4c06c9e2787bb7eb9a72e48df01280d50383b04f19665f5ec25c89b94a8d20`;
  `buttercup-fairness.json` `871acda08ba7a7c440a5652c103a5e3a5fad97d2cd44ae7ad0fd6d8d42df14aa`;
  `buttercup-summary.json` `399f6d56c7ce66173bce8ad883d20c3fbbf4b984e3edb62ed1bba7c055ca9a67`;
  `monolith-fairness.json` `804d1552478339e66eb5b1a5ba8c27bcf0428c75e0bbb5e51f31aa23f56d8538`;
  `monolith-summary.json` `00d10a673a76874bfa7e3c7c65417e8f562b5df0604bf030f1ec86888b4e6621`;
  `SHA256SUMS` `05512c53674de12519a168a65a962a1058fda90ffb8ee8b0e5abd5933591e607`
  (6/6 OK).
- **Failures/blockers/caveats:** no run failures (all rc 0); no model calls,
  no secrets, no Lambda10 load; remote only exact git fetch + cleanup. One
  initial buttercup SSH connect timed out before execution and was retried
  successfully. Deterministic simulated work, single CPU/nice 19/tmpfs, 5
  seeds; bootstrap CIs descriptive (n=5), not significance tests; starvation is
  a completion-gap proxy; return-timestamp overlaps are observation-window
  overlaps, not queue violations; mailbox per-claim list scans are a plausible
  CPU-overhead source but not profiled in isolation. PostgreSQL loopback PR
  #611 remains separate and does not establish multi-host behavior.

### 2026-12-21 — RQ3 background literature/repository self-organizing swarm experiment (branch `research/background-swarm`)

- **Status:** bounded live experiment completed; 3 Claude Code headless CLI
  worker processes using real Mansio v1 SQLite WAL `Mailbox`, typed `Envelope`,
  leases/renew/fence/ACK, atomic `ack_with_messages`, and `LocalCas` artifacts;
  isolated worktree `/home/pding/projects/mansio-v1-background-swarm`; PR
  pending independent review. Run code commit
  `1acfa4e312b49ddc5417456de0d06e8c13a0a6e0`; results exported clean at
  `e5afcac7117a059f314973284694e9a3aeb19374`; baseline code commit
  `85c754ca60256708993e3b48087961c3f60937fd`. Single host `pding-x1` (Linux
  6.18.68, Python 3.14.10); no Lambda10 load/multi-host claim.
- **Objective/task flow:** one objective published by coordinator; worker-2
  autonomously decomposed into 7 literature tasks (`durable-execution`,
  `message-brokers`, `distributed-actors`, `multi-agent-frameworks`,
  `swarm-comparators`, `agent-protocols`, `durability-primitives`) + `synthesis`
  depending on all 7. All 9 tasks acked; owners worker-1 (4 claims), worker-2
  (3), worker-3 (2); fences=1, attempts=1, revisions=4; 9/9 model calls
  succeeded; 0 stale-fence/validation errors. 9 LocalCas artifacts; 9
  coordinator envelope messages; synthesis draft 27,697 chars.
- **Model/cost/truth labels:** real Claude Code CLI `2.1.352` (`claude -p`,
  restricted Bash tool); requested `sonnet` alias reported `muse-spark-open`
  for all 9 calls (gateway-mapped; not claimed Anthropic model); 352,116
  gateway tokens, `$2.4325` gateway cost, 374.7 s wall (54 turns). Initial
  objective enqueue and final audit/citation-path corrections were scripted/
  auditor actions; decomposition/research/claiming/ACK/artifact handoff were
  autonomous worker actions; final `LITERATURE_REVIEW.md` not purely autonomous.
- **Audit/failures:** all 27 worker finding URLs returned HTTP 200; 12 repo
  pins verified; corrected worker Temporal/CrewAI paths and HEAD-vs-tag
  conflations; GitHub unauth API rate limited late in audit (raw/git ls-remote
  used). Two aborted attempts preserved (`aborted_attempt_permission_denied`,
  `aborted_attempt_validation_rule`); baseline prompt KeyError fixed before
  success; clean run has no failures.
- **Manual baseline:** single Claude CLI baseline (same objective, no Mansio):
  1 call/4 turns, 26,709 tokens, `$0.237345`, 258.3 s wall, 8 findings, 5,985
  chars; n=1 feasibility comparison, not a performance claim; shallower and
  included stale/misdirected repo references.
- **Artifacts:** `research/background/LITERATURE_REVIEW.md`,
  `research/background/SELF_ORGANIZING_SWARM_REPORT.md`,
  `research/background/results/run_summary.json` sha256
  `2d78dd612868caec0fbe68eff496f0acd6c42971a13fa76961e5e47945b421a1`
  (includes restored `config` and `config.run_source`),
  `events.jsonl` sha256
  `70094f689f8c38f9ec57c02c04848d17936e334e08cc274300bee2a3779dae04`,
  synthesis artifact sha256
  `2eea1bd9598568e9829a99907b21a5f9f2c3f6a6e0d1d7a3db5583a527ac3338`;
  `results/SHA256SUMS` (39 files) sha256
  `f9a9b54ad202b55aff205b0e62be134aff899bd54c1c65d9ea652b1e5e9edf98`.
- **RQ3 interpretation:** bounded support for durable task publication,
  worker claiming, lease/renew/fence/ACK, dependency-gated synthesis, CAS
  artifact handoff, and message logging. Gaps: dependency DAG/next-ready
  gating is harness-side (no first-class core API); no live crash/fault
  injection; no live peer-to-peer agent exchange (all messages to coordinator);
  no background lease heartbeat during long calls; no dynamic core worker
  spawning/multi-host; final review auditor-edited.

## Change log for this file

- 2026-12-21: added RQ3 background literature/repository self-organizing swarm entry (branch `research/background-swarm`, run commit `1acfa4e`, 3 Claude Code CLI workers via Mansio mailbox/Envelope/LocalCas, 9/9 tasks acked, 9 calls/352,116 tokens/$2.4325/374.7 s, bounded RQ3 support with harness-side dependency/audit caveats; baseline and failures preserved; SHA256SUMS 39 files).
- 2026-12-21: added bounded RQ2 overlap-contention scaling entry (branch `research/rq2-contention-scaling`, run commit `20f0859`: 4 shapes x 2 overlap densities x 3 seeds x 2 protocols x 2 hosts = 96 trials, 2688 tasks/1344 chains exact-oracle verified; H1 verified, H2 not supported/mixed, robust Mansio CPU overhead, mixed tails/starvation, matched tokens/budget; raw/summary hashes and scope limits recorded).
- 2026-12-21: added bounded RQ2 arrival/skew/overlap discrimination entry (branch `research/rq2-arrival-skew`, run commit `5fde11a`: 2x2x2 factors x 3 seeds x 2 protocols x 2 hosts, 96 trials, 2304 tasks/1152 chains verified; H1 verified, H2 not supported, robust CPU overhead; provider-stall caveat and post-hoc sensitivity preserved; raw/summary hashes recorded).
- 2026-12-21: recorded PR #623 merge `13fa074` (final head `47ea90a`; independent review PASS; GitHub Actions `CI / verify` PASS; GitGuardian skipping/NEUTRAL not counted as success); CI workflow/verifiers from merged PR #625 `10641fa`; main #624 merged without conflicts; arrival-skew results/hashes unchanged.

- 2026-12-21: added bounded real-model RQ2 H2.1-H2.3 overlap entry (corrected 4-chain design after independent-review block: buttercup 18 trials/432 calls + monolith seed subset 12 trials/288 calls, all 720 tasks exact-oracle verified; mixed/inconclusive fairness, clear Mansio CPU overhead, raw/summary hashes and superseded diagnostics recorded).

- 2026-12-21: initial canonical log created after #606 merge; records #606
  merged evidence and integration milestones #607/#608; paper RQ rewrite and
  bounded buttercup/monolith smoke entry added in paper branch. Added merged
  #603/#605 L2/L3 adaptation evidence and `docs/research/EVIDENCE_MATRIX.md`
  canonical matrix. Design correction, PostgreSQL core-contract study, and
  merged PR #611 evidence added; stale pending #603/#605 bullets cleaned up;
  2026-12-21 RQ2/RQ3 merged-evidence audit added (#593/#598-#601), fairness
  README stale script hash corrected.
- 2026-12-21: added RQ2/H2.2 controlled overlap-fairness entry (PR #614 merged `6b2ef06`,
  final code tree `99f8be8`; local pding-x1 + buttercup + monolith replication;
  negative Mansio fairness/overhead result; post-return timing/warmup
  definitions, raw JSON hashes and limitations; reconciled with #613 audit note
  that no experiment was completed at audit time).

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
  #607 merged architecture guards; #609 log merged `9190dc1`; PR #611
  (merged `bc90857`) bounded loopback PostgreSQL core-contract study is
  merged evidence; long-horizon/self-hosting and multi-host topology remain
  PLANNED.
- **Key wording constraints added:** no exactly-once side effects (at-least-once
  before journal commit, idempotent after commit); no universal central-free
  claim (scoped local SQLite design); union oracle upper bound distinct from
  executable merged patch; B/Mansio timing asymmetry and compaction/budget
  confounds explicitly retained.
- **Location:** paper branch `research/mansio-paper-rqs` (isolated worktree
  `/home/pding/projects/mansio-v1-paper-rqs`), updating
  `docs/research/manuscript/index.html`, `methodology.html`, and this log copy;
  canonical log is now on main (`docs/research/EXPERIMENT_LOG.md`, #609),
  updated with the design correction and merged PR #611 evidence.

### 2026-12-21 — RQ3 H3.3 bounded long-horizon collaboration vs minimal queue + explicit protocol

- **Status:** bounded live experiment completed and committed; no distributed
  or multi-host claim; no Lambda10 load; no API key recorded.
- **Code/artifacts:** `research/rq3_longhorizon/` (host `pding-x1`, temp DB on
  `/var/tmp` btrfs, removed after run). Code commit
  `7b3a3505006155551f115ac58cc783f76cb72196`; raw run `results/run.json`
  sha256 `3d2dc5501157c13fcfaef2d3efea38a135161fdc23e4147031cb9526c186889b`,
  summary `results/summary.json` sha256
  `bdf56797dd473aee8649e3e41ed6d688ec8b9bcfe76fe8d1cd29ba0bcab1382f`.
- **Method:** 3 overlapping agents (`alice`,`bob`,`carol`), 2 projects (`P1`,
  `P2`), 6 causal turns/project (12 model calls/trial), digest-chained
  artifacts and `revises` causal links, crash injected after ACK once per
  project with resume; seeds `20261220,20261221`; both protocols share
  `prompt_builder`/`response_builder`, `RosettaChatAdapter`
  (`inkling-2-small`, temperature 0, max_tokens 128, timeout 20 s) and
  `LocalCas`. Baseline = `MinimalQueueA` + explicit app protocol
  (`queue_baseline_app.py`: typed envelope validation, causal chain, outbox).
  Oracle verifies causality, hop, no retraction, digest, artifact JSON,
  recipient-only CAS access, and final values.
- **Results (4/4 trials ok):** both protocols 2/2 correct, 12 calls/trial,
  2 crash events/trial, final values `P1=95`/`P2=155`, 1812 tokens per protocol
  (906/trial; 852 prompt + 960 completion per protocol); wall mean 6717.314 ms (L3) vs 6739.134 ms
  (queue+app), nearly identical ranges; call p50/p95 differ by <2 ms. Cost unavailable (`cost_usd=null`). Code lines: L3 production
  stack 2709 (workflow-specific 1218) vs baseline 1172 (queue 182 + app 279
  + shared artifacts 711). **Negative/equivalence result: no correctness,
  token, call, or material latency benefit shown for L3 on this bounded
  workload; baseline uses explicit application protocol and same CAS.**
- **Confounds/limits:** 6-turn chain, 2 seeds, one model, simulated in-process
  crash at one stage; not multi-hour/self-hosting; full-module LOC includes
  unused features; single-host SQLite WAL + local CAS only.
- **Storage portability gaps / plan:** documented in
  `research/rq3_longhorizon/README.md` and
  `docs/architecture/storage-contract.md`; additive L1 API parity, clock
  authority, network failure/failover/partition tests, shared CAS/journal,
  and deadlock/retry tests remain before any remote/multi-host claim.

### 2026-12-21 — RQ2 bounded real-model overlap competition (H2.1–H2.3; branch `research/model-overlap-fairness`)

- **Status:** bounded live model-backed experiment completed and committed;
  isolated machine worktree `/home/pding/projects/mansio-v1-model-overlap`,
  branch `research/model-overlap-fairness`, PR draft #617. No multi-host
  topology claim; no Lambda10 load; no API key recorded. Final corrected run
  uses code commit `5031fe0c1da2750424ea57cde3b92f20329e17cf`
  (`source_dirty=false` on both hosts).
- **Question/hypotheses:** RQ2 fairness/overlap under real model-backed agents.
  H2.1 exact correctness and project/dependency isolation; H2.2 completion
  fairness (Jain/Gini/zero-work), starvation, task wait p95 across varying
  overlap ratios; H2.3 tokens/latency/CPU trade-off. Predeclared in
  `research/model_overlap/README.md`; corrected design and results replace the
  structurally confounded initial workload noted below.
- **Independent-review correction:** the first run (code `b164388`, commit
  `71613e2`) used 3 projects x 2 chains = 6 root chains for 8 agents, forcing
  the same `(2,2,2,2,2,2,0,0)` completions, Jain 0.75, Gini 0.25, two
  zero-work agents, and `starvation_gap_max_ms == wall_ms` in all 30 trials.
  Review blocked its fairness/starvation claims. Corrected commit `5031fe0`
  uses 4 chains (12 roots >= 8 agents, 24 tasks/trial), rejects workloads with
  `projects * chains < agents`, and rotates protocol order across cells
  (buttercup baseline-first 5/9, monolith 3/6). Corrected run had zero-work 0
  in 30/30 trials, Jain 0.9474-1.0, Gini 0.0-0.125, and starvation max
  independent of wall time.
- **Design:** 8 agents x 3 projects; 3 projects x 4 chains x 2 dependent
  stages = 24 tasks/trial; stage 0 asks exact modular arithmetic, stage 1 uses
  the actual stage-0 integer in the next prompt; strict bare-integer parse and
  independent exact oracle; invalid output fails with no semantic retry.
  Overlap ratios 0.25/0.5/1.0 request 2/4/8 multi-project agents via
  `membership_for_overlap`. Matched protocols on the same `BipartiteScheduler`:
  `minimal_queue_app` (#606 `MinimalQueueB` + application protocol) and
  `mansio` (real `MailboxQueue` + public L1 Mailbox). Same tasks, prompts,
  membership, warmup barrier, lease 120000 ms, timeouts, and rate limits.
- **Model/bounds:** public Rosetta gateway `https://rosetta.service.oaklight.top`,
  `inkling-2-small`, temperature 0, reasoning effort low, max_tokens 512;
  global concurrency 4, per-model 2, minimum start interval 0.2 s, max 240
  RPM / 40,000 TPM; max 2 model attempts per logical call; per-trial max 32
  calls / 6,000 tokens; suite max 900 s; host hard bounds 600 calls / 120,000
  tokens; `cost_usd=null` (no gateway price).
- **Hosts/process:** `oaklight.buttercup` Linux 7.3.4+deb13-amd64 x86_64,
  Python 3.13.5, SQLite 3.46.1, 16 CPU; `oaklight.monolith` Linux
  7.2.15-arch1-1 x86_64, Python 3.14.10, SQLite 3.54.1, 12 CPU; both
  `cpu_affinity=[0]`, `process_nice=19`, `taskset -c 0 nice -n 19`, `/tmp`
  tmpfs, fresh temp state per trial. Live provider check passed on both:
  `/health` HTTP 200 `ready=true`, `/v1/models` 200 with 45 models including
  `inkling-2-small`, preflight chat returned `0` (61 tokens). Remote key files
  were mode 0600, removed after run, absence checked; raw artifacts have
  `api_key_recorded=false` and no key content.
- **Commands (fresh checkout of `5031fe0`; `PYTHONDONTWRITEBYTECODE=1
  PYTHONPATH=src:.`):**
  - Buttercup: `taskset -c 0 nice -n 19 python3 research/model_overlap/run_overlap_model.py --out /tmp/mansio-model-overlap-aiQSWc/model_overlap.json --seeds 20261221,20261222,20261223 --overlap-ratios 0.25,0.5,1.0 --protocols minimal_queue_app,mansio --agents 8 --projects 3 --chains 4 --stages 2 --api-key-file /tmp/mansio-model-overlap-aiQSWc/key --model inkling-2-small --trial-max-calls 32 --trial-max-tokens 6000 --global-max-calls 600 --global-max-tokens 120000` (rc=0; 112.367 s suite; 18 trials; 432 attempts; 53,303 trial tokens).
  - Monolith replication seed subset: same command with
    `--out /tmp/mansio-model-overlap-cJFTor/model_overlap.json --seeds
    20261221,20261222 --api-key-file /tmp/mansio-model-overlap-cJFTor/key`
    (rc=0; 74.105 s suite; 12 trials; 288 attempts; 35,725 trial tokens).
  - Analysis: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. python3
    research/model_overlap/analyze.py --in <raw.json> --out <summary.json>`;
    artifacts copied back and remote temp dirs removed.
- **Artifacts (under `research/model_overlap/results/`):**
  `buttercup-model_overlap.json` sha256
  `e7db51b28445c23e0815785ddab47d6411d9eacf4b42d002e29c36a29d34399d`,
  summary `3aaa340d942cf2c0733afa2fe5991005c6f7e039301f6c06ce9f0d6ad0cdbd89`;
  `monolith-model_overlap.json` sha256
  `cdb69b22197c080cb7324a333abf895ba93a975e766ca5158b22dcea713ec68a`,
  summary `c90f9a521f7327bf4be79308ec59a9cb6c69756f00104bde5f4ef560ad6ee773`;
  `SHA256SUMS` sha256
  `f7b665ef7c5334afd486d9bd6cfd58c9bb0b288b4ee0f1e74f1091265cc59477`.
  Raw artifacts embed command argv, script/dependency SHA-256 map, host and
  gateway/preflight metadata, and per-task prompts/expected/outcome/usage.
- **Correctness:** buttercup 432/432 tasks and 216/216 chains verified; monolith
  288/288 tasks and 144/144 chains; zero model failures/retries, invalid/missing/
  unknown outputs, missing-parent tasks, cross-project membership claims,
  requested-project mismatches, duplicate ACKs/completions/claims, definite
  dependency violations, or dead letters; no lease expiry.
- **Findings (medians; `minimal_queue_app` vs `mansio`):**
  - Buttercup: Jain 0.973/0.973, Gini 0.0729/0.0729, zero-work 0/0; wait95
    2721.137/2371.5044 ms; starvation max 2154.7967/2206.2026 ms and mean
    2017.1424/1998.5066 ms; throughput 3.8841/3.8652 tasks/s; API p50
    450.0352/451.0513 ms, p95 565.1917/557.4544 ms; call-wall p95
    1996.9364/2112.9152 ms; tokens/verified 122.3333/122.3333; CPU
    503.0165/801.6869 ms.
  - Monolith: Jain 0.9474/0.9602, Gini 0.125/0.099, zero-work 0/0; wait95
    2614.1395/2292.6811 ms; starvation max 2100.0538/2414.76 ms and mean
    1926.5036/1954.1923 ms; throughput 4.0299/3.8051 tasks/s; API p50
    437.9694/439.0213 ms, p95 549.8723/588.6957 ms; call-wall p95
    1999.7342/2120.5863 ms; tokens/verified 124.3958/124.0; CPU
    144.91/251.7178 ms.
  - Paired `(seed, ratio)` cells (`mansio - baseline`; 9 buttercup, 6
    monolith; descriptive 5,000-resample bootstrap median CIs): zero-work tied
    0 in 15/15. Buttercup Jain/Gini delta 0 [0,0] (Mansio 1 cell, ties 8);
    monolith Jain delta 0 [-0.0128,0.0256] (Mansio 2, baseline 1, ties 3),
    Gini 0 [-0.0521,0.0260]. CPU +320.5433 ms [284.3094,395.2035] buttercup
    (baseline 9/9) and +106.8079 ms [82.8272,123.88205] monolith (baseline
    6/6). Monolith wait50 +27.90985 ms [0.2078,266.93215] (baseline 6/6);
    buttercup wait95 +2.074 [-399.7,679.0], monolith wait95 -58.757
    [-321.46,122.3]; starvation/throughput/API-latency paired CIs mostly span
    zero. Token totals delta 0 (ties 5/3).
  - **Result:** bounded mixed/inconclusive fairness result. Corrected workload
    has real completion variation and no fixed zero-work agents, but paired
    Jain/Gini differences are small and mostly ties/zero-spanning CIs. Mansio
    has clear CPU overhead, worse monolith task-wait p50, and no consistent
    fairness, task-wait p95, starvation, throughput, token, or API-latency
    advantage.
- **Superseded diagnostics:** initial 2-chain run `b164388`/`71613e2`
  structurally forced zero-work/fixed Jain (superseded by review); `852cc06`
  (lease 5000 ms, max_tokens 128) failed closed on 18 truncated responses/stale
  claims; `793b4fc` (max_rpm 120) had a ~28 s rolling-window admission stall.
  Only `5031fe0` artifacts above are reported.
- **Limitations:** local SQLite WAL reference only; no PostgreSQL/multi-host/
  failover claim; no dollar cost (`cost_usd=null`); two-stage arithmetic not SWE
  agent quality; 3 seeds (2 on monolith) x 3 overlap ratios descriptive; shared
  gateway variance; balanced rotation order leaves residual order confounding.

### 2026-12-21 — RQ3 H3.4 multi-round dialogue with causal revisions, real SIGKILL/resume, cross-host replication

- **Status:** bounded live experiment completed on monolith and buttercup with
  independent pinned-commit runs; results/manifests committed; no distributed
  or multi-host claim; no Lambda10/high-load load; no API key recorded.
- **Code/artifacts:** `research/rq3_dialogue/`; live source commit
  `eb6801e91bbe21094356c23d79626513c12d14bf` (`source_dirty=false` on both
  hosts). Raw/summary files and checksums in
  `research/rq3_dialogue/results/`: `monolith-run.json` sha256
  `78bb8df1f21f88f1ed2210a1abff372571b82ecbbdf686aa025f50e03647d133`,
  `monolith-summary.json` sha256
  `f1deef3841e0eecb69fbcbbd89463a3c04f49b7cd314adf2687e707c0bf9c3e1`,
  `buttercup-run.json` sha256
  `a0bf87527811c04be5299a08a84ac2bd56ae4b8dd716c5f7dbf7708db2eba90d`,
  `buttercup-summary.json` sha256
  `a52c689de76268a4735cc64e6f5eef0052fe12e9762bcd29d5038b4ae5125789`,
  `MANIFEST.json` sha256
  `42d1c681b3feb11cc068b6094f344fc94ee2cd566fca21ac8ad47d2e261c7af3`,
  `SHA256SUMS` sha256
  `7694e10d7f8bd951821a1629a48d4c51981547fadb40684ea169a2c39fff3b56`.
- **Runtime defect found/fixed:** real SIGKILL validation exposed
  `AgentWorker.flush_pending_effects` delivering another agent's pending reply
  with the wrong sender when multiple workers share one runtime journal file.
  Commit `e6e4fc7` scopes pending-effect reconciliation to the mailbox
  recipient; regression test
  `tests/test_worker.py::test_flush_pending_effects_scoped_to_recipient_agent`
  added. Live runs use the fixed runtime.
- **Method:** 3 agents (`alice`,`bob`,`carol`), 3 projects (`P1`,`P2`,`P3`),
  3 rounds x 3 agents = 9 causal turns/project (27 model calls/trial); each
  turn is a dialogue message addressed `@<previous-speaker>:` and revises a
  digest-chained JSON ledger artifact with full history; oracle verifies
  causality, hop, no retraction, ledger/history, review prefixes, recipient-only
  CAS access, `mallory` rejection, and final values (`P1=197`, `P2=317`,
  `P3=425`). Real OS `SIGKILL` sent by parent after ACK once per project
  (3/trial; `exit_code=-9` recorded) with fresh child-process resume.
  Protocols: `mansio_l3` (real `AgentWorker`/`Envelope`/`LocalCas`/effect
  journal) vs `queue_plus_app_protocol` (`MinimalQueueA` + explicit typed
  envelope/causal reply/CAS/outbox-before-ACK application protocol). Matched
  budgets: model `inkling-2-small`, temperature 0, max 512 tokens/call,
  timeout 20 s, lease 25000 ms, L3 worker wake `max_turns=100` (non-binding),
  max 27 calls/trial, max 40000 gateway tokens/trial, max 240000 ms wall/trial;
  seeds `20261221,20261222,20261223`; 3 trials/protocol/host.
- **Results:** 12/12 trials ok across both hosts; 324 model calls total (27 per
  trial, no duplicates after SIGKILL); 36 real SIGKILL events total; all
  budgets `within_budget=true`; oracle 100%; cost unavailable (`cost_usd=null`).
  Monolith: L3 3/3, tokens 21610 (7059–7278/trial), wall mean 18536.067 ms
  (range 18081.469–19198.371), call p50/p95 659.168/783.493 ms; baseline 3/3,
  tokens 21332 (7066–7133/trial), wall mean 19069.870 ms
  (17784.302–21364.820), call p50/p95 638.848/810.356 ms; queue-minus-L3 wall
  +533.803 ms, token -278. Buttercup: both 3/3, tokens 21399 (7133/trial);
  L3 wall mean 18817.340 ms (18716.146–18982.616), call p50/p95
  664.344/783.637 ms; baseline wall mean 19245.026 ms
  (18969.083–19426.505), call p50/p95 667.872/838.194 ms; queue-minus-L3 wall
  +427.686 ms, token 0. Code lines: L3 production stack 2712
  (workflow-specific 1221) vs baseline 1152 (queue 182 + app protocol 259 +
  shared artifacts 711); L3 crash-seam harness 139 separate. **Negative/
  equivalence result: same correctness, durability, calls, tokens, and no
  material latency advantage shown for L3; latency n=3 exploratory and slightly
  favors L3 in wall mean on both hosts (ranges overlap/nearly touch), so no
  latency superiority claim.**
- **Confounds/limits:** bounded 27-call/trial workload, 3 seeds, one model,
  deterministic project-order seeds, SIGKILL injected only after ACK on `bob`
  turn 1, dialogue quality verified structurally (not open-ended semantic
  judge), shared local CAS and single-host SQLite WAL per trial; not multi-hour
  or multi-host/distributed. Remaining storage portability gaps and remote
  multi-host plan remain as documented in
  `research/rq3_longhorizon/README.md` and
  `docs/architecture/storage-contract.md`.

### 2026-12-21 — RQ3 H3.5 bounded two-host shared-PostgreSQL contract study (monolith + buttercup)

- **Status:** bounded live experiment completed at clean commit
  `048d12dc57a527da3719c08847458cf70306cd38`; results/checksums committed; no
  Lambda10/high-load; no API key recorded; no network-filesystem SQLite WAL
  and no full distributed guarantee claimed. Coordinated with RQ2 reviewer
  session (no conflict; remote dirs clean) and paper agent before running.
- **Raw artifact:** `research/backend_contract/results/multihost_study.json`
  sha256 `559e9bbee3a4b4a5c8df269e3439bc6ad55294034db289984ff13a4303aaedae`;
  `research/backend_contract/SHA256SUMS` verifies all 10 files.
- **Topology:** one temporary PostgreSQL 16.16 container
  (`postgres:16-alpine`, `--cpus 1 --memory 256m`) on `oaklight.monolith`
  bound only to `192.168.99.1:55433`, queried over LAN TCP by clients on
  monolith (192.168.99.1) and buttercup (192.168.99.2). Both hosts checked out
  the same commit with `remote_dirty=false`; password generated per run,
  supplied only via process stdin/env (`password_recorded=false`; JSON scan
  clean); post-cleanup checks recorded container and both remote temp roots absent (`true`). SQLite
  WAL remained a local single-host reference file on each host; no shared
  network-filesystem SQLite was attempted.
- **Method:** audit of `PgBackend` confirmed it implements only the core
  contract subset (enqueue/claim/server-clock lease/fence/ack/release/replay/
  recovery) and not additive L1 APIs or L2/L3/CAS/journal integration. Ran
  existing 6-test contract suite locally with SQLite from both hosts (6+6
  passed) and remotely against shared PostgreSQL from both hosts (6+6
  passed); 3 rounds of 16-claimer cross-host race (8/host, 48 claims total);
  3 rounds of real SIGKILL of a monolith holder after claim; 3 rounds of
  `pg_terminate_backend` of a monolith holder session initiated from
  buttercup; all followed by buttercup lease-expiry reclaim, stale receipt
  ACK/release checks (`ContractStale` while fenced/claimed, `ContractInvalid`
  after ACK), idempotent ACK replay, and final cross-host status check.
- **Results:** 7/7 scenarios passed. Claim race: exactly one winner/ACK per
  round (fence=1, attempt=1), both hosts observed `acked` and matching result
  after clients finished. SIGKILL: holder gone, buttercup reclaimed
  fence=2/attempt=2, stale ACK/release rejected, replay preserved result.
  Session termination: `terminated=true`, holder observed `connection_lost`,
  buttercup reclaimed fence=2/attempt=2 with same stale/replay assertions.
  Total injections: 3 SIGKILL + 3 `pg_terminate_backend`. An earlier
  development run exposed and fixed a harness race where a loser host read
  transient inline state before cross-host ACK commit; final run uses
  post-client final status from both hosts and has a unit test for it.
- **Limits/negative findings:** core contract subset only; no additive L1
  parity (`ack_with_messages`, `fenced_transaction`), no L2/L3/CAS/effect
  journal multi-host support, no network partition, failover, replication,
  split-brain, clock-skew injection, or sustained load. PostgreSQL server
  clock is lease authority; client clock skew was not injected. Production /
  full distributed guarantees remain unverified.

### 2026-12-21 — RQ2 overlap-contention scaling experiment (shapes x overlap density; branch `research/rq2-contention-scaling`)

- **Status:** bounded live experiment completed on both hosts; isolated
  worktree `/home/pding/projects/mansio-v1-rq2-contention`, branch
  `research/rq2-contention-scaling` from main `b43d0c0`; PR #620 draft; independent review
  PASS WITH FIXES (no blocking bug/false claim; docs/tests cleanup applied,
  run scripts unchanged for provenance). Run code commit
  `20f0859913d39150b64abffab7f337af1f8818f8` (`source_dirty=false` on both
  hosts). No Lambda10 load; no API key recorded; local SQLite WAL only; no
  multi-host topology claim.
- **Question/hypotheses:** extend #617 beyond 8x3 by varying agents/projects,
  queue depth/backlog, and overlap density. H1 exact correctness/isolation
  invariant across all shapes; H2 Mansio fairness/tail/starvation advantage
  should grow with overlap density and queue/agent contention; H3 matched
  budget/overhead trade-off across shapes. Negative/mixed results preserved.
- **Design/shapes:** deterministic two-stage arithmetic chains with strict
  bare-integer parse/exact oracle. Four shapes (`research/overlap_contention/shapes.py`):
  `small` 4 agents/2 projects/2 chains/2 stages = 4 roots/8 tasks;
  `medium` 8/3/4/2 = 12 roots/24 tasks; `wide` 8/3/8/2 = 24 roots/48 tasks
  (same scale, 2x queue depth/backlog); `large` 12/4/4/2 = 16 roots/32 tasks
  (higher agent/project scale). All satisfy `projects * chains >= agents`.
  Overlap density 0.25 vs 1.0 via balanced `membership_for_overlap`; seeds
  `20261221,20261222,20261223`; protocols matched under public
  `BipartiteScheduler`: `minimal_queue_app` (#606 independent single-table
  `MinimalQueueB` + app protocol) vs `mansio` (real `MailboxQueue` + public
  L1 Mailbox). Protocol order balanced: baseline-first 12/24 cells and
  Mansio-first 12/24 per host.
- **Model/bounds:** `inkling-2-small` via public Rosetta gateway, temperature
  0, reasoning effort low, max_tokens 512; global concurrency 4, per-model 2,
  min start interval 0.2 s, max 240 RPM / 40,000 TPM, max 2 attempts/logical
  call, call timeout 30 s, trial timeout 90 s, lease 120000 ms. Per-trial
  budgets scale with tasks: `tasks*2` attempts and `tasks*200` tokens
  (matched protocols within shape/cell); host bounds 2700 attempts / 280,000
  tokens, suite budget 1800 s. `cost_usd=null`.
- **Hosts/process:** Buttercup Linux 7.3.4+deb13-amd64 x86_64, Python 3.13.5,
  SQLite 3.46.1, 16 CPU; Monolith Linux 7.2.15-arch1-1 x86_64, Python 3.14.10,
  SQLite 3.54.1, 12 CPU; both `taskset -c 0 nice -n 19`,
  `cpu_affinity=[0]`, `process_nice=19`, `/tmp` tmpfs. Preflight passed both:
  `/health` 200 `ready=true`, `/v1/models` 200 (45 models including
  `inkling-2-small`), chat preflight `0`/61 tokens. Remote key files mode
  0600, removed after runs, absence checked; remote dirs removed.
- **Commands:** Buttercup remote dir `/tmp/mansio-rq2-contention-SpXjU7`:
  `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 python3
  research/overlap_contention/run_contention.py --out
  /tmp/mansio-rq2-contention-SpXjU7/contention.json --shapes
  small,medium,wide,large --seeds 20261221,20261222,20261223 --overlap-ratios
  0.25,1.0 --protocols minimal_queue_app,mansio --api-key-file
  /tmp/mansio-rq2-contention-SpXjU7/key --global-max-calls 2700
  --global-max-tokens 280000 --suite-budget-s 1800` (rc=0; 48 trials; 1344
  attempts; 163,265 tokens; 351.502 s). Monolith same command with dir
  `/tmp/mansio-rq2-contention-2O3Rlx` (rc=0; 48 trials; 1344 attempts; 163,170
  tokens; 348.328 s). Analysis: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:.
  python3 research/overlap_contention/analyze_contention.py --in <raw> --out
  <summary>`.
- **Artifacts:** `research/overlap_contention/results/buttercup-contention.json`
  sha256 `e6fc1d061cf74b34817b081ec0a75a91e1414dc715cf380578149f3eba94505f`,
  summary `aaa6531f3389d845968cad22b5a11f0c2444f3cbb99b5d861828d9a0ce4c740f`;
  `monolith-contention.json` sha256
  `4baff97597e6dc9eb0411f96aaeb80dad25169a8fd785d9d4c1e9cf1ba718e79`,
  summary `a4bf2ba9abfbf5fe5458ed0c6309f59869123772f21b04737f86ae122e600bbf`;
  `SHA256SUMS` sha256
  `e974ded6b91307951ee749eca1ac733075009d9058912b21de47614abc98e86d` (4/4
  verified; all 13 recorded dependency hashes match current tree).
- **Correctness:** both hosts 48/48 trials all-verified and within trial
  budgets; 1344/1344 tasks and 672/672 chains each; 0 model failures/retries,
  invalid/missing/unknown/wrong outputs, missing-parent, membership leaks,
  requested-project mismatches, duplicate claims/completions/done, definite
  dependency violations, observation overlaps, done errors, or dead letters;
  zero-work agents 0 in 96/96 trials. Host global use 1344/2700 attempts,
  163,265/163,170 of 280,000 tokens.
- **Results (medians baseline vs Mansio; paired 24 cells/host):**
  - Buttercup: small ratio .25/.1 Jain 1/1, wait99 4.27/2.64 & 4.75/6.09 ms,
    CPU 144.06/178.14 & 154.79/208.84 ms; medium .25/.1 Jain .947/.947 &
    .973/1.0, wait99 3628/3411 & 2627/2153 ms, CPU 543/809 & 554/922 ms; wide
    .25/.1 Jain .960/.960 & .993/.993, wait99 10797/9771 & 8495/9414 ms, CPU
    931/1593 & 779/1523 ms; large .25/.1 Jain .908/.928 & .970/.970, wait99
    5380/3250 & 2334/2553 ms, CPU 711/1439 & 713/1456 ms.
  - Monolith: small .25/.1 Jain 1/1 & 1/1, wait99 1.04/1.39 & 1.06/1.35 ms,
    CPU 44.98/51.28 & 48.05/58.33 ms; medium .25/.1 Jain .947/.947 & 1.0/.973
    (baseline-favoring), wait99 3985/3090 & 2469/2624 ms, CPU 125/193 &
    122/227 ms; wide .25/.1 Jain .954/.960 & .986/.986, wait99 10234/10277 &
    9169/8849 ms, CPU 245/436 & 238/462 ms; large .25/.1 Jain .928/.928 &
    .970/.970, wait99 4032/3646 & 2687/2421 ms, CPU 180/444 & 191/465 ms.
  - Paired overall: Buttercup Jain/Gini median delta 0 [0,0] (Mansio favored
    5, baseline 0, ties 19 cells); wait50 +0.55 ms [-0.37,2.69] (7/17),
    wait95 -1.00 ms [-215.82,57.99] (13/11), wait99 +0.31 ms
    [-271.17,91.61] (12/12), starvation mean -51.68 ms [-122.94,-11.98]
    (18/6), starvation max -59.16 ms [-120.19,62.28] (13/11), tasks/s +0.0025
    [-0.0594,0.0999] (12/12), CPU +484.56 ms [174.37,660.41] (0/24), API p95
    -7.68 ms [-36.28,13.88] (13/11), tokens delta 0 [0,0] (3/5/ties16).
  - Paired overall Monolith: Jain/Gini delta 0 [0,0] (Mansio 3, baseline 4,
    ties 17); wait50 +0.138 ms [0.087,1.066] (7/17), wait95 +0.036 ms
    [-425.08,21.03] (12/12), wait99 -22.60 ms [-253.73,0.38] (13/11),
    starvation mean -4.52 ms [-133.55,24.11] (14/10), starvation max -28.56 ms
    [-129.51,29.57] (14/10), tasks/s +0.0141 [-0.0456,0.1440] (13/11), CPU
    +136.52 ms [60.27,225.04] (1/23), API p95 -5.56 ms [-33.92,49.18] (12/12),
    tokens delta 0 [0,0] (7/6/ties11).
- **Interpretation:** **H1 verified; H2 not supported/falsified as a
  consistent advantage.** Fairness indices are mostly ties/near-zero with a
  few small cell-specific Mansio improvements and baseline reversals; P95/P99
  tail waits and starvation are mixed across shapes/hosts with no monotone
  overlap/depth trend (e.g., Buttercup `wide` overlap1 P99 +738 ms
  [637,919] baseline3/3 vs `medium` overlap1 -592 ms [-1118,-464] Mansio3/3;
  Monolith reverses other strata). CPU overhead is robust on both hosts
  (baseline favored 24/24 Buttercup, 23/24 Monolith). Throughput/tokens are
  matched; all budgets within caps.
- **Limitations:** bounded two-stage arithmetic oracle; 3 seeds x 2 density x
  4 shapes; per-shape-ratio n=3, shape n=6, overall n=24 descriptive bootstrap
  CIs; shapes not full orthogonal factorial (queue depth/agents/projects
  partly coupled); shared gateway/provider variance; local SQLite WAL only; no
  multi-host/PostgreSQL/failover/NFS claim; `cost_usd=null`.

### 2026-12-21 — RQ3 H3.6 additive L1 contract parity and cross-host failure study (SQLite local vs PostgreSQL remote)

- **Status:** bounded live experiment completed at clean commit
  `f475f5478b28f1cb10dbce599013e1bfc09b3722`; results/checksums committed; no
  Lambda10/high-load; no API key/password recorded; no partition/failover or
  NFS SQLite WAL claim. Coordinated scope with paper agent before committing.
- **Raw artifact:** `research/backend_contract/results/additive_study.json`
  sha256 `b78f85a390e40b331803e9c6cc8f4c58543c1b024074f070439d655490168f3d`;
  `research/backend_contract/SHA256SUMS` covers scripts, tests, and results.
- **Implementation:** backend-neutral contract extended with
  `OutgoingMessage`, `ack_with_messages`, and `fenced_transaction`.
  `PgBackend` implements atomic ACK+deterministic successors (sorted advisory
  locks, conflict rollback, idempotent replay), live-claim fenced transaction
  validated before/after callback with PostgreSQL server `clock_timestamp()`,
  and SQLite-reference error ordering; `SqliteReferenceBackend` delegates to
  real `Mailbox` and maps contract errors. `get`/`status` wrap explicit
  transactions so reads cannot leave implicit transactions that break later
  writes. `test_additive_contract.py` adds 6 parameterized tests.
  **Tradeoff/behavior change:** fence/owner mismatch is checked before status,
  so stale old receipts after another owner's ACK can report `ContractStale`
  instead of earlier `ContractInvalid`; historical #619 raw remains as recorded
  and its validator now accepts either rejection class after ACK.
- **Topology:** one temporary PostgreSQL 16.16 container on monolith bound to
  `192.168.99.1:55433` (1 CPU/256 MB), clients from monolith and buttercup over
  LAN TCP; SQLite WAL only as independent local files on each host; both hosts
  checked out the same clean commit; container/work roots absent after cleanup;
  sealed secret not written.
- **Results:** 9/9 scenarios passed. SQLite additive suite 6/6 each host;
  PostgreSQL additive suite 6/6 each host. Cross-host `ack_with_messages` (3
  rounds): atomic successor visibility, idempotent replay, conflicting replay
  `ContractConflict`, multi-draft conflict rollback. Cross-host `release` (3
  rounds): pending fence2/rev3, stale `ack_with_messages`/`release`/`ack`
  all `ContractStale` with no successor, reclaim fence3/attempt2/rev4, final
  acked + successor pending. Cross-host `fenced_transaction` (3 rounds):
  commit visible; callback rollback; lease expiry inside callback ->
  `ContractStale`/rollback/fence2 reclaim; SIGKILL while open -> invisible
  before/after kill (0/0), reclaim, stale rejected; commit-then-SIGKILL lost
  response -> exactly 1 journal row both hosts, ack succeeds. Uncertain commit
  `ack_with_messages` (3 rounds): SIGKILL after commit before output; host B
  observes acked + successor pending; replay idempotent; conflict replay
  `ContractConflict`. Timeout before commit (3 rounds): open fenced journal
  invisible, `pg_terminate_backend` from buttercup -> holder AdminShutdown /
  connection_lost, journal stays absent, reclaim fence2/attempt2, stale ops
  `ContractStale`, new ack+successor commits. Summary: 9 SIGKILL + 3
  `pg_terminate_backend` injections.
- **Limits/negative findings:** bounded additive subset only; remaining L1
  APIs (`claim_specific`, `supersede`, `renew`, list/scan), schema migration,
  L2/L3/CAS/effect-journal multi-host, partitions, failover, replication,
  split-brain, clock-skew injection, and sustained load are untested and not
  claimed. Arbitrary asynchronous commit timing is not characterized; only
  committed/lost-response and aborted-before-commit outcomes were injected.
  An earlier run exposed a shared-PostgreSQL test-isolation bug in the new
  test's journal assertions; fixed with unique per-run prefixes and final clean
  run passed.

### 2026-12-21 — RQ2 arrival/skew/overlap discrimination experiment (branch `research/rq2-arrival-skew`)

- **Status:** bounded live experiment completed on Buttercup and Monolith with
  provider-stall caveat; isolated worktree
  `/home/pding/projects/mansio-v1-rq2-arrival-skew`, branch
  `research/rq2-arrival-skew` from main `33f22ca`; PR #623 merged as
  `13fa074ffd8b872c520b81bc5b8266b6eef81616` (final head
  `47ea90af43e9c7ff8fda2c12203a69fb4ff97f86`). Independent review PASS at
  `d25c5ee` and `47ea90a`; earlier review follow-ups (docs/sensitivity/caveat)
  applied. GitHub Actions `CI / verify` PASS at `47ea90a` (run 50860295173:
  repository tests, targeted contention+arrival tests, scoped Ruff, artifact
  checksums/provenance, secret scan; workflow/verifiers added by merged PR #625
  `10641fade092df66c2b4ed88babb847a3ab2e832`). GitGuardian reported
  `NEUTRAL`/skipping because the PR is too large to scan; it is not counted as
  a success. Run code commit
  `5fde11a5210aa31b17a415d10a1c3c31a51ed6bb` (`source_dirty=false` both hosts).
  No Lambda10 load; local SQLite WAL reference only; no multi-host claim.
- **Question/hypotheses:** target #617's null/mixed overlap result with a
  discriminating workload. H1 exact correctness/isolation across all factors;
  H2 Mansio fairness/tail/starvation advantage more favorable under skewed
  service, staggered arrival, or overlap=1.0 (predeclared interaction contrasts
  `skewed-uniform`, `staggered-burst`, `overlap1-0.25`); H3 matched budgets/
  overhead. Positive-control manipulation required nonzero arrivals/holds/
  overlap realization.
- **Design/factors:** fixed 8 agents x 3 projects x 4 chains x 2 stages = 12
  roots/24 tasks per trial, exact two-stage arithmetic oracle. 2x2x2 factorial:
  arrival `burst` (all at 0) vs `staggered` (per project 2 roots at 0, 1 at
  ~2000 ms, 1 at ~4000 ms, deterministic +/-300 ms jitter); service `uniform`
  (0 hold) vs `skewed` (deterministic per-task hold 0/750/2500 ms at 70/20/10%;
  sleep while holding claim before model call, recorded separately from model
  time); overlap `0.25` vs `1.0`; seeds `20261221,20261222,20261223`; protocols
  matched under common custom single-flight round-robin app worker loop:
  `minimal_queue_app` (#606 single-table MinimalQueueB + app protocol) vs
  `mansio` (real MailboxQueue + public L1). 24 paired cells/host = 48 trials;
  protocol order 12/12 first-position cells.
- **Model/bounds:** `inkling-2-small`, temperature 0, reasoning effort low,
  max_tokens 512; concurrency 4 global/2 per-model, min start 0.2 s, 240 RPM /
  40k TPM, max 2 attempts/call, call timeout 30 s, trial timeout/lease 120 s;
  per-trial caps 48 attempts / 4,800 tokens; host caps 2400/240,000; suite
  1800 s. Preflight both passed (`/health` 200, 45 models, chat `0`; 61/59
  tokens); key mode 0600 removed and temp dirs cleaned; `cost_usd=null`.
- **Hosts/process:** Buttercup Linux 7.3.4+deb13-amd64/Python 3.13.5/SQLite
  3.46.1/16 CPU; Monolith Linux 7.2.15-arch1-1/Python 3.14.10/SQLite 3.54.1/12
  CPU; both CPU0/nice19/tmpfs.
- **Commands:** Buttercup dir `/tmp/mansio-rq2-arrival-dOdlVY`: `PYTHONDONTWRITEBYTECODE=1
  PYTHONPATH=src:. taskset -c 0 nice -n 19 python3
  research/overlap_arrival_skew/run_arrival.py --out
  /tmp/mansio-rq2-arrival-dOdlVY/arrival_skew.json --seeds
  20261221,20261222,20261223 --arrival-modes burst,staggered --service-modes
  uniform,skewed --overlap-ratios 0.25,1.0 --protocols minimal_queue_app,mansio
  --api-key-file /tmp/mansio-rq2-arrival-dOdlVY/key --global-max-calls 2400
  --global-max-tokens 240000 --suite-budget-s 1800` (rc=0; 48 trials; 432.066
  s; 1153 attempts; 143,931 tokens). Monolith same command in
  `/tmp/mansio-rq2-arrival-Hdj6kQ` (rc=0; 48 trials; 672.362 s; 1153 attempts;
  145,385 tokens). Analysis: `python3 research/overlap_arrival_skew/analyze_arrival.py
  --in <raw> --out <summary>`.
- **Artifacts:** `research/overlap_arrival_skew/results/buttercup-arrival_skew.json`
  sha256 `b69e8b66...` (full `b69e8b662df2549772acfae554d31e016c94357bc918a1c9d6edf6a147167a34`),
  summary `2e721bfe...` (`2e721bfe0a54ea14b682c848ee84ca397f04170f52282f471fd6a6dae4d46cd6`);
  `monolith-arrival_skew.json` sha256 `889a2617...` (`889a2617f77ebb86800f316edb560c8b3fb1c44f055ec5060dd4ddb94fedd8ac`),
  summary `8069bacb...` (`8069bacb3c8fb3bff6489bb3a47040eba7922f007c3abd862f1aa0857604702d`);
  post-hoc `outlier_sensitivity.json` sha256 `4dbe0b12...` (includes raw
  input hashes and script hash); `SHA256SUMS` `d54cebd1...` (5/5 verified;
  13 dependency hashes match tree). `analyze_arrival.py` and runner unchanged
  since run commit; tests, README/docs, sensitivity script and pyproject lint
  scope were updated post-run.
- **Correctness/manipulation:** both hosts 48/48 trials all-verified and within
  budget; 1152/1152 tasks, 576/576 chains each; 0 failures/invalid/wrong/
  missing/unknown/leaks/mismatches/duplicates/dependency violations/overlap/
  dead letters. 1 model retry/host (both succeeded). Staggered actual added
  max ~4233 ms, arrival span 4068-4232 ms; skewed hold totals 9000-10250 ms
  across 24 tasks (5-9 nonzero); burst/uniform 0; overlap 0.25/1.0 realized.
  Zero-work agents 0 in 46/48 Buttercup and 45/48 Monolith trials (remaining
  staggered trials had one idle agent due arrival gaps).
- **Provider degradation:** intermittent gateway stalls produced model API p95
  >5000 ms in 2 Buttercup trials (max 27,963 ms) and 12 Monolith trials (max
  25,985 ms), max wall 82.1/82.3 s. Clean rerun attempts: one blocked at 30 s
  preflight timeout; second hit `lease_expired` during >120 s provider stall
  and was aborted/cleaned; no replacement data fabricated. Complete first run
  preserved as final with explicit provider caveat.
- **Results (medians baseline vs Mansio; paired 24 cells/host):**
  - Buttercup overall paired: Jain/Gini delta 0 [−0.022,0]/[0,0.031] (M4/B8/t12);
    wait50 +1.16 ms [0.95,1.70] (4/20), wait95 −21.69 ms [−290.85,0.0006]
    (16/8), wait99 −17.03 ms [−306.05,95.55] (13/11), starvation mean −7.00 ms
    [−138.55,111.70] (12/12), starvation max −172.20 ms [−696.49,75.70]
    (15/9), throughput +0.075 [0.014,0.260] tasks/s (17/7), CPU +720.84 ms
    [479.36,992.59] (1/23), tokens −0.5 [−25.5,61.0] (12/11/1).
  - Monolith overall paired: Jain/Gini delta 0 [−0.026,0.012]/[−0.016,0.042]
    (M8/B11/t5, M9/B11/t4), wait50 +0.246 [0.007,0.880] (7/17), wait95 −108.30
    ms [−378.40,220.57] (13/11), wait99 −290.50 ms [−1363.61,539.60] (15/9),
    starvation mean −45.26 ms [−2138.61,209.96] (12/12), starvation max
    −44.87 ms [−2775.82,2772.39] (14/10), throughput +0.158 [−0.154,0.528]
    (13/11), CPU +253.23 ms [212.77,348.36] (2/22), tokens −20.5
    [−105,26] (15/9).
  - Interactions: Jain/Gini all CI-spanning zero/mixed on both hosts.
    Buttercup staggered−burst throughput −0.129 [−0.339,−0.052] favors baseline
    and CPU +497 ms [126,1172] baseline-favoring. Monolith skewed−uniform
    starvation max −12.5 s CI [−28.4,−1.8 s] and staggered−burst wait95
    −5.5 s CI [−10.4,−0.24 s] appear favorable, but post-hoc interaction
    sensitivity is not robust: at >5 s exclusion skew−uniform wait95 is
    −777.3 ms [−2813.2,−145.5] (n=4) while staggered−burst is −111.0 ms
    [−252.6,1989.0] (CI spans zero), and at 10/20 s all skew wait95 CIs span
    zero; no Buttercup replication.
  - Post-hoc sensitivity (drop pair if either API p95 >5000 ms): Buttercup
    keeps22/24, Monolith13/24; Buttercup Jain/Gini 0 (4/6/12), wait95 −1.73
    (14/8), wait99 +1.28 (11/11), CPU +734 (0/22); Monolith Jain −0.023
    (5/7/1), wait95 +0.54 (6/7), wait99 −130 (8/5), CPU +242 (0/13).
    Interaction sensitivity (Monolith n=4 kept contrast groups at 5 s,
    Buttercup n=10): Buttercup wait95 contrasts all CI-span zero; Monolith
    skew−uniform wait95 −777.3 ms [−2813.2,−145.5] and staggered−burst −111.0
    ms [−252.6,1989.0]; at 10/20 s thresholds Monolith skew−uniform CIs span
    zero (−599 [−2813,11593], n=5; −956 [−6691,5137], n=9) and staggered
    CIs remain wide/spanning. No stable fairness/tail superiority; CPU
    overhead robust.
- **Starvation metric caveat:** gap metric is a pre-completion-gap proxy
  (start-to-first and between-successive verified completions; zero-work gets
  wall) and omits trailing idle after last completion. Adding trailing gap
  changes max by >1 ms in 15/48 Buttercup and 12/48 Monolith trials (max
  increases 1520.28/3784.99 ms); H2 interpretation unchanged, raw data allow
  recomputation.
- **Interpretation:** H1 verified; H3 matched budgets/CPU overhead replicated;
  **H2 not supported** (fairness interactions null/mixed; apparent Monolith
  tail gains not robust across provider-stall exclusion thresholds/small n,
  no Buttercup replication). Worker-hold skew and staggered arrival realized
  but live run is provider-confounded;
  report as mixed/negative bounded evidence, not a failure to detect a
  proven effect nor evidence of universal equivalence.
- **Limitations:** 24 tasks/trial, two-stage arithmetic, 3 seeds, condition n=3,
  interaction n=12; deterministic holds/arrival waves not stochastic online
  model; custom shared worker loop; provider stalls/external variance;
  local SQLite only; `cost_usd=null`.

### 2026-12-21 — RQ1/RQ3 H3.7 lease-maintenance and supersession cross-host contract study (SQLite local vs PostgreSQL remote)

- **Status:** predeclared before implementation/live run (commit `b5da15e`);
  bounded live experiment completed at clean commit
  `70020e8e2792a08d25025900d1c5959a542d604d`; results/checksums committed; no
  Lambda10/high-load; no API key/password recorded; no partition/failover or
  NFS SQLite WAL claim. Coordinated heads-up with RQ2 reviewer and paper agent;
  dirty paper worktrees untouched.
- **Raw artifact:** `research/backend_contract/results/lease_study.json`
  sha256 `e1d5c4575f8fc2876aafc78fa5ac6833aaa96ee7f00c817703dcfa7f13398a21`;
  `research/backend_contract/SHA256SUMS` verifies 20/20 files;
  `src/mansio_v1/mailbox.py` reference hash recorded as
  `358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.
- **Review finding and fix before final run:** an earlier clean run at
  `e584761` (result `77636ab7...`) passed 10/10, but independent review found
  that `PgBackend.renew` (and pre-existing `ack`/`release`/
  `ack_with_messages`/`fenced_transaction`) read server time before waiting
  on row locks; a lease expiring while another transaction held the row could
  then be renewed/ACKed after the wait. SQLite reads its clock after acquiring
  the write lock. Commit `70020e8` reads PostgreSQL `clock_timestamp()` after
  row locks and revalidates `ack_with_messages` after successor advisory
  locks; tests add a blocked-row expiry regression for renew and ACK, align
  suite timeout budget, add reference-source provenance, enforce 8
  claimers/host, add dead-status/validation coverage, and test reconstructed
  field-only receipts on the SQLite adapter. Final clean rerun at `70020e8`
  passed 10/10; earlier run preserved in git history.
- **Gap chosen:** #619/#621 covered core + `release`/`ack_with_messages`/
  `fenced_transaction`; remaining mutating L1 APIs were `claim_specific`,
  `renew`, `supersede`. Smallest extension: implement those three on
  `PgBackend` and SQLite reference adapter, test parity, and run cross-host
  renewal/takeover/supersession/ambiguous-commit checks. Also aligned PG lazy
  recovery to increment `revision` like SQLite, and extended contract `get`
  with `body`/`sender`/`claim_owner`/`lease_until_ms` for assertions.
- **Topology/budget:** one temporary PostgreSQL 16.16 container
  (`postgres:16-alpine`, `--cpus 1 --memory 256m`) on monolith bound to
  `192.168.99.1:55433`; clients on monolith (Linux 7.2.15, Python 3.14.10)
  and buttercup (Linux 7.3.4, Python 3.13.5) over LAN TCP; identical clean
  pinned checkout (`remote_dirty=false`) with psycopg 3.3.10 / pytest 9.2.0
  temp venvs. Seeds `20261224,20261225,20261226`; 3 rounds per cross-host
  scenario; 16 claimers/round in `claim_specific` race (8/host, 48 claims);
  lease 1200–8000 ms; no model calls/sustained load. Password only through
  stdin/env; cleanup checks `container_absent=true`,
  `host_a_work_root_absent=true`, `host_b_work_root_absent=true`; secret scan
  clean.
- **Results:** 10/10 scenarios passed. SQLite lease suite 6/6 each host
  (3.89/4.14 s); PostgreSQL lease suite 6/6 each host (4.83/5.35 s).
  `claim_specific` race (3 seeds): exactly one winner and ACK per round
  (fence=1/attempt=1/revision=2 then acked revision=3), decoy pending
  untouched on both hosts; all 3 winners were on host A (`A-7`,`A-0`,`A-5`;
  co-located with PG caveat). Cross-host `renew` (3 seeds): claim rev2/
  lease+4000 -> renew from other host rev3/lease extended by observed
  4472–4520 ms; both hosts observe same lease/revision; pre-renew receipt
  rejected `ContractStale` for renew/ack/release/ack_with_messages with no
  successor; renewed receipt ACK -> rev4 + successor pending. Expiry/takeover
  `renew` (3 seeds): same-owner `claim_specific` reclaim fence2/attempt2/rev4
  after 1200 ms lease; old receipt all four operations rejected
  `ContractStale`; renew -> rev5, both hosts observe lease; ACK -> rev6 +
  successor pending. Ambiguous-commit `renew` (3 seeds): 3/3 SIGKILL markers
  after commit before kill; both hosts observe claimed rev3 and extended
  lease; old-receipt retry rejected `ContractStale` without advancing
  revision; observed-state receipt ACKs rev4 + successor pending. Cross-host
  `supersede` (3 seeds): wrong expected_revision rejected `ContractStale`
  with no mutation; supersede from other host -> body v2/pending/fence2/
  attempt0/rev3; old holder all four operations rejected `ContractStale` with
  no successor; `claim_specific` -> fence3/attempt1/rev4; ACK -> rev5 +
  successor pending. Ambiguous-commit `supersede` (3 seeds): 3/3 SIGKILL
  markers; both hosts observe pending v2/fence1/attempt0/rev2; old
  expected_revision retry rejected `ContractStale` without duplicate
  mutation; `claim_specific` -> fence2/attempt1/rev3; ACK -> rev4 + successor
  pending. Total 6 SIGKILL injections with 6 verified markers.
- **Limits/negative-equivalence result:** bounded parity/equivalence only, no
  performance/availability superiority. All race winners host A; no
  cross-host latency fairness claim. `lease_wait_ms` is measured inside the
  reclaim client after `connect_backend()`, excluding SSH/Python/DB connect
  setup and starting after the claim command returned (591.9–782.8 ms
  observed for a 1200 ms lease); no latency claim. Not tested/claimed:
  network partitions, failover, replication, split-brain, clock-skew
  injection, sustained load, remaining list/scan/recover/schema APIs, or
  L2/L3/CAS/effect-journal multi-host integration. No failed invariant in
  final clean run.

### 2026-12-21 — RQ1/RQ3 H3.8 ambiguous-commit and contention study for claim/release/ack_with_messages (SQLite local vs PostgreSQL remote)

- **Status:** predeclared before implementation/live run (commit `c236ee7`);
  bounded live experiment completed at clean commit
  `1961c1e4e7ea83a32c7c241eaf48ba99371494ac`; results/checksums committed; no
  Lambda10/high-load; no API key/password recorded; no partition/failover or
  NFS SQLite WAL claim. RQ2 reviewer confirmed their arrival/skew runs finished
  and remote temp dirs removed; no PG/port conflict. Dirty paper worktrees
  untouched.
- **Raw artifact:** `research/backend_contract/results/ambiguity_study.json`
  sha256 `6e40e56e3710eeae68844d7343454cef1b4fdc782d193589cd8e5e841f73f833`;
  `research/backend_contract/SHA256SUMS` verifies 25/25 files;
  `src/mansio_v1/mailbox.py` reference hash
  `358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.
- **Gap chosen:** merged #621 tested `ack_with_messages` committed-then-SIGKILL
  and live/stale release, but not lost-response committed `release` or FIFO
  `claim`, cross-host concurrent release vs ACK, or PostgreSQL
  successor-advisory-lock expiry contention for `ack_with_messages` (fix in
  #622). H3.8 adds a new contract test file
  (`test_ambiguity_contract.py`: 4 tests; SQLite 3 passed/1 skipped, PG 4
  passed) and four cross-host scenarios with seeds
  `20261227,20261228,20261229`.
- **Topology/budget:** one temporary PostgreSQL 16.16 container
  (`postgres:16-alpine`, `--cpus 1 --memory 256m`) on monolith bound to
  `192.168.99.1:55433`; clients on monolith (Linux 7.2.15, Python 3.14.10)
  and buttercup (Linux 7.3.4, Python 3.13.5) over LAN TCP; identical clean
  pinned checkout (`remote_dirty=false`) with psycopg 3.3.10/pytest 9.2.0
  temp venvs. 1200–8000 ms leases; successor lock held until waiter observed
  and 3000 ms trigger lease expired +≥300 ms (bounded 8 s waiter/15 s hold
  safety); per-command timeouts ≤45 s; no model calls/sustained load. Password
  only through stdin/env; cleanup checks `container_absent=true`,
  `host_a_work_root_absent=true`, `host_b_work_root_absent=true`; secret scan
  clean.
- **Results:** 8/8 scenarios passed. SQLite ambiguity suite 3 passed/1 skipped
  each host (2.72/2.94 s; advisory test PG-only); PostgreSQL ambiguity suite
  4 passed each host (4.41/4.86 s). Lost-response committed release (3 seeds):
  3/3 SIGKILL markers; both hosts observe pending/payload/fence2/attempt1/
  revision3 cleared owner/lease; old receipt renew/ack/release/
  ack_with_messages all `ContractStale`, no successor, no double mutation;
  fresh claim fence3/attempt2/revision4; ACK -> rev5 + successor pending.
  Lost-response committed FIFO claim (3 seeds): 3/3 SIGKILL markers; both
  hosts observe claimed/payload/fence1/attempt1/revision2 with future server
  lease; second claim `no_claim`; observed-state field-only receipt ACK ->
  rev3 + successor pending. Successor advisory-lock contention (3 seeds):
  holder emitted `successor_lock_held`, waiter observed true and
  `expired_while_holding=true` all 3; blocked `ack_with_messages` rejected
  `ContractStale`, successor absent, trigger unchanged; reclaim-specific
  fence2/attempt2/rev4; ACK -> rev5 + successor pending. Release vs ACK race
  (3 seeds, server-clock synchronized +4000 ms): exactly one winner per
  round; winners `ack_with_messages`, `release`, `ack_with_messages` (mixed);
  release-wins -> pending/fence2/attempt1/rev3/no successor and ACK loser
  `ContractStale`; ACK-wins -> acked/rev3/fence1/attempt1/one successor and
  release loser `ContractInvalid`; both hosts coherent, no mixed state.
  Total 6 SIGKILL injections with 6 verified markers.
- **Limits/negative-equivalence result:** bounded parity/equivalence only; no
  performance/availability/fairness/superiority claim. Lost-response SIGKILL
  is after commit before client output; no pre-commit abort in this study
  (#621 bounded fenced timeout covers a pre-commit abort). Race n=3 seeds; no
  probability or latency model. Not tested/claimed: network partitions,
  failover, replication, split-brain, clock-skew injection, sustained load,
  remaining list/scan/recover/schema APIs, or L2/L3/CAS/effect-journal
  multi-host integration. No failed invariant in final clean run.

### 2026-12-21 — RQ1/RQ3 H3.9 ambiguous-commit replay, fencing race, and bounded TCP-cut study (separated server/client hosts)

- **Status:** predeclared before implementation/live run (commit `ed68d03`);
  bounded live experiment completed at clean commit
  `18edf54d4e7f6b5a138def5eef3e5077f299d596`; results/checksums committed; no
  Lambda10/high-load; no API key/password recorded; no partition/failover or
  NFS SQLite WAL claim. RQ2 reviewer peer notified; no conflicting PG/proxy
  job; dirty paper worktrees untouched.
- **Raw artifacts:** clean `research/backend_contract/results/replay_fault_study.json`
  sha256 `fa53c9088666d25e9d028278a9e676c93ee0f17a644cf73077768177182d0bfd`;
  preserved initial failure `results/replay_fault_study_initial_failure.json`
  sha256 `93c0cbdd8c7735033a3e29cafab5152ba36d69bcb40bd41ff2bc7137710b9039`;
  `SHA256SUMS` verifies 31/31 files; reference source `src/mansio_v1/mailbox.py`
  hash `358b09545af7697207db687c17a5a1510b1d9d0050eef61917ae75a545560cfd`.
- **Initial failure preserved (negative harness evidence):** initial clean run
  at `d308a2f` passed 6/7 scenarios but TCP-cut validation failed because the
  harness called old-receipt stale operations before the 4000 ms lease
  expired; `renew` legitimately succeeded (revision 2 -> 3), shifting later
  revisions and causing stale/reclaim assertions to fail. This was a harness
  ordering bug, not a PostgreSQL contract failure. Fix adds an explicit
  `wait-lease-expired` client step (waits until `server_now_ms > lease_until_ms
  + 100`) before stale operations and validates that ordering; both failed and
  clean raw artifacts committed.
- **Gap/topology:** beyond #621/#622/#624 adds post-expiry idempotent ACK
  replay, fenced transaction replay with idempotent upsert versus plain
  duplicate-key negative control, `claim_specific` dead-letter parity,
  renew-vs-ACK race, and a bounded loopback TCP-cut fault. Explicit
  host/process separation: PostgreSQL server container on monolith
  (`192.168.99.1:55433`, postgres:16-alpine, `--cpus 1 --memory 256m`);
  all PostgreSQL client processes as separate SSH processes on buttercup over
  LAN TCP; no PG client on monolith; controller pding-x1; SQLite local
  reference suites on each host as independent semantic baseline only (not a
  shared/fault topology comparator). Seeds `20261230,20261231,20270101`;
  3 rounds/scenario; no model calls/sustained load; password stdin/env only;
  cleanup checks `container_absent=true`, both work roots absent; secret scan
  clean; both remote checkouts `remote_dirty=false`.
- **Clean results:** 7/7 scenarios passed. SQLite replay suite 4 passed each
  host (1.08/1.11 s); PostgreSQL replay suite 4 passed on buttercup client
  (2.32 s). Post-expiry ACK replay (3 seeds): 3/3 SIGKILL markers; committed
  acked row; replay after server clock exceeded lease + 100 ms idempotent
  with unchanged result/successor; conflicting replay `ContractConflict`;
  missing-successor replay `ContractInvalid` no insert; stale release/renew
  `ContractInvalid`. Fenced replay (3 seeds): 3/3 SIGKILL markers; one journal
  row; upsert replay committed same row; plain duplicate-key rejected
  (`UniqueViolation`), row unchanged; ACK revision3 + successor. Renew vs ACK
  race (3 seeds): winners `renew`, `ack_with_messages`, `ack_with_messages`;
  renew-wins ACK loser `ContractStale` and recovered ACK revision4; ack-wins
  renew loser `ContractInvalid`; coherent finals. TCP cut (3 seeds): 3/3
  loopback proxy kills, proxy exited nonzero, holder reported `connection_lost`
  (`OperationalError`), journal rows 0, trigger claimed/fence1/attempt1/rev2,
  stale ops after expiry all `ContractStale` no successor, reclaim-specific
  fence2/attempt2/rev4, ACK revision5 + successor. 6 SIGKILL markers total.
- **Limits/negative-equivalence:** bounded parity/equivalence only; no
  performance/availability/fairness/partition-tolerance/superiority claim.
  Network fault is exactly one abrupt loopback-proxy kill closing one open
  fenced-transaction connection; no packet loss/corruption, blackhole/timeout,
  firewall/NAT mutation, partition, split-brain, server crash/failover/
  replication, or concurrent multi-cut. SIGKILL is after commit before output;
  no pre-commit abort claim. Race n=3 seeds; no probability/latency model.
  Untested: query/recovery/schema APIs, L2/L3/CAS/effect-journal multi-host,
  sustained load, production readiness. No full distributed guarantee.

### 2026-12-21 — Claude-native Agent Teams vs Mansio vs hybrid matched literature/repository study (bounded n=1, pre-audit)

- **Status:** predeclared protocol v2 (`PROTOCOL.md`), frozen harness commit
  `7ed88c586d435a8eb5ecc9b9711f8ce420cee4ad`; exact-HEAD preflight +
  live source `ee1ebe3cbb5419390da94f01eea1c80f41684edf` (`dirty=false`);
  independent protocol re-audit PASS (draft PR #631; CI verify + GitGuardian
  pass; unmerged). Earlier failed preflight attempt preserved as failed
  evidence in `research/claude_native_compare/results/preflight_failed_attempt_04016f47/`
  (`counted_as_success=false`). No Lambda10 load; single host `pding-x1`; no
  multi-host claim.
- **Setup:** installed Claude Code `2.1.352`; four model contexts per arm
  (3 research workers T1..T7 + 1 lead/synthesis T8); requested `--model
  sonnet`; `--safe-mode --strict-mcp-config`; Bash tool (native team also
  Agent/Task/SendMessage); fixed workload in `workload.py`; caps 900 s / 80 API
  turns / 750,000 tokens / $8.00 / 12 CLI invocations (recovery 300 s / 20 /
  150,000 / $2.00 / 4), watchdog kills on breach. Authoritative
  `message.model=muse-spark-bf16` verified in preflight for `claude -p` and
  interactive; banner/modelUsage `muse-spark-open` recorded separately.
- **Artifacts:** `research/claude_native_compare/REPORT.md`,
  `results/analysis.json`, `results/citation_audit.json`, sanitized per-arm
  results with `redaction_manifest.json` (original/sanitized SHA-256), raw
  local archive `/tmp/mansio-claude-native-raw/arms/<arm>/` mode 0700; no
  absolute user-home path in committed results; secret scan tracked files OK.
- **Results (bounded n=1):**
  - **A Claude-native Agent Teams:** 51 API turns / 759,485 tokens
    (**`budget_exceeded`: tokens > 750,000**) / 375.8 s; native TaskCreate 8,
    TaskUpdate 17, Agent 3, SendMessage 1; 7/7 evidence JSONs + report with all
    five elements; lead pane reports fallback evidence after teammate timeout;
    worker P1+P2 overlap 0/3 (alpha/beta P1, gamma P2); citation audit 25 URLs,
    1 HTTP 404 URL in report, 12 404 source paths, 6 unresolved paths; gateway
    cost null/unknown (shutdown-only cost-state).
  - **B Mansio mailbox/leases/artifacts:** 49 API turns (sum `num_turns`) /
    278,164 tokens / $1.96486 / 521.0 s; 8 tasks + objective ACKed, 0 stale
    fence, 0 validation errors, 8 artifacts, 3/3 workers completed both P1 and
    P2; 37 URLs, 0 404 URLs, 0 bad commits, 5 404 source paths, 6 unresolved
    paths; all caps respected.
  - **C hybrid (one native team + Mansio cross-project state):** 50 API turns
    / 771,112 tokens (**`budget_exceeded`: tokens > 750,000**) / 170.4 s; 4
    validation errors, 1 stale fence, 0 ACKed tasks/artifacts, only T2/T3
    evidence written (T3 valid; T2 repositories empty), no report; SendMessage
    0, TaskUpdate 1; failed rubric (fewer than 7 valid evidence tasks, no
    report). Observed causes include frozen `OUTPUT_SCHEMA` allowing
    `messages[].recipient="lead"` while shared `validate_result` rejects it,
    missing finding fields in a submission, lease expiry, and token cap.
- **R1 recovery probes:** all record `unknown_cost=true`,
  `unknown_tokens=true` + reason and partial raw/call hashes. A: claim observed,
  SIGKILL, wait 2 s, resume 80.2 s, 16 turns / 179,158 tokens >150,000 cap =>
  `budget_exceeded`, R1 evidence exists, report missing. B: killed worker-1 at
  claim, wait 12 s, worker-2 reclaim attempt2/fence2 call 23,988 tokens then
  stale fence (10 s lease expired), attempt3/fence3 26,283 tokens then stale;
  task `dead`, no ACK, wall 252.4 s, 2 calls / 50,271 tokens / $0.345295. C:
  no claim observed before 60 s fallback kill (recorded), wait 12 s, resume
  95.2 s / 157,289 tokens >150,000 cap => `budget_exceeded`; hybrid claim by
  alpha then validation recipient error + stale fence; evidence exists, report
  missing, task still claimed.
- **Limits/findings:** single host, n=1 fixed suite (decomposition scripted
  across arms; not autonomous open-ended decomposition), small sample, model
  variance; A/C cost-cap enforcement is prompt-level/watchdog token-based
  because native cost-state arrives at shutdown (B print cost available);
  preflight tiny probe used 8–9 turns / 73,875–85,783 tokens so main 750k cap
  is tight (disclosed in protocol); B recovery raw call filename can overwrite
  on same-task re-claim and worker lacks mid-call lease renew; C interface
  mismatch must be fixed before any comparison claim; citation audit not a full
  pass (A/B/C source-path 404s recorded; no silent rewriting); independent
  auditor final classification pending; no Mansio superiority claim.

### 2026-12-21 — Independent audit corrections for Claude-native three-arm results (A FAILED, B PARTIAL, C FAILED)

- **Independent audit:** verdict PR #631 comment `7925693124`; report
  `research/claude_native_semantics/AUDIT.md` on PR #630 head `15712cd`
  (CI verify+GitGuardian pass). Final classifications: A FAILED, B PARTIAL,
  C FAILED; R1 A incomplete/budget-exceeded, B failed (task dead/no ACK), C
  failed/budget-exceeded. PR #631 remains draft/unmerged.
- **A fabricated/invalid commit correction:** `citation_audit.py` now flags
  non-40-hex/invalid commit strings instead of silently checking only 40-hex.
  Rerun finds A **7 invalid commit strings of 15 checked across 12 unique repo
  entries** (including T4 placeholders `862ffdcd8720e8a3d1234567890abcdef12345678`
  41 chars and `0045630c9d65a1b2c3d4e5a6f7a8b9c0d1e2f3a4b5` 42 chars, plus
  12-char prefixes/free text), B/C 0 invalid. A report also falsely claims all
  commits pinned/paths curl-verified despite 1 404 URL + 12 404 source paths.
  Raw evidence preserved; `citation_audit.json`, `analysis.json`, `REPORT.md`,
  matrix, and paper draft PR #17 updated.
- **Recovery budget propagation correction:** raw A/C recovery summaries record
  top-level `budget_exceeded=false` from the initial-phase flag while
  `resume_wait.budget_exceeded=true` (tokens >150,000); raw summaries preserved
  unchanged, analysis/report annotate overall `budget_exceeded=true` with
  initial/resume phase fields.
- **Harness/validation disclosure:** frozen `OUTPUT_SCHEMA` recipient
  `lead|coordinator|peer` conflicts with shared `validate_result` whitelist
  (formal validation affects A T1-T4, C T3/R1); C T2 is separately an invalid
  wrapper (only evidence/findings keys). C sanitized `prompt.txt` SHA
  (`b5dd7865...`) differs from config/raw SHA (`93e80234...`) because home
  redaction replaced a path; manifest records both; A raw/sanitized prompt SHA
  matches config.
- **Verification:** 115/115 redaction hashes match raw+sanitized; secret scan
  tracked files OK; no absolute user-home path leaks; revised citation audit
  `results/citation_audit.json`; paper docs draft PR #17 updated (manuscript
  arxiv untouched).

### 2026-12-21 — Claude-native three-arm iteration 2 (harness fixes; attempt 2 on frozen 7bfddfb / e087f70)

- **Scope:** preregistered v3 protocol (`research/claude_native_compare/iteration2/PROTOCOL.md`),
  diagnosis (`iteration2/DIAGNOSIS.md`), peer-audited PASS at harness
  `7bfddfb` after fixing two blockers (`ee2abe6`: postrun report.md no longer
  substitutes for literature evidence; contract enforces wrapper kind and
  messages/subtasks). Attempt 1 at `6516248` superseded after a B per-call
  300 s timeout vs 80-turn/900 s wall defect was found; raw attempt-1 archive
  preserved local mode 0700, note in `iteration2/ATTEMPT1_SUPERSEDED.md`.
  Preflights `preflight_superseded_7e01402`, `preflight_superseded_6516248`,
  final pass `results_iteration2/preflight` at exact clean HEAD `7bfddfb`
  (source head recorded `7bfddfb`; print/interactive/persistent-worker
  `message.model=muse-spark-bf16`, all gates true, contract hashes recorded).
- **Main results (bounded n=1, clean source head `e087f70`):**
  A 45 turns / 703,436 tokens / $3.91851 reported (`has_unknown_model_cost=true`)
  / 441.6 s, 8/8 evidence valid, report 4,778 chars; citation audit 12 URLs 0 bad,
  14 commit strings 0 invalid (6 valid HTTP 200 + 8 `unverified`), 31 paths
  (4 HTTP 404, 23 unresolved) => proposed **PARTIAL** (quality/fidelity defects,
  no fabricated commit strings).
  B 56 turns / 764,452 tokens / $4.59696 / 412.6 s, T1–T7 7/7 ACKed valid via
  Mansio mailbox with persistent worker sessions (8 calls, 4 contexts);
  lead T8 call pushed tokens over 750,000 cap and watchdog blocked publish;
  no report => **FAILED** (strict no-report clause; evidence stage valid).
  C 46 turns / 756,822 tokens (budget_exceeded) / cost unknown / 657.3 s,
  2/7 evidence valid, 6 hybrid claims, 0 ACK/publish, 0 artifacts, 1 stale
  fence, no report => **FAILED**.
- **Recovery R1:** A claimed before kill true, resume timeout 240 s with
  API/network retry in pane, 4 turns / 45,274 tokens / $0.24277 reported,
  no R1 evidence => FAILED. B worker-1 killed at claim, worker-2 reclaimed
  fence 2 and ACKed valid R1 (5 turns / 32,296 tokens / $0.23014, wall 218.4 s;
  killed-attempt cost/tokens unknown) => PASS. C claimed_before_kill false
  (kill before hybrid claim observed), resumed R1 evidence valid/ACKed but
  session total 150,522 tokens >150,000 cap (resume_wait budget_exceeded) =>
  FAILED.
- **Separation:** schema/recipient/wrapper mismatches from iteration 1 are
  fixed by one shared contract + postrun gate; B persistent sessions, cost
  delta, unique raw names, caps/timeout alignment, heartbeat, recovery flag
  propagation, synthetic skip, and C prompt wrapper are fixed. Remaining
  failures are protocol/quality/environment outcomes (B cap breach before
  report; C non-use of durable publish/ACK; A report misstates all commits
  unverified and has 404 paths; A recovery API retry timeout; C recovery
  kill-before-claim and token cap). No invalid commit strings in any
  delivered evidence; sanitized results + manifests under
  `research/claude_native_compare/results_iteration2/`; raw local archive
  `/tmp/mansio-claude-native-raw/iteration2/` mode 0700; independent peer live
  audit PASS at HEAD `5d3db72` (classifications agreed; 108/108 live-arm
  manifest hashes and 7/7 current preflight hashes verified; superseded
  preflight manifests noted as relocated historical records).


### 2026-12-22 — Post-merge audit corrections for merged #631/#632 (derived; no rerun)

- **Scope:** corrective follow-up branch from `main` (`9479dde`); raw archives
  and old `results/` / `results_iteration2/` files preserved byte-identical.
  No live model arm rerun; derived artifacts under
  `research/claude_native_compare/corrections/`, details in
  `corrections/AUDIT_CORRECTIONS.md` and `corrections/corrections.json`.
- **Per-entry citation binding fixed:** `citation_audit.py` now binds each
  repository entry's own commit to its own source_paths instead of merging by
  repo name and checking cross-commit products; commit HTTP checks dedupe by
  `(repo, commit)` retaining entry bindings. Corrected audits written as new
  `corrections/citation_audit_iteration{1,2}_per_entry.json`. Counts change,
  e.g. iteration-1 A entries 12→15 (12 unique), bad paths 12→9, unresolved
  6→13; iteration-2 A entries 12→14, bad paths 4→2, unresolved 23→27;
  iteration-2 B entries 12→14, path checks 34→29; iteration-2 C entries 4→5.
  Invalid commits remain 7 in iteration-1 A and 0 elsewhere, now entry-bound.
- **Model provenance:** requested alias `sonnet`; authoritative transcript
  `message.model=muse-spark-bf16` across all arms/recoveries/preflight; banner
  `modelUsage=muse-spark-open`; B raw stderr `unrecognized_model` warnings
  counted separately (8 B main raw files + 1 B recovery per iteration).
- **Synthetic skip scope:** iteration-1 main arms had 0 `<synthetic>` events;
  iteration-1 A_recovery/C_recovery each had 1 zero-usage `<synthetic>` event
  counted as one turn/model by old harness (tokens unaffected); iteration-2
  harness skipped and recorded 0 main / 1 each recovery; B pipeline N/A.
- **Budget/unknown cost:** documented per-arm known/unknown/flagged cost and
  budget fields; iteration-2 A `$3.91851` reported with
  `has_unknown_model_cost=true`, B `$4.59696` model_cost (gateway null) with
  `budget_exceeded=true` tokens 764,452>750,000, C cost unknown with
  `budget_exceeded=true`; recovery killed-phase cost/tokens unknown, partial
  resumed costs A 0.24277, B 0.23014, C unknown; iteration-1 raw phase-level
  budget flags vs annotated overall preserved/disclosed.
- **Relocated manifests:** `verify_manifests.py` applies explicit relocation
  map without rewriting historical manifests; all 8 iteration-1 and 7 current
  iteration-2 manifests verified; both superseded preflights
  `verified_relocated` with 8/8 raw + 8/8 sanitized SHA-256 matches; missing
  raw would be explicit and never reconstructed (`raw_fabricated=false`).
- **Final classifications:** deterministic rule (failure clauses take
  precedence): iteration-1 A FAILED / B PARTIAL / C FAILED (immutable audit);
  iteration-2 A PARTIAL / B FAILED (7/7 evidence valid but no report; strict
  no-report clause) / C FAILED; recovery A FAILED / B PASS / C FAILED.
- **Tests/verification:** new `test_citation_audit.py`, `test_verify_manifests.py`,
  `test_corrections.py`; targeted suite + repo tests, ruff, secret scan;
  independent exact-head review pending before merge.


### 2026-12-22 — RQ2/RQ3 evidence-gap audit, schema/validator hardening, R1 methodology fixes (prereg only)

- **Scope:** branch `research/rq3-recovery-evidence-gaps` from `main`
  `62f5bd7`; old `results/` and `results_iteration2/` untouched; no live model
  run.
- **Gap audit:** `docs/research/RQ2_RQ3_EVIDENCE_GAPS.md` records remaining RQ2
  gaps (fairness H2 negative/mixed, 2-stage arithmetic tasks,
  single-host local SQLite, cost_usd null, Lambda10 site approval unconfirmed,
  backend-vs-topology boundary) and RQ3 gaps (typed-record design only,
  long-horizon/self-hosting planned, bounded rq3_longhorizon/dialogue,
  background prototype limits, A/B/C fixed-suite n=1, R1 methodology and
  missing native cross-session messaging).
- **Schema/validator fixes:** `evidence_contract.py` now requires finding
  `accessed`, repository `http(s)` URL, and guards malformed non-string
  task_id/recipient values (returns validation errors, no unhashable TypeError);
  tests added in `test_recovery_method.py`.
- **R1 methodology fixes:** new `recovery_method.py` replaces substring claim
  heuristic with structured Task/transcript/hybrid-event parsing; recovery
  summaries now record `recovery_method` (`kill_reason`, `probe_valid`,
  `probe_validity_limitations`, `kill_phase`, `resume_mode`,
  `session_continuity`, `attempted_resume`), claim observation evidence,
  and expose B fresh-worker/session asymmetry without altering old results.
  Native recovery no longer records an unverified substring match as claim;
  fallback kill without claim is marked `probe_valid=false`.
- **Preregistered small recovery comparison:** `iteration3/RECOVERY_COMPARISON_PROTOCOL.md`
  + `analysis_config.json` (status: preregistered only, NOT RUN pending
  independent review): arms N native ListAgents/SendMessage cross-session
  messaging vs M Mansio durable mailbox; local deterministic no-network
  handoff task `R1C_handoff_probe`; kill phases K_claim/K_handoff; 2 seeds x
  2 arms x 2 phases = max 8 trials; caps 300s/20 turns/150k tokens/$2/4 CLI,
  2 model contexts; same-session-id `--resume` restart both arms; no fallback
  kill without structured claim; unknown interrupted cost; deterministic
  oracle. No live trial run.
- **Verification:** tests `test_recovery_method.py`, `test_recovery_protocol.py`
  added; targeted/repo tests, ruff, secret scan (to run in verification).

## Iteration 3 R1C matched recovery comparison — live attempt blocked (2026-12-22)

- **Status:** 4 of 8 preregistered live trial starts used on Buttercup; all four
  environment-invalid; no valid N-vs-M comparison result; remaining continuation
  blocked pending budget/disposition. Raw archive mode 0700 at
  `/tmp/mansio-claude-native-raw/iteration3/`; sanitized manifests in
  `research/claude_native_compare/results_iteration3/`; report
  `results_iteration3/ITERATION3_REPORT.md`; disposition
  `iteration3/RUN_DISPOSITION_ADDENDUM.md`.
- **Preflight/fixes:** `9d8a483` initial live harness; `75f1008` cleanup
  sender_resume/process-group fix (Buttercup preflight false-positive remained
  negative evidence); `5314610` exact claude argv matching (both-host preflight
  PASS but did not exercise wrapper Bash); `bc73b58` explicit `--allowedTools
  Bash` + exact wrapper/write gate (Buttercup failed transcript-flush race,
  Monolith PASS); `7ea9689` poll wrapper-init result (both-host preflight PASS,
  all 7 gates including cleanup_ok, `muse-spark-bf16` across print/native/Mansio).
- **Live trials (all invalid):** N K_claim `@9d8a483` raw failed budget_exceeded
  (152,158 tokens; Bash digest denied); N K_handoff `@9d8a483` raw failed
  budget_exceeded (157,606 tokens; Bash denied first attempt + stale trial-1
  sender peer in ListAgents); M K_claim `@5314610` raw probe_valid=false
  fallback_no_claim_observed (wrapper Bash denied); M K_handoff `@5314610`
  stopped live partial with aborted transcripts (wrapper Bash denied). Unknown
  interrupted cost/tokens left null; no success claimed.
- **Immutability/security:** old `results/` and `results_iteration2/` identical
  to `d0780b3`; temp remote auth settings removed/verified absent on both
  hosts; no residual claude/tmux processes; secret scan OK, home paths redacted.

## Iteration 3 R1C follow-up — remaining 4 Buttercup live starts completed (2026-12-22)

- **Decision/deviation:** strict 8-start cap kept; 4/8 starts were consumed by
  environment-invalid early Buttercup trials (preserved), remaining 4/8 all run
  on Buttercup at frozen `7ea9689`, seed `20261221`, one replicate/cell. No
  Monolith live reproduction, no within-host seed-variance claim. Addendum:
  `iteration3/RUN_FOLLOWUP_ADDENDUM.md`.
- **Follow-up results:** N K_claim full (134,620 tokens/16 turns/98.0 s; oracle,
  completion, handoff true); N K_handoff full (114,900/15/59.8 s); M K_claim
  probe_valid=true failed `budget_exceeded` (152,176>150,000 tokens; handoff
  true, oracle/completion false, task_state claimed attempt2/fence2); M
  K_handoff probe_valid=false `budget_exceeded_before_kill` (claim observed,
  21>20 turns, 143,502 observed tokens, no kill/handoff). All cleanup
  verified_clean, 0 actual Bash permission denials, authoritative model
  `muse-spark-bf16`; gateway/interrupted costs null/unknown.
- **Evidence:** raw `/tmp/mansio-claude-native-raw/iteration3/buttercup/buttercup-followup`
  (remote `/tmp/mansio-it3-raw/buttercup-followup`, 0700); sanitized
  `results_iteration3_followup/trials/buttercup/` 69/69 manifest hashes
  verified; report `results_iteration3_followup/FOLLOWUP_REPORT.md`; secret
  scan OK; remote temp auth settings removed/verified absent; no residual
  claude/tmux; prior invalid raw/results and old `results/`/`results_iteration2/`
  preserved unchanged.
