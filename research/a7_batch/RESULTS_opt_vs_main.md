# A7 batch: opt (claim_first_of) vs main, lambda10

Status: all cells `已完成` and analyzed: base/opt (36 + 36), opt faults (6), gc0/gc2 (24), gc faults (6), N=128 base/opt/gc0/gc2 (12); all rc=0. Sections: opt vs main first, then gc (added after the `a7batch3-*` slots).

## Split of #655 (owner direction)
Measured head `39254803` contains both changes. It is split as (A) `perf/a7-claim-first-of-20261223`, `claim_first_of` only (no group commit), base `e58a3b1b`, and (B) this branch `perf/a7-group-commit-20261223`, group commit stacked on A. A's `src/` is a subset of the measured `src/` (gc code removed; the opt cells ran with gc off, so the executed path is the same) but it is **not** the measured hash; A and B need their own exact-head review. Both carry one lint-equivalent edit in `MailboxQueue.claim` (`enumerate` instead of a manual counter, ruff SIM113); B's `src/` differs from `39254803` only by that edit. Evidence status: A = X1/X4 met, X3 (N=128) met, X2 not met alone. B = see the verdict above; it needs its own exact-head review and fault block before any merge.

## Provenance
- Host lambda10, `taskset -c 0-11 nice -n 10`, node-local ext4, through `/var/tmp/pding/a7/slot.sh` (tags `a7batch2-*` for base/opt, `a7batch3-*` for gc and N=128), Python 3.12.16, SQLite 3.54.1, `synchronous=FULL`, WAL.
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

## Group commit and N=128 (same head `39254803`, same slot rules)
gc0 = `window_ms=0`, gc2 = `window_ms=2`; both use `claim_first_of` through the committer (so gc vs main and gc vs opt are separate comparisons and are not additive). N=128 rows: `base-n128` = main, `opt-n128` = opt, then gc0/gc2 (those three ran back to back in one slot; main ran in the slot before, load1 7 vs 4).

| N | H | variant | end (3 seeds) | verified | tps | peak-5s | claim-hit p50/p99 ms | ready-wait p95 ms | CPU ms/task | lock calls | lock max s | >5 ms | errors | host-cpu-limited | load1 | violations |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 128 | 0 | base-n128 | drain,drain,drain | [1536, 1536, 1536]/1536 | 49.0 | 67.4 | 1/131 | 1574 | 12 | 4448 | 0.14 | 299 | 0 | 0/3 | 7 | 0 |
| 128 | 0 | opt-n128 | drain,drain,drain | [1536, 1536, 1536]/1536 | 48.6 | 67.4 | 1/103 | 1708 | 13 | 4372 | 0.12 | 257 | 0 | 0/3 | 4 | 0 |
| 128 | 0 | mansio_gc0 | drain,drain,drain | [1536, 1536, 1536]/1536 | 48.9 | 67.2 | 1/69 | 1567 | 13 | 4288 | 0.08 | 158 | 0 | 0/3 | 4 | 0 |
| 128 | 0 | mansio_gc2 | drain,drain,drain | [1536, 1536, 1536]/1536 | 47.9 | 67.0 | 4/69 | 1594 | 15 | 4244 | 0.07 | 151 | 0 | 0/3 | 4 | 0 |
| 256 | 0 | mansio_gc0 | drain,drain,drain | [3072, 3072, 3072]/3072 | 95.2 | 130.2 | 2/247 | 2011 | 13 | 8496 | 0.29 | 374 | 0 | 0/3 | 3 | 0 |
| 256 | 0 | mansio_gc2 | drain,drain,drain | [3072, 3072, 3072]/3072 | 96.0 | 129.4 | 4/247 | 1874 | 12 | 8209 | 0.28 | 338 | 0 | 0/3 | 4 | 0 |
| 256 | 20 | mansio_gc0 | drain,drain,drain | [3072, 3072, 3072]/3072 | 96.0 | 130.0 | 2/247 | 1908 | 12 | 8487 | 0.28 | 382 | 0 | 0/3 | 5 | 0 |
| 256 | 20 | mansio_gc2 | drain,drain,drain | [3072, 3072, 3072]/3072 | 94.4 | 130.0 | 4/203 | 2048 | 12 | 8189 | 0.25 | 340 | 0 | 0/3 | 3 | 0 |
| 512 | 0 | mansio_gc0 | drain,cap,cap | [6144, 6140, 6139]/6144 | 136.1 | 265.2 | 2/12241 | 12408 | 71 | 17075 | 10.01 | 1552 | 361 | 0/3 | 9 | 0 |
| 512 | 0 | mansio_gc2 | drain,cap,drain | [6144, 6140, 6144]/6144 | 137.1 | 265.2 | 4/12853 | 13053 | 33 | 15844 | 10.01 | 1310 | 383 | 0/3 | 5 | 0 |
| 512 | 20 | mansio_gc0 | drain,drain,cap | [6144, 6144, 6139]/6144 | 136.1 | 262.2 | 2/12853 | 12850 | 32 | 17116 | 10.01 | 1554 | 382 | 0/3 | 5 | 0 |
| 512 | 20 | mansio_gc2 | drain,cap,cap | [6144, 6140, 6139]/6144 | 131.3 | 261.8 | 4/12853 | 13163 | 73 | 15777 | 10.01 | 1311 | 380 | 0/3 | 9 | 0 |
| 1024 | 0 | mansio_gc0 | infea,infea,infea | [0, 0, 0]/12288 | 0.0 | 0.0 | 9591/18086 | 38062 | 666091 | 4700 | 10.04 | 4679 | 4975 | 3/3 | 59 | 0 |
| 1024 | 0 | mansio_gc2 | infea,infea,infea | [0, 0, 0]/12288 | 0.0 | 0.0 | 9134/18086 | 52869 | 666169 | 4695 | 10.04 | 4674 | 5000 | 3/3 | 52 | 0 |
| 1024 | 20 | mansio_gc0 | infea,infea,infea | [0, 0, 0]/12288 | 0.0 | 0.0 | 10574/18990 | 44744 | 666226 | 4690 | 10.04 | 4672 | 4998 | 3/3 | 59 | 0 |
| 1024 | 20 | mansio_gc2 | infea,infea,infea | [0, 0, 0]/12288 | 0.0 | 0.0 | 10574/19939 | nan | 666421 | 4724 | 10.04 | 4703 | 4998 | 3/3 | 61 | 0 |

Raw: `results/raw_gc_n128.tgz` (sha256 `87b527be08ee8455c83b831476ce998149243013a50c88d8432e15e4f907ea8e`). Per-seed values behind the claims below (CPU ms/task, claim-hit p99 ms):
- N=128 H=0 CPU: main 12.40/12.38/13.01, opt 13.09/12.80/14.49, gc0 13.43/11.91/14.00, gc2 13.83/14.69/15.60. p99: main 131/138/131, opt 103/89/103, gc0 66/69/69, gc2 77/66/69.
- N=256 H=0 claim-hit p99: main 566/878/1177, opt 489/655/878, gc0 184/315/247, gc2 247/213/286 (gc ranges do not overlap main's). H=20N: main 922/1017/624, gc0 247/259/224, gc2 203/184/235.
- N=512 gc cells: 6/12 drained, 6/12 ended `cap`. Every cap cell has exactly 1 missing row (1 `enqueue:OperationalError`, i.e. an enqueue that hit the 10 s busy timeout) and 3-4 pending rows; the last ack was at 44-49 s of a 150 s cap. Inference (not checked row by row): the pending rows are dependents of the missing row, so the cell cannot finish. CPU/task of those cells (about 72 ms) includes the idle wait to the cap and is not comparable; drained cells show 30-33 ms/task.
- gc fault block (gc0, N=128, crash and pause, 3 seeds each): 6/6 drained, 1536/1536 verified, 0 wrong results, 0 dependency violations, 0 double-accepted acks.

Reading (descriptive): at N=512 gc changes the regime: 136 tasks/s and peak-5s 265 versus 1.6 tasks/s for main, ready-wait p95 still 12-13 s (offered load is above service rate), `lock.max_s` still 10.01 s but slow waits 1,300-1,550 versus 3,500 and OperationalErrors ~370 versus ~2,150 per cell. N=1024 stays at 0 tasks for gc and main. Confound: the committer serializes a shard's writes in one process, so gc is also an in-process write-admission change (8 committers across 8 shard processes); I did not separate the two effects. Sampler profile of gc cells was not taken in this phase (`未验证`). Host load before cells: 3-5 at N<=256, 5-9 for gc N=512, 52-72 for main/opt N>=512 and gc N=1024 (shared host).

## Verdict against the frozen preregistration
Standalone opt (`claim_first_of` only):
- X1 met (all cells + fault block, 0 violations). X4 met (diff review + tests).
- X2 not met: 0 sustained combinations at N=512/1024 for main and opt. The N=256 clause (claim-hit p99 -25.4% H0, -38.6% H20, ready-wait and CPU not worse) is borderline and per-seed ranges overlap, so no effect is claimed.
- X3 met at N=128 H=0: peak-5s 67.4 vs 67.4, p99 131 -> 103 ms, CPU 12.40 -> 13.09 (x1.056), ready-wait p95 1574 -> 1708 ms. N=256 H=0: no regression.
- Decision: **standalone negative at N>=512; no standalone merge.**

Group commit (`window_ms=0` = gc0, `2` = gc2), against main (gc vs opt is in the table; not additive):
- X1: met for the correctness counters in all 36 gc cells (0 wrong results, 0 dependency violations, 0 double-accepted acks) and the fault block (6/6 drained and verified). Caveat: `all_verified` is false in 6 of 12 gc N=512 cells because of one enqueue lost to the busy timeout (see above); main has the same error class in thousands. X4: met by design/diff review and tests (reviewed PASS at this head); fsync behavior itself was not separately measured (`未确认`).
- X2 primary clause: **not met**. A cell "sustains" only if it drains before the cap with ready-wait p95 <= 4 s; gc N=512 has p95 12-13 s and 6/12 cap endings, so gc sustains 0 combinations, same as main. N=1024: 0 for all.
- X2 secondary clause (largest N where both sustain = 256): gc0 claim-hit p99 878 -> 247 ms (-72%, H0) and 922 -> 247 ms (-73%, H20); ready-wait p95 2089 -> 2011 and 2249 -> 1908; CPU/task +5.8% at H0 (11.91 -> 12.60) and -4% at H20. This clause is **met for gc0** (and gc2: 247, 203 ms; CPU 11.70 and 12.35). Whether the secondary clause alone is enough is the coordinator's call.
- X3: gc0 at N=128 H=0: peak-5s 67.2 vs 67.4 (x0.997), claim-hit p99 131 -> 69 ms (x0.53), CPU 12.40 -> 13.43 (x1.083, within 1.10 but per-seed ranges overlap and the main cells ran at a different load). gc0 at N=256 H=0: peak-5s x0.994, CPU x1.058. gc2 at N=128: CPU 14.69 (x1.185) **fails** the 1.10 limit; its window adds no benefit over gc0.
- Decision per the merge rule (X1 and X4 and X2 and X3): gc0 meets X1/X4/X3 and X2 only through the secondary clause; the primary clause (more sustained combinations at 512/1024) is not met. gc2 fails X3. Default stays OFF in any case.

## What the data say (descriptive, not preregistered)
- N=512: verified tasks per cell 84-102 -> 125-153 (about +40%), CPU/task 7.0 -> 5.1 s, lock calls per verified 37 -> 27, yet throughput stays ~2 tasks/s and every cell hits the 10 s busy timeout (lock max 10.02 s, ~3,500 slow waits, ~2,100 OperationalErrors per cell). N=1024: 0-3 tasks verified in both variants.
- N=256: lock calls per cell 8,891 -> 8,728 (-1.8%): there are almost no lost-race write transactions to remove at this scale, so claim_first_of changes little there.
- Reading (inference): the collapse is write-admission retry storm, as the coordinator profile says; reducing lost-race transactions is not enough on its own. This is a standalone negative result for opt at N>=512.
- Liveness watch item from review (single-row candidate group lost -> poll returns None): at N=256 ready-wait p95 was 2111 vs 2089 ms (+1%), no signal; at N>=512 it is not separable from the collapse.

## Pending
- Nothing queued. hub+opt and any wlock interaction are outside this PR (coordinator decision).

Limits: one host, shared load, 3 seeds, thread-per-agent harness with fixed 2 s mean work; claims apply to this workload family only.
