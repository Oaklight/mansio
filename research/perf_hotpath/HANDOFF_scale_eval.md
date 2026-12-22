# Handoff to mansio-scale-eval

Branch `perf/v1-coordination-hotpath-20261222`; code SHA: see PR head (src last
changed in `3570e65`; harness `bc8d488`). Base `3bd4c64`.

- API (no schema change): `Mailbox.peek_pending`, `acked_ids`, `has_expired_claims`;
  `MailboxQueue.claim` is read-only until a candidate is claimed.
- Run any tree: `PYTHONPATH=<tree>/src:<worktree> python3 research/perf_hotpath/bench.py --label X --out F`
  and `python3 -m research.perf_hotpath.rq2_rerun --label X ...`. Provenance records
  `mansio_v1` path + sha256.
- Not done here (yours): large-scale/multi-host harness, >32 agents, PG backend,
  real-model loads. Open item: write-lock queueing on claim/ack at A≥16 (p99 ≥1 s).
- Results/verdicts: `REPORT.md`. Do not cite them as superiority evidence.
