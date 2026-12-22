# RQ2 matched-baseline fairness experiment — preregistration

Status: **FROZEN BEFORE RUN** (2026-12-22). Protocol, membership graph,
workloads, metrics, hypotheses, seeds, decision rules, and analysis code are
fixed in this commit. No paid model or network calls are used; the experiment
is deterministic local Python/SQLite WAL on Buttercup, replicated with the
same frozen commit/command on Monolith if available. Existing results are
read-only and unchanged.

## Audit motivation

The existing RQ2 evidence is mixed/negative for Mansio fairness advantage
(see `docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md`). The deterministic
`overlap_fairness` study used an **irregular** 8-agent/3-project membership
graph (project member counts 5/6/5; pair types 3/3/2), so per-project worker
capacity was not equal, and it reported agent completion Jain/Gini and agent
starvation without an explicit per-project service share/starvation metric.
Real-model overlap studies add provider stalls and unknown cost. This study
isolates the scheduler/queue mechanism with a regular bipartite graph, equal
per-project capacity and workload, explicit isolation violations, and
per-project service/latency/starvation/throughput metrics.

## Membership graph and equal capacity (fixed)

- 3 projects `p0,p1,p2`; 6 agents `a0..a5`.
- Base regular bipartite graph before seed shuffle: two agents per unordered
  project pair: `(p0,p1) x2`, `(p1,p2) x2`, `(p2,p0) x2`.
- For each seed `s`, the 6 edges are deterministically shuffled with
  `random.Random(s ^ 0xB41A4CED)`, and each agent's two-project order is
  reversed deterministically with probability 0.5. Result is recorded in raw
  JSON and checked to have: every agent degree 2; every project degree 4;
  every pair edge count 2 (`regular=true`).
- Equal capacity: 6 identical workers, single-flight per agent, same
  deterministic work function per task class; each project has 4 member
  agents, 16 tasks, and 160 ms of simulated work (4 chains x
  (uniform: 4x10 ms; stage_skew: 4+12+12+12 ms)). No worker has extra
  capacity or project privileges.

## Workloads (fixed)

Common DAG for both profiles: 3 projects x 4 independent linear chains x 4
stages = 48 tasks (16/project). Each stage `s` depends on stage `s-1` of the
same chain; roots have no deps. All tasks are pre-enqueued in a seed-shuffled
order (successors may precede predecessors; queues enforce dependencies). Task
expected output is a deterministic hash over `(task_id, seed, stage, a, b)`.
No model, network, or external oracle.

| Profile | stage 0/1/2/3 work ms | per-project total ms | Total task work |
| --- | --- | ---: | ---: |
| `uniform` | 10 / 10 / 10 / 10 | 160 | 480 ms |
| `stage_skew` | 4 / 12 / 12 / 12 | 160 | 480 ms |

Work is `time.sleep(work_ms/1000)` outside queue transactions plus a tiny
deterministic CPU loop; outputs are verified exactly.

## Protocols and matched controls (fixed)

All protocols use the same `mansio_v1.scheduler.BipartiteScheduler`, same
workload, same work function, lease 5000 ms, max_attempts 3, timeout 30 s,
drain_idle 200 ms, poll idle 20 ms, seed-shuffled protocol execution order:
- `minimal_project` — compliant single-table project-gated queue (matched minimal baseline).
- `fair_sqlite` — compliant independent shared-SQLite polling baseline with atomic claims/leases/fencing.
- `mansio` — real `MailboxQueue` over `src/mansio_v1/mailbox.py`.
- `minimal_global` — **non-compliant positive control**: ignores requested
  project and claims globally oldest ready task; expected to exhibit
  membership isolation violations.

## Seeds, hosts, unit of analysis

- Seeds (5): `20261221,20261222,20261223,20261224,20261225`.
- Hosts: `oaklight.buttercup` (primary) and `oaklight.monolith` (replication
  if available), same frozen commit and CLI (`taskset -c 0 nice -n 19`,
  container/tmp work root), raw JSON recorded per host.
- Analysis unit: paired `(host, profile, seed)` trial cell for protocol deltas;
  5 seeds x 2 profiles = 10 paired cells per host. No task-level
  pseudoreplication; bootstrap 95% intervals (5,000 resamples, deterministic
  seed `20261221`) are descriptive, not significance tests.

## Metrics (definitions fixed before run)

- **Isolation violations**: `cross_project_claims` (claimed task project not
  in agent membership) + `requested_project_mismatches` (claimed task project
  != project requested by scheduler) + definite `dependency_violations`
  (successor claim return before predecessor done start) + duplicate claim
  events + duplicate done events; total
  `isolation_violations_total = sum`. `dependency_order_overlaps` are
  reported separately and are not violations.
- **Correctness violations**: missing tasks + wrong results + unknown
  completions + duplicate completions + done errors + dead letters +
  redelivered tasks; total `correctness_violations_total`. Oracle requires
  48/48 exact once and all tasks ACKed.
- **Per-project service**: verified completions per project and share
  `service_completions / 48`; per-project claim waiting latency p50/p95/max
  (from dependency ready return timestamp to claim return); per-project
  starvation gap = maximum interval without a verified completion of that
  project, including from timed start to first completion (trailing idle
  after last completion not counted; caveat recorded).
- **Agent metrics**: per-agent verified completion counts, Jain/Gini over
  completion counts, zero-work agents, agent starvation gap max/mean.
- **Throughput and latency**: `tasks_per_s = verified_tasks / wall_seconds`;
  task wait latency p50/p95/max (all tasks); wall_ms and CPU_ms (secondary);
  per-project service latencies as above.

## Falsifiable hypotheses and decision rules

- **H1 (correctness/isolation).** Every trial of every compliant protocol
  (`minimal_project`, `fair_sqlite`, `mansio`) on both hosts verifies all 48
  tasks exactly once with zero isolation violations and zero correctness
  violations; every `minimal_global` control trial has at least one membership
  violation (cross-project claim or requested-project mismatch). **Falsified**
  by any compliant trial violation/missing/wrong/timeout or if any control
  trial has no membership violation.
- **H2 (balanced service/liveness).** In every compliant trial, each of the
  three projects receives exact equal 16/48 verified service completions,
  zero-work agents = 0, and max per-project starvation gap <= 10 x max stage
  work (`100 ms` uniform; `120 ms` stage_skew). **Falsified** by any
  compliant trial failing any of these three conditions.
- **H3 (matched-baseline performance).** Relative to `minimal_project`,
  `mansio` has median paired delta < 0 for max per-project starvation gap and
  wait p95, and median paired delta >= 0 for verified throughput
  (`mansio - minimal_project`) on **each host** (pooled over 10 paired
  `(profile, seed)` cells). **Falsified** if any of the three sign conditions
  fails on either host. Paired deltas vs `fair_sqlite` and bootstrap 95% CIs
  are reported descriptively.

No Mansio superiority, universal fairness law, or multi-host topology claim
is presumed; if any hypothesis is falsified, the negative result is retained.

## Artifact/provenance protocol

Raw JSON records schema version, generated timestamp, command argv,
`source_commit`/`source_dirty`, script and dependency SHA-256 map, host
hardware/kernel/Python/SQLite/CPU affinity/nice/filesystem, config, seeds,
profiles, per-seed membership graphs, all trial events/tasks/metrics. Raw
JSON and analysis summary are committed under
`research/rq2_matched_baseline/results/` with SHA-256 checksums; raw files
are also preserved mode 0600 in a mode-0700 local archive. Remote runs use a
clean checkout of the exact frozen commit and remove temporary directories
after copying artifacts. No secrets or paid model calls are involved.
