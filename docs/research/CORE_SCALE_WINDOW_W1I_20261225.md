# Core matched-scale window W1i (N=16384) — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests and all raw evidence remain
unchanged and preserved.

## Prior outcomes and reason for W1i

- W1g (`6ea0c15b`, production `e163bb7d`) completed 15/15 cells clean, slot
  rc=0 at 15:17:30Z (raw root
  `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f/`): N2048 3 seeds
  24576/24576, N4096 3 seeds 49152/49152, 398–437 tps, 18.0–19.5 ms/task,
  RSS 599 MiB at N4096.
- W1h attempt 1 (`f959e967`) stopped rc=1 at 15:40:40Z on pause N64 seed
  20270273 with shard0 SIGSTOP 12 s holding the shared SQLite write lock
  beyond the 10 s default busy timeout; raw preserved at
  `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134/`. Fix #718
  (`c360c3f1`, src `2c0d62b0`) mirrors the baseline shard's existing bounded
  ACK retry policy in `ElasticScheduler` (up to 3 ACK attempts on SQLite
  lock/busy `OperationalError`; `PermissionError` stale fencing terminal and
  never retried; non-fatal transient claim lock error; disclosed
  `elastic.lock_retries`); Mailbox default 10 s timeout, lease 8000 ms,
  fencing, recovery, WAL and commit semantics unchanged. Harness re-pin #719
  (`97de3dd4`, core_polling `bb84e269`) also re-pinned baseline
  `research/v1_scale` to `2c081ac4` after #717 changed only `stage_d`.
- W1h2 (`41c85a06`, production `c360c3f1`, baseline `2c081ac4`,
  core_polling `bb84e269`, manifest `b7e4343a…`, root
  `/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269/`) completed 12/12
  cells clean, slot rc=0 at 16:47:33Z (12 JSONs concat SHA-256
  `345e59f1d82c2cff848ae23226919e6ba40e35154380de4ce53b6ea4bedd386c`):
  - 9 N=64 normal/crash/pause preflight cells clean 768/768 each, including
    pause seed 20270276 that failed W1h attempt 1; `elastic.lock_retries=0`
    in W1h2 (pause lock race did not reproduce).
  - 3 N=8192 seeds (20270274–76) drained 98304/98304: run_wall
    231.22/237.22/232.20 s, wall_to_last_ack 230.89/236.95/231.80 s,
    425.77/414.87/424.10 tps, CPU 20.58/20.90/20.53 ms/task, sampled RSS
    peak 881 MiB, claimed_max 1024/1016/1024 (8×128 bound), zero
    wrong/missing/dependency/double-accept/multi-claim/stale, claim logs
    98304/98304 no orphans.
  - `host_cpu_limited=true` (shard CPU p50 ~8.7/12); producer lag max
    197.57/201.83 s; ready-wait p99 56.41/55.07 s; host MemAvailable ~239 GB;
    5 threads/shard (guard 32); sampled RSS peak 881 MiB (guard 8192 MiB);
    `/var/tmp` 1.5 TB free.
- Scale observation at N=8192: doubling N 4096→8192 doubled task count and
  run_wall (~120 s→~232 s) at a ~415–426 tps DB-bound plateau; RSS rose
  599→881 MiB. Projecting N=16384 (2× tasks, 196608 total, t0 stagger
  `5+16384/24`≈688 s) yields expected drain ~460–490 s and RSS roughly
  <2 GiB, but producer lag, CPU limit, tail latency, and memory must be
  observed and disclosed, not assumed. No lease/worker/retune change.

## Exact pins

- Production integration head: `c360c3f16908e9efd1068abcb144003623a09598`;
  `src/mansio_v1` tree `2c0d62b0fa3f79e543313929b0857a1e8b46d333`.
- Baseline harness tree `research/v1_scale`:
  `2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`.
- Canonical harness tree `research/core_polling`:
  `bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.
- Exact execution harness head: the archived merge commit of this W1i freeze
  PR (recorded in #692 at assignment). This freeze PR changes only
  `docs/research/`; no pinned code/harness tree changes.
  `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`, and
  `MANSIO_A7_HARNESS_TREE == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1I_20261225.json` (SHA-256
`56ce15972da60bc56e8c17bbb20c11cf71c97eb62f3a18ed854cd0f673b15337`); window tag
`core-readiness-20261225-w1i`; fresh seeds `20270277`, `20270278`,
`20270279`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1i/` (distinct from
W1h2 root). One `slot.sh` job, `A7_MAX_RUN_S=7200`, `ulimit -n 65536`, cores
0-11, nice 10, gate `MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 12 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270277, 20270278, 20270279 | 90 |
| 4-6 | 64 | crash | 20270277, 20270278, 20270279 | 120 |
| 7-9 | 64 | pause | 20270277, 20270278, 20270279 | 120 |
| 10-12 | 16384 | none | 20270277, 20270278, 20270279 | 900 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, `max_inflight=128`, 2 DB +
2 work workers per shard; cell IDs include `-db2-w2-r1-i128-lwa1`). Same
guards, reconciliation, metrics, and stop rules as W1h2, with disclosed
`elastic.lock_retries`. `cap_s` is measured from t0; t0 includes base stagger
`5 + n/24` (~688 s at N=16384), so each N=16384 cell has up to 900 s after
t0. Expected total duration ~60–70 min inside the 7200 s bound (worst-case
three 900 s caps + preflight still fit ~5100 s).

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692 at
assignment), no `.git`, at `/var/tmp/pding/a7/trees/core-w1i-<execution-head8>`;
write `TREE_HEAD`; verify manifest SHA-256
`56ce15972da60bc56e8c17bbb20c11cf71c97eb62f3a18ed854cd0f673b15337`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`,
`research/core_polling == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`,
`research/v1_scale == 2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`, and
`src/mansio_v1 == 2c0d62b0fa3f79e543313929b0857a1e8b46d333`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1i \
MANSIO_A7_SOURCE_HEAD=c360c3f16908e9efd1068abcb144003623a09598 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=bb84e2696228ab20d0330a01cf0e0ba3d046fa6d \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1I_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1i \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-c360c3f1-bb84e269-w1i -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, resource-scaling, or
general claim. W1i is candidate-only 16384 completion/resource evidence;
matched `mansio` baseline, CPU/task and tail regression, fault block on final
head, promotion, and documented limits remain separate gates.

## Post-run outcome (added after W1i ended, 2026-12-25)

Docs-only record; frozen manifest, pins, archive, and raw evidence unchanged.
W1i ended at 2026-12-25T18:04:27Z UTC with slot `rc=0`, 12/12 cells clean
(stop rule never triggered). Execution head `47eac7fd`; archive
`/var/tmp/pding/a7/trees/core-w1i-47eac7fd`; raw root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1i` (12 cell JSONs;
concatenated SHA-256
`bbc799f7bbe787d28af88f6d022d88276873f828b6d69d9314774735b0a78962`).

- N=64 preflight (9/9 clean, 768/768 each, seeds 20270277–79): normal wall
  35.02/36.03/34.05 s, 22.06/21.59/22.64 tps, CPU 18.32/22.60/21.76 ms/task;
  crash wall 37.05/37.04/36.02 s, 2–7 multi-claim reconciled, stale 0; pause
  wall 38.01/39.02/36.02 s, 8 stale ACKs rejected and 8 multi-claim
  reconciled each; fault events verified; `elastic.lock_retries=0`.
- N=16384 (3 seeds, all drained 196608/196608): run_wall
  515.40/525.28/542.37 s, wall_to_last_ack 514.42/524.26/541.66 s,
  throughput 382.20/375.02/362.97 tps, CPU 23.71/24.11/24.73 ms/task,
  sampled RSS peak 1450/1448/1451 MiB (guard 8192; host MemAvailable
  ~241–244 GB before), claimed_max 1013/1020/1023 (8×128), zero wrong/
  missing/dependency/double-accept/multi-claim/stale, claim logs 196608/196608
  no orphans; `host_cpu_limited=true` (shard CPU p50 ~8.8/12); producer lag
  max 480.70/490.13/505.19 s; ready-wait p95 59.08/62.23/69.70 s, p99
  128.13/134.73/144.36 s; 5 threads/shard. Max cell run 542.37 s < cap 900;
  whole window ~69 min < 7200 s.
- Scale summary (candidate-only, seeds per window): N2048 398–415 tps /
  18.0–18.1 ms/task / 449–454 MiB; N4096 415–437 tps / 18.8–19.5 ms /
  596–599 MiB; N8192 415–426 tps / 20.5–20.9 ms / 881 MiB; N16384 363–382 tps
  / 23.7–24.7 ms / 1448–1451 MiB. Tasks 4096→16384 scale 4× (wall ~119→~528
  s, RSS ~599→~1450 MiB); throughput declines ~10–15% at 16384 with rising
  ready tail/producer lag, CPU/task ~+26% vs N4096, and host_cpu_limited=true
  at every scale N. Candidate-only completion/resource evidence; no matched
  baseline, resource/fault-on-final-head, CPU/tail regression, promotion, or
  superiority claim.
