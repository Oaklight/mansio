# A7 negative results (coordinator)

## wlock v2 (`a001f9e5`, process-wide `threading.Lock` + flock with exponential backoff): fails X3 at N=128/256
Source: `ab-wlock` block `ab-wlock-n128-256` (lambda10, 3 seeds, main `e58a3b1b` vs wlock `a001f9e5`, interleaved, 2026-12-23
09:55-10:13Z). Medians over 3 seeds; all cells drained and verified, 0 wrong results, 0 dependency violations, 0 double acks.

| N | H/agent | peak-5s main -> wlock | claim-hit p99 ms main -> wlock (ratio) | ready-wait p95 ms | `BEGIN IMMEDIATE` total wait s |
|---|---|---|---|---|---|
| 128 | 0 | 66.0 -> 67.8 | 137.5 -> 213.4 (1.55x) | 1643 -> 1728 | 13.4 -> 19.2 |
| 128 | 20 | 67.4 -> 68.6 | 137.5 -> 247.0 (1.80x) | 1616 -> 2024 | 13.5 -> 89.2 |
| 256 | 0 | 131.0 -> 130.2 | 513.5 -> 566.1 (1.10x) | 1994 -> 2049 | 110.6 -> 102.1 |
| 256 | 20 | 130.0 -> 132.6 | 594.4 -> 566.1 (0.95x) | 2025 -> 2033 | 131.8 -> 104.9 |

X3 requires claim-hit p99 <= 1.10x main at N=128: **not met** (1.55x, 1.80x). Throughput is not regressed (0.99-1.03x).
Cause (single-cell evidence, N=128 H=20): wlock seeds 20261223/24 show a maximum `BEGIN IMMEDIATE` wait of 3.63 s / 4.05 s
(main: 0.15 s), total wait 89 s / 697 s (main 13.5 s), `done` p99 2.7 s / 3.8 s, and in seed 20261224 ready-wait p95 5.45 s
(sustain rule 4.0 s). This is write-admission starvation: a plain `threading.Lock` lets late arrivals barge ahead, and the
exponential cross-process backoff (0.2 -> 5 ms) makes the longest waiter the slowest to retry. Same failure class as the
write-lock starvation regression recorded in the Rosetta gateway_db README. v2 is not merged.

### v2 at N=512 (complete, block `ab-wlock-n512`, 10:13-10:28Z, 3 seeds x H in {0, 20}/agent)
| arm | cells drained / sustained | tps (median) | peak-5s | claim-hit p99 ms | ready-wait p95 ms | CPU ms/task | errors | wrong / dep / double-ack |
|---|---|---|---|---|---|---|---|---|
| main H=0 | 0/6 (infeasible_early; cell count differs from the H=20 row (6 vs 3); the archived manifest lists 3 main N=512 H=0 cell JSONs (seeds 20261222-24), so "0/6" is most likely a typo for 0/3 (manifest-based inference, raw data not re-checked)) | 1.7 | 6.8 | 18990 | 55421 | 6763 | 6335 | 0 / 0 / 0 |
| wlock v2 H=0 | 3/3, 3/3 | 173.6 | 266.6 | 1362 | 2256 | 10.4 | 0 | 0 / 0 / 0 |
| main H=20 | 0/3 (infeasible_early) | 2.0 | 6.0 | 18990 | 54871 | 5625 | 6323 | 0 / 0 / 0 |
| wlock v2 H=20 | 3/3, 3/3 | 179.3 | 264.2 | 1298 | 2188 | 10.2 | 0 | 0 / 0 / 0 |

X2 (sustains strictly more combinations at N=512) holds for v2, X1's counters are 0 (the X1 fault block was not run), but X3 failed at N=128, so v2 is not merged. This
is the result that motivates v3 (same admission idea without the starvation and without fcntl).

### v2 at N=1024 (complete, block `ab-wlock-n1024`, finished 10:51Z, 3 seeds x H in {0, 20}/agent)
| arm | drained / sustained | verified | tps (median) | peak-5s | claim-hit p99 ms | ready-wait p95 ms | max `BEGIN IMMEDIATE` wait | shard CPU (cores, p50) | errors | wrong / dep / double-ack |
|---|---|---|---|---|---|---|---|---|---|---|
| main (6 cells) | 0 / 0 | 0-3 of 12288 | 0.0 | 0.2-0.4 | 13496-18990 | 53765-57446 | 10.0 s (timeout) | 11.0-11.1 (host_cpu_limited) | about 5,070 per cell | 0 / 0 / 0 |
| wlock v2 (6 cells) | 6 / 6 | 12288 of 12288 each | 240-277 | 445-488 | 2697-3123 | 2831-3688 | 3.1-6.1 s | 1.6-3.1 | 0 | 0 / 0 / 0 |

Peak-5s of v2 is close to the workload's worker-bound ceiling (N / mean work 2 s = 512 tasks/s). Even so, the 3-6 s maximum
admission wait shows the starvation signature of v2 persists at this scale; v3 (FIFO hand-off) is meant to remove it. These
v2 numbers say nothing about v3, and v2 cannot be merged (fcntl in production, X3 failure at N=128).

## v3 (c073cf06, in-process strict-FIFO gate, no fcntl) vs main e58a3b1b — X3 NOT MET at N=128

lambda10, interleaved, 3 seeds per block (N=128/256: two blocks pooled into one median, s1 = 20261222-24 and s2 = 20261225-27 per the slot log, 6 seeds; 3 seeds at N=512/1024. Deviation: amendment A1 asks X3 to hold on each set; per-set X3 was not reported separately. The pooled 1.48-1.55x fails X3). Summary: `results/ab-wlock3-summary.md`.

- X1: 0 wrong results, 0 dependency violations, 0 double acks in all cells. (Fault block not run: candidate fails X3.)
- X2 met: N=512 and N=1024 sustain 3/3 per H (main 0/3). N=1024: ~274 tps, ready-wait p95 3.3 s, 0 errors.
- X3 NOT met: N=128 claim-hit p99 203 ms vs 131-138 ms (1.55x / 1.48x; bound 1.10x). Peak-5s 1.01x and CPU ms/task 0.93-0.96x pass. N=256 passes (p99 1.05x at H=0, 0.89x at H=20).
- Decision per frozen rule: not merged as-is. The p99 regression at low N is the same size as v2's, so FIFO ordering did not remove it; the cost is queueing in the gate on the claim path.
- Any follow-up (e.g. gate enabled only above a thread-count threshold) is a new post-hoc design and needs its own preregistration amendment.

## v4 (934dd95d, queue only above 8 local contenders) vs main e58a3b1b - X3 NOT MET at N=128 (Amendment A2 outcome)

lambda10, interleaved, fresh seeds 20261228-30, 3 seeds per arm and condition. Summary: `results/ab-wlock4-summary.md`.

- X1: 0 wrong results, 0 dependency violations, 0 double acks in all cells. Fault block not run (X3 failed).
- X2 met: N=512 and N=1024 sustain 3/3 per H (main 0/3). N=512 ~181 tps, N=1024 ~276 tps (peak-5s ~519), ready-wait p95 3.2 s at N=1024, 0 errors.
- X3 NOT met: N=128 claim-hit p99 184.3 ms vs 137.5 (H=0, 1.34x) and 131.0 (H=20, 1.41x); bound 1.10x. Peak-5s (0.99-1.01x) and CPU ms/task (0.95-0.97x) pass. N=256 passes (p99 1.00x at H=0, 0.71x at H=20).
- Improvement over v3 (1.55x -> 1.34-1.41x) but not enough. Per A2 the threshold is not re-tuned; recorded as a negative result.
- Limit of the metric: claim_hit_p99_ms is a histogram bucket edge (137.5 -> 184.3 is one bucket step), so the X3 ratio at N=128 is quantized to bucket granularity. This does not change the frozen decision.
- Interpretation (inference, untested): at N=128 each shard has ~16 agent threads, so contender counts exceed 8 often enough for the queue to engage; queueing then adds tail latency on the claim path.

## A5 resource-aware scale: N=4096 not clean (2026-12-24)
Protocol `SCALE_A5_PROTOCOL.md` (frozen before data); gate ON, `poll_s = 0.02 * N / 512`, tree `a5-883826f5` (`src` `841adf08d0e233c9` = main `87f08b8f`), lambda10, fresh seed 20270130. Results: `SCALE_A5_RESULTS.md`; raw hashes: `archive/REMOTE_SHA256_MANIFEST_a5_scale.txt`.

- N=1024 (poll 0.04) and N=2048 (poll 0.08): drained, 100% verified, 0 errors, sustained (ready-wait p95 2.76 s / 3.54 s). Positive cells, not negatives.
- N=4096 (poll 0.16): **not clean and not sustained**. End reason `cap` at 400 s; 48164/49152 verified (98.0%); 298 `dead` (lease expired `max_attempts` times), 690 pending never claimed, 543 multi-claim tasks, 924 reclaims, 1222 stale acks rejected, 2 claim `OperationalError`; claim-hit p99 9.59 s (exceeds the 8 s lease); ready-wait p95 10.57 s; shard CPU p50 11.12 of 12 allowed cores (`host_cpu_limited` true); load 1m 113.6; PSI cpu `some avg10` 76.4%; 9.98 M polls. Correctness counters 0 (0 wrong / 0 missing rows / 0 dependency violations / 0 double acks).
- Stop rule fired: seeds 20270131/20270132 and any repeat were not run; no retuning. Cause `未确认` (single arm, no OFF arm, no other shard counts; `src` identical to main).
