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
