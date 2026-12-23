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
| SIGKILL → reclaimable | parent calls `kill()` | `proc.wait()` returns, then another owner's `claim()` returns a row (5 ms poll) | 5 |

- Clocks: `time.perf_counter()` in the parent. The lease runs on wall-clock ms in
  the child and starts at the child's claim, slightly before the parent's start
  mark, so SIGKILL latency is at most `lease_ms` plus the 5 ms poll, minus that gap.
- SIGTERM latency includes the child's stop-check loop (5 ms sleep in the test hook)
  and the parent's 0.5 ms poll. It is a visible-to-another-process latency, not
  process-exit time. Process exit is not timed.
- Percentiles use index `int(q * n)` on the sorted sample. With n = 15 and n = 5
  (the signal rows) p95 and p99 equal the maximum; with n = 200 they are the
  190th and 198th order statistics. Read p50 and max for the signal rows.
- No warm-up run is discarded. Each SIGTERM/SIGKILL run uses a fresh process and a
  fresh database file. L1 runs share one database file.
- Probe is the unstarted-claim case only: the child parks right after `claimed`,
  before the adapter. Adapter, journal and ACK paths are not timed.

## Results

### pding-x1 (not formal evidence)

This run was a local probe made while lambda10 was unreachable. It predates the
execution policy above, would not be repeated on pding-x1, and must not be cited as the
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

### lambda10 (formal evidence)

`results/latency-lambda10-52270c601fadab2f0094c02ea05505b857fc2797.json`, run log in
`results/lambda10-run.log`. Python 3.12.16, node-local ext4 under
`/var/tmp/pding/mansio-v1/active`, `taskset -c 0 nice -n 19`,
`ulimit -t 120 -v 2097152 -n 256 -f 65536`, lease 1500 ms, `synchronous=FULL`.
Launched by `exit_wait.sh` after the A6 campaign exited (A6 exit 07:14:32Z, probe
07:14:32Z to 07:14:50Z, other-user runnable tasks 0, 231 GiB available), so it did
not overlap A6. Source `52270c6`; merged main `8f8cf244` has byte-identical
`src/`, `tests/` and `research/graceful_exit/`. `check_result.py`: PASS.

| metric | n | p50 | max |
| --- | --- | --- | --- |
| L1 release (ms) | 200 | 0.217 | 4.31 |
| L1 claim (ms) | 200 | 0.218 | 12.54 |
| SIGTERM → pending (ms) | 15 | 9.02 | 42.25 |
| SIGKILL → reclaimable (ms) | 5 | 1503.4 | 1505.7 |

SIGKILL latency matches the 1500 ms lease to within the 5 ms poll: a killed
worker's claim becomes available only at lease expiry. SIGTERM latency does not
depend on the lease, but it was measured at a 1500 ms lease only; no other lease
length was run, and no speedup claim is made. The pding-x1
outlier (2387 ms) did not recur here (n = 5, cause still 未确认).

Setup facts recorded in the files: host, Python, source SHA, lease, directory path
(JSON) and `other-R=0 avail=231G` plus timestamps to the second (`run.log`). The
`taskset`/`nice`/`ulimit` settings and "node-local ext4" are from `exit_wait.sh`
and the lambda10 layout notes, not recorded in the result; the no-overlap claim
rests on the one-second log timestamps (A6 exit and probe start are the same
second). Site-owner approval for this run is `unconfirmed` (about 18 s on one
pinned CPU, not a load test); confirm it with the site owner.

Validate a result before committing it (`--src-sha` is required; the checker
deliberately rejects the pding-x1 file: local path, SIGKILL max above lease + 500 ms):

```
python research/graceful_exit/check_result.py RESULT.json --host lambda10 \
    --src-sha 52270c601fadab2f0094c02ea05505b857fc2797
(cd results && sha256sum -c SHA256SUMS) && python scripts/verify_research_artifacts.py
```

## Limits

n is small (15 and 5); the figures show orders of magnitude, not tail behaviour.
The probe says nothing about exactly-once execution: a crash after the adapter
ran, or SIGKILL, still relies on lease expiry and at-least-once redelivery.
