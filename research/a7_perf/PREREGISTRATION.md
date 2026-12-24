# A7 preregistration (frozen before any candidate-branch data)

Date: 2026-12-23. Coordinator: perf lead. Baseline: `main` at `5e2401f3` (includes #645 hot path). Harness:
`research/v1_scale` unmodified (owned by scale-eval). Host: lambda10 only, via `slot.sh`, `taskset -c 0-11 nice -n 10`,
`synchronous=FULL`, WAL. Diagnostic profiling of the baseline (sampler overlay) is allowed to choose *what to build*; it
does not change the thresholds below.

## Primary target: sustained agent count
"Sustains" is the existing Stage-A rule: drains before the cap, 100% verified, ready-wait p95 <= 4.0 s, in every seed.
Worker-bound ceilings are about N / mean-work (2 s), so at N >= 256 throughput cannot rise much for a good system; the
discriminating metrics are sustain/drain at the largest N, claim-hit p99, ready-wait p95 and CPU ms/task.

## Hypotheses (candidate X vs main, same cells, interleaved, 3 seeds, medians)
- **X1 correctness (gate):** every cell drains-or-stops-by-rule with 0 wrong results, 0 dependency violations, 0 double-
  accepted acks, 0 missing rows, all verified; the crash and pause fault block passes as in A6 (O5). Any violation fails X.
- **X2 scale:** at N=512 and N=1024 (H=0 and H=20N), X sustains in strictly more (N, H) combinations than main, OR at the
  largest N where both sustain, claim-hit p99 is >= 25% lower and ready-wait p95 is not worse by > 10%, and CPU ms/task is
  not worse by > 10%.
- **X3 no regression:** at N=128 and N=256 (H=0), peak-5s tasks/s >= 0.95x main, claim-hit p99 <= 1.10x main (N=256 may
  instead improve under X2), CPU ms/task <= 1.10x main.
- **X4 durability contract:** diff review shows `synchronous=FULL`, WAL and the fence/lease/ACK/revision checks unchanged;
  tests for those pass.

## Decision rule
Merge a candidate only if X1 and X4 hold and (X2 and X3). Otherwise record it as a negative result in
`research/a7_perf/NEGATIVE_RESULTS.md` with the data. A combination of candidates is judged by the same rule against
main, plus each member's own result; interactions are reported, not assumed. Thresholds and cells are not changed after
seeing candidate data; any deviation is listed as an amendment with its reason.

## Reporting limits
One host, shared-load window (load average recorded per cell, other tenants unconfirmed), 3 seeds, thread-per-agent
harness, fixed 2 s mean work. Results apply to this workload family. No general-superiority claim. Not exactly-once.

## Amendment A1 (2026-12-23, before any v3 data)
Disclosure: wlock v2 failed X3 at N=128 (see `NEGATIVE_RESULTS.md`); a partial, still-running N=512 block (1 seed per arm)
was also looked at before it finished (main collapsed, v2 drained). v3 was designed after seeing those data: strict FIFO
hand-off in-process (no barging) and a constant jittered cross-process poll (no exponential backoff).
Thresholds X1-X4 and the decision rule are unchanged. To limit forking paths, v3 is evaluated on the original seeds
(20261222-24) AND on a fresh confirmation seed set (20261225-27) at N=128 and N=256 (H=0 and 20/agent), main re-run
interleaved in the same blocks; X3 must hold on both sets. N=512/1024 for v3 run only if X3 holds. v2's results stay in the
record. Both versions are reported; only a version that satisfies the rule can be merged.

### Amendment A1 revision (still before any v3 data)
While preparing v3 the repository test `test_production_modules_do_not_import_research_or_fcntl` failed: production code must not
use `fcntl`/file+flock (`docs/architecture/v1-layer-convergence.md`; flock queues are research comparators only). The v2
cross-process flock gate (and the original prototype) therefore cannot be merged regardless of performance. **v3 is the
process-wide strictly FIFO in-process admission only, with no OS locks**; cross-process contention is left to main's existing
SQLite retry loop. This supersedes the "constant jittered cross-process poll" wording in A1. Evaluation protocol of A1 unchanged.

### Amendment A1 scheduling note (before v3 data)
Queue wait on lambda10 is long, so v3's N=512/1024 blocks are queued together with the N=128/256 blocks instead of afterwards.
Their results are interpreted only if X3 holds on both seed sets; otherwise they are recorded but not used for a merge decision.

## Amendment A2 (v4, local-contention admission) - frozen before any v4 data

Context: v3 (strict-FIFO gate always on) met X1/X2 and failed X3 at N=128 (claim-hit p99 1.5x main; see NEGATIVE_RESULTS.md). The user approved a v4 whose admission is chosen by *local contention*, not a hard-coded global N.

- Design: a writer thread counts itself as contending (`enter`); if the contender count of its process for that database file, itself included, is `<= write_queue_threshold` (default **8**, fixed now, no tuning on v4 data) it goes straight to SQLite exactly as on main; otherwise it queues FIFO as in v3. Rationale: the retry storm that the queue removes needs many simultaneous retriers; with <=8 there is nothing to remove. Threshold is per-process contender count, so it adapts to load, agent count per shard and hot databases.
- This is post-hoc relative to v3 (designed after the X3 failure). Mitigation: independent fresh seeds 20261228-30 (never used before), same thresholds X1-X4, single threshold value, no per-arm re-tuning. If X3 fails again at any N, v4 is recorded as a negative result and not rescued by changing the threshold.
- Matrix: main `e58a3b1b` vs v4 (head recorded in the tree's TREE_HEAD), interleaved, N=128,256 x H=0,20 and N=512,1024 x H=0,20, 3 seeds each. X1-X4 unchanged. Fault block (crash/pause) runs only if X2 and X3 hold.
- Not claimed: general superiority; exactly-once; behaviour with writers in other processes (they still contend in SQLite).


## Erratum (appended 2026-12-23, frozen text above not rewritten)
The amendment text above that says v3 "met X1/X2" is over-stated: the X1 fault block was not run for v2, v3 or v4 (see `NEGATIVE_RESULTS.md`). Only the X1 counters (0 wrong, 0 dependency violations, 0 double acks) were checked in the A/B cells. The X3 failures are unaffected.

## Amendment A3 (prospective engineering acceptance policy) - dated 2026-12-23, frozen before any v3-on-main data
Owner decision (2026-12-23): for engineering acceptance of A7 candidates from now on, **X1 (correctness, including the crash and pause fault block) and X4 (durability/contract unchanged) are mandatory; X2 (scale) is primary; X3 (low-N cost) is measured and disclosed as a tradeoff and is not a veto.**
- This is **prospective**. The original criteria above, and the verdicts already recorded under them (wlock v2/v3/v4 and hub: X3 failed), are not edited and are not retroactively passed. A candidate evaluated under A3 is reported as "A3 pass/fail", never as "X3 pass".
- Candidate: wlock v3 (process-wide strictly FIFO in-process write admission, no OS locks), re-applied on latest main (which includes #657 and #660). The earlier v3 data (`c073cf06` on `e58a3b1b`) is not reused for the decision; new matched data on the new head is required. v4 tuning stops.
- Mode rule (fixed now): if on the new data the N=128 H=0 claim-hit p99 ratio v3/main is > 1.10, or CPU per task ratio > 1.10, or peak-5s ratio < 0.95, v3 ships as an **explicit mode (default OFF)** via a separate, independently reviewed commit that adds a constructor flag; otherwise it ships default ON. No adaptive policy.
- Protocol: `V3_VALIDATION_PROTOCOL.md` (seeds fresh, never used before: 20270101-20270112).
