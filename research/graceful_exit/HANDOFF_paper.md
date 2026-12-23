# Handoff to the paper agent: graceful-exit fenced release

**Execution policy** (user directive, 2026-12-23)

All formal experiments, benchmarks, performance tests, real-model experiments and
large-scale tests run only on remote lambda10 (node-local ext4, bounded, pinned).
pding-x1 is for development, light unit tests, result analysis and paper builds.
If lambda10 is unavailable, wait or report; never fall back to local execution.
Existing running experiments are not restarted.


Source: PR #646, merged as `8f8cf244ca5083ce8d2e5f7fbb45785591263f76`; code
identical to `52270c601fadab2f0094c02ea05505b857fc2797`. Doc: `docs/runtime.md`
item 12. Tests: `tests/test_worker_graceful_exit.py`.

## What can be stated
- On SIGTERM/SIGINT a worker stops claiming. A claim taken but not yet handed to
  the adapter is returned with the existing fenced `Mailbox.release` (exact owner,
  fence, revision, live lease), so another worker can take it without waiting for
  lease expiry.
- The release loses safely to a committed ACK, an expiry reclaim or an earlier
  release (`release_stale`, nothing written). Tests pin each case.
- After the adapter was invoked the turn is finished; a failing invoke keeps its
  lease; a journaled effect is ACKed from the journal. SIGKILL, crash and
  partition rely on lease expiry, unchanged.
- Measured on lambda10 (small n, see `README.md` for definitions; p50 / max):
  SIGTERM → pending 9.0 / 42 ms (n = 15); SIGKILL → reclaimable 1503 / 1506 ms
  with a 1500 ms lease (n = 5); L1 release 0.22 / 4.3 ms (n = 200).

## What must not be stated
- Not exactly-once. Delivery stays at-least-once; adapter invocation can repeat
  after a crash before the journal commit, and a failing invoke is not released.
- No claim of general speedup or capacity: n = 15 (SIGTERM) and 5 (SIGKILL), one
  CPU, one workload shape, probe covers the unstarted-claim case only.
- Releases are not free: each spends one unit of the crash-retry budget
  (`attempt` is preserved). After `max_attempts` releases the next lease expiry
  dead-letters the message. Repeated release alone does not dead-letter it.
- pding-x1 numbers are a local script check (`4465a74`), not formal evidence; cite
  only the lambda10 numbers.
- SIGTERM latency was measured at a 1500 ms lease only; do not extrapolate it to
  other lease lengths or quote a speedup factor.

## Open (reviewer-level, not changed)
- Attempt refund on release would change the L1 contract; undecided.
- A release counts as a breaker success (stop flag is sticky; small effect).
