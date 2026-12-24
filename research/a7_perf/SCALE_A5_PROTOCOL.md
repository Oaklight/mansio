# Resource-aware logical scale 2048 / 4096 (A5) - frozen before data, 2026-12-24

Context: the A4 N=2048 preflight (`SCALE_2048_4096_RESULTS.md`) hit the cap with 2698 SQLite busy-timeout errors, 8.9 M polls in 300 s, 111 ms CPU per verified task (about 16-21 ms at N=1024) and a host load average of 110 on cores 0-11. In the thread-per-agent harness every idle logical agent polls every 20 ms, so the poll rate grows linearly with N and competes with the writers for the same 12 cores. A5 changes exactly one thing, the poll interval, and holds everything else of A4 fixed. A4 itself is not retuned or repeated; A5 is a new protocol (owner-approved: new protocol with resource-aware scaling). Free logical agents only: no model calls, no paid budget. lambda10 only, via `slot.sh`, cores 0-11 nice 10, one job at a time.

## Resource-aware rule (fixed now)
Aggregate poll rate is held at its N=512 value (512 / 0.02 s = 25,600 polls/s): `poll_s(N) = 0.02 * N / 512`, i.e. N=1024 -> 0.04 s, N=2048 -> 0.08 s, N=4096 -> 0.16 s. Cores, shard count (8), work model, workload size (12 tasks per agent), lease (8 s) and the gate (ON, env `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`) are unchanged. Cap 400 s for N >= 2048 (300 s was A4's value; the extra time is only headroom, the stop rules below still apply). Cells with a non-default poll interval are not comparable to the 20 ms cells in latency terms (an idle agent now notices work up to `poll_s` later); they are reported as their own series.

## Arm and provenance
Single arm: the commit that adds `--poll-s` to the `runner.py cell` CLI (default unchanged, 0.02) on top of main `87f08b8f`; `src/` is identical to main `87f08b8f` (src hash `841adf08d0e233c9`, computed from the lambda10 tree). It differs from the A4 tree (`ebc14c34`, src hash `ebbbfb01b8d4b4c6`) only by the `Mailbox` docstring change merged in #664 (AST of `mailbox.py` identical modulo docstrings). Tree head and src hash are recorded in the run.

## Cells (fresh seeds, never used)
1. Bridge: N=1024, poll 0.04, H=0, seed 20270130 (checks that the scaled poll rate still sustains at a size that already sustained at poll 0.02; this is a new configuration, not a rerun).
2. N=2048, poll 0.08, seed 20270130, cap 400 s.
3. Only if 1 and 2 are clean: N=4096, poll 0.16, seed 20270130, cap 400 s.
4. Only if 3 is clean: seeds 20270131 and 20270132 at N=2048 and N=4096.
Maximum 7 cells. "Clean" = drained before the cap, 100% verified, 0 wrong results / dependency violations / double acks / errors. Stop rules: any X1 counter non-zero, a non-clean cell, or host trouble stops escalation and the cell is reported as it is. No retuning, no repeat of a failed cell. If the bridge is not clean the ladder is not started.

## Metrics (reported; X1 is the only pass/fail)
drained / sustained (ready-wait p95 <= 4 s), tps and peak-5s (worker-bound ceiling N/2), claim-hit p99, ready-wait p95, CPU ms per task, total polls, lock wait, host load average and PSI at end, RSS, errors, fairness (Jain).

## Not claimed
General superiority; exactly-once; anything about real agents, model latency, tool oracles, other filesystems (SQLite WAL on lambda10 ext4 `/var/tmp` only); any statement that scaled polling is equivalent to 20 ms polling.
