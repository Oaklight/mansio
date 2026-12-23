# A7 baseline profile (main `5e2401f3`, lambda10, mansio, H=0, seed 20261222, poll 20 ms)

Raw: `results/profile-main/cell-n{256,512,1024}/*.json` (harness cell records, `taskset -c 0-11 nice -n 10`,
node-local ext4, run through `slot.sh`, 2026-12-23 09:21-09:25Z). One seed, one cell per N: diagnostic, not a verdict.
The stack sampler did not load in this pass (`sys.argv` is unset when `-m` imports `sitecustomize`); fixed in a later
commit and re-run.

| N | end | verified | tps | peak-5s | claim-hit p50/p99 ms | ready-wait p95 | `BEGIN IMMEDIATE` calls / total wait | slow (>5 ms) | shard CPU | polls total |
|---|---|---|---|---|---|---|---|---|---|---|
| 256 | drained | 3072/3072 | 100.1 | 129.6 | 1.3 / 513 | 2.1 s | 8,921 / 111 s | 775 | p50 0.47 cores, max 4.4 | 164,874 |
| 512 | infeasible_early | 111/6144 | 1.9 | 6.6 | 5888 / 18990 | 54.7 s | 3,580 / 27,555 s | 3,573 | 11.1 of 12 cores | 588 |
| 1024 | infeasible_early | 1/12288 | 0.0 | 0.2 | 7157 / 18086 | 57.2 s | 5,422 / 52,435 s | 5,418 | 11.1 of 12 cores | 78 |

N=512/1024 also show 1,872 / 5,017 `claim:OperationalError` (busy timeout 10 s) and `host_cpu_limited`.

## Reading (inference from these numbers, to be confirmed by the sampler pass)
1. Collapse is a **write-admission retry storm**, not fsync: the shards burn 11 of 12 cores while completing a few dozen
   operations. Each of the 66-130 threads per shard retries `BEGIN IMMEDIATE` every 0.5-2 ms; the retries compete for the GIL
   with the one thread that holds the SQLite write lock, stretching its hold time, which causes more retries.
2. Almost every `BEGIN IMMEDIATE` waits to the 10 s `busy_timeout`; the handful that succeed starve the rest
   (Jain over agent completions 0.18 at N=512, 0.001 at N=1024).
3. At N=256 the same loop works (111 s total wait, 0.5 s max) but costs 12.6 CPU ms/task, about twice `indexed_pl`.
4. A6: `indexed_pl` (per-process write mutex) sustains N=1024 at 513 tasks/s on the same host, so the in-process
   convoy is the first thing to remove.
5. Candidate selection is a second multiplier: with the ready backlog never empty, every agent peeks the same oldest ready
   rows and runs one write transaction per candidate (`claim_specific`, up to 8 per poll), so most write transactions are
   lost races that still run two recovery UPDATEs.

## Implication for branch scope
- wlock (coordinator): in-process admission mutex per database path plus cross-process flock with bounded backoff.
- batch: one write transaction that claims the first still-pending of several candidate ids (removes lost-race write
  transactions); skip the recovery UPDATEs when no lease has expired.
- poll: back-off/jitter for agents that just lost a race; avoid re-peeking identical heads.
- wal: not implicated by this profile (no fsync/checkpoint signal at N=512); verify with the sampler before spending effort.

## Sampler pass (profile-main2: main `5e2401f3`, lambda10, 2026-12-23 09:52-09:55Z, seed 20261222, H=0)
Raw: `results/profile-main2/` (9 shard-process sample files per N, plus cell records). Wall-clock stack samples every 10 ms of every
thread, agent work and between-poll sleeps excluded ("non-work" = thread inside Mansio/queue code).

| N | cell | non-work samples in write admission (`_begin_immediate`) | of which `BEGIN IMMEDIATE` attempt (:480) / retry sleep (:489) | `COMMIT` (`_tx:497`) | read-only polling (`has_expired_claims`, `acked_ids`, `peek_pending`) |
|---|---|---|---|---|---|
| 256 | drained, 95.6 tps | 84.2% | 12.3% / 72.0% | 2.1% | 9.4% |
| 512 | infeasible_early, 2.8 tps | 99.4% | 44.2% / 55.2% | 0.0% | 0.3% |

Confirms the reading above: threads spend essentially all non-idle time retrying the write lock; fsync/commit and
checkpointing do not appear. The retry loop (0.5-2 ms jittered sleeps, many threads per shard process) is the scale limiter
for main at N >= 512. Wall-clock samples show where threads wait, not CPU; the 11 of 12 busy cores in the cell record
supply the CPU side. Single seed per N: diagnostic only.
