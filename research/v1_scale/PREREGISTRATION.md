# v1 scale characterization — Stage A preregistration (no-LLM storage/scheduler)

Status: **FROZEN BEFORE ANY REPORTED RUN** (2026-12-22). Frozen at the commit that
adds this file; the harness is committed afterwards. Debug/smoke runs made while
writing the harness are not reported. Any change after the first reported run is an
*amendment* appended at the end with date and reason; metric definitions and decision
rules below are never edited in place. Existing results under `research/*` and
`results/` are immutable and untouched. No model, network, or paid call is used in
Stage A.

## Why (and what this can not show)

Recent related work reports 128 agents (ScaleMAS) and 1,024 agents (Agensh) on real
LLM agents; see `docs/research/SCALE_PRIOR_WORK_SETUPS.md` for verified setups.
Stage A does **not** reproduce those and makes no claim about model quality. It
characterizes the *coordination substrate* (SQLite-WAL mailbox + scheduler claim path)
under 8–1024 **logical** agents with realistic task structure, and compares it with a
matched strong baseline. A logical agent here is a single-flight claim loop whose
"work" is a timed sleep; it is not an LLM and not a separate OS process (see below).

## System under test and baselines

- `mansio`: production `mansio_v1.scheduler.MailboxQueue` + `mansio_v1.mailbox.Mailbox`
  at the SHA recorded in each result file (frozen run: `3bd4c64`). Production code is
  read-only. The harness reimplements the 30-line worker loop of
  `BipartiteScheduler.worker` (rotate projects, claim, work, done, 20 ms idle sleep)
  because `BipartiteScheduler` refuses shards with fewer workers than projects; a unit
  test checks loop equivalence on a small workload.
- `indexed` (matched strong baseline, harness-owned): one SQLite WAL file,
  `synchronous=FULL`, per-agent connection, same jittered `BEGIN IMMEDIATE` retry, same
  lease/fence/max_attempts semantics, same dependency semantics (task claimable only
  when every `requires` id is acked, across projects), same result-as-artifact
  storage. Differences are exactly what a competent engineer would add: unmet-dependency
  counter decremented at ack, partial index on `(project, seq) WHERE status='pending' AND unmet=0`,
  partial index on claimed lease expiry, **read-only readiness peek before taking the
  write lock**, and O(1)-index lookups instead of loading all acked ids. The baseline is
  not handicapped; if it loses to `mansio` that is reported.
- Post-optimization comparison (`mansio@<perf SHA>`) is a separate, later run with the
  same harness, same seeds, same metrics, on an isolated worktree at a SHA agreed with
  the performance agent; it adds rows, never replaces the frozen-baseline rows.

## Logical agents vs OS processes vs host limits

Every result records three different numbers: `logical_agents` (N), `shard_processes`
(K OS processes hosting threads; one thread = one logical agent with its own SQLite
connection), and `max_claimed_simultaneous` (peak count of `claimed` rows in the DB,
sampled). K=8 for the main matrix. A validation block runs one OS process per
logical agent at N=32 and N=128 to test whether sharding distorts results. Host
limits are recorded (CPU cores pinned, RAM, fd/thread limits, load average and CPU
pressure before/after). Never describe an N=1024 cell as "1,024 processes".

## Workload (deterministic from seed)

- Agents N ∈ {8, 32, 128, 256, 1024}; projects P = max(3, N/4); every agent is a member
  of exactly 2 projects (`i mod P` and `(i + 1 + i//P) mod P`, distinct); membership
  graph and degree distribution are recorded. Overlapping projects share agents.
- Jobs: 3 jobs per agent (T = 12·N tasks). A job is a 4-stage chain in one project
  (stage k requires stage k-1) and its stage 3 additionally requires stage 2 of an
  earlier job of a *neighbouring* project (one sharing an agent): cross-project artifact
  exchange. Each task's output is `sha256(id|seed|stage|sorted dep outputs)[:16]`; the
  worker must read its dependencies' stored results (artifact fetch) to compute it,
  and the oracle recomputes every output offline. All stages are enqueued at job
  arrival, so dependency-blocked tasks sit pending (ready backlog ≠ pending backlog).
- Arrival: 30% of jobs preloaded at t=0 (initial backlog, untimed setup); the rest
  arrive over a 20 s window as Poisson (`uniform`) or 3 equal bursts (`bursty`),
  enqueued by a separate producer OS process. `skewed` assigns 50% of jobs to 10% of
  projects.
- Work per task: lognormal, mean 2.0 s, σ=0.5, clipped to 6.0 s (a time-compressed
  stand-in for tens-of-seconds agent turns; the conversion to real-agent counts is in
  "Scaling ceiling" below). Lease 8 s, max_attempts 3, idle poll 20 ms, busy_timeout
  10 s, DB on node-local btrfs under `/var/tmp` (never NFS).
- History: pre-existing `acked` rows `H ∈ {0, 20·N}` seeded by one bulk SQL
  transaction (documented fixture) before T0, identically for both systems.
- Run ends when all tasks are `acked`/`dead` or at the cap T_cap = 150 s after T0.

## Matrix (frozen)

| block | cells |
| --- | --- |
| main | N ∈ {8,32,128,256,1024} × system ∈ {mansio, indexed} × H ∈ {0, 20N} × arrival=uniform × 3 seeds {20261222, 20261223, 20261224}, K=8 shards |
| shape | N ∈ {128,256} × {bursty, skewed} × H=0 × both systems × 3 seeds |
| validation | N ∈ {32,128}, one OS process per agent, H=0, uniform, both systems, 3 seeds |
| faults | N=128, H=0, uniform, both systems, 3 seeds, two faults: `crash` (SIGKILL one shard at t=10 s, respawn the same shard after 5 s) and `pause` (SIGSTOP one shard at t=10 s for 12 s > lease, then SIGCONT, producing stale acks) |

Order of cells is seed-shuffled; both systems alternate to spread host drift.
Bounded execution: stop the whole campaign if MemAvailable < 6 GiB, if a cell exceeds
T_cap + 60 s wall, or if more than 3 cells fail for harness (non-system) reasons.
Failed cells are reported, never silently retried more than once.

## Metrics (frozen definitions)

Per cell: completed/verified counts; wall time to drain or cap; throughput =
verified tasks / (last ack − T0) and **peak 5 s window completion rate**; per-op latency
p50/p95/p99/max for `claim` (split `claim_hit`/`claim_empty`), `done`, `enqueue`, and
`dep_fetch`; **ready wait** = claim_return − t_ready where t_ready = max(arrival, latest
dependency ack_return), p50/p95/p99/max overall and per project; **ready backlog**
(pending with all dependencies acked), sampled every 1 s, reported as max and
time-weighted mean; claimed/pending/blocked counts; CPU seconds (user+sys) and peak RSS
(VmHWM) per shard/producer/parent from `/proc`; `/proc/<pid>/io` write_bytes and syscw; DB
lock wait = total and count of time spent inside `BEGIN IMMEDIATE` acquisition (harness
wrapper around the private `Mailbox._begin_immediate`, same wrapper in baseline), count of
`database is locked` errors escaping to the caller; DB, WAL sizes at end;
loadavg/PSI before and after.

Correctness (hard checks): every task exactly one final `acked` (or reported `dead`),
`result` equals offline oracle, zero definite dependency-order violations (claim_return
< dependency ack_start), zero lost/duplicated task ids, zero acks accepted with a stale
fence, enqueue idempotent. Fairness: per-project ready-wait p95 and max/median ratio
across projects; Jain index over per-project completed/offered at cap or drain; per-agent
completion Jain/Gini (reported only when ready backlog was non-empty ≥ 50% of the run).

## Hypotheses and decision rules (frozen)

- **S1 correctness.** All hard checks pass in every cell that reaches drain, both
  systems. Falsified by any violation (the cell, seed and key output are reported).
- **S2 sustained capacity.** A cell *sustains* if it drains before T_cap with 100%
  verified and ready-wait p95 ≤ 4.0 s (2× mean task duration). The sustained
  ceiling of a (system, H) is the largest N whose three seeds all sustain. Reported as
  measured; no expected value is asserted beyond: `mansio` cost per claim grows with
  acked history and pending backlog (it reads all acked rows and the project's pending
  rows each claim), so its ceiling at H=20N is predicted ≤ its ceiling at H=0.
  Falsified if the H=20N ceiling is larger.
- **S3 matched baseline.** For each (N, H) the median over seeds of `indexed` vs
  `mansio` on: peak-5 s completion rate, claim_hit p99, ready-wait p95, CPU seconds
  per verified task. `mansio` is "worse" on a metric if its median is worse in all
  three paired seeds; "better" if better in all three; otherwise "no consistent
  difference". Verdict for the headline: *Mansio's current claim path is not
  competitive* only if it is worse on ≥ 3 of 4 metrics at ≥ 3 of the 5 N values at H=0.
  Otherwise not claimed. Verdict reported either way.
- **S4 fault recovery.** In `crash` and `pause` cells all tasks end verified, no
  task lost, recovery (first reclaim of each orphaned task after lease expiry) within
  lease + 5 s p95, stale acks (pause) rejected, never accepted.
- **S5 sharding validity.** One-process-per-agent cells' throughput and ready-wait p95
  are within ±25% of the matching K=8 cells (seed-matched medians); if not, K=8 results
  are flagged as harness-limited at that N.

## Scaling ceiling in real-agent units

From the measured peak 5 s completion rate R (tasks/s) at H=0, the
substrate-supported number of real agents whose turns take d seconds is ≈ R·d; reported
for d ∈ {10, 30, 60} s as an **extrapolation labelled as such**, valid only if the
agent turns generate the same claim/ack pattern (one claim, one ack per task, 20 ms idle
poll while waiting). This is not evidence about LLM throughput or API limits.

## Primary vs secondary

Primary: S1–S5 as above. Everything else (CPU/RSS/IO tables, per-project breakdown,
idle-poll storm analysis) is descriptive. Changing a definition after seeing results
is prohibited; if a definition turns out unsound it is recorded as an amendment and
both versions are reported.

## Amendments

All amendments below were made on 2026-12-22 **before any reported run**; they follow
non-reported smoke runs (bounded, discarded) of the harness. Metric definitions and S1–S5
decision rules are unchanged.

- **A1 (new block `poll250`).** Smoke observation (not reported): at N=1024 with the
  production 20 ms idle poll, the pinned host cores saturate and almost nothing completes
  for either system, so that cell measures the host, not the substrate. Added block
  `poll250`: idle poll 250 ms, N ∈ {128, 256, 1024} × H ∈ {0, 20N} × systems {mansio,
  indexed, indexed_pl} × 2 seeds {20261222, 20261223}. It is a *sensitivity* block;
  S2/S3 are evaluated separately for `main` (20 ms, production parity) and `poll250`.
- **A2 (early stop).** From t0+60 s, a non-fault cell ends with `end_reason =
  infeasible_early` when the remaining tasks exceed 1.5 × (best 5 s completion rate seen so
  far) × (time left to the 150 s cap). Such a cell is classified *not sustained* exactly as a
  cap-reached cell; its peak-5 s rate is a lower bound only if the rate would have risen later.
- **A3 (host-CPU diagnostic).** The sampler records the shard processes' CPU (cores used,
  1 s ticks). A cell is flagged `host_cpu_limited` when the median shard CPU ≥ 0.85 ×
  min(K, pinned cores). Ceilings in flagged cells are reported as "not sustained, host-CPU
  limited", never as a substrate ceiling.
- **A4 (extra baseline `indexed_pl`).** Same as `indexed` plus a per-process mutex around the
  write transaction, so waiting threads sleep instead of spinning in the 0.5–2 ms jittered
  `BEGIN IMMEDIATE` retry. Used only in `poll250`; it tests whether write-lock spinning,
  not the claim algorithm, limits many logical agents per process.
- **A5 (execution host, 2026-12-22, owner instruction).** All reported Stage A runs execute on
  `lambda10` (node-local ext4 under `/var/tmp`, Python 3.12, SQLite 3.54.1, 12 pinned cores,
  nice 10), not on the coordinating workstation. A partial local campaign was killed after 5
  cells; those raw files are kept as `LOCAL smoke/partial` and are never aggregated with
  lambda10 results. Design, matrix, metrics and rules are unchanged.

## Amendment A6 — post-optimization matched Stage A (written before any post-opt cell ran)

Trigger: PR #645 merged (`main` = `dd94138`). Optimized source = the `src/mansio_v1` tree
`9441b16…` (last changed in `3570e65`, identical at `899f71e` and `dd94138`). Baseline source = tree
`f6d2e9b…` (`3bd4c64`; used by all original data). Original results (A1–A5, `results/summary.*`,
`results/verdicts.json`) are immutable and are not edited.

Design. Host lambda10 only, same pinning/nice, same harness code except the two changes below.
New blocks: `po_main` (N∈{128,256,1024}, H∈{0,20N}, 3 seeds, poll 20 ms; systems `mansio`,
`indexed_pl`), `po_poll250` (same, 2 seeds, poll 250 ms), `po_faults` (N=128, crash and pause, 3 seeds;
systems `mansio`, `indexed`, `indexed_pl`). `mansio` runs on the optimized tree. A control with the
baseline source tree (same harness commit, only `src` replaced) re-runs `mansio` at N∈{128,256},
H∈{0,20N}, 3 seeds, poll 20 ms, and `po_faults` for `mansio`, so that optimized-vs-original deltas
are paired in time on the same host state. N=1024 control is not re-run (the original cells already
ended `infeasible_early` with 0 verified tasks).
Harness changes: (i) each shard appends a claim line to `*.claims.jsonl` at claim return, so
claims of a SIGKILLed shard are durable; reclaim delay is computed from that log (original crash cells
had `reclaims`=0 because the claim record was created only after the work sleep); (ii) new blocks.
`indexed_pl` is now also run at poll 20 ms (it was run only at 250 ms in the original data).

Metrics are those of Stage A (peak-5 s rate, claim-hit p99, ready-wait p95/p99, CPU ms/task, lock wait,
backlog, fairness, RSS, host load/PSI, `host_cpu_limited`, correctness counters), plus the shard CPU
cores. Hypotheses:
- **O1 correctness**: same as S1 on every drained cell.
- **O2 history independence**: optimized `mansio` sustained ceiling at H=20N ≥ its ceiling at H=0
  (falsified if smaller), per poll setting.
- **O3 matched baseline**: S3 rule against `indexed_pl` at H=0, poll 20 ms, paired seeds; the headline
  "not competitive" needs ≥3 of 4 metrics worse at ≥2 of the 3 N values (the N set is 3, not 5;
  the original S3 rule is not changed). Verdicts for H=20N and poll 250 ms are reported the same way.
- **O4 optimized vs original**: per (N,H) paired-seed deltas against the control, reported as
  better/worse/no consistent difference on the same four metrics. No threshold verdict.
- **O5 fault recovery**: as S4, with crash cells now measured: every seed's reclaim-delay p95 ≤ 5 s
  after lease expiry; all tasks verified; no stale ack accepted.
- Cells with `host_cpu_limited` set, or `infeasible_early`, are reported as host-limited, never as a
  scheduler ceiling. Sustained = drained, 100% verified, ready-wait p95 ≤ 4.0 s, all seeds.
Known context from the perf report (not a result here): write-lock queueing at ≥16 agents is open.
