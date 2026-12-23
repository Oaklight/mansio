# Graceful-exit fenced release: latency probe

`latency.py` measures (a) L1 `Mailbox.release` and `claim` latency, (b) time from
SIGTERM to the row being `pending` and visible to another process, and (c) time
from SIGKILL to the row becoming claimable again (lease expiry, `--lease-ms`).
The child is `tests.test_worker_graceful_exit.CHILD`: a worker that has claimed a
message and is parked before the adapter runs.

## Results

`results/latency-pding-x1.json` — host pding-x1, btrfs `/home`, `taskset -c 0
nice -n 19`, 200 L1 operations, 15 SIGTERM runs, 5 SIGKILL runs, lease 1500 ms,
`synchronous=FULL` (mailbox default). Source commit is in the JSON.

| metric | p50 | p95 | max |
| --- | --- | --- | --- |
| L1 release (ms) | 0.62 | 1.01 | 2.17 |
| SIGTERM → pending (ms) | 10.2 | 33.2 | 33.2 |
| SIGKILL → reclaimable (ms) | 1513 | 2387 | 2387 |

SIGKILL latency is the remaining lease plus the 5 ms probe period; it scales with
`lease_ms`, whereas SIGTERM latency does not.

**lambda10: 阻塞 / not measured.** `ssh lambda10` failed twice with
`Ncat: Error: general SOCKS server failure`. The probe is unchanged and small, so
the lambda10 run is: copy this checkout, then
`MANSIO_SOURCE_COMMIT=<sha> taskset -c 0 nice -n 19 ~/ml_lab/envs/pyco/bin/python3.12
research/graceful_exit/latency.py --dir /var/tmp/pding/mansio-v1/active --out <json>`
(live SQLite on node-local ext4, never NFS). Site-owner approval is `unconfirmed`.

## Limits

n is small (15 and 5); the figures show orders of magnitude, not tail behaviour.
The probe covers the unstarted-claim case only. It says nothing about exactly-once
execution: a crash after the adapter ran, or SIGKILL, still relies on lease expiry
and at-least-once redelivery.
