# v3 write admission on latest main: validation results (protocol `V3_VALIDATION_PROTOCOL.md`, amendment A3)

Run on lambda10 only, one slot job at a time via `slot.sh`, 2026-12-24T02:38:33Z - 03:56:33Z (`archive/slotlines_v3main.txt`, all blocks `rc=0`). Fresh seeds, no cell of an earlier head reused. Raw cell JSON stays on lambda10 `/var/tmp/pding/a7/raw/ab-v3main/`; sha256 of the 78 files in `archive/REMOTE_SHA256_MANIFEST_v3main.txt`.

## Provenance (coordinator check)
- main arm: tree `main-70d87804`, `src` hash `1ce1c2fff88091e7`; v3 arm: tree `wlock-v3-c66744b3`, `src` hash `e66cc1d0d9a27f46`. Both equal the git `src` file hashes of those commits (recomputed from git and on lambda10). `research/v1_scale` identical in both trees (diff 0 lines).
- Arms interleaved per cell by `ab_driver.py`; 1-minute load average in slot.log at the end of the N=512 and N=1024 blocks: 17.7 and 28.7 (what else ran on the host `未确认`; both arms ran interleaved under the same conditions).

## Matched A/B (medians over seeds; table from `ab_analyze.py`)
| N | H/agent | arm | seeds | drained | sustained | tps | peak5 | claim_hit_p99_ms | ready_wait_p95_ms | cpu_ms_per_task | lock_wait_s | errors | wrong_result | dep_violations | double_ack |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 128 | 0 | main | 6 | 6 | 6 | 46.8 | 67.7 | 124.7 | 1710.8 | 15.0 | 12.1 | 0 | 0 | 0 | 0 |
| 128 | 0 | v3 | 6 | 6 | 6 | 46.0 | 67.5 | 155.4 | 1671.0 | 15.4 | 15.8 | 0 | 0 | 0 | 0 |
| 128 | 20 | main | 6 | 6 | 6 | 46.6 | 67.2 | 113.1 | 1703.0 | 15.2 | 11.2 | 0 | 0 | 0 | 0 |
| 128 | 20 | v3 | 6 | 6 | 6 | 46.4 | 67.1 | 159.2 | 1795.6 | 15.7 | 15.4 | 0 | 0 | 0 | 0 |
| 256 | 0 | main | 6 | 6 | 6 | 90.3 | 133.3 | 526.3 | 2021.5 | 12.8 | 117.5 | 0 | 0 | 0 | 0 |
| 256 | 0 | v3 | 6 | 6 | 6 | 89.8 | 132.8 | 412.4 | 1865.5 | 12.3 | 78.3 | 0 | 0 | 0 | 0 |
| 256 | 20 | main | 6 | 6 | 6 | 91.0 | 133.9 | 513.5 | 1951.0 | 12.8 | 113.7 | 0 | 0 | 0 | 0 |
| 256 | 20 | v3 | 6 | 6 | 6 | 90.4 | 133.0 | 392.7 | 1878.7 | 12.2 | 78.0 | 0 | 0 | 0 | 0 |
| 512 | 0 | main | 3 | 0 | 0 | 2.8 | 9.4 | 18085.7 | 54303.0 | 4007.8 | 27571.2 | 6193 | 0 | 0 | 0 |
| 512 | 0 | v3 | 3 | 3 | 3 | 171.3 | 261.8 | 922.1 | 2062.1 | 10.5 | 361.5 | 0 | 0 | 0 | 0 |
| 512 | 20 | main | 3 | 0 | 0 | 2.1 | 6.8 | 18085.7 | 54169.9 | 5353.3 | 27596.5 | 6180 | 0 | 0 | 0 |
| 512 | 20 | v3 | 3 | 3 | 3 | 178.4 | 264.2 | 836.4 | 2040.8 | 10.6 | 332.6 | 0 | 0 | 0 | 0 |
| 1024 | 0 | main | 3 | 0 | 0 | 0.0 | 0.0 | 18085.7 | 56980.2 | 667323.2 | 52532.8 | 15220 | 0 | 0 | 0 |
| 1024 | 0 | v3 | 3 | 3 | 3 | 287.6 | 516.8 | 2219.2 | 2893.3 | 15.8 | 3999.5 | 0 | 0 | 0 | 0 |
| 1024 | 20 | main | 3 | 0 | 0 | 0.0 | 0.2 | 17224.5 | 55271.3 | 667113.9 | 52515.8 | 15198 | 0 | 0 | 0 |
| 1024 | 20 | v3 | 3 | 3 | 3 | 281.4 | 517.2 | 2012.9 | 2725.4 | 21.4 | 4140.4 | 0 | 0 | 0 | 0 |

N=128/256: 6 seeds (two sets of 3: s1 20270104-06, s2 20270107-09). N=512/1024: 3 seeds (20270101-03).

## X1 (correctness, mandatory): holds
- 0 wrong results, 0 dependency violations, 0 double acks, 0 errors in all 36 v3-arm A/B cells (main's N>=512 cells hit the cap with busy-timeout errors).
- Fault block, v3 arm, N=128 H=0, seeds 20270110-12: crash (SIGKILL shard 0 + respawn) 3/3 and pause (SIGSTOP/SIGCONT) 3/3 drained, all rows verified, 0 dependency violations, 0 double accepted acks; pause rejected 16 stale acks per cell (expected fencing); crash recovery delay after lease expiry p95 0.65-1.06 s, pause p95 1.33-3.83 s. No main fault baseline was run (not needed for X1).

## X2 (scale, primary): holds
- At N=512 and N=1024, H=0 and H=20: v3 sustains 4/4 combinations (drained, 100% verified, ready-wait p95 <= 4 s: 2.0-2.9 s); main sustains 0/4 (0/3 drained in each).
- v3 throughput: N=512 about 171-178 tps, N=1024 about 281-288 tps. claim-hit p99 v3 0.84-2.2 s.

## X3 (low-N cost, measured and disclosed; not a veto under A3)
Ratios v3/main by seed set (claim-hit p99, CPU/task, peak-5s, ready-wait p95):
| N | H | set | p99 | CPU | peak5 | ready p95 |
|---|---|---|---|---|---|---|
| 128 | 0 | s1 | 1.28x (119->152 ms, rounded; pooled ratios computed from unrounded medians) | 1.043 | 1.009 | 0.97 |
| 128 | 0 | s2 | 1.22x (131->159 ms) | 1.038 | 1.006 | 0.98 |
| 128 | 20 | s1 | 1.41x (113->159 ms) | 1.029 | 1.003 | 1.05 |
| 128 | 20 | s2 | 1.48x (108->159 ms) | 0.969 | 0.991 | 1.02 |
| 256 | 0 | s1 | 0.82x | 0.949 | 0.994 | 0.94 |
| 256 | 0 | s2 | 0.68x | 0.986 | 1.009 | 0.91 |
| 256 | 20 | s1 | 0.78x | 0.946 | 0.996 | 0.97 |
| 256 | 20 | s2 | 0.68x | 0.989 | 0.996 | 0.96 |
- Cost: at N=128 the claim-hit p99 is 1.22-1.48x higher (about +30-50 ms); CPU/task and throughput are within +-5%. At N=256 the p99 is 18-32% lower. The original X3 (<= 1.10x at N=128) is still failed and stays recorded as failed; the original preregistration is not edited.
- claim-hit p99 values are histogram bucket edges, so ratios are quantized.

## Mode decision (rule fixed in A3 before data)
N=128 H=0 claim-hit p99 ratio 1.22-1.28x > 1.10 => v3 ships as an **explicit mode, default OFF** (`local_write_admission`, constructor flag on `Mailbox` and `MailboxQueue`; harness opt-in via env `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`). The measured arm is the gate always on = flag True; the OFF path is main's code path.

## Not claimed
General superiority; exactly-once; behaviour for writers in other processes; any N>1024; wall-time results beyond these cells; main under faults.
