# Core matched-scale window W1h (N=8192) — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests and all raw evidence remain
unchanged.

## Prior outcomes and reason for W1h

- W1g (`6ea0c15b`, production `e163bb7d`, manifest `c6c52d2c…`, root
  `/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f/`) completed 15/15
  cells clean, slot rc=0 at 2026-12-25T15:17:30Z (raw 15 JSONs concat SHA-256
  `bd632ebea101b869a0c236cef12147cac483aa38d404dcd01437ce8b12fdc7d9`).
  - 9 N=64 normal/crash/pause preflight cells clean 768/768 each.
  - 3 N=2048 seeds (20270268–70) drained 24576/24576: 398–415 tps, 18.0–18.1
    ms CPU/task, 449–454 MiB RSS, claimed_max 1023–1024.
  - 3 N=4096 seeds (20270268–70) drained 49152/49152: 415–437 tps, 18.8–19.5
    ms CPU/task, 596–599 MiB RSS, claimed_max 1022–1024, zero wrong/missing/
    dependency/double-accept/multi-claim/stale, claim logs 49152/49152.
  - `host_cpu_limited=true` (shard CPU p50 8.61/12 at N=4096); producer lag
    max 82.07 s; ready-wait p99 up to 29.85 s.
- Measured headroom at N=4096: host MemAvailable ~239 GB; 5 threads/shard
  (guard 32); sampled RSS sum peak 599 MiB (guard 8192 MiB); WAL 649 MB; raw
  root 95 MB after close; `/var/tmp` 1.5 TB free. With fixed 8 shards, 2 DB +
  2 work workers/shard, lease 8000 ms, and `max_inflight=128`, throughput is
  expected to stay near the ~415 tps DB-bound plateau while t0 delay scales
  as `5 + n/24` (~346 s at N=8192) and task count doubles; producer lag, host
  CPU limit, and tail metrics must be observed and disclosed, not assumed.
  No lease, worker, or retune changes.
- W1f unbounded failure evidence remains preserved at
  `/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-a73d7007/`.

## Exact pins

- Production integration head: `e163bb7da2eee2bca417b721cca5acf88d20456a`;
  `src/mansio_v1` tree `fef7e4aeacc1f48492550bce1bd0fde70294417d`.
- Baseline harness tree `research/v1_scale`:
  `aaf66a8362a455be1f23278a177587615a8c4c3d`.
- Canonical harness tree `research/core_polling`:
  `fe99d13413b1eb5cac4412e730c623a487f0f2d3` (post-#715 doc tree).
- Exact execution harness head: the archived merge commit of this W1h freeze
  PR (recorded in #692 at assignment). This freeze PR changes only
  `docs/research/`; no pinned code/harness tree changes.
  `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`, and
  `MANSIO_A7_HARNESS_TREE == fe99d13413b1eb5cac4412e730c623a487f0f2d3`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1H_20261225.json` (SHA-256
`1f6186f3c4eb057fcf8607536ce44effbc21197de87ce90aa07a68c64fd0bd0f`); window tag
`core-readiness-20261225-w1h`; fresh seeds `20270271`, `20270272`,
`20270273`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 12 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270271, 20270272, 20270273 | 90 |
| 4-6 | 64 | crash | 20270271, 20270272, 20270273 | 120 |
| 7-9 | 64 | pause | 20270271, 20270272, 20270273 | 120 |
| 10-12 | 8192 | none | 20270271, 20270272, 20270273 | 600 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, `max_inflight=128`, 2 DB +
2 work workers per shard; cell IDs include `-db2-w2-r1-i128-lwa1`). Same
guards, reconciliation, metrics, and stop rules as W1g. Expected total
duration: 9 N=64 preflight ~5–6 min plus 3 N=8192 cells (~346 s t0 wait +
~240–300 s drain each) ≈ 35–40 min inside the 5400 s bound.

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692 at
assignment), no `.git`, at `/var/tmp/pding/a7/trees/core-w1h-<execution-head8>`;
write `TREE_HEAD`; verify manifest SHA-256
`1f6186f3c4eb057fcf8607536ce44effbc21197de87ce90aa07a68c64fd0bd0f`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`,
`research/core_polling == fe99d13413b1eb5cac4412e730c623a487f0f2d3`,
`research/v1_scale == aaf66a8362a455be1f23278a177587615a8c4c3d`, and
`src/mansio_v1 == fef7e4aeacc1f48492550bce1bd0fde70294417d`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1h \
MANSIO_A7_SOURCE_HEAD=e163bb7da2eee2bca417b721cca5acf88d20456a \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=fe99d13413b1eb5cac4412e730c623a487f0f2d3 \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1H_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134 \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-e163bb7d-fe99d134 -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 16384, resource-scaling,
or general claim. W1h is candidate-only 8192 completion/resource evidence.
W1i (N=16384, fresh seeds 20270274–76, cap 900 s, A7_MAX_RUN_S=7200) requires
clean W1h and its own separate freeze record/window; matched `mansio`
baseline, CPU/tail regression, and promotion remain separate gates.

## Post-run outcome (attempt 1, no N=8192 cell executed; docs-only)

W1h attempt 1 ended at 2026-12-25T15:40:40Z UTC with slot `rc=1` on cell 9
(pause N=64 seed 20270273) before any N=8192 cell ran; the 8 preceding N=64
normal/crash/pause cells were clean 768/768 each. shard0 was SIGSTOPped for
12 s while holding the shared SQLite write lock; shards 1–7 each recorded two
`done:OperationalError('database is locked')` at the 10.0002 s default
`busy_timeout_ms=10_000` before SIGCONT. Final DB 537 acked/15 claimed/215
pending, no dead. Raw root
`/var/tmp/pding/a7/raw/core-readiness-e163bb7d-fe99d134/` and this record
are preserved; the failed cell is not retried. Fix #718 (`c360c3f1`) adds
baseline-parity bounded ACK retry/lock_retries in `ElasticScheduler`; W1h2
is a separate prospective window (fresh seeds 20270274–76, new pins, archive,
manifest) with N=8192 evidence still pending.
