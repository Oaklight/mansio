# Supplementary experiment — unbalanced / bursty loads (preregistration)

Status: **FROZEN BEFORE RUN** (commit recorded before supplement batch).
Scope: small-scale deterministic supplement within the same bounded framework,
same membership graph, equal per-project worker capacity (4 member agents per
project), matched baselines and timing, dual-host replication. No paid model
or network calls.

## Motivation

In the main balanced experiment every verified trial has fixed per-project
service completions 16/48 (share 0.3333), so `service_completions`/`service_share`
is trivially equal when all tasks verify and cannot independently prove
fairness. Fairness must be shown via timing-based per-project service metrics
(wait p95, starvation gaps, throughput, CPU) and isolation-violation taxonomy.
This supplement tests whether the same matched-baseline, capacity-balanced
scheduler generalizes when offered load is uneven and when task arrivals are
time-bursty.

## Membership graph and capacity (frozen, same as main)

- Regular bipartite graph seed-shuffled from base edges
  `(p0,p1)x2, (p1,p2)x2, (p2,p0)x2`: every agent degree 2, every project degree
  4, each pair count 2. Frozen `membership_matrix`/`membership_graph_summary`
  verified regular in tests.
- Equal capacity: 6 identical single-flight workers, same deterministic work
  function per task class, each project `max_attempts` and lease identical.

## Supplement workloads (frozen)

| Profile | Chains per project | Tasks total (per-project) | Stage work ms | Arrival | Per-project total work |
| --- | --- | --- | --- | --- | --- |
| `supplement_unbalanced` | p0 6, p1 3, p2 3 | 48 (24/12/12) | 10/10/10/10 | eager (all roots before start) | p0 240 ms, p1/2 120 ms |
| `supplement_bursty` | p0 4, p1 4, p2 4 | 48 (16/16/16) | 10/10/10/10 | staggered waves 0/800/1600 ms (±20 ms jitter per root) | p0/1/2 160 ms |

Roots (stage 0) with offset >0 are added during the timed region by a
deterministic producer thread that waits for the scheduler's timed-start
barrier (`recorder._all_ready`), then sleeps to scheduled offsets and adds via
the recorded queue. All successor stages are dependency-blocked; enqueue
order of non-root tasks is immediate (before start) and does not affect
burst semantics. Enqueue timing is outside transactions and recorded as
`added_rel_ms` where applicable. Jitter and wave assignment are deterministic
from `seed ^ 0xB0B15E45`.

## Protocols, seeds, hosts (frozen)

- Protocols: `minimal_project`, `fair_sqlite`, `mansio` (compliant),
  `minimal_global` (non-compliant control).
- Seeds: `20261221,20261222,20261223,20261224,20261225` (same 5 seeds as main).
- Hosts: Buttercup then Monolith, same frozen commit/command, `taskset -c 0
  nice -n 19`, identical `--lease-ms 5000`, `--max-attempts 3`, `--timeout-s
  30`, `--drain-idle-s 0.2`, `--work-root` temp, `PYTHONPATH=src:.`.

## Metrics (same definitions as main, fixed)

Isolation violations: `cross_project_claims` + `requested_project_mismatches` +
`dependency_violations` + duplicate claim/done events;
correctness: missing/wrong/unknown/duplicate completions + done errors + dead
letters/redelivered; per-project service: verified completions and share
(`service_completions/48`, expected share derived from offered per-project task
share), per-project wait p50/p95/max, per-project starvation gap max/mean
(pre-completion gap only); agent Jain/Gini, zero-work agents, global
wait/per-agent starvation/throughput/CPU/wall, and queue snapshots.

## Falsifiable hypotheses and decision rules (supplement)

- **H1s** (correctness/isolation) identical to H1 but evaluated on the 20
  supplement trials/host (5 seeds × 2 profiles × 4 protocols = 40/host):
  every compliant trial 48/48 exact once, zero isolation/correctness
  violations, `minimal_global` has ≥1 membership violation per trial.
  Falsified by any counted violation.
- **H2s** (balanced service / per-project share): In every compliant
  supplement trial, verified service completions per project equal the
  offered per-profile per-project task share (supplement_unbalanced
  24/12/12 = 0.5/0.25/0.25; supplement_bursty 16/16/16 = 0.3333),
  `zero_work_agents=0`, and max per-project starvation gap ≤ 10 × max stage
  work (100 ms, same for both supplement profiles). Falsified by any
  project missing completions, share deviation, zero-work agent, or gap above
  threshold.
- **H3s** (matched-baseline performance) identical to H3 but evaluated on
  supplement paired cells (`mansio - minimal_project` median paired deltas
  pooled over 10 supplement cells/host): Mansio lower max per-project
  starvation gap and wait p95 without lower throughput on each host.
  Falsified if any delta fails on either host. Paired CIs descriptive only.

No model calls, USD cost, or multi-host topology claim is made.

## Provenance / preservation

Raw supplement JSON and `summary_supplement.json` are committed under
`results_supplement/` with SHA-256 checksums, preregistration supplement
commit recorded in `summary_supplement.json:preregistration_commit`,
`source_commit`/`source_dirty` from runner, host hardware/python/sqlite/
affinity/nice/filesystem, seeds, membership graphs, script/dependency hashes,
and per-trial events/tasks. Local raw archives remain 0700/0600; remote temp
checkouts are removed after copying. Fixed-share terminal totals remain
trivial; fairness is assessed only via timing/starvation/throughput.

## Post-run analysis corrections (documented; raw unchanged)

These are **additive, separately labeled derived metrics** computed from the
immutable raw task rows. The preregistered H1s/H2s/H3s decision rules above and
their verdicts are preserved; no new experiment is run.

- **Root arrival wait correction.** The raw runner records every root's
  ready time as timed start, so bursty root `wait_ms` is mostly time-to-arrival.
  Derived `arrival_offset_ms`, `ready_rel_ms`, and `adjusted_wait_ms` use
  `ready_rel_ms = max(arrival_offset, dependency done_rel_ms)`. Bursty
  arrival-aware wait p95 is ~9.9–11.0 ms (protocol medians), not the raw
  ~1.6 s; `ready_work_gap_max_ms` exposes the actual no-ready-work gaps
  (≈771.8–786.7 ms medians).
- **Throughput timing.** Raw `tasks_per_s` divides verified tasks by
  `wall_ms`, which includes the 2 s drain tail for bursty. Derived
  `completion_window_ms` is the last verified completion and
  `active_tasks_per_s` excludes the trailing idle tail. Raw throughput is
  retained (≈12.96/s bursty); derived active throughput is ≈28.8/s.
- **Conditional starvation.** Because the original per-project completion-gap
  proxy counts long inter-wave no-ready-work gaps, a separate
  `conditional_starvation_max_ms` is derived: per project, take the union of
  [ready, verified completion) intervals for verified tasks; within each
  connected component, candidate gaps are first completion minus component
  start and consecutive completion differences; take the maximum per project
  and then the maximum across projects (Agentabi's exact definition). This is
  reported separately from `backlog_episode_max_ms` (component duration). The
  original H2s verdict stays **falsified** (15/15 bursty trials/host breach the
  preregistered 100 ms proxy); the derived H2 ready-work-conditional verdict is
  **supported** on both hosts.
- **Metadata audit.** Raw `config.equal_capacity.tasks_per_project` is 48 per
  supplement profile, which is incorrect for `supplement_unbalanced`:
  analysis derives actual offered counts {p0:24,p1:12,p2:12} and work
  {240,120,120} ms from raw task rows. Raw is unchanged.

H3s original verdict remains **falsified** using the raw wall-clock
`tasks_per_s`; the readiness-conditional sensitivity is also **falsified**
(median Mansio − minimal_project conditional starvation +1.49 ms BC / +4.98 ms
MO, arrival-aware wait p95 +3.04 / +3.47 ms, active throughput −3.16 / −0.21
tasks/s); no superiority claim is made.
