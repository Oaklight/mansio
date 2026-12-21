# Minimal reliable SQLite queue baseline vs Mansio mailbox (isolated)

Status: **进行中 — code and deterministic harness committed before final run; results filled from committed raw JSONs after the bounded local run.**

This is an independent research track (branch `research/minimal-reliable-queue`, from `main@8c1635c`). It does not modify PR #603, PR #604, PR #605, or the manuscript branch, and it runs no ANL model traffic or sustained load.

## Question and predeclared expectations

Can a genuinely minimal reliable SQLite queue — baseline **A** (single `tasks_a` table: atomic claim, expiring lease, monotonic per-task fence mandatory on ack/release, idempotency key, SIGKILL recovery) and baseline **B** (A plus dependency gating inside the claim transaction, project column, per-project isolation, 8-worker/3-project bipartite assignment, no envelope/message abstractions) — match Mansio v1's `mallbox` mailbox on an identical task DAG, worker count, payloads, work duration, polling, lease, storage setup, and fault points?

Predeclared expectations (committed before the final run; negative outcomes accepted):

- **H1 correctness equivalence:** all three protocols verify every task in the deterministic DAG with 0 wrong results, 0 duplicate effects, 0 live threads after join.
- **H2 performance equivalence / no assumed Mansio benefit:** task latency and wall time differences are measured; if intervals span zero or signs are inconsistent, report equivalence/negative rather than a benefit. The baseline is not intentionally handicapped: same WAL, `synchronous=FULL`, busy timeout, polling interval, lease, work, and worker count; per-thread connections.
- **H3 faults:** all three protocols reject stale same-agent fencing on ack/release and recover after a SIGKILLed lease holder; recoveries counted only after oracle verification.
- **H4 complexity:** line/class/import counts are reported as measured; A is expected smaller than B and Mansio.
- **Negative-outcome rule:** no causal claim about model quality or real-world cost is made from this deterministic harness; any overlap/noise is reported as equivalence, and any baseline lead is reported as negative for a Mansio advantage.

## What is implemented

- `baseline_queue.py`: `MinimalQueueA` and `MinimalQueueB` only, no message/envelope abstractions. SQLite WAL, `synchronous=FULL`, `busy_timeout=10s`, owner-only `0600` files. Claims run in one `BEGIN IMMEDIATE` transaction; ack/release require the exact owner, fence, and unexpired lease; idempotency key replay is no-op and conflicting payload raises `IdempotencyConflict`. Expired leases are recovered on claim (`attempt >= max_attempts` → dead).
- `protocols.py`: thin adapters for A, B, and the real `src/mansio_v1/mailbox.py` `Mailbox`. A and Mansio use the same application-level successor-release dispatcher after ack (neither queue has a dependency column); B enforces dependencies in its claim transaction. Mansio uses one recipient per project (`proj:<project>`) and `supersede` as its release primitive.
- `workload.py`: identical deterministic 3-stage chains (`p{project}-c{chain}-s{stage}`); `projects=3` means 3 projects × 3 chains × 3 stages = 27 tasks, `projects=1` = 9 tasks. Work is a fixed 2 ms sleep plus a tiny CPU loop and deterministic hash oracle (no model calls).
- `run_matrix.py`, `crash_worker.py`: bounded deterministic matrix (DAG, crash, stale suites) writing raw per-trial JSON with provenance and SHA-256 of scripts. Live SQLite files are created in a local `/var/tmp` temp dir and removed; results are written to `results/`.
- `analyze.py`: aggregation, per-config distributions, matched baseline-minus-Mansio comparisons (median, bootstrap CI, Cliff's delta), complexity metrics, and `results/summary.json`.
- `tests/test_minqueue.py`: unit/integration tests for atomic claim single winner, idempotency/conflict, stale same-agent fencing (ack and release), blocked dependency, cross-project isolation, all-protocol DAG end-to-end, balanced 8/3 assignments, and release-after-ack rejection.

## Matrix and budgets

- Seeds: `20261220,20261221,20261222`; configs: `(workers,projects)` = `(1,1),(2,1),(4,1),(8,1),(8,3)`; protocols A, B, Mansio; 45 DAG trials.
- Crash: 3 seeds × 3 protocols, one task, child claims then parent `SIGKILL`s it; lease 2000 ms, poll 5 ms; parent waits past lease expiry, reclaims with the same owner id, checks premature claim, stale ack/release rejection, fence advance, and verified completion.
- Stale: 3 seeds × 3 protocols deterministic no-crash stale same-agent probe (100 ms lease) plus duplicate-ack replay.
- Normal lease 5000 ms, poll 5 ms, work 2 ms, timeout 30 s; no model calls, no network, no production changes.

## Deliverables

- `results/dag.json`, `results/crash.json`, `results/stale.json`: raw trials with parameters, provenance, checks, resources, per-worker/project counts.
- `results/summary.json`: generated from raw JSONs by committed `analyze.py`; `results/SHA256SUMS` covers results and scripts.
- This README: filled outcomes and limitations below after the final run.

## Outcomes (to be filled from committed results)

_Placeholder until the final deterministic run completes._
