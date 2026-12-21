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
source commit and dirty flag (it does not fail closed on a dirty tree); the
final committed artifact must show `source_dirty=false`.

## Results (committed artifacts, code commit `0adc18a26875ab12386aab981e7b6ac3fb5e3e05`)

Three independent host runs (local `pding-x1`, `buttercup`, `monolith`) each
executed 5 seeds × 4 protocols × 96 tasks = 20 trials, 480 tasks per protocol.
All three used source commit
`0adc18a26875ab12386aab981e7b6ac3fb5e3e05` with `source_dirty=false` and the
same command/seeds/membership/work; remote runs cloned that exact commit into
a temporary directory and removed it after artifact collection. No model,
token, gateway, or Lambda10 workload was used.

**Correctness/isolation (all hosts):** 5/5 trials per protocol verified
480/480 tasks; 0 missing/wrong/unknown results; 0 duplicate claims/completions;
0 dependency-order violations; 0 done errors; 0 dead letters; 0 redelivered
tasks; all tasks acked. `minimal_global` made expected cross-project claims
(local 180, buttercup 159, monolith 141 / 480 tasks), confirming why it is the
unisolated comparator; `minimal_project`, `fair_sqlite`, and `mansio` made
0 cross-project claims.

### Per-host seed-level medians (5 seeds; raw per-seed rows in `summary.json`)

| host | protocol | Jain | Gini | wait p95 ms | starvation max ms | verified tasks/s | CPU ms | wall ms | x-proj claims |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| pding-x1 | minimal_global | 0.9948 | 0.0391 | 73.91 | 12.91 | 269.09 | 27.43 | 356.76 | 180 |
| pding-x1 | minimal_project | 0.9948 | 0.0391 | 70.75 | 13.23 | 269.05 | 25.39 | 356.81 | 0 |
| pding-x1 | fair_sqlite | 0.9948 | 0.0339 | 70.91 | 12.65 | 268.00 | 25.47 | 358.20 | 0 |
| pding-x1 | mansio | 0.9931 | 0.0443 | 72.55 | 14.54 | 258.68 | 115.43 | 371.11 | 0 |
| buttercup | minimal_global | 0.9948 | 0.0391 | 84.21 | 22.91 | 255.13 | 93.88 | 376.28 | 159 |
| buttercup | minimal_project | 0.9931 | 0.0443 | 72.46 | 16.45 | 257.43 | 83.60 | 372.91 | 0 |
| buttercup | fair_sqlite | 0.9914 | 0.0495 | 78.60 | 23.81 | 253.29 | 116.29 | 379.01 | 0 |
| buttercup | mansio | 0.9897 | 0.0573 | 88.43 | 27.27 | 238.98 | 259.87 | 401.71 | 0 |
| monolith | minimal_global | 0.9948 | 0.0391 | 73.99 | 13.22 | 268.68 | 31.61 | 357.30 | 141 |
| monolith | minimal_project | 0.9948 | 0.0391 | 65.38 | 13.54 | 268.78 | 29.54 | 357.16 | 0 |
| monolith | fair_sqlite | 0.9948 | 0.0391 | 63.68 | 12.79 | 267.93 | 29.43 | 358.30 | 0 |
| monolith | mansio | 0.9931 | 0.0443 | 76.47 | 15.03 | 254.99 | 142.38 | 376.48 | 0 |

Zero-work agents = 0 in every trial on every host; per-agent verified counts
range 10–14 per 96-task trial (8 agents; Gini/Jain are over verified counts).
Starvation is the max agent completion-gap proxy defined above; waiting p95 is
task-level within-trial then median across seeds.

### Paired seed-level deltas (`mansio - minimal_project`; median bootstrap CI)

| host | Jain Δ | Gini Δ | wait p95 Δ ms | starvation max Δ ms | throughput Δ tasks/s | CPU Δ ms |
|---|---:|---:|---:|---:|---:|---:|
| pding-x1 | -0.0017 [-0.0068, 0.0017] | +0.0052 [-0.0078, 0.0208] | +3.75 [0.01, 11.31] | +1.69 [1.31, 45.77] | -10.85 [-34.66, -2.62] | +90.41 [87.66, 100.48] |
| buttercup | -0.0017 [-0.0068, 0.0000] | +0.0078 [0.0000, 0.0260] | +13.63 [6.08, 20.02] | +11.94 [8.58, 35.43] | -18.95 [-33.12, -10.74] | +168.46 [122.20, 189.79] |
| monolith | 0.0000 [-0.0034, 0.0051] | 0.0000 [-0.0156, 0.0104] | +6.90 [4.17, 15.74] | +1.95 [1.41, 7.04] | -10.90 [-15.81, -7.14] | +113.11 [108.93, 115.37] |

Positive delta definition is `mansio - baseline`; for Gini/starvation/wait/CPU
lower is favorable, for Jain/throughput higher is favorable. Against
`minimal_project`, Mansio had no fairness advantage on any host (Jain/Gini
slightly worse or tied), higher p95 waiting and starvation-gap on all hosts,
lower verified throughput, and much higher process CPU. Against
`minimal_global`, Mansio was also not fairer (lower median Jain and higher
median Gini/starvation on all hosts), while `minimal_global` is non-compliant
because it leaks projects. `fair_sqlite` had equal/close fairness to
`minimal_project` (host-dependent tiny differences) and zero leakage; it is a
strong fair baseline, not beaten by Mansio.

**H2.1:** supported for the three project-isolated protocols; `minimal_global`
predictably falsifies isolation. **H2.2:** falsified for Mansio superiority on
this bounded workload; assignment-aware project scheduling did not reduce
Gini/Jain/starvation or p95 waiting versus matched minimal/fair baselines,
and the unisolated global queue also showed no fairness penalty. **H2.3:**
observed trade-off favors minimal/fair baselines (same correctness/isolation,
equal or better fairness, lower CPU/wall overhead). One local seed
(`20261222`, `fair_sqlite`) had a high tail (starvation 63.3 ms, wait p95
114.0 ms, wall 406 ms), showing scheduler/IO noise remains; paired CIs with
n=5 are descriptive, not significance tests. No model/token/multi-host claim.

### Artifacts and provenance

- Local raw/summary: `results/fairness.json` sha256
  `95053811a6ef07d953773fbd07f54c6f64697caa1855bd0dea77253a59ad2769`;
  `results/summary.json` sha256
  `5ef8f5add0a68b7a8f814f2e00c346fa4cd95cfb018616598d52ffc05f4f9d99`.
- Buttercup replication raw/summary: `results/buttercup-fairness.json` sha256
  `b8eb19e48dd427d93f76bc5710c26a07986953f593a6aceaf8b36419c530ffe8`;
  `results/buttercup-summary.json` sha256
  `2ac19772d0d4746819eee8a84120eb6fcdbfed4ef86b141e5f60459119743221`.
- Monolith replication raw/summary: `results/monolith-fairness.json` sha256
  `54501820e599daef09f23c90ce8c53f5ececf7a52b522b911e2c68de69820aa8`;
  `results/monolith-summary.json` sha256
  `a11c497825a75f56a4e974683b6bdf1d641d8f0e1fa60f6039b1557517be2412`.
- `results/SHA256SUMS` sha256
  `cb3e352c3456cc123ce2a9cd9f378dceee4f62d731991f717fd822767c21deaf`
  (6/6 files OK).
- Hosts: `pding-x1` Linux 6.18.68-2-lts x86_64, Python 3.14.10, SQLite
  3.55.0, 22 CPUs, `/tmp` tmpfs; `buttercup` Linux 7.3.4+deb13-amd64 x86_64,
  Python 3.13.5, SQLite 3.46.1, 16 CPUs, tmpfs; `monolith` Linux
  7.2.15-arch1-1 x86_64, Python 3.14.10, SQLite 3.54.1, 12 CPUs, tmpfs.
  All runs used `taskset -c 0 nice -n 19`; raw JSON records host/kernel/fs,
  source commit/dirty flag, script SHA-256, protocol order, and per-trial
  configuration/timings/events. Remote runs used `git init` + `fetch
  --depth=1 origin research/v1-fairness-overlap` at the exact commit, then
  removed their temporary directory; only the JSON artifacts were copied back.
- Remote failures: none (buttercup rc=0, 8.3 s; monolith rc=0, 7.6 s; 20
  trials each). Local run rc=0, 7.5 s. No model/network beyond the remote git
  fetch; no secrets in artifacts; no Lambda10 load.

Exact remote command template (run on each host from a fresh temp directory;
substitute git URL/ref as shown in the log entry):

```bash
base=$(mktemp -d /tmp/mansio-rq2-fairness-XXXXXX)
git init -q "$base/repo"
git -C "$base/repo" remote add origin https://github.com/Oaklight/mansio.git
git -C "$base/repo" fetch -q --depth=1 origin research/v1-fairness-overlap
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
  statistical significance claim from small seed count.
- `minimal_global` intentionally ignores project isolation, so its fairness
  numbers are informative about scheduling policy, not a compliant deployment
  substitute.
- Protocol implementation effort is not identical; the fair SQLite baseline
  and Mansio scheduler both use public leases/fences, while minimal queues use
  compact schemas. All use the same scheduler and measured work; overhead
  differences are part of H2.3, not hidden.
- No faults/crash injection in this matrix; correctness is steady-state.
