# RQ2/H2.2 controlled overlap-fairness experiment (Mansio v1)

Status: predeclared harness; results are filled from the committed
`research/overlap_fairness/results/*.json` artifacts after the bounded run.

## Question and hypotheses

This experiment addresses **RQ2 — overlapping projects: fairness and
isolation beyond a single queue** under many-to-many Agent×Project membership.
It uses a fixed 8-agent × 3-project contention matrix with matched workload,
work, lease, polling/scheduling policy, and timing regions.

- **H2.1 (correctness/isolation).** Dependency-aware project-isolated queues
  (minimal project queue, fair SQLite polling, Mansio scheduler) complete every
  task with the deterministic oracle, never claim a blocked dependency, never
  duplicate claims/completions, never dead-letter under no faults, and make zero
  cross-project claims. The intentionally unisolated minimal global queue is a
  correctness/isolation comparator and is expected to make cross-project claims.
- **H2.2 (measured fairness).** Assignment-aware round-robin scheduling reduces
  completion Gini, zero-work agents, completion-gap starvation, and per-task
  p95 waiting relative to the unisolated global minimal queue under matched
  worker/project budgets and balanced assignments. Fairness is measured, not
  assumed; negative or noisy results are reported as such.
- **H2.3 (overhead trade-off).** Dependency isolation and scheduling add
  overhead versus the minimal global queue; any correctness/fairness benefit
  must be shown at matched workload, not inferred from one seed or a
  model-blocked run.

## Protocols compared (matched under one scheduler)

All protocols run through the real `src/mansio_v1/scheduler.py`
`BipartiteScheduler` with 8 agent threads and identical `AgentSpec`
membership, task objects, work function, lease, and drain policy. The queue
adapter is the only protocol variable.

1. **`minimal_global`** — single minimal SQLite table with dependencies and
   atomic claim/lease/fence/ACK, but `claim(agent, requested_project)` returns
   the globally oldest ready task and ignores project assignment. It is the
   unisolated minimal comparator; cross-project claims are recorded, not hidden.
2. **`minimal_project`** — existing reviewed #606 single-table `MinimalQueueB`
   adapter with dependency/project gating, atomic claim/lease/fence/ACK, and
   project-scoped claim selection.
3. **`fair_sqlite`** — independent shared-SQLite polling baseline
   (`fair_sqlite.py`): per-thread SQLite WAL connections, atomic
   `BEGIN IMMEDIATE` claims, expiring leases, monotonic fence/revision checks,
   idempotent replay handling, dependency SQL gating, and project-scoped
   selection. It is a strong fair baseline, not a strawman.
4. **`mansio`** — real `MailboxQueue` over `src/mansio_v1/mailbox.py` SQLite WAL
   reference backend, using `BipartiteScheduler`'s per-agent project rotation.

Workers execute one task at a time (`single-flight per agent`). All protocols
pre-enqueue every task before the timed region; dependencies are checked inside
the claim path or by the reviewed project queue. There is no model, network,
token, or multi-host traffic in this experiment.

## Workload and matched controls

- **Configuration (default/final run):** 3 projects × 8 chains × 4 dependent
  stages = 96 tasks (32 per project); stage `s` depends on stage `s-1` in the
  same chain. Every task is pre-enqueued in a seed-shuffled order.
- **Work:** deterministic simulated work: `work_ms=10` sleep outside any queue
  transaction plus a tiny deterministic CPU loop and hash oracle. No model
  calls and no token-cost claim.
- **Agents/membership:** 8 agents `a0..a7`; each belongs to 2 projects
  (`membership_matrix`, pair types 3/3/2 for 8 agents × 3 projects), giving
  project member counts 5/6/5 (max-min = 1). Pair assignment and each agent's
  project polling order vary deterministically with seed.
- **Seeds:** `20261221,20261222,20261223,20261224,20261225` (5 seeds).
- **Protocol order:** shuffled deterministically per seed to reduce fixed
  order effects; the exact order is recorded in each trial.
- **Timing/lease:** `lease_ms=5000`, `timeout_s=20`, `drain_idle_s=0.2`,
  scheduler idle poll 20 ms, `max_attempts=3`; no faults/lease expiry are
  injected, so retries/dead letters should remain zero.
- **Contention host:** local single CPU via `taskset -c 0 nice -n 19`, local
  filesystem temp database per trial, then removed. Host, kernel, filesystem,
  Python/SQLite versions, git commit, dirty flag, per-file script SHA-256,
  and command are recorded in `results/fairness.json`.

## Metrics (definitions fixed before the final run)

- **Correctness/isolation:** oracle-verified tasks; missing/wrong/unknown
  results; duplicate completions/claims; cross-project completions and claims;
  dependency-order violations (`claim_ts < max(dep ack_ts)`); done errors;
  dead letters; redelivered tasks; all-tasks-acked trial count.
- **Fairness (per-agent verified completions):** Gini coefficient (0 equal,
  higher unequal), Jain fairness index (1 equal, lower unequal), zero-work
  agent count, min/max completions, and per-seed completion distributions.
- **Starvation proxy:** for each agent, longest elapsed interval without a
  verified completion, from trial start to first completion and between
  successive completions; a zero-work agent gets the whole trial wall time.
  Report max and mean across agents. This is an explicitly bounded proxy, not
  a general starvation law.
- **Waiting:** task waiting time = observed claim return time minus ready time
  (roots ready at trial start; a dependent ready when all dependencies'
  ACK-return events are recorded). Per-trial p50/p95/max across tasks; seeds
  are summarized without treating tasks as independent replicates.
- **Throughput/cost:** verified tasks per wall second, wall ms, process CPU ms,
  total poll/claim calls, queue snapshot status/attempt counts. `cost_usd` is
  not applicable (no paid/model calls; no invented price).

The seed-level trial is the inferential unit. `analyze.py` reports per-seed
paired deltas (`mansio - baseline`) with median bootstrap intervals resampling
seed-level pairs; no task-level pseudoreplication and no significance claim
from `n=5`.

## Commands (committed run; code commit is recorded in provenance)

```bash
# from repository root on the isolated experiment worktree
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/overlap_fairness/run_matrix.py \
  --out research/overlap_fairness/results/fairness.json \
  --seeds 20261221,20261222,20261223,20261224,20261225 \
  --protocols minimal_global,minimal_project,fair_sqlite,mansio \
  --agents 8 --projects 3 --chains 8 --stages 4 --work-ms 10 \
  --lease-ms 5000 --timeout-s 20

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 research/overlap_fairness/analyze.py \
  --in research/overlap_fairness/results/fairness.json \
  --out research/overlap_fairness/results/summary.json

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 -m pytest research/overlap_fairness/tests/test_overlap_fairness.py -q
```

`results/fairness.json` keeps raw per-trial metrics/events/per-agent rows;
`results/SHA256SUMS` records raw/summary hashes. `run_matrix` records the exact
source commit and rejects dirty runs only by reporting the flag (the final
committed artifact must show `source_dirty=false`).

## Results (filled from compatible committed artifacts)

<!-- RESULTS_SECTION -->

## Limitations / confounds (always report with results)

- Deterministic simulated work and local SQLite WAL only; no model quality,
  token, long-horizon, remote/shared-DB, PostgreSQL loopback, or multi-host
  claim. PR #611 loopback PostgreSQL evidence is a separate bounded contract
  study and is not multi-host evidence.
- Single CPU (`taskset -c 0`, `nice -n 19`) intentionally creates contention;
  results may differ on multi-core hosts, other filesystems, or longer tasks.
- 5 seeds and 8/3 membership are bounded; no universal fairness law, no
  statistical significance claim from small seed count.
- `minimal_global` intentionally ignores project isolation, so its fairness
  numbers are informative about scheduling policy, not a compliant deployment
  substitute.
- Protocol implementation effort is not identical; the fair SQLite baseline
  and Mansio scheduler both use public leases/fences, while minimal queues use
  compact schemas. All use the same scheduler and measured work; overhead
  differences are part of H2.3, not hidden.
- No faults/crash injection in this matrix; correctness is steady-state.
