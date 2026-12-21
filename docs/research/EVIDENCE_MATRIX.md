# Mansio v1 evidence matrix (canonical summary)

Paper working title: **MANSIO: Reliable Coordination for Overlapping
Multi-Agent Workloads**

Research questions: **RQ1** minimal reliable core; **RQ2** overlapping
projects (fairness/isolation under many-to-many Agent×Project membership);
**RQ3** long-horizon collaboration beyond queues. Detailed provenance lives in
`docs/research/EXPERIMENT_LOG.md`; raw artifacts are committed under
`research/` and `results/`.

| RQ / layer | Claim being tested | Evidence (merged/committed) | Status | Honest limits / confounds |
| --- | --- | --- | --- | --- |
| RQ1 / L1 core | Minimal reliable SQLite queue contract matches Mailbox on deterministic DAG/faults | #606 `research/minqueue_baseline/` (45/45 DAG, 567/567 verified; 9/9 crash; 9/9 stale; negative/no-benefit wall deltas favored minimal queues) | **Verified (bounded)** | 2 ms simulated work, 3 seeds, 1 CPU/btrfs; B pre-enqueue timing asymmetry; no model/token claim |
| RQ1 / L1 core | L1 additive atomic APIs preserve schema v1 and strict fencing | #608 merged `8dad557`; `tests/test_mailbox_extensions.py` 12 tests (suite total 122 at PR head) + full suite; independent PASS | **Verified (unit/concurrency)** | Local SQLite WAL reference only; remote/shared DB not yet implemented/tested |
| RQ1 / storage contract | Coordination semantics are backend-portable, not inherently SQLite-WAL-specific | `docs/architecture/storage-contract.md`; `research/backend_contract/` (6 contract checks × SQLite WAL reference + PostgreSQL 16.16 loopback container = 12 passed; `results/contract_study.json`); supplementary `research/storage_contract/` memory-backend check 16 passed | **Verified (loopback semantics)** | PostgreSQL study is loopback container + core contract subset (no failover/partition/multi-host/latency/clock-skew); memory backend non-durable/process-local; remote/shared multi-host topology **PLANNED/unverified** |
| RQ2 / L2 scheduling | Dependency-aware bipartite Agent×Project scheduling with project isolation, fairness rotation, drain stop | #605 merged `8ef791e`; `src/mansio_v1/scheduler.py` public L1 API only; `tests/test_overlap.py` 18 tests (8×3 Flock/Mailbox E2E, head-of-line, all-blocked, fencing, drain); `results/manifest.json` deterministic | **Verified (deterministic)** | 8 agents/3 projects deterministic 2 ms-ish tasks; manifest 9 tasks; model-backed scheduler E2E not run; no deployment/fairness law claim |
| RQ2 / L2 scheduling | Fair SQLite polling baseline vs dependent collaboration in overlapping tasks | #604 merged `16f9516` `research/collab/`: core 16/16 complete 96/96 jobs, models 47/48, fault521 8/8, crash/stale evidence; wall p50 within 14.1% with inconsistent sign | **Verified (bounded) with negative result** | No steady-state Mansio benefit on bounded workload; n small; timing/assignment caveats |
| RQ3 / L3 runtime | Crash-safe effect journal, fenced ACK, artifact handoff via L1 `fenced_transaction` | #603 merged `2f55973`; `src/mansio_v1/worker.py`; deterministic suite 150 passed/1 skipped; bounded live two-agent E2E passed on public Rosetta (3 turns, 2.65 s, `inkling-2-small`) | **Verified (deterministic + one bounded live smoke)** | Live E2E opt-in/non-CI, one model/one prompt; no multi-host or long-horizon LLM claim; "buttercup + monolith" bounded smoke recorded in log (n=1/host) |
| RQ3 / L3 collaboration | Long-horizon, self-hosting Mansio engineering/research collaboration | Not yet executed at task scale; design/plan in paper branch | **PLANNED** | Needs real multi-turn agents, independent oracles, cost/token/latency accounting, isolated worktrees |
| Cross-cutting | Layer ownership/static guards prevent drift | #607 merged `cd459f9`; `tests/test_architecture_boundaries.py` (6 tests) enforces L1/L2/L3 imports, single table ownership, no research/fcntl/FlockQueue in `src` | **Verified (static)** | Top-level `src/mansio_v1/*.py` scope only; nested packages out of scope |
| Cross-cutting | Storage contract vs backend vs topology are separate concerns | This document + `docs/architecture/storage-contract.md` | **Design verified; multi-host PLANNED** | SQLite local WAL limitation is a backend choice, not Mansio architectural limit; remote/shared DB and multi-host deployment still need E2E evidence |
