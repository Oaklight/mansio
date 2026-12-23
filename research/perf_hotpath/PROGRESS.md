# Progress log (perf/v1-coordination-hotpath-20261222)

- [x] Worktree `mansio-v1-perf` from `3bd4c64`; code inspected.
- [x] Bottleneck candidates identified from source (to be confirmed by profile):
  `MailboxQueue.claim` runs `recover_expired` (write tx), `list_messages("acked")`
  (global full scan, full rows), `list_messages(pending)` (all pending rows,
  JSON-parsed each poll), then `claim_specific` (a second write tx that
  recovers again, re-SELECTs the row).
- [x] Prereg + harness committed (`6dd1bfa`).
- [x] Pre-change runs (BC, MO) + cProfile (`results/profile`).
- [x] Implementation, focused + full tests.
- [x] Post-change runs; H3' not supported (REPORT.md).
- [ ] PR (not merged). Coordination note for `mansio-scale-eval` (file + SHA).

## Execution policy (user directive, 2026-12-23)

All formal experiments, benchmarks, performance tests, real-model experiments and
large-scale tests run only on remote lambda10 (node-local ext4, bounded, pinned).
pding-x1 is for development, light unit tests, result analysis and paper builds.
If lambda10 is unavailable, wait or report; never fall back to local execution.
Existing running experiments are not restarted.

