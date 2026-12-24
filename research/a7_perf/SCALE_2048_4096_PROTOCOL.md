# Free logical scale 2048 / 4096 protocol (A4) - frozen before data, 2026-12-24

Owner-approved (2026-12-23): free logical scale after v3 integration, bounded resources, preregistered protocol. No model calls and no paid budget: the harness `research/v1_scale` simulates agents (thread per logical agent, 8 shard processes, 4-stage jobs, mean work 2 s). lambda10 only, via `slot.sh`, cores 0-11 nice 10, one job at a time. No new cell is a rerun of a completed cell.

## Arm
Single arm: merged main (`ebc14c34`, src hash recorded in TREE_HEAD) with `MANSIO_V1_LOCAL_WRITE_ADMISSION=1` (gate ON). The OFF arm (= main behaviour) is not run at these N: it already sustains 0/4 at N=512/1024 (V3_MAIN_RESULTS.md), and running it would only burn the cap on lambda10.

## Cells (fresh seeds, never used)
1. Preflight, N=2048, H=0, seed 20270120, cap 300 s.
2. Only if (1) is clean: preflight N=4096, H=0, seed 20270120, cap 300 s.
3. Only if (2) is clean: N=2048 and N=4096 H=0, seeds 20270121-22 (2 more each).
"Clean" = drained before the cap, 100% verified, 0 wrong results / dependency violations / double acks / errors.
Stop rules: any X1 counter non-zero, a cell that hits the cap without draining, or host trouble (fd or memory limits, OOM) stops escalation; the cell is reported as it is. No retuning of any parameter, no repeat of a failed cell.

## Bounds
`ulimit -n` raised to the hard limit (1,048,576); expected threads <= 4096 + shard overhead; RSS and host load recorded in the cell JSON; slot job limit 3600 s; no more than 8 cells in total.

## Metrics (reported, no pass/fail beyond X1)
drained / sustained (ready-wait p95 <= 4 s), throughput tps and peak-5s, worker-bound ceiling N/2 tps for reference, claim-hit p99, ready-wait p95, CPU ms/task, lock wait, RSS, errors, fairness (Jain). Reported with per-seed values; claim-hit p99 values are histogram bucket edges.

## Not claimed
General superiority; exactly-once; anything beyond these N and this workload; behaviour with real model latency, tool oracles or other filesystems (SQLite WAL on lambda10 ext4 `/var/tmp` only, never NFS).
