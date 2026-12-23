# A7 P0 coordination (coordinator: perf lead)

Goal: raise Mansio's sustained agent count (256/512/1024) with `synchronous=FULL`, WAL and the
fence/lease/ACK/revision contracts unchanged. Formal runs only on lambda10; pding-x1 = dev, light unit tests,
analysis, paper builds.

## Branches and ownership (no overlapping edits)
| branch | owner area | may touch | must not touch |
| --- | --- | --- | --- |
| `perf/v1-mailbox-writelock-20261223` (coordinator) | writer admission: `_begin_immediate`, `_tx`, `fenced_transaction` gate, busy-retry loop | those functions in `mailbox.py` | PRAGMA/checkpoint code, `worker.py`, `scheduler.py` |
| `perf/a7-wal-20261223` | `_connect` PRAGMAs, checkpoint/WAL-size policy, connection reuse | `_connect`, new helper methods | `synchronous` (stays FULL), write admission |
| `perf/a7-poll-20261223` | idle polling and read path: `worker.poll_once`, `MailboxQueue.claim` read path, scheduler poll/backoff/notify | `worker.py` poll path, `scheduler.py` poll loop, new read-only `Mailbox` methods appended at the end of the class | write admission, PRAGMAs |
| `perf/a7-batch-20261223` | SQL hotpath / batching: set-based claim/ack, `RETURNING` (must be version-guarded: CI SQLite may be old), bounded batch | new `Mailbox` methods appended, claim/ack SQL bodies | write admission, PRAGMAs |

Rules: keep diffs local to owned functions, no reformatting, new code in new files/appended methods where possible, rebase
(merge) onto current main before each benchmark, one PR per branch, each PR independently benchmarked against main and
independently reviewed at its exact head. Coordinator composes the winners afterwards (`perf/a7-combined-*`) and verifies the
combination. Negative results are committed to the branch notes, not dropped.

## lambda10 scheduling
Every formal run goes through `slot.sh`:
`/var/tmp/pding/a7/slot.sh <branch>-<what> -- taskset -c 0-11 nice -n 10 <python> -m research.v1_scale.runner ...`
It queues on `/var/tmp/pding/a7/a7.lock`, then takes the gateway-bench `disk.lock`, bounds wait and run time, and logs to
`/var/tmp/pding/a7/slot.log`. One A7 run at a time; each branch builds its own tree under
`/var/tmp/pding/a7/trees/<branch>-<sha>` (from `git archive`, never the NFS checkout) and writes raw output under
`/var/tmp/pding/a7/raw/<branch>/`. Do not touch `/var/tmp/pding/mansio-v1-scale` (scale-eval) or `/tmp/pding-gwbench*`.
Live SQLite stays on node-local ext4 under `/var/tmp`. Do not queue anything while holding a slot; do not start a second copy of
a run that is already queued or running (check `slot.log`).

## Measurement rules (frozen before data)
Matched A/B: same harness (`research/v1_scale`, owned by scale-eval, not edited), same host window, interleaved cells, same
seeds, medians. Baseline = current main tree. N in {256, 512, 1024}, H in {0, 20N}, poll 20 ms (250 ms optional),
3 seeds. Metrics: drained+verified, peak-5s tasks/s, claim-hit p50/p95/p99, ready-wait p95, CPU ms/task, lock-retry sleeps and
wait, loadavg before each cell. Correctness gate: 0 wrong results, 0 dependency violations, 0 double-accepted acks,
all verified; fault block (crash, pause) must still pass. A change merges only if it passes the gate, beats main on a
preregistered primary metric without a worse tail elsewhere, and has an independent exact-head review plus CI.
Results are about this workload family and host; no general-superiority claim.
