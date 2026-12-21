# RQ2/H2.2 controlled overlap-fairness experiment (Mansio v1)

Status: harness and final bounded results merged in PR #614 (merge `6b2ef06`;
final head `7ccfc10`; code commit at final runs
`99f8be840e34e30b6e64570054c686b54611ad41`, `source_dirty=false`).
Independent review PASS; no model/token or Lambda10 load and no
production/runtime change.

## Question and hypotheses

This experiment addresses **RQ2 — overlapping projects: fairness and
isolation beyond a single queue** under many-to-many Agent×Project membership.
It uses a fixed 8-agent × 3-project contention matrix with matched workload,
work, lease, polling/scheduling policy, and timed-region boundaries.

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
adapter is the only protocol variable. Each worker initializes its thread-local
queue connection/object in a warmup barrier before the timed region; the
barrier releases only after all 8 workers are initialized, so startup is
recorded separately (`worker_startup_ms`) and excluded from wall/CPU/waiting.

1. **`minimal_global`** — single minimal SQLite table with dependencies and
   atomic claim/lease/fence/ACK, but `claim(agent, requested_project)` returns
   the globally oldest ready task and ignores project assignment. It is the
   unisolated minimal comparator; membership-leaking and requested-project
   mismatch claims are recorded, not hidden.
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
- **Timing/lease:** `lease_ms=5000`, `max_attempts=3` (passed to all queue
  adapters; Mansio `MailboxQueue` uses Mailbox default 3), `timeout_s=20`,
  `drain_idle_s=0.2`, scheduler idle poll 20 ms; no faults/lease expiry are
  injected, so retries/dead letters should remain zero.
- **Contention host:** local single CPU via `taskset -c 0 nice -n 19`, local
  filesystem temp database per trial, then removed. Host, kernel, filesystem,
  Python/SQLite versions, source commit/dirty flag, CPU affinity/nice, command
  argv, per-file script SHA-256, protocol order, and per-trial metrics/events
  (including expected/outcome oracle values) are recorded in
  `results/fairness.json`.

## Metrics (definitions fixed before the final run)

- **Correctness/isolation:** oracle-verified tasks; missing/wrong/unknown
  results; duplicate completions/claims; **membership cross-project claims**
  (`actual_project not in agent.allowed_projects`); **requested-project
  mismatches** (`requested_project != actual_project`); dependency-order
  violations; done errors; dead letters; redelivered tasks; all-tasks-acked
  trial count.
- **Dependency timing:** claim/ACK events record call-start and return times.
  A **dependency-order violation** is counted only when the successor claim
  returned before the dependency's ACK call even started (definite ordering
  violation). When return timestamps overlap inside the dependency's ACK call
  interval, the task is counted separately in `dependency_order_overlaps`; this
  is an observation-window overlap, not claimed as a violation. Per-task
  expected and actual outcomes are stored for independent verification.
- **Fairness (per-agent verified completions):** Gini coefficient (0 equal,
  higher unequal), Jain fairness index (1 equal, lower unequal), zero-work
  agent count, min/max completions, and per-seed completion distributions.
- **Starvation proxy:** for each agent, longest elapsed interval without a
  verified completion, from timed start to first completion and between
  successive completions; a zero-work agent gets the whole trial wall time.
  Report max and mean across agents. This is an explicitly bounded proxy, not
  a general starvation law.
- **Waiting:** task waiting time = claim-return timestamp minus ready timestamp
  (roots ready at the post-warmup timed start; a dependent ready at the maximum
  dependency ACK-return timestamp), clamped at zero. Both timestamps are
  post-storage-return observations, so predecessor ACK-commit duration is not
  charged as successor queue wait. Per-trial p50/p95/max across tasks; seeds
  are summarized without treating tasks as independent replicates.
- **Throughput/cost:** verified tasks per wall second, wall ms, process CPU ms
  (measured from the post-warmup timed start), total poll/claim calls, worker
  startup ms, and queue snapshot status/attempt counts. `cost_usd` is not
  applicable (no paid/model calls; no invented price).

The seed-level trial is the inferential unit. `analyze.py` reports per-seed
paired deltas (`mansio - baseline`) with median bootstrap intervals resampling
seed-level pairs; no task-level pseudoreplication and no significance claim
from `n=5`.

## Commands (final committed run; code commit recorded in provenance)

```bash
# local run from repository root on the isolated experiment worktree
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
source commit and dirty flag (it does not fail closed on a dirty tree); the
final committed artifact must show `source_dirty=false`. Raw JSON records
`command_argv`, host CPU affinity/nice, and script hashes (including
`fair_sqlite.py`); the outer `taskset`/`nice` wrapper is recorded in the
command above and in the host fields.

## Results (committed artifacts, code commit `99f8be840e34e30b6e64570054c686b54611ad41`)

Three independent host runs (local `pding-x1`, `buttercup`, `monolith`) each
executed 5 seeds × 4 protocols × 96 tasks = 20 trials, 480 tasks per protocol.
All three used source commit
`99f8be840e34e30b6e64570054c686b54611ad41` with `source_dirty=false` and the
same command/seeds/membership/work; remote runs shallow-fetched that exact
commit into a temporary directory and removed it after artifact collection. No
model, token, gateway, or Lambda10 workload was used.

**Correctness/isolation (all hosts):** 5/5 trials per protocol verified
480/480 tasks; 0 missing/wrong/unknown results; 0 duplicate claims/completions;
0 definite dependency-order violations; 0 done errors; 0 dead letters; 0
redelivered tasks; all tasks acked. Observed return-timestamp dependency
overlaps were 0 on local/monolith; buttercup recorded 1 in `fair_sqlite` and 2
in `minimal_global` (3 of 1,920 tasks), classified separately from violations
(see metric definition). `minimal_global` made expected membership
cross-project claims (local 150, buttercup 173, monolith 150 / 480 tasks) and
requested-project mismatches (314 / 324 / 309); `minimal_project`, `fair_sqlite`,
and `mansio` made 0 membership leaks and 0 requested-project mismatches.

### Per-host seed-level medians (5 seeds; raw per-seed rows in `summary.json`)

| host | protocol | Jain | Gini | wait p95 ms | starvation max ms | verified tasks/s | CPU ms | wall ms | x-proj claims | request mismatches |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| pding-x1 | minimal_global | 0.9948 | 0.0391 | 73.14 | 12.24 | 268.67 | 25.11 | 357.31 | 150 | 314 |
| pding-x1 | minimal_project | 0.9931 | 0.0417 | 70.91 | 12.45 | 268.63 | 24.02 | 357.37 | 0 | 0 |
| pding-x1 | fair_sqlite | 0.9948 | 0.0391 | 65.99 | 12.21 | 262.70 | 23.25 | 365.43 | 0 | 0 |
| pding-x1 | mansio | 0.9948 | 0.0391 | 73.33 | 14.12 | 259.20 | 115.18 | 370.37 | 0 | 0 |
| buttercup | minimal_global | 0.9948 | 0.0391 | 84.42 | 17.71 | 259.53 | 98.93 | 369.91 | 173 | 324 |
| buttercup | minimal_project | 0.9931 | 0.0417 | 77.39 | 15.20 | 252.28 | 102.82 | 380.54 | 0 | 0 |
| buttercup | fair_sqlite | 0.9931 | 0.0443 | 72.82 | 18.01 | 254.41 | 106.48 | 377.35 | 0 | 0 |
| buttercup | mansio | 0.9914 | 0.0495 | 83.33 | 23.62 | 238.30 | 263.38 | 402.85 | 0 | 0 |
| monolith | minimal_global | 0.9948 | 0.0391 | 74.22 | 12.61 | 269.74 | 29.51 | 355.89 | 150 | 309 |
| monolith | minimal_project | 0.9948 | 0.0391 | 71.39 | 12.47 | 268.86 | 28.28 | 357.06 | 0 | 0 |
| monolith | fair_sqlite | 0.9931 | 0.0443 | 64.57 | 12.45 | 262.72 | 28.35 | 365.41 | 0 | 0 |
| monolith | mansio | 0.9931 | 0.0443 | 68.82 | 14.80 | 255.11 | 143.01 | 376.31 | 0 | 0 |

Zero-work agents = 0 in every trial on every host; per-agent verified counts
range 10–14 per 96-task trial (8 agents; Gini/Jain are over verified counts).
Starvation is the max agent completion-gap proxy; waiting p95 is task-level
within-trial then median across seeds.

### Paired seed-level deltas (`mansio - minimal_project`; median bootstrap CI)

| host | Jain Δ | Gini Δ | wait p95 Δ ms | starvation max Δ ms | throughput Δ tasks/s | CPU Δ ms |
|---|---:|---:|---:|---:|---:|---:|
| pding-x1 | 0.0000 [-0.0085, 0.0017] | 0.0000 [-0.0026, 0.0234] | +3.85 [-5.64, 7.53] | +1.91 [-0.81, 3.46] | -7.97 [-10.06, -7.29] | +92.03 [88.90, 94.70] |
| buttercup | -0.0017 [-0.0051, 0.0034] | +0.0052 [-0.0156, 0.0182] | +9.64 [-1.50, 18.66] | +8.68 [3.66, 34.07] | -13.88 [-24.59, -11.29] | +157.39 [145.02, 171.12] |
| monolith | -0.0034 [-0.0034, 0.0017] | +0.0104 [-0.0052, 0.0130] | +4.01 [-2.98, 4.77] | +1.84 [1.10, 20.23] | -10.73 [-15.82, -5.35] | +114.79 [112.00, 116.19] |

Positive delta definition is `mansio - baseline`; for Gini/starvation/wait/CPU
lower is favorable, for Jain/throughput higher is favorable. Against
`minimal_project`, paired median Jain/Gini deltas were zero or mixed (unpaired
per-host medians were host-dependent: local Mansio 0.9948/0.0391 vs
minimal_project 0.9931/0.0417 slightly favors Mansio; buttercup/monolith are
equal or favor minimal_project); Mansio had higher median starvation gap on all
hosts and lower verified throughput with much higher process CPU. Waiting p95
was higher in median on all hosts (paired CIs cross zero on local/buttercup).
Against `fair_sqlite`, Mansio was never better on unpaired median Jain/Gini,
had higher median wait p95 and starvation gap on all hosts (buttercup wait p95
+10.92 ms [4.12, 20.35]; local +4.44 [-1.61, 12.18]; monolith +5.10
[-2.30, 8.16]), and lower throughput/CPU worse. Against `minimal_global`, Mansio was not fairer
(lower/equal median Jain, higher/equal Gini/starvation; wait p95 mixed:
-5.62 ms on monolith, +0.19 ms local, +3.42 ms buttercup), lower throughput,
and higher CPU; `minimal_global` is non-compliant because it leaks projects
and mismatches requested projects. `fair_sqlite` and `minimal_project` were the
strong compliant baselines; host-dependent small Jain/Gini differences between
them are noisy.

**H2.1:** supported for the three project-isolated protocols; `minimal_global`
predictably falsifies isolation. **H2.2:** falsified for Mansio superiority on
this bounded workload: assignment-aware project scheduling did not reduce
Gini/Jain/starvation or p95 waiting versus matched minimal/fair baselines, and
the unisolated global queue also showed no fairness penalty on Jain/Gini
(starvation higher, wait p95 mixed). **H2.3:** observed trade-off favors
minimal/fair baselines (same correctness/isolation, equal or better fairness,
lower CPU/wall overhead). Host tails remain noisy: buttercup `mansio` had
23.6–48.6 ms starvation max on 3 seeds and `fair_sqlite` 28.1 ms on one seed;
monolith `mansio` had 32.7 ms starvation max on one seed. Paired CIs with n=5
are descriptive, not significance tests. No model/token/multi-host claim.

### Artifacts and provenance

- Local raw/summary: `results/fairness.json` sha256
  `6cc7d3a19e4436efb7937950f9f3e20f17c29a8f0418566a6c478b9f53bdb001`;
  `results/summary.json` sha256
  `8b4c06c9e2787bb7eb9a72e48df01280d50383b04f19665f5ec25c89b94a8d20`.
- Buttercup replication raw/summary: `results/buttercup-fairness.json` sha256
  `871acda08ba7a7c440a5652c103a5e3a5fad97d2cd44ae7ad0fd6d8d42df14aa`;
  `results/buttercup-summary.json` sha256
  `399f6d56c7ce66173bce8ad883d20c3fbbf4b984e3edb62ed1bba7c055ca9a67`.
- Monolith replication raw/summary: `results/monolith-fairness.json` sha256
  `804d1552478339e66eb5b1a5ba8c27bcf0428c75e0bbb5e51f31aa23f56d8538`;
  `results/monolith-summary.json` sha256
  `00d10a673a76874bfa7e3c7c65417e8f562b5df0604bf030f1ec86888b4e6621`.
- `results/SHA256SUMS` sha256
  `05512c53674de12519a168a65a962a1058fda90ffb8ee8b0e5abd5933591e607`
  (6/6 files OK).
- Hosts: `pding-x1` Linux 6.18.68-2-lts x86_64, Python 3.14.10, SQLite
  3.55.0, 22 CPUs, `/tmp` tmpfs, affinity `[0]`, nice 19; `buttercup` Linux
  7.3.4+deb13-amd64 x86_64, Python 3.13.5, SQLite 3.46.1, 16 CPUs, tmpfs,
  affinity `[0]`, nice 19; `monolith` Linux 7.2.15-arch1-1 x86_64, Python
  3.14.10, SQLite 3.54.1, 12 CPUs, tmpfs, affinity `[0]`, nice 19. Raw JSON
  records host/kernel/fs, source commit/dirty flag, command argv, script
  SHA-256, protocol order, and per-trial configuration/timings/events.
- Remote runs used `git init` + pinned `fetch --depth=1 origin
  99f8be840e34e30b6e64570054c686b54611ad41` + checkout `FETCH_HEAD` into
  temporary dirs (`/tmp/mansio-rq2-fairness-OBfBBW` on buttercup,
  `/tmp/mansio-rq2-fairness-JCyxzp` on monolith), then removed them after
  copying the JSON artifacts.
- Remote failures: none (buttercup rc=0, 8.4 s; monolith rc=0, 7.6 s; 20
  trials each). Local run rc=0, 7.6 s. No model/network beyond the remote git
  fetch; no secrets in artifacts; no Lambda10 load.

Exact remote command template (pinned to the recorded code commit; run on each
host from a fresh temp directory):

```bash
base=$(mktemp -d /tmp/mansio-rq2-fairness-XXXXXX)
git init -q "$base/repo"
git -C "$base/repo" remote add origin https://github.com/Oaklight/mansio.git
git -C "$base/repo" fetch -q --depth=1 origin 99f8be840e34e30b6e64570054c686b54611ad41
git -C "$base/repo" checkout -q FETCH_HEAD
cd "$base/repo"
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/overlap_fairness/run_matrix.py --out "$base/fairness.json" \
  --seeds 20261221,20261222,20261223,20261224,20261225 \
  --protocols minimal_global,minimal_project,fair_sqlite,mansio \
  --agents 8 --projects 3 --chains 8 --stages 4 --work-ms 10 \
  --lease-ms 5000 --timeout-s 20
sha256sum "$base/fairness.json"
```

## Limitations / confounds (always report with results)

- Deterministic simulated work and local SQLite WAL only; no model quality,
  token, long-horizon, remote/shared-DB, PostgreSQL loopback, or multi-host
  claim. PR #611 loopback PostgreSQL evidence is a separate bounded contract
  study and is not multi-host evidence.
- Single CPU (`taskset -c 0`, `nice -n 19`) intentionally creates contention;
  results may differ on multi-core hosts, other filesystems, or longer tasks.
- 5 seeds and 8/3 membership are bounded; no universal fairness law, no
  statistical significance claim from small seed count. Seed-level trials are
  the unit; per-trial task wait p95 is not task-level replication.
- Timing uses post-return observation timestamps; dependency return intervals
  can overlap within microsecond scheduling windows (3/1,920 tasks observed on
  buttercup; counted separately from definite violations). Worker-local queue
  initialization is completed in a warmup barrier before the timed region;
  startup ms is recorded separately. Claim-return waiting includes the
  protocol's own claim-path execution.
- `minimal_global` intentionally ignores project isolation, so its fairness
  numbers are informative about scheduling policy, not a compliant deployment
  substitute; membership leaks and requested-project mismatches are reported
  separately.
- Protocol implementation effort is not identical; the fair SQLite baseline
  and Mansio scheduler both use public leases/fences, while minimal queues use
  compact schemas. All use the same scheduler and measured work; overhead
  differences are part of H2.3, not hidden.
- No faults/crash injection in this matrix; correctness is steady-state.
