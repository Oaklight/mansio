# A7 batch: opt (claim_first_of) vs main, lambda10

Status: base/opt matched cells `已完成` (36 + 36 cells, 6 fault cells, all rc=0). gc variants and the N=128 X3 pair are `进行中` (queued, see the end).

## Provenance
- Host lambda10, `taskset -c 0-11 nice -n 10`, node-local ext4, through `/var/tmp/pding/a7/slot.sh` (tags `a7batch2-*`), Python 3.12.16, SQLite 3.54.1, `synchronous=FULL`, WAL.
- Baseline tree `perf-a7-batch-base-e58a3b1b` = `git archive e58a3b1b` (main; `src/` identical to the `5e2401f3` profiled by the coordinator) + the `research/a7_batch` overlay.
- Candidate tree: **commit `39254803`**, `src/` content hash `1d9398361dd544b9` (coordinator-verified identical to `git archive 39254803`). The directory is named `perf-a7-batch-opt-35d2b62b` for historical reasons (it was created from `35d2b62b` and refreshed in place to `39254803` before any run started; `TREE_HEAD` in the directory says `39254803`). Do not read it as `35d2b62b`.
- The harness cell records have empty `git_head`/`src_tree` fields because the trees have no `.git`; provenance above is the authority.
- Independent exact-head review of `39254803`: **REVIEW: PASS** (recorded by the coordinator in `research/a7_perf/REVIEWS.md`; S1 bounded to <=1 page when a ready row heads the queue, S2 fixed, 3 tests mutation-checked, contract untouched).
- Invalid earlier attempts are preserved on lambda10 under `raw/perf-a7-batch-20261223/invalid-argparse-only/`: three queue entries died at once with rc=2 because argparse read `--only -n512-` as an option. They produced no cell data. Re-queued with `--only=VALUE`.
- Matched A/B: same harness, same host window (interleaved by chunk, not by cell: base then opt per N), 3 seeds (20261222-4), medians. Raw: `results/raw_base_opt_faults.tgz` (sha256 `70597f4dacafae9eca076670aeee5942e29f4081e1c607cdb692df751628cc41`); table by `python -I research/a7_batch/analyze.py RAW base opt`.

## Results (medians of 3 seeds)
| N | H | variant | end (3 seeds) | verified | tps | peak-5s | claim-hit p50/p99 ms | ready-wait p95 ms | CPU ms/task | lock calls | lock max s | >5 ms | errors | host-cpu-limited | load1 | violations |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 256 | 0 | base | drain,drain,drain | [3072, 3072, 3072]/3072 | 93.0 | 131.0 | 1/878 | 2089 | 12 | 8891 | 0.93 | 716 | 0 | 0/3 | 4 | 0 |
| 256 | 0 | opt | drain,drain,drain | [3072, 3072, 3072]/3072 | 93.6 | 131.6 | 1/655 | 2111 | 12 | 8728 | 0.72 | 620 | 0 | 0/3 | 4 | 0 |
| 256 | 20 | base | drain,drain,drain | [3072, 3072, 3072]/3072 | 94.1 | 131.0 | 1/922 | 2249 | 12 | 8906 | 0.95 | 743 | 0 | 0/3 | 3 | 0 |
| 256 | 20 | opt | drain,drain,drain | [3072, 3072, 3072]/3072 | 92.6 | 131.6 | 1/566 | 2110 | 11 | 8722 | 0.65 | 627 | 0 | 0/3 | 4 | 0 |
| 512 | 0 | base | infea,infea,infea | [84, 102, 95]/6144 | 1.6 | 5.6 | 5608/19939 | 55343 | 7012 | 3523 | 10.02 | 3514 | 2185 | 3/3 | 52 | 0 |
| 512 | 0 | opt | infea,infea,infea | [132, 125, 135]/6144 | 2.2 | 7.6 | 5608/18086 | 55203 | 5062 | 3551 | 10.02 | 3544 | 2104 | 3/3 | 45 | 0 |
| 512 | 20 | base | infea,infea,infea | [81, 101, 79]/6144 | 1.4 | 4.6 | 5888/18086 | 54859 | 8254 | 3483 | 10.02 | 3478 | 2165 | 3/3 | 51 | 0 |
| 512 | 20 | opt | infea,infea,infea | [131, 129, 153]/6144 | 2.2 | 7.4 | 5341/18086 | 55215 | 5101 | 3591 | 10.02 | 3588 | 2086 | 3/3 | 50 | 0 |
| 1024 | 0 | base | infea,infea,infea | [1, 1, 1]/12288 | 0.0 | 0.2 | 5086/15623 | 54702 | 666952 | 5441 | 10.04 | 5436 | 5076 | 3/3 | 71 | 0 |
| 1024 | 0 | opt | infea,infea,infea | [1, 1, 0]/12288 | 0.0 | 0.2 | 5888/18086 | 56160 | 666911 | 5432 | 10.04 | 5429 | 5081 | 3/3 | 64 | 0 |
| 1024 | 20 | base | infea,infea,infea | [1, 3, 1]/12288 | 0.0 | 0.2 | 5341/16404 | 56932 | 666812 | 5433 | 10.04 | 5429 | 5076 | 3/3 | 72 | 0 |
| 1024 | 20 | opt | infea,infea,infea | [0, 1, 2]/12288 | 0.0 | 0.2 | 6492/18990 | 56846 | 665493 | 5443 | 10.05 | 5439 | 5069 | 3/3 | 59 | 0 |

`lock calls` = write transactions entered (`_begin_immediate` invocations), `lock max s` = longest single wait, `>5 ms` = waits over 5 ms. `violations` = wrong results + dependency violations + double-accepted acks (all 0). Load before cells was 3-4 at N=256 and 45-72 at N>=512 (shared host, other tenants `未确认`), so N>=512 cells ran on a busy host for both variants.

Fault block (opt, N=128, crash and pause, 3 seeds each): 6/6 drained, 1536/1536 verified, 0 dead, 0 wrong, 0 dependency violations, 0 double-accepted acks, 0 missing rows; pause cells rejected 16 stale acks each; reclaim-delay p95 at most 2.03 s (limit 5 s).

## Verdict against the frozen preregistration
- **X1 correctness: met** for opt (all 42 cells: 0 wrong results, 0 dependency violations, 0 double-accepted acks; fault block passes).
- **X4 durability contract: met** by diff review and tests (synchronous=FULL, WAL, fence/lease/ACK/revision checks unchanged; `_*_in_tx` moves are behavior-preserving).
- **X2 scale: not met on the primary clause.** At N=512 and N=1024 (H=0 and 20N) opt sustains in 0 combinations, same as main (all 12 cells per variant `infeasible_early`, `host_cpu_limited`). The second clause applies at N=256 (largest N where both sustain): claim-hit p99 878 -> 655 ms (-25.4%) at H=0 and 922 -> 566 ms (-38.6%) at H=20N, ready-wait p95 and CPU/task not worse. The H=0 improvement clears the 25% threshold by 0.4 points, and per-seed values overlap (main 566/878/1177 ms, opt 489/655/878 ms at H=0), so I do not claim it as an effect.
- **X3 no regression:** N=256 H=0: peak-5s 131.0 -> 131.6, p99 lower, CPU/task equal: no regression. **N=128 is not measured yet** (queued as `a7batch3-*-n128`), so X3 is `未确认`.
- Decision rule needs X2 and X3: **not decided**; standalone, the candidate does not remove the N>=512 collapse.

## What the data say (descriptive, not preregistered)
- N=512: verified tasks per cell 84-102 -> 125-153 (about +40%), CPU/task 7.0 -> 5.1 s, lock calls per verified 37 -> 27, yet throughput stays ~2 tasks/s and every cell hits the 10 s busy timeout (lock max 10.02 s, ~3,500 slow waits, ~2,100 OperationalErrors per cell). N=1024: 0-3 tasks verified in both variants.
- N=256: lock calls per cell 8,891 -> 8,728 (-1.8%): there are almost no lost-race write transactions to remove at this scale, so claim_first_of changes little there.
- Reading (inference): the collapse is write-admission retry storm, as the coordinator profile says; reducing lost-race transactions is not enough on its own. This is a negative result for opt standalone at N>=512. It remains a candidate to stack with an admission fix (wlock); interaction is not assumed.
- Liveness watch item from review (single-row candidate group lost -> poll returns None): at N=256 ready-wait p95 was 2111 vs 2089 ms (+1%), no signal; at N>=512 it is not separable from the collapse.

## Pending
- gc variants (`mansio_gc0`, `mansio_gc2`) at N=512/1024/256 and the gc fault cells, on the hardened head `39254803` (queue `a7batch3-*`); gc vs opt will be reported separately (the committer also removes in-process retries, a confound with wlock).
- N=128 base/opt pair for X3.

Limits: one host, shared load, 3 seeds, thread-per-agent harness with fixed 2 s mean work; claims apply to this workload family only.
