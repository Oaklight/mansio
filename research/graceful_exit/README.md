# Graceful-exit fenced release: latency probe

`latency.py` measures (a) L1 `Mailbox.release` and `claim` latency, (b) time from
SIGTERM to the row being `pending` and visible to another process, and (c) time
from SIGKILL to the row becoming claimable again (lease expiry, `--lease-ms`).
The child is `tests.test_worker_graceful_exit.CHILD`: a worker that has claimed a
message and is parked before the adapter runs.

## Execution policy (user directive, 2026-12-23)

All formal experiments, benchmarks, performance tests, real-model experiments and
large-scale tests run only on remote lambda10 (node-local ext4, bounded, pinned).
pding-x1 is for development, light unit tests, result analysis and paper builds.
If lambda10 is unavailable, wait or report; never fall back to local execution.
Existing running experiments are not restarted.

## Timing definitions (audited against `latency.py`)

| metric | start | end | n |
| --- | --- | --- | --- |
| L1 `release` | before `Mailbox.release` call | call returns (commit done, `synchronous=FULL`) | 200 |
| L1 `claim` | before `Mailbox.claim` | call returns | 200 |
| SIGTERM → pending | parent calls `send_signal(SIGTERM)` | parent, a different process, reads `status == 'pending'` (0.5 ms poll) | 15 |
| SIGKILL → reclaimable | parent calls `kill()` | another owner's `claim()` returns a row (5 ms poll) | 5 |

- Clocks: `time.perf_counter()` in the parent. The lease runs on wall-clock ms in
  the child and starts at the child's claim, slightly before the parent's start
  mark, so SIGKILL latency is at most `lease_ms` plus the 5 ms poll, minus that gap.
- SIGTERM latency includes the child's stop-check loop (5 ms sleep in the test hook)
  and the parent's 0.5 ms poll. It is a visible-to-another-process latency, not
  process-exit time. Process exit is not timed.
- Percentiles use index `int(q * n)` on the sorted sample. For n < 100 both p95 and
  p99 equal the maximum (n = 15 and n = 5 here). Read p50 and max only; p95/p99 in
  the JSON are the maximum for those rows.
- No warm-up run is discarded. Each SIGTERM/SIGKILL run uses a fresh process and a
  fresh database file. L1 runs share one database file.
- Probe is the unstarted-claim case only: the child parks right after `claimed`,
  before the adapter. Adapter, journal and ACK paths are not timed.

## Results

### pding-x1 (not formal evidence)

This run was a local probe made while lambda10 was unreachable. It predates the
execution policy above, would not be repeated there, and must not be cited as the
benchmark result; it only checks that the probe script works.

`results/latency-pding-x1.json`: btrfs `/home`, `taskset -c 0 nice -n 19`, lease
1500 ms, `synchronous=FULL`. Source commit in the JSON is `4465a74`, which
predates the review fixes in `52270c6`; those fixes (signal restore, second
signal, no extra sleep after stop) are outside the timed path, but the run was
not repeated at `52270c6`.

| metric | p50 | max |
| --- | --- | --- |
| L1 release (ms) | 0.62 | 2.17 |
| SIGTERM → pending (ms) | 10.2 | 33.2 |
| SIGKILL → reclaimable (ms) | 1513 | 2387 |

One SIGKILL run (2387 ms) exceeded the 1500 ms lease by about 0.9 s. The cause is
未确认 (no per-run trace was kept); with n = 5 it is not interpreted.

### lambda10

`results/latency-lambda10-<sha>.json` is produced by
`/var/tmp/pding/mansio-v1-exit/exit_wait.sh`, which waits for the A6 campaign to
exit, checks resource limits, then runs the probe once under
`taskset -c 0 nice -n 19` with `ulimit -t 120 -v 2097152 -n 256 -f 65536`, live
SQLite under `/var/tmp/pding/mansio-v1/active` (node-local ext4). Staged source:
`52270c6`; merged main `8f8cf244` has byte-identical `src/`, `tests/` and
`research/graceful_exit/` (only two unrelated `docs/research/` files differ).
Status: see the evidence PR; site-owner approval is `unconfirmed`.

Validate a result before committing it:

```
python research/graceful_exit/check_result.py RESULT.json --host lambda10 \
    --src-sha 52270c601fadab2f0094c02ea05505b857fc2797
(cd results && sha256sum -c SHA256SUMS) && python scripts/verify_research_artifacts.py
```

## Limits

n is small (15 and 5); the figures show orders of magnitude, not tail behaviour.
The probe says nothing about exactly-once execution: a crash after the adapter
ran, or SIGKILL, still relies on lease expiry and at-least-once redelivery.
