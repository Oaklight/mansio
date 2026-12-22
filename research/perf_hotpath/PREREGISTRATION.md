# Coordination hot-path performance study — preregistration

Status: **FROZEN BEFORE ANY MEASUREMENT** (2026-12-22). Branch
`perf/v1-coordination-hotpath-20261222`, base `main` `3bd4c64`. This document,
`bench.py`, `metrics.py`, and `queues.py` are committed before the first
pre-change run; later edits are amendments appended below, never rewrites.

The original RQ2 hypotheses H1/H2/H3 and verdicts (PR #642/#644,
`research/rq2_matched_baseline/`) are **immutable**. Everything below is a new,
separately labelled study. H3 is *replicated* as H3′ with new code and is never
used to restate the original verdict.

## Systems under test

| Label | Code | Notes |
| --- | --- | --- |
| `mansio@orig` | `src/` at `3bd4c64` (git archive) | unmodified `MailboxQueue` |
| `mansio@opt` | `src/` at the PR head | optimized, same public API |
| `minimal_project`, `fair_sqlite` | frozen `research/` baselines | unmodified, as in #644 |
| `minimal_project_tuned`, `fair_sqlite_tuned` | `queues.py` | same generally applicable tuning given to Mansio: read-only idle probe before the write lock |

Equal-tuning audit (all five already share): WAL, `synchronous=FULL`,
thread-local connection reuse, jittered `BEGIN IMMEDIATE` retry
(0.5–2 ms), same `BipartiteScheduler`, 20 ms idle poll, lease 5000 ms,
max_attempts 3, same drain rule. Baseline indexes `(project,status)` already
serve their claim query; no baseline scans terminal history. The only
asymmetry fixed by tuning is lock policy on idle polls, which the tuned
baselines receive. Scheduler poll interval is unchanged for every protocol.

## Hosts and config

Primary `oaklight.buttercup`, replication `oaklight.monolith` (the #644 hosts),
`taskset -c 0 nice -n 19`, python/sqlite versions and loadavg recorded per run.
`bench.py` work root `/var/tmp/pding-hotpath` (btrfs: fsync honoured). RQ2
replication uses the #644 default tmpfs work root for exact config match. No
network/model calls; each cell uses its own DB file; no load against shared
cluster hosts.

## Scenarios (bench.py)

- **S1 history**: one agent, 150 claim+done cycles on project `p0` (150 pending
  independent tasks), then 100 empty polls on an empty project; acked history
  H ∈ {0, 1000, 10000, 50000} rows pre-inserted in the same table.
- **S2 idle polling**: worker `w0` on `p0` (300 tasks, chains of 3, 1 ms work)
  plus I ∈ {0, 8, 32} idle agents polling an empty project (20 ms cadence).
- **S3 concurrency knee**: agents A ∈ {1, 2, 4, 8, 16, 32} (min 3 agents:
  A=1,2 run with 3), 3 projects, agent i ↔ projects `{i%3,(i+1)%3}`, 192 tasks
  (16 chains × 4 stages × 3 projects), 2 ms work, history H ∈ {0, 5000}.
- Seeds `20261221,20261222,20261223` (task order, protocol order). Protocol
  order per seed is seed-shuffled; matched seeds across trees.

## Metrics (fixed definitions)

Claim latency p50/p95/p99 (ms), separately for hits and empty polls, measured
at the queue call; done latency; throughput = verified tasks / window from the
common start barrier to last done; process CPU ms over the window; **lock
wait** = count and total sleep of the jittered `BEGIN IMMEDIATE` retry loop
(all queue modules instrumented identically); history depth H; idle agent
count I; concurrency A.

**Ready-backlog starvation** (`metrics.ready_backlog`): `t_ready(task)` =
max(done-return time of its dependencies, window start); `ready_wait` =
claim-return − `t_ready`; reported p50/p95/p99 and max per project;
`idle_with_ready_agent_ms` = integral over the window of agent-time where an
agent is not between claim-return and done-start while a task of one of its
projects is ready and unclaimed; `idle_with_ready_fraction` = that over total
agent-time. These were defined before any rerun and are not in #644.

## Hypotheses and decision rules (new study)

- **P1 correctness preserved.** Every cell verifies all tasks exactly once, 0
  duplicate claims, 0 isolation violations; full test suite and fault/regression
  tests pass. Else **falsified** (and the change is not mergeable).
- **P2 history independence.** S1 `mansio@opt` claim-hit p50 at H=50000 ≤
  1.5 × its p50 at H=0, median over seeds. (`mansio@orig` is expected to fail;
  its ratio is reported.)
- **P3 idle-poll lock contention.** S2 `mansio@opt` lock-retry sleeps at I=32 ≤
  10 % of `mansio@orig`, and worker throughput at I=32 ≥ 0.8 × its I=0
  throughput.
- **H3′ (replication of H3 on the matched #644 workload).** 5 seeds × 2
  profiles per host, exact #644 command/config. Paired deltas
  (`mansio@opt` − `minimal_project_tuned`; secondary vs frozen
  `minimal_project`, and vs `fair_sqlite_tuned`): max per-project starvation
  gap < 0, wait p95 < 0, throughput ≥ 0, each on the median paired delta, on
  **both** hosts. All three → "H3′ supported"; otherwise "H3′ not supported".
  Ready-backlog metrics (ready_wait p95, idle_with_ready_fraction) and CPU are
  reported descriptively with bootstrap CIs (5000 resamples, seed 20261221),
  not as decision rules.
- **P4 tradeoffs.** Report all of p50/p95/p99, throughput, CPU, lock waits,
  history depth, idle agents for every protocol and cell. Knee = smallest A
  with throughput(2A) < 1.10 × throughput(A) in S3.

No result of this study is evidence of general superiority: one workload
family, tiny tasks, n = 3 (bench) or 5×2 (RQ2) seeds, 1 CPU, local SQLite.
