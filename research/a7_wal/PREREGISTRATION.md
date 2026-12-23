# A7-wal preregistration (written before any A7-wal data)

Scope: WAL checkpoint policy, per-connection cache/connection footprint, hot/cold active-index layout.
`synchronous=FULL`, fencing, atomic ACK/successors, dependency isolation, crash recovery are fixed. One database file (no split).
`sync_normal` is a labelled diagnostic arm only and can never be a candidate.

Harness: `research/v1_scale` (unedited) through `research/a7_wal/run.py`; variants via `A7_VARIANT` (see `variants.py`).
`stock` = no patching (instrumentation-overhead control); `base` = production + timing only. Matched baseline = `base`.

Phase 1 screening: N=512, H=20N, 1 seed, one cell per variant, interleaved/shuffled (fixed seed). Purpose: pick finalists only.
Phase 2 confirmation: finalists + base at N in {256,512,1024}, H in {0,20N}, 3 seeds, medians.

Primary metric: claim-hit p99 and peak-5s tasks/s at N=512 and 256 (both must not regress); secondary: commit p99/p999 (post-COMMIT
time incl. in-commit auto-checkpoint), WAL max/p99 bytes (1 Hz), RSS peak sum, CPU ms/task, lock wait total.
A finalist is promoted to a production change only if it improves claim-hit p99 or WAL max by >= 20% with peak-5s within -3%
and passes the correctness gate (0 wrong, 0 dependency violations, 0 double acks, all verified) in every cell; the fault block
(crash, pause) must pass for the promoted build. Negative and null results are kept in the report.
Caveat fixed in advance: A6 showed N=1024 mansio is host-CPU-limited (`infeasible_early`); there, only footprint (RSS/WAL) and
correctness are compared, not throughput.

## Amendment 1 (2026-12-23, before any a7-wal data)
- The perf lead's baseline profile (`research/a7_perf/PROFILE.md`) shows N=512/1024 collapse on write admission, with no fsync or
  checkpoint signal. Screening hypothesis for WAL: tuning can only move (a) commit p99/p999 and claim/ack tail at N=256 (drains),
  (b) WAL max/p99 size, (c) RSS footprint. It is not expected to change sustain at N>=512. Screening is therefore split into two
  blocks of <=45 min: N=256 H=20N (effect on tail/WAL/RSS) and N=512 H=20N (does any variant avoid the collapse; expected: no).
- Confirmation thresholds are replaced by the coordinator's `research/a7_perf/PREREGISTRATION.md` (X1-X4). The 20%/-3% screening rule
  above only selects finalists. If no variant moves commit tail, WAL or RSS by >= 20% at N=256, the outcome is a recorded negative
  result with no production change.
