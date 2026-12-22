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
