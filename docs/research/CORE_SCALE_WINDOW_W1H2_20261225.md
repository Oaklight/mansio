# Core matched-scale window W1h2 (N=8192) — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. W1h attempt 1 and earlier records/raw evidence remain unchanged and
preserved.

## Prior outcomes and reason for W1h2

- W1g (`6ea0c15b`, production `e163bb7d`, manifest `c6c52d2c…`, root
  `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f/`) completed 15/15
  cells clean, slot rc=0 at 2026-12-25T15:17:30Z (raw 15 JSONs concat SHA-256
  `bd632ebea101b869a0c236cef12147cac483aa38d404dcd01437ce8b12fdc7d9`):
  9 N=64 preflight clean 768/768; 3 N=2048 seeds clean 24576/24576 (398–415
  tps, 18.0–18.1 ms/task, 449–454 MiB RSS); 3 N=4096 seeds clean 49152/49152
  (415–437 tps, 18.8–19.5 ms/task, 596–599 MiB RSS, claimed_max 1022–1024,
  zero stale/multi-claim/wrong/dependency/double-accept). Headroom at N=4096:
  host MemAvailable ~239 GB; 5 threads/shard (guard 32); sampled RSS sum peak
  599 MiB (guard 8192 MiB); WAL 649 MB; `/var/tmp` 1.5 TB free;
  `host_cpu_limited=true` (shard CPU p50 8.61/12); producer lag max 82.07 s;
  ready-wait p99 up to 29.85 s.
- W1h attempt 1 (`f959e967`, production `e163bb7d`, baseline `aaf66a83`,
  core_polling `fe99d134`, root
  `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134/`) stopped rc=1 at
  2026-12-25T15:40:40Z on cell 9 (pause N=64 seed 20270273) before any N=8192
  cell ran. Eight N=64 normal/crash/pause cells were clean 768/768. In the
  paused cell, shard0 SIGSTOP lasted 12 s (t≈10.03→22.04 s) while it held the
  shared SQLite write lock; shards 1–7 each recorded two
  `done:OperationalError('database is locked')` at the 10.0002 s default
  `busy_timeout_ms=10_000` and then `ElasticRunError`; final DB 537 acked/15
  claimed/215 pending, no dead, scan/dump errors zero.
- Production fix merged via #718 (`c360c3f1`, src tree `2c0d62b0`):
  `ElasticScheduler` mirrors the frozen baseline shard's existing bounded ACK
  retry policy—up to 3 ACK attempts only on SQLite lock/busy
  `OperationalError` with the same receipt/outcome (idempotent replay),
  `PermissionError` stale fencing terminal on every attempt and never
  retried, contended claim lock error nonfatal through normal readiness
  feedback, and nonfatal `lock_retries` disclosed in `elastic` metrics.
  Mailbox default 10 s busy timeout, lease 8000 ms, fencing, recovery, WAL
  and commit semantics are unchanged; no ambiguous-ACK retry.
- Main also advanced via #717 (`e96f628`), which changed
  `research/v1_scale/stage_d` only (Stage-A workload/oracle unchanged), and
  harness re-pin #719 (`97de3dd4`, core_polling tree `bb84e269`) updated
  production/baseline pins and candidate `initial_extra` with
  `lock_retries=0`.

## Exact pins

- Production integration head: `c360c3f16908e9efd1068abcb144003623a09598`;
  `src/mansio_v1` tree `2c0d62b0fa3f79e543313929b0857a1e8b46d333`.
- Baseline harness tree `research/v1_scale`:
  `2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`.
- Canonical harness tree `research/core_polling`:
  `bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.
- Exact execution harness head: the archived merge commit of this W1h2 freeze
  PR (recorded in #692 at assignment). This freeze PR changes only
  `docs/research/`; no pinned code/harness tree changes.
  `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`, and
  `MANSIO_A7_HARNESS_TREE == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1H2_20261225.json` (SHA-256
`b7e4343ad3bbd0252a20cf79ebfe3428c266808b18cc955cf0a1fa125399a4de`); window tag
`core-readiness-20261225-w1h2`; fresh seeds `20270274`, `20270275`,
`20270276`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 12 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270274, 20270275, 20270276 | 90 |
| 4-6 | 64 | crash | 20270274, 20270275, 20270276 | 120 |
| 7-9 | 64 | pause | 20270274, 20270275, 20270276 | 120 |
| 10-12 | 8192 | none | 20270274, 20270275, 20270276 | 600 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, `max_inflight=128`, 2 DB +
2 work workers per shard; cell IDs include `-db2-w2-r1-i128-lwa1`). Same
guards, reconciliation, metrics, and stop rules as W1g, plus disclosed
`elastic.lock_retries` from the #718 parity fix. `cap_s` is measured from t0;
t0 includes base stagger `5 + n/24` (~346 s at N=8192), so each N=8192 cell
has up to 600 s after t0. Expected total duration ~35–40 min inside 5400 s.

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692 at
assignment), no `.git`, at `/var/tmp/pding/a7/trees/core-w1h2-<execution-head8>`;
write `TREE_HEAD`; verify manifest SHA-256
`b7e4343ad3bbd0252a20cf79ebfe3428c266808b18cc955cf0a1fa125399a4de`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`,
`research/core_polling == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`,
`research/v1_scale == 2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`, and
`src/mansio_v1 == 2c0d62b0fa3f79e543313929b0857a1e8b46d333`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1h2 \
MANSIO_A7_SOURCE_HEAD=c360c3f16908e9efd1068abcb144003623a09598 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=bb84e2696228ab20d0330a01cf0e0ba3d046fa6d \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1H2_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269 \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-c360c3f1-bb84e269 -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 16384, resource-scaling,
or general claim. W1h2 is candidate-only 8192 completion/resource evidence.
W1i (N=16384, fresh seeds 20270277–79, cap 900 s, A7_MAX_RUN_S=7200) requires
clean W1h2 and its own separate freeze record/window; matched `mansio`
baseline, CPU/tail regression, and promotion remain separate gates.

## Post-run outcome (added after W1h2 ended, 2026-12-25)

Docs-only record; frozen manifest, pins, archive, and raw evidence unchanged.
W1h2 ended at 2026-12-25T16:47:33Z UTC with slot `rc=0`, 12/12 cells clean
(stop rule never triggered). Execution head `41c85a06`; archive
`/var/tmp/pding/a7/trees/core-w1h2-41c85a06`; raw root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269` (12 cell JSONs;
concatenated SHA-256
`345e59f1d82c2cff848ae23226919e6ba40e35154380de4ce53b6ea4bedd386c`).

- N=64 preflight (9/9 clean, 768/768 each, seeds 20270274–76): normal wall
  33.04–41.04 s / 18.96–23.62 tps; crash 33.04–41.04 s / 19.09–23.59 tps
  with 3–6 multi-claim reconciled; pause 35.02–39.03 s / 19.91–22.23 tps with
  6–8 stale ACKs rejected and multi-claim reconciled, including seed
  20270276 that failed W1h attempt 1; `elastic.lock_retries=0` in this run.
- N=8192 (3 seeds, all drained 98304/98304): run_wall 231.22/237.22/232.20 s,
  wall_to_last_ack 230.89/236.95/231.80 s, 425.77/414.87/424.10 tps, CPU
  20.58/20.90/20.53 ms/task, sampled RSS peak 881 MiB (guard 8192), claimed_max
  1024/1016/1024 (8×128), zero wrong/missing/dependency/double-accept/
  multi-claim/stale, claim logs 98304/98304 no orphans; host_cpu_limited=true
  (shard CPU p50 ~8.7/12); producer lag max 197.57/201.83 s; ready-wait p99
  56.41/55.07 s.
- Candidate-only completion/resource evidence; no matched baseline, 16384, or
  superiority claim. W1i (N=16384) is a separate prospective window.
