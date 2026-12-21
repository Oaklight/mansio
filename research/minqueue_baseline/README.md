# Minimal reliable SQLite queue baseline vs Mansio mailbox (isolated)

Status: **已完成 (bounded deterministic experiment; independent review round 1 returned PASS with minor issues; minor findings fixed in commit `5f09736` and matrix rerun; re-review pending).** All results below are filled from committed raw JSONs only; no invented evidence.

This is an independent research track (branch `research/minimal-reliable-queue`, worktree from `main@8c1635c`). It does not modify PR #603, PR #604, PR #605, or the manuscript branch, and it runs no ANL model traffic, network calls, or sustained load.

## Question and predeclared expectations

Can a genuinely minimal reliable SQLite queue — baseline **A** (single `tasks_a` table: atomic claim, expiring lease, monotonic per-task fence mandatory on ack/release, idempotency key, SIGKILL recovery) and baseline **B** (A plus dependency gating inside the claim transaction, project column, per-project isolation, 8-worker/3-project bipartite assignment, no envelope/message abstractions) — match the real Mansio v1 `Mailbox` on an identical task DAG, worker count, payloads, work duration, polling interval, lease duration, storage setup, and fault points?

Predeclared expectations (committed before the final run; negative outcomes accepted):

- **H1 correctness:** all three protocols verify every task in the deterministic DAG, with 0 wrong results, 0 duplicate effects, and 0 live threads after join.
- **H2 performance:** task latency and wall time are measured with matched trials. If intervals span zero or signs are inconsistent, report **no evidence of a material difference / inconclusive**, not proof of equivalence, and not a Mansio benefit. Baselines are not intentionally handicapped: same WAL, `synchronous=FULL`, bounded short-jitter write-lock retry, polling, lease, work, and worker count; per-thread connections.
- **H3 faults:** all three protocols reject stale same-agent fencing on ack/release and recover after a SIGKILLed lease holder; recovered tasks count only after oracle verification.
- **H4 complexity:** class/line/import counts are reported as measured; A should be smaller than B and Mansio.
- **Negative-outcome rule:** no causal claim about model quality, token cost, or real-world long-horizon performance is made from this deterministic harness. Any baseline lead is reported as negative for a Mansio advantage, not as a general performance law.

## What is implemented

- `baseline_queue.py`: `MinimalQueueA` (96 class-body LOC, 5 methods) and `MinimalQueueB` (128 class-body LOC, 5 methods) only; no message/envelope abstractions. Shared `BaseQueue` helpers (74 class-body LOC, 8 methods). SQLite WAL, `synchronous=FULL`, owner-only `0600` files; claim is one `BEGIN IMMEDIATE` transaction with bounded short-jitter retry (same lock-contention pattern as the mailbox, not SQLite's default 1–100 ms busy backoff); ack/release require exact owner, fence, and unexpired lease; idempotency-key replay is a no-op and conflicting payload raises `IdempotencyConflict`; expired leases recovered on claim (`attempt >= max_attempts` → dead). B adds a project column, dependency check in the claim SQL (`json_each` LEFT JOIN; missing deps block), and project filtering; A is intentionally flat/global (no dependency column, no project isolation).
- `protocols.py`: thin adapters for A, B, and the real `src/mansio_v1/mailbox.py` `Mailbox`. A and Mansio use the same application-level successor-release dispatcher after ack (neither has a dependency column); B enforces dependencies inside its claim transaction. Mansio uses one recipient per project (`proj:<project>`). Mailbox has no atomic release primitive: the adapter pre-validates owner/fence/revision/unexpired lease and then calls `supersede` (which itself checks only revision); this pre-check is **not atomic** with `supersede` (documented limitation). A/B validate release atomically inside their own transaction.
- `workload.py`: identical deterministic 3-stage chains (`p{project}-c{chain}-s{stage}`); `projects=3` = 3 projects × 3 chains × 3 stages = 27 tasks, `projects=1` = 9 tasks. Work is a fixed 2 ms sleep plus a tiny CPU loop and deterministic hash oracle (no model calls; no hidden-test suite in this deterministic pass). Assignment validation requires `workers >= projects`.
- `run_matrix.py`, `crash_worker.py`: bounded deterministic matrix (DAG, crash, stale) writing raw per-trial JSON with provenance and script SHA-256. DAG workers construct handles and reach a readiness barrier **before** wall/CPU/IO timing starts; `workers_ready`, `workers_active`, and `setup_ms` are recorded. Live SQLite files are created in a local `/var/tmp` temp directory and removed.
- `analyze.py`: per-config aggregates, matched comparisons (median, bootstrap 95% CI, paired and pooled Cliff's delta), complexity metrics, embedded/current script hashes, and `results/summary.json`.
- `tests/test_minqueue.py`: **18 tests** (all pass locally): atomic claim single winner; idempotency/conflict (A/B/Mansio); stale same-agent fencing on ack/release; expired release before reclaim; release-after-ack rejection all protocols; successful release/reclaim; blocked dependency including missing dep; cross-project leakage; all-protocol DAG end-to-end; Mansio isolation; B/Mansio idempotency; 8/3 assignment balance and invalid `workers < projects`.

## Matrix and budgets

- Seeds `20261220,20261221,20261222`; configs `(workers,projects)` = `(1,1),(2,1),(4,1),(8,1),(8,3)`; protocols A, B, Mansio; **45 DAG trials** (9 or 27 tasks each; 567 task executions total).
- Crash: 3 seeds × 3 protocols = 9 trials; **2-stage DAG (root + successor)**, one task claimed by a child process, parent `SIGKILL`s it; crash lease 2000 ms, poll 5 ms; parent waits past lease expiry, reclaims with the **same owner id**, checks no premature claim, stale ack/release rejection, fence advance, idempotent replay, root completion, successor release/completion, and oracle verification.
- Stale: 3 seeds × 3 protocols = 9 deterministic no-crash trials; 1000 ms lease; checks lease-expired release **before any reclaim**, same-agent expiry/reclaim, stale ack/release after reclaim, idempotent replay.
- Normal lease 5000 ms, poll 5 ms, work 2 ms, timeout 30 s. Final run pinned to one CPU (`taskset -c 0`, `nice -n 19`); no explicit `ulimit` caps were applied. Recorded JSON `process_constraints` report affinity `[0]`, nice `19`, and inherited/unlimited rlimits: `rlimit_cpu_seconds [-1, -1]`, `rlimit_as_bytes [-1, -1]`, `rlimit_fsize_bytes [-1, -1]`, `rlimit_nofile [524288, 524288]`. Node-local filesystem **btrfs** (not lambda10 ext4). No model calls, tokens, gateway traffic, or network.
- Optional C (POSIX file+flock) was not implemented in this bounded pass; A/B/Mansio are the required comparison.

## Results (final rerun at code commit `5f09736`, `source_dirty=false`, 2026-12-21)

Provenance/toolchain: Python 3.14.10, SQLite 3.55.0, Linux 6.18.68 x86_64; DB root filesystem btrfs; process constraints above. Script SHA-256 values are recorded in every suite JSON (`provenance.script_sha256`), and `results/summary.json` contains the embedded at-run hashes plus current script hashes. **No model-backed trials were run** (deterministic full matrix first; no gateway health check or unapproved ANL/network load).

### Correctness and faults

- **DAG:** 45/45 trials pass all checks; **567/567 tasks verified**, 0 wrong results, 0 duplicate effects, 0 incomplete tasks, 0 errors, 0 live threads after join. All three protocols 100% verified in every config/seed.
- **Crash (2-stage DAG):** 9/9 trials pass; **18/18 recovered tasks verified** (root + successor); same-owner reclaim 9/9; no premature claim 9/9; stale ack rejected 9/9; stale release rejected 9/9; fence advanced 9/9; replay no duplicate 9/9; successor released and verified 9/9. Recovery claim p50 **2054.2 ms** (p95 3023.0), recovery done p50 **2068.0 ms** (p95 3032.2) — includes the 2000 ms lease wait plus local fsync/scheduling delay; this is not a protocol-speed comparison.
- **Stale:** 9/9 trials pass; expired release before reclaim rejected 9/9; stale ack rejected 9/9; stale release after reclaim rejected 9/9; fence advanced 9/9; idempotent replay 9/9; final acked 9/9; duplicate effects 0. Note: for Mansio this relies on the adapter's non-atomic pre-check because `Mailbox` has no atomic release; A/B enforce atomically in their own transaction.

### Per-config medians across 3 seeds

Task latency is claim→ack wall time; latency p50/p95 are medians of per-trial p50/p95s across seeds. CPU/IO are per-trial medians; process IO is `/proc/self/io` `write_bytes` delta during the timed worker phase (setup/connection creation excluded); DB bytes include db+wal+shm at end. `active` is median active workers (completed ≥1 task).

| protocol | workers | projects | verified/total (3 seeds) | wall ms p50 / p95 | task p50 ms | task p95 ms | CPU s | IO write bytes | DB bytes | Gini | active |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `A_min_queue` | 1 | 1 | 27/27 | 36.144 / 37.581 | 3.414 | 3.554 | 0.005 | 1,282,048 | 20,480 | 0.000 | 1 |
| `A_min_queue` | 2 | 1 | 27/27 | 25.842 / 30.588 | 3.422 | 5.400 | 0.005 | 1,724,416 | 20,480 | 0.056 | 2 |
| `A_min_queue` | 4 | 1 | 27/27 | 27.696 / 29.261 | 3.395 | 9.549 | 0.006 | 1,724,416 | 20,480 | 0.250 | 3 |
| `A_min_queue` | 8 | 1 | 27/27 | 29.112 / 29.676 | 4.145 | 11.123 | 0.007 | 2,134,016 | 20,480 | 0.625 | 3 |
| `A_min_queue` | 8 | 3 | 81/81 | 60.671 / 66.007 | 7.980 | 27.699 | 0.017 | 5,742,592 | 20,480 | 0.153 | 8 |
| `B_min_dep_project_queue` | 1 | 1 | 27/27 | 33.150 / 33.313 | 2.852 | 2.876 | 0.005 | 1,609,728 | 20,480 | 0.000 | 1 |
| `B_min_dep_project_queue` | 2 | 1 | 27/27 | 28.183 / 31.605 | 2.854 | 4.803 | 0.005 | 1,609,728 | 20,480 | 0.167 | 2 |
| `B_min_dep_project_queue` | 4 | 1 | 27/27 | 22.254 / 23.579 | 2.948 | 6.526 | 0.005 | 1,609,728 | 20,480 | 0.250 | 3 |
| `B_min_dep_project_queue` | 8 | 1 | 27/27 | 26.598 / 29.397 | 2.901 | 10.255 | 0.007 | 1,609,728 | 20,480 | 0.625 | 3 |
| `B_min_dep_project_queue` | 8 | 3 | 81/81 | 55.612 / 58.549 | 5.718 | 19.744 | 0.015 | 4,476,928 | 20,480 | 0.097 | 8 |
| `mansio_mailbox` | 1 | 1 | 27/27 | 37.176 / 37.547 | 3.449 | 3.560 | 0.006 | 2,121,728 | 24,576 | 0.000 | 1 |
| `mansio_mailbox` | 2 | 1 | 27/27 | 27.576 / 32.139 | 3.572 | 5.559 | 0.006 | 2,154,496 | 24,576 | 0.056 | 2 |
| `mansio_mailbox` | 4 | 1 | 27/27 | 26.542 / 27.357 | 4.256 | 9.546 | 0.007 | 2,121,728 | 24,576 | 0.250 | 3 |
| `mansio_mailbox` | 8 | 1 | 27/27 | 30.792 / 31.536 | 4.308 | 11.181 | 0.007 | 2,121,728 | 24,576 | 0.625 | 3 |
| `mansio_mailbox` | 8 | 3 | 81/81 | 65.367 / 69.765 | 8.531 | 31.409 | 0.019 | 5,971,968 | 24,576 | 0.088 | 8 |

Per-trial setup to ready barrier was 0.28–1.94 ms (p50 by row: A 0.28/0.44/0.78/1.40/1.39; B 0.30/0.51/0.78/1.38/1.41; Mansio 0.35/0.55/0.96/1.82/1.94 ms), excluded from wall/CPU/IO. Effective concurrency at 8 workers/1 project remained 3 active workers for every protocol on this 1-CPU host (2 ms tasks finish before all 8 threads claim); at 8 workers/3 projects 7–8 were active. Worker counts in the table are nominal; active counts and raw per-worker completions are in `results/dag.json`.

### Matched effect sizes (15 seed/config pairs each; delta = baseline − Mansio, negative = baseline smaller)

- **A − Mansio wall:** median **−1.37 ms**, bootstrap 95% CI **−1.81 to −0.21 ms** (excludes 0 narrowly); signs 12 negative / 3 positive; paired Cliff's δ **−0.600**, pooled δ **−0.120**.
- **B − Mansio wall:** median **−4.23 ms**, bootstrap 95% CI **−4.91 to −2.56 ms**; signs 14 negative / 1 positive; paired Cliff's δ **−0.867**, pooled δ **−0.244**.
- **Task latency p50 (A − Mansio):** median **−0.06 ms**, 9/15 pairs negative. **B − Mansio:** median **−0.70 ms**, 15/15 pairs negative.
- **CPU delta:** A − Mansio median **−0.00116 s**; B − Mansio median **−0.00114 s** per trial; tiny absolute differences.
- **IO/storage:** DB bytes are 20,480 for A/B vs 24,576 for Mansio consistently. Process write bytes are mixed/noisy (e.g. 8w/3p B 4.48 MB vs Mansio 5.97 MB vs A 5.74 MB; 1w B 1.61 MB vs Mansio 2.12 MB vs A 1.28 MB; 8w/1p B 1.61 vs A 2.13 vs Mansio 2.12); only DB file size and tiny per-task p50 favor baselines consistently, IO write ranking is not clean.
- **Fairness:** completion Gini is highly variable (8w/3p: A 0.153, B 0.097, Mansio 0.088; 8w/1p all 0.625; 2w/1p A 0.056, B 0.167, Mansio 0.056); the 8/3 assignment is structurally unbalanced (p0 3 workers, p1 3, p2 2), only 3 seeds ran, and active concurrency varied; **no fairness superiority is claimed**. Raw per-worker/project counts are in `results/dag.json`.

### Complexity (measured by `analyze.py`; docstrings excluded from code-line count)

| implementation | code lines (excl. docstrings) | class-body LOC | class methods | top-level imports |
| --- | ---: | ---: | ---: | ---: |
| `baseline_queue.py` (A+B+shared helpers) | 315 | `MinimalQueueA` 96; `MinimalQueueB` 128; shared `BaseQueue` 74 | A 5; B 5; BaseQueue 8 | 10 |
| Mansio `Mailbox` (`src/mansio_v1/mailbox.py`) | 546 | 403 | 19 | 10 |

B adds dependency gating, project isolation, single-query dependency claim, and project filter for +32 class-body LOC over A. Mansio's larger class includes schema validation, permissions, supersede, renew, and report/dataclass support; not a like-for-like feature count.

### Conclusions / negative findings

- **H1 supported:** all three protocols verified 567/567 deterministic DAG tasks, 0 duplicates, 0 wrong, 0 leaked threads.
- **H2: no Mansio benefit demonstrated; baselines match or are modestly faster in this bounded run.** After giving A/B the same bounded short-jitter lock-retry pattern, matched wall-time and task-p50 differences favor the minimal queues by ~0.7–4 ms wall and ~0.1–0.7 ms task p50, with paired Cliff's δ favoring baselines (varies with scheduler/IO noise across reruns). Absolute differences are tiny (relative to 27–72 ms walls), on one CPU/btrfs with simulated 2 ms work and only 3 seeds; do not generalize to real models, ANL, network, or storage. No claim of universal equivalence is made; intervals exclude zero only narrowly for A and more clearly for B.
- **H3 supported with caveat:** all protocols pass expired-release-before-reclaim, same-agent stale ack/release after reclaim, idempotent replay, 2-stage DAG SIGKILL recovery (18/18 verified), and successor release. Caveat: Mansio's release is an adapter pre-check + `supersede` and is not atomic; A/B's release is atomic. A/Mansio ack → successor enqueue is also two steps in the dispatcher; crash between ack and successor enqueue is not injected (crash is before ack; B pre-enqueues with deps), and this remains an untested failure window.
- **H4 supported:** A is smallest; B adds dependencies/projects with +32 LOC; Mansio is ~2x code lines and more methods/surface.
- **Model/token cost:** zero model calls/tokens/network; no claim about model quality, tokens, or USD cost. Model-backed trials remain gated on healthy gateway + bounded/site-approved budgets and were not run.

## Limitations and threats to validity

- Deterministic simulated work (2 ms sleep + tiny CPU loop), not real LLM calls, prompts, token budgets, or hidden-test SWE quality; no agent-hours/token cost measurements.
- One process with threads for DAG trials; only crash suite uses subprocess SIGKILL. Local filesystem btrfs (not lambda10 ext4), 1 CPU nice 19, 3 seeds, 9/27-task DAGs, no network, no sustained load.
- Effective active workers are lower than nominal at 8 workers/1 project (3 active across protocols) because 2 ms tasks finish before all threads claim; at 8w/3p active was 7–8. This limits concurrency/fairness conclusions; worker start is now barrier-aligned.
- A is a global flat queue without project isolation; at 8w/3p it can claim any project, while B and Mansio honor p0=3/p1=3/p2=2 assignments. B−Mansio is assignment-matched; A−Mansio is not fully assignment-matched at 8w/3p.
- Mailbox has no atomic release; the adapter's pre-check narrows but cannot eliminate a concurrent-reclaim race before `supersede`. The mailbox uses `supersede` revision checks; A/B check owner/fence/lease atomically.
- A/Mansio successor enqueue happens after ack outside the ack transaction; crash between ack and enqueue can lose the successor enqueue (not injected in this harness). B stores deps and pre-enqueues, so it has no such gap.
- **Timing asymmetry (B vs Mansio):** B pre-enqueues all tasks during setup (`protocols.py:53-89`), outside the timed wall/CPU/IO region, whereas A and Mansio enqueue successor tasks inside the timed `complete()` path (`protocols.py:163-179`); Mansio's `complete()` also performs an extra `get()` for replay detection (`protocols.py:190`). B's larger wall/task-latency margin therefore includes avoided timed successor-enqueue transactions and is not a pure queue-implementation comparison; interpret B − Mansio accordingly.
- Local fsync/scheduling noise affects recovery timing (recovery claim p95 ~2.99 s vs 2 s lease) and IO counters; process IO deltas include SQLite WAL writes only within the timed phase, setup excluded.
- Optional file+flock C was not implemented; no POSIX queue measurement.
- Independent review round 1 on commit `56f333f` returned PASS with minor issues; earlier revisions fixed the reported issues (barrier, config validation, stale-release check, 2-stage crash, paired stats, complexity/provenance, matched contention retry). The 2026-12-21 PASS-with-minor-issues review on `7ce7e5e` reported README `BaseQueue` LOC 56 vs 74, 6 Ruff findings in the research subset, and an incomplete B/Mansio timing-asymmetry disclosure; commit `5f09736` fixes those, and the full matrix was rerun at that clean commit. Re-review of this revision is pending; self-verification only otherwise.

## Provenance and reproduction

- Code commit at final run: `5f097362cbc536591bd89ae99e389d63ebbfe97f`; `source_dirty=false` in every suite JSON; process constraints recorded (affinity `[0]`, nice 19, rlimits).
- Raw results: `results/dag.json`, `results/crash.json`, `results/stale.json`; derived `results/summary.json` (analyze.py); checksums in `SHA256SUMS` (scripts, tests, raw results, summary).
- Local tests: `PYTHONPATH=src:. python3 -m pytest research/minqueue_baseline/tests/test_minqueue.py -q` → 18 passed.
- Deterministic rerun (bounded; `/var/tmp` DB root; no network):
  `PYTHONPATH=src:. python3 research/minqueue_baseline/run_matrix.py --out research/minqueue_baseline/results --seeds 20261220,20261221,20261222 --workers 1,2,4,8 --projects-multi 3 --work-ms 2 --poll-ms 5 --lease-ms 5000 --crash-lease-ms 2000 --stale-lease-ms 1000 --timeout-s 30`
  then `PYTHONPATH=src:. python3 research/minqueue_baseline/analyze.py --results research/minqueue_baseline/results`.
- Safety: SQLite files local `/var/tmp/...` and cleaned; results in the isolated research worktree; no changes to #603/#604/#605/manuscript; no API keys or model calls.