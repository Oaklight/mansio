# Minimal reliable SQLite queue baseline vs Mansio mailbox (isolated)

Status: **已完成 (bounded deterministic experiment); independent review pending.** Results are filled from committed raw JSONs only; no invented evidence.

This is an independent research track (branch `research/minimal-reliable-queue`, worktree from `main@8c1635c`). It does not modify PR #603, PR #604, PR #605, or the manuscript branch, and it runs no ANL model traffic, network calls, or sustained load.

## Question and predeclared expectations

Can a genuinely minimal reliable SQLite queue — baseline **A** (single `tasks_a` table: atomic claim, expiring lease, monotonic per-task fence mandatory on ack/release, idempotency key, SIGKILL recovery) and baseline **B** (A plus dependency gating inside the claim transaction, project column, per-project isolation, 8-worker/3-project bipartite assignment, no envelope/message abstractions) — match the real Mansio v1 `Mailbox` on an identical task DAG, worker count, payloads, work duration, polling interval, lease duration, storage setup, and fault points?

Predeclared expectations (committed before the final run; negative outcomes accepted):

- **H1 correctness equivalence:** all three protocols verify every task in the deterministic DAG, with 0 wrong results, 0 duplicate effects, and 0 live threads after join.
- **H2 performance equivalence / no assumed Mansio benefit:** task latency and wall time are measured with matched trials; if intervals span zero or signs are inconsistent, report equivalence/negative rather than a benefit. Baselines are not intentionally handicapped: same WAL, `synchronous=FULL`, busy timeout, polling, lease, work, and worker count.
- **H3 faults:** all three protocols reject stale same-agent fencing on ack/release and recover after a SIGKILLed lease holder; recovered tasks count only after oracle verification.
- **H4 complexity:** class/line/import counts are reported as measured; A should be smaller than B and Mansio.
- **Negative-outcome rule:** no causal claim about model quality, token cost, or real-world long-horizon performance is made from this deterministic harness. Overlap/noise is reported as equivalence; any baseline lead is reported as negative for a Mansio advantage.

## What is implemented

- `baseline_queue.py`: `MinimalQueueA` (96 LOC, 5 methods) and `MinimalQueueB` (129 LOC, 5 methods) only; no message/envelope abstractions. SQLite WAL, `synchronous=FULL`, `busy_timeout=10s`, owner-only `0600` files. Claim is one `BEGIN IMMEDIATE` transaction; ack/release require exact owner, fence, and unexpired lease; idempotency-key replay is a no-op and conflicting payload raises `IdempotencyConflict`; expired leases are recovered on claim (`attempt >= max_attempts` → dead). B adds a project column, dependency check in the claim transaction, and project filtering; A is intentionally flat/global (no dependency column, no project isolation).
- `protocols.py`: thin adapters for A, B, and the real `src/mansio_v1/mailbox.py` `Mailbox`. A and Mansio use the same application-level successor-release dispatcher after ack (neither has a dependency column); B enforces dependencies inside its claim transaction. Mansio uses one recipient per project (`proj:<project>`) and `supersede` as its release primitive. Same `WorkerHandle` logic, lease, poll, and work for all protocols.
- `workload.py`: identical deterministic 3-stage chains (`p{project}-c{chain}-s{stage}`); `projects=3` = 3 projects × 3 chains × 3 stages = 27 tasks, `projects=1` = 9 tasks. Work is a fixed 2 ms sleep plus a tiny CPU loop and deterministic hash oracle (no model calls; no hidden test suite in this bounded pass).
- `run_matrix.py`, `crash_worker.py`: bounded deterministic matrix (DAG, crash, stale suites) writing raw per-trial JSON with provenance and script SHA-256. Live SQLite files are created in a local `/var/tmp` temp directory and removed.
- `analyze.py`: per-config aggregates, matched comparisons (median, bootstrap 95% CI, Cliff's δ), complexity metrics, and `results/summary.json`.
- `tests/test_minqueue.py`: 13 tests (all pass locally): atomic claim single winner, idempotency/conflict, stale same-agent fencing on ack and release, release-after-ack rejection, blocked dependency, cross-project leakage, all-protocol DAG end-to-end, Mansio cross-project isolation, and 8-worker/3-project assignment balance.

## Matrix and budgets

- Seeds `20261220,20261221,20261222`; configs `(workers,projects)` = `(1,1),(2,1),(4,1),(8,1),(8,3)`; protocols A, B, Mansio; **45 DAG trials** total (each trial has 9 or 27 tasks).
- Crash suite: 3 seeds × 3 protocols = 9 trials; one task; child process claims then parent `SIGKILL`s it; crash lease 2000 ms, poll 5 ms; parent waits past lease expiry, reclaims with the **same owner id**, checks no premature claim, stale ack/release rejection, fence advance, and verified completion.
- Stale suite: 3 seeds × 3 protocols = 9 deterministic no-crash trials; 1000 ms lease; same-agent expiry/reclaim; stale ack/release rejection; duplicate-ack replay.
- Normal lease 5000 ms, poll 5 ms, work 2 ms, timeout 30 s. Final run pinned to one CPU (`taskset -c 0`, `nice -n 19`, ulimits), local node filesystem **btrfs** (not lambda10 ext4). No model calls, tokens, gateway traffic, or network.
- Optional C (POSIX file+flock) was not implemented in this bounded pass; A/B/Mansio were the required comparison.

## Results (final run at code commit `8b95fb0`, `source_dirty=false`, 2026-12-20)

Provenance/toolchain: Python 3.14.10, SQLite 3.55.0, Linux 6.18.68 x86_64, DB root filesystem btrfs; script SHA-256 values are recorded in every suite JSON and in `results/summary.json`; `source_dirty=false`. **No model-backed trials were run** (deterministic full matrix first; no gateway health check or unapproved ANL/network load).

### Correctness and aggregate metrics

- **DAG:** 45/45 trials pass all checks; **567/567 tasks verified**, 0 wrong results, 0 duplicate effects, 0 incomplete tasks, 0 live threads after join. All three protocols 100% verified in every config/seed.
- **Crash:** 9/9 trials pass; all 9 recovered tasks verified; same-owner reclaim 9/9; no premature claim 9/9; stale ack rejected 9/9; stale release rejected 9/9; fence advanced 9/9. Recovery claim p50 **2039.1 ms** (p95 2051.4), recovery done p50 **2049.7 ms** (p95 2056.4) — dominated by the 2000 ms lease wait, not protocol speed.
- **Stale:** 9/9 trials pass; stale ack rejected 9/9; stale release rejected 9/9; fence advanced 9/9; duplicate-ack replay 9/9; final acked 9/9; duplicate effects 0.

Per-config medians across 3 seeds (table cells are p50 / p95 where two numbers; CPU and IO are p50 per trial; IO is `/proc/self/io` write_bytes delta during the worker phase; DB bytes include db+wal+shm after run):

| protocol | workers | projects | verified/total tasks | trials | wall ms p50 / p95 | task latency p50 ms | task latency p95 ms | CPU s | IO write bytes | DB bytes | completion Gini |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `A_min_queue` | 1 | 1 | 27/27 | 3 | 36.419 / 37.054 | 3.356 | 3.482 | 0.005 | 1,314,816 | 20,480 | 0.0 |
| `A_min_queue` | 2 | 1 | 27/27 | 3 | 26.733 / 27.250 | 3.338 | 4.471 | 0.006 | 1,806,336 | 20,480 | 0.056 |
| `A_min_queue` | 4 | 1 | 27/27 | 3 | 26.288 / 40.717 | 3.410 | 4.453 | 0.006 | 1,806,336 | 20,480 | 0.528 |
| `A_min_queue` | 8 | 1 | 27/27 | 3 | 41.588 / 41.684 | 3.329 | 3.578 | 0.008 | 1,806,336 | 20,480 | 0.764 |
| `A_min_queue` | 8 | 3 | 81/81 | 3 | 87.169 / 87.402 | 3.443 | 4.806 | 0.018 | 6,053,888 | 20,480 | 0.699 |
| `B_min_dep_project_queue` | 1 | 1 | 27/27 | 3 | 33.465 / 35.093 | 2.831 | 3.020 | 0.005 | 1,642,496 | 20,480 | 0.0 |
| `B_min_dep_project_queue` | 2 | 1 | 27/27 | 3 | 26.284 / 26.728 | 2.834 | 2.977 | 0.005 | 1,658,880 | 20,480 | 0.167 |
| `B_min_dep_project_queue` | 4 | 1 | 27/27 | 3 | 40.983 / 41.015 | 2.844 | 2.927 | 0.006 | 1,675,264 | 20,480 | 0.583 |
| `B_min_dep_project_queue` | 8 | 1 | 27/27 | 3 | 41.545 / 41.828 | 2.873 | 2.990 | 0.007 | 1,675,264 | 20,480 | 0.792 |
| `B_min_dep_project_queue` | 8 | 3 | 81/81 | 3 | 87.351 / 87.366 | 2.826 | 3.775 | 0.016 | 4,263,936 | 20,480 | 0.625 |
| `mansio_mailbox` | 1 | 1 | 27/27 | 3 | 39.501 / 41.826 | 3.481 | 4.476 | 0.007 | 2,154,496 | 24,576 | 0.0 |
| `mansio_mailbox` | 2 | 1 | 27/27 | 3 | 28.834 / 30.699 | 4.330 | 5.872 | 0.007 | 2,203,648 | 24,576 | 0.056 |
| `mansio_mailbox` | 4 | 1 | 27/27 | 3 | 30.159 / 31.570 | 4.632 | 9.174 | 0.008 | 2,187,264 | 24,576 | 0.250 |
| `mansio_mailbox` | 8 | 1 | 27/27 | 3 | 31.504 / 35.914 | 4.368 | 11.054 | 0.010 | 2,187,264 | 24,576 | 0.625 |
| `mansio_mailbox` | 8 | 3 | 81/81 | 3 | 62.648 / 67.391 | 7.521 | 28.184 | 0.020 | 5,988,352 | 24,576 | 0.190 |

### Matched effect sizes (15 seed/config pairs each; negative = baseline smaller)

- **A − Mansio wall:** median **−2.1 ms**, bootstrap 95% CI **−5.4 to +11.9 ms** (CI spans 0); Cliff's δ **−0.058**; signs 8 negative / 7 positive. Equivalence/no evidence of a wall benefit either way.
- **B − Mansio wall:** median **+5.6 ms**, bootstrap 95% CI **−3.1 to +12.1 ms** (CI spans 0); Cliff's δ **+0.111**; signs 7 negative / 8 positive. Equivalence/no evidence of a wall benefit.
- **Task latency p50 (A − Mansio):** median **−1.04 ms**, 14/15 pairs negative. **B − Mansio:** median **−1.56 ms**, 14/15 pairs negative. Mansio's extra revision/meta bookkeeping shows up in per-task p50 at this tiny task size; the absolute difference is sub-2 ms and does not translate into a consistent wall-time gain in this bounded run.
- **CPU delta:** A − Mansio median **−0.00153 s**; B − Mansio median **−0.00172 s** per trial; both tiny and not a strong claim.
- **IO/storage:** DB bytes are consistently 20,480 for A/B vs 24,576 for Mansio (extra meta/message schema). Process write bytes are mixed/noisy (e.g. 8w/3p B 4.26 MB vs Mansio 5.99 MB vs A 6.05 MB; 1w B 1.64 MB vs Mansio 2.15 MB vs A 1.31 MB); not a clean IO ranking.
- **Fairness:** completion Gini is highly variable across configs/seeds (e.g. 8w/3p: A 0.699, B 0.625, Mansio 0.190; 8w/1p: A 0.764, B 0.792, Mansio 0.625). The 8/3 assignment is structurally unbalanced (`p0` 3 workers, `p1` 3, `p2` 2) and only 3 seeds were run; **no fairness superiority is claimed**; raw per-worker/per-project counts are in `results/dag.json`.

### Complexity (measured by `analyze.py`)

| implementation | code lines | class LOC | methods | top-level imports |
| --- | ---: | ---: | ---: | ---: |
| `MinimalQueueA` (in `baseline_queue.py`) | 311 (file, A+B shared) | 96 | 5 | 8 (file) |
| `MinimalQueueB` (in `baseline_queue.py`) | 311 (file, A+B shared) | 129 | 5 | 8 (file) |
| Mansio `Mailbox` (`src/mansio_v1/mailbox.py`) | 620 | 403 | 19 | 10 |

B adds dependency gating, project isolation, and project-filtered claim for +33 LOC over A. Mansio's larger class also includes schema validation, permissions, supersede, and report/dataclass support; this is not a like-for-like feature count.

### Conclusions / negative findings

- **H1 supported:** minimal queues and Mansio mailbox are equivalent on deterministic DAG correctness in this matrix (567/567 verified, 0 duplicates, 0 wrong, 0 leaked threads).
- **H2 equivalence/negative for Mansio advantage:** wall-time intervals span zero and signs are inconsistent. Minimal A/B match Mansio; no Mansio performance benefit is demonstrated. A/B show lower per-task p50 latency and smaller DB files, but this bounded workload does not establish a general latency/IO advantage and does not test model reasoning or prompt costs.
- **H3 supported:** all three protocols fence stale same-agent ack/release and recover after SIGKILL; recovery timing is dominated by lease expiry.
- **H4 supported:** A is smallest; B adds dependencies/projects minimally; Mansio is substantially larger and offers more surface (e.g., supersede/renew/schema validation) not exercised here.
- **No model/token cost claim:** zero model calls/tokens were spent or measured; model-backed trials remain gated on a healthy gateway and bounded/site-approved budgets (not run here, no unapproved ANL load).

## Limitations and threats to validity

- Deterministic simulated work (2 ms sleep + tiny CPU loop), not real LLM calls or hidden-test SWE quality; no token/agent-hour/cost data; no model prompt variability.
- One process with threads for steady-state DAG trials; only crash suite uses subprocess SIGKILL. No cross-machine/network, no production workload, no sustained load.
- Local filesystem is btrfs, not lambda10 ext4; synchronous fsync/commit latency affects short leases and IO counters. Crash lease 2000 ms and stale lease 1000 ms were chosen after observing single-CPU scheduling/fync noise; crash recovery p50 mostly measures the lease wait.
- Only 3 seeds and 5 worker/project configs, 9 or 27 tasks per trial; small sample, high variance; fairness assignment is unbalanced and not a clean fairness test.
- A has no dependency column or project isolation (global queue); A and Mansio rely on the same application-level successor release, while B pre-enqueues all tasks with deps. This is a real feature difference, not an intentionally weakened baseline; A was not constrained on projects and could work-steal globally.
- Optional file+flock baseline C was not implemented; no POSIX queue measurement.
- No independent review outcome yet; this report is self-verified against committed raw JSONs and local tests only.

## Provenance and reproduction

- Code commit at run: `8b95fb0575d66f2d4936a159f8be376e786e95e9` (`source_dirty=false` in all suite JSONs).
- Raw results: `results/dag.json`, `results/crash.json`, `results/stale.json`; derived: `results/summary.json` (generated by committed `analyze.py`); manifest/checksums: `SHA256SUMS` at this directory (scripts, tests, and results JSONs).
- Local tests: `PYTHONPATH=src:. python3 -m pytest research/minqueue_baseline/tests/test_minqueue.py -q` → 13 passed.
- Deterministic rerun (bounded; `/var/tmp` DB root; no network):
  `PYTHONPATH=src:. python3 research/minqueue_baseline/run_matrix.py --out research/minqueue_baseline/results --seeds 20261220,20261221,20261222 --workers 1,2,4,8 --projects-multi 3 --work-ms 2 --poll-ms 5 --lease-ms 5000 --crash-lease-ms 2000 --stale-lease-ms 1000 --timeout-s 30`
  then `PYTHONPATH=src:. python3 research/minqueue_baseline/analyze.py --results research/minqueue_baseline/results`.
- Safety: SQLite files local `/var/tmp/...` and cleaned; results in the isolated research worktree; no changes to #603/#604/#605/manuscript; no API keys or model calls.
