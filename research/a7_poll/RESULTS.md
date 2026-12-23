# A7 poll: shared polling hub - results

Head under test: `b07eb88a` (hub v2); `src/mansio_v1` tree `3bbcd4b1eb53142a3f1419912d5a62a2159cf4af` (unchanged by the later merge of main; later
commits touch only `research/`). Host lambda10, `taskset -c 0-11 nice -n 10`, via `slot.sh`, node-local ext4, Python 3.12, `synchronous=FULL`, WAL.
Harness: unmodified `research/v1_scale` runner via `research/a7_poll/run.py`. 3 seeds (20261222-24), medians; `lock max s` is the max over cells;
`lock calls/>5ms` are BEGIN IMMEDIATE attempts / slow attempts summed over shards. Raw cells: `results-v2/` (head `b07eb88a`, provenance in
`results-v2/PROVENANCE.json`), `results/` (hub v1 `c0cbc21f`, kept as history; `results/INVALID-wlock3/` is invalid and must not be cited).
Preregistration: `research/a7_perf/PREREGISTRATION.md` (X1-X4). Scope: this workload family, this host, 3 seeds; no general claim.

## Head `b07eb88a` (v2), same-window interleaved arms for N=128/256
`mansio` = thread-per-agent (main); `mansio_hub` = this PR; `indexed_pl` = scale's matched baseline with a per-process write mutex.
| N | H | system | drained | peak-5s tps | claim-hit p50 / p99 ms | ready-wait p95 s | CPU ms/task | lock calls | lock max s | lock >5ms | threads/shard |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 128 | 0 | mansio | 3/3 | 67.8 | 1.2 / 131 | 1.68 | 12.8 | 4451 | 0.15 | 316 | 18 |
| 128 | 0 | mansio_hub | 3/3 | 65.2 | 2.5 / 93 | 2.36 | 29.0 | 4386 | 0.10 | 206 | 10 |
| 128 | 0 | indexed_pl | 3/3 | 68.0 | 0.6 / 73 | 1.66 | 6.8 | 4206 | 0.11 | 135 | 18 |
| 256 | 0 | mansio | 3/3 | 130.2 | 1.3 / 688 | 2.18 | 11.6 | 8893 | 0.93 | 739 | 34 |
| 256 | 0 | mansio_hub | 3/3 | 126.8 | 3.4 / 152 | 2.61 | 24.3 | 8711 | 0.15 | 541 | 10 |
| 256 | 0 | indexed_pl | 3/3 | 131.0 | 0.6 / 176 | 1.80 | 6.1 | 8391 | 0.23 | 295 | 34 |
| 256 | 20N | mansio | 3/3 | 129.8 | 1.3 / 539 | 2.04 | 10.9 | 8899 | 0.69 | 747 | 34 |
| 256 | 20N | mansio_hub | 3/3 | 126.8 | 3.5 / 144 | 2.53 | 26.3 | 8721 | 0.13 | 542 | 10 |
| 256 | 20N | indexed_pl | 3/3 | 130.8 | 0.6 / 184 | 1.83 | 6.5 | 8409 | 0.27 | 310 | 34 |

Hub only at H=0 on head `b07eb88a` (v2 hub at 512/1024 vs v1 `mansio`/`indexed_pl` of the same campaign, not interleaved):
| N | system | drained | peak-5s tps | claim-hit p50 / p99 ms | ready-wait p95 s | CPU ms/task | lock calls | lock max s | threads/shard | source |
|---|---|---|---|---|---|---|---|---|---|---|
| 512 | mansio_hub | 3/3 | 257.6 | 5.0 / 213 | 2.48 | 19.8 | 17381 | 0.15 | 10 | v2 |
| 512 | mansio | **0/3** (2% verified) | 6.2 | 5608 / 19939 | 54.9 | 5669 | 3605 | 10.0 | 66 | v1 campaign |
| 512 | indexed_pl | 3/3 | 264.2 | 0.5 / 402 | 1.90 | 5.2 | 16766 | 0.51 | 66 | v1 campaign |
| 1024 | mansio_hub | 3/3 | 488.6 | 18.6 / 383 | 0.80 | 44.9 | 44938 | 0.40 | 10 | v2 |
| 1024 | mansio | **0/3** (0% verified) | 0.2 | 6492 / 16404 | 56.4 | 666059 | 5427 | 10.0 | 130 | v1 campaign |
| 1024 | indexed_pl | 3/3 | 513.4 | 0.9 / 723 | 1.91 | 10.3 | 33745 | 3.01 | 130 | v1 campaign |

Hub v1 (`c0cbc21f`, all cells interleaved, `results/summary.md`) also sustained N=512 H=20N (255 tps, wait p95 2.7 s) and N=1024 H=20N (457 tps, 0.46 s) where `mansio` did 0/3;
`indexed_pl` N=1024 H=20N had wait p95 5.4 s (not "sustains"). These H=20N rows are v1 and were not re-run on v2.
Ablation (v1, H=0, `results/ablate/`): `mansio_hub_db128` (same poller, 128 DB threads/shard) collapsed at N=512 (0/3 drained) and N=1024 (0/2), while 8 DB threads/shard
sustained both: the bounded connection count, not only the single poller, is what matters. `mansio_hub_thr` (work on threads) also sustained (N=1024: 502 tps).

## Preregistered gates (against `mansio`/main)
- **X1 correctness: crash 3/3 pass; pause 3/3 pass on the fixed harness (v3: drained, 100% verified, 0 violations, 15-16 stale ACKs rejected per cell).** The first pause run (v2) had one seed with a harness bug: All drained cells: 0 dependency violations, 0 double-accepted ACK, 0 missing rows.
  Pause seed 20261223 showed 4 wrong results. Cause (inference from the code path, confirmed by the fix not yet re-measured): `research/a7_poll/shard.py` keyed its per-claim record by task id;
  after SIGCONT a reclaimed task ran twice in one shard, the stale coroutine popped the new record, the new coroutine hit `KeyError`, and the hub ACKed the agent exception as `error:<exc>`
  (same contract as `BipartiteScheduler`). Fixed (key = task id + fence) in the harness; hub and mailbox code are not involved. The v3 rerun (head `8ae57a1e`, src unchanged) is the pause evidence; the v2 pause cells stay in `results-v2/faults` as history.
- **X2 scale: met** (3 seeds): hub sustains N=512 and N=1024 where main sustains neither, at H=0 (v2) and H=20N (v3: matched with `indexed_pl`; main 0/3 at both H in the coordinator's interleaved `ab-wlock4` data, not re-run here).
- **X3 no regression at N=128/256, H=0: FAILED on CPU.** peak-5s 0.96x / 0.97x (>= 0.95 ok); claim-hit p99 0.71x / 0.22x (ok); **CPU ms/task 2.27x / 2.09x (limit 1.10x)**.
  Ready-wait p95 is also worse (+40% at N=128, +20% at N=256; not an X3 criterion).
- **X4 durability contract:** diff touches no PRAGMA, no write admission, no claim/ack SQL; only `hub.py`, two read-only `Mailbox` methods, tests. Independent diff review pending.
- Decision rule says merge only if X2 and X3; X3 fails on CPU, so as measured this is a **partial result**: a way to sustain N>=512 that costs about 2x CPU per task at N<=256.

## What did and did not work (kept)
- Single poller + bounded DB threads removes the thread-per-agent write-lock herd: BEGIN IMMEDIATE max wait 0.10-0.40 s vs 0.9-10 s, 10 threads/shard vs 18-130.
- Scoped index-seek scans (v1 -> v2) cut hub CPU only modestly (N=256: 27.9 -> 24.3 ms/task; N=128: 33.3 -> 29.0), so the global table scan was not the main CPU cost. A local microbenchmark
  suggested 3.7 ms -> 0.4 ms per tick (diagnostic, not evidence). The remaining hub CPU (asyncio loop + thread hand-off per claim/ack, claim attempts) is **not identified** (`未确认`); no profile was taken.
- Hub claim p50 is higher (2.5-18.6 ms vs 0.6-1.3) because every claim pays an executor hop; p99 is lower.
- `indexed_pl` (per-process write mutex) matches the hub's N=512/1024 throughput at 2-8x lower CPU/task (N=512: 5.2 vs 19.8 ms). The hub's distinct property is bounded threads/connections, not CPU.
  It should be judged together with the wlock branch, not instead of it.

## v3 (head `8ae57a1e`, src tree identical): H=20N, hub vs `indexed_pl` interleaved, and pause faults
| N | H | system | drained | peak-5s tps | claim-hit p50 / p99 ms | CPU ms/task | lock calls | lock max s | threads/shard |
|---|---|---|---|---|---|---|---|---|---|
| 512 | 20N | mansio_hub | 3/3 | 256.4 | 5.8 / 247 | 21.1 | 17479 | 0.90 | 10 |
| 512 | 20N | indexed_pl | 3/3 | 261.8 | 0.5 / 383 | 5.0 | 16764 | 0.54 | 66 |
| 1024 | 20N | mansio_hub | 3/3 | 453.2 | 21.5 / 402 | 33.8 | 33225 | 0.42 | 10 |
| 1024 | 20N | indexed_pl | 3/3 | 515.0 | 0.6 / 688 | 10.0 | 33650 | 1.08 | 128 |
Pause (N=128, hub, 3 seeds): 3/3 drained, 100% verified, 0 violations, 65.4 tps, CPU 29.7 ms/task, 15-16 stale ACKs rejected per cell.

### Hub N=1024 H=20N: low agent-Jain and wait p95 0.38 s are a recording artifact, not unfair service
Per-agent Jain was 0.48 / 0.60 / 0.96 for the three hub seeds (others 0.94-0.98), with 512 / 384 / 0 agents "with zero completions" (multiples of the 128 agents of one shard).
The same cells show the cause: the durable claim log has all 12288 claims in every seed and the database has 12288/12288 acked and verified, but the shards' final
records contain only 6125 / 7685 / 12288 claims (`claims_without_ack_record` 6163 / 4603 / 0, `never_claimed` the same). Per-agent completions, ready-wait and
claim-hit statistics are computed from those shard records, so for these two seeds they cover only a subset of tasks and the Jain and wait p95 (0.38 s) values are **not
reliable**; tps (from database ack times), CPU/task, lock statistics and correctness do not depend on those records. Why the records are missing is **未确认**
(shard output is not retained; candidate: final per-shard dump under 8.9 of 12 cores at N=1024). Evidence it is not hub-specific: `indexed_pl` N=1024 H=20N lost 1524 of 12288 records in two v1 seeds,
and hub N=128 crash cells lose 15-20 by design (killed shard). Hub N=1024 H=20N under hub v1 (`results/`, all records present) had Jain 0.96, wait p95 0.43-0.50 s.
No service-fairness conclusion is drawn from the low Jain; per-project fairness (`jain_proj_completed_over_offered` = 1.0) is unaffected. The cells are kept.
