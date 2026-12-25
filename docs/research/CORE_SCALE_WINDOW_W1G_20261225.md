# Core matched-scale window W1g — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests remain unchanged and their raw
evidence is preserved.

## Prior outcomes and reason for W1g

- W1–W1e: failed preflight/lifecycle iterations preserved in #692 (provenance
  recursion, idle-rotation starvation fixed by production `5ca7dca5`, analysis
  schema/periodic metrics/fault_log fixes).
- W1f (`eb7270f4`, production `5ca7dca5`, root
  `/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-a73d7007/`): 9 N=64 preflight
  cells clean (768/768 each); N=2048 seed 20270265 clean 24,576/24,576
  (418.34 tps, 17.40 ms/task, RSS 455 MiB); N=4096 seed 20270265 stopped
  non-clean at cap 360 s with acked 48,485 / dead 157 / pending 510,
  `stale_acks_rejected=1226`, `multi_claim_tasks=702`, zero wrong/dep/double
  ACK, claim log 49,711/49,711; stop rule withheld the remaining four cells.
  Cause: unbounded per-shard claim bursts (512 READY agents) queued claim,
  dependency-read and ACK work ahead of the 8 s lease on `db_workers=2`.

Production fix merged via #710 (`e163bb7d`): `ElasticScheduler` `max_inflight`
semaphore (default `max(8, 64 * db_workers)`) acquired before claim submission
for async and sync paths, held through dependency reads/execution/ACK/release,
with work-slot acquired first for sync functions; lease unchanged at 8000 ms.
Harness integration merged via #711 (`bad1944f`): explicit `max_inflight=128`
in Arm/CoreCell/CLI/manifest/shard and `-i128` cell IDs, candidate disclosure,
and re-pinned production/baseline trees. Tests: 47 targeted runner/shard/elastic
tests passed, ruff clean, exact-head CI green; 7 new focused
`tests/test_elastic.py` tests bound peak submitted work, ack-once, release on
empty/claim error/execution error/stop/stale paths.

## Exact pins

- Production integration head: `e163bb7da2eee2bca417b721cca5acf88d20456a`;
  `src/mansio_v1` tree `fef7e4aeacc1f48492550bce1bd0fde70294417d`.
- Baseline harness tree `research/v1_scale`:
  `aaf66a8362a455be1f23278a177587615a8c4c3d`.
- Canonical harness tree `research/core_polling`:
  `16d7e95f103cc0011db363fa335083700019915d`.
- Exact execution harness head: the archived merge commit of the W1g freeze
  PR (recorded in #692 at assignment). PR #711
  (`bad1944fab248fb3e1b48652e059c874eeeb498f`) is the last code-changing
  harness commit; the docs-only freeze merge does not alter any pinned tree.
  `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`, and
  `MANSIO_A7_HARNESS_TREE == 16d7e95f103cc0011db363fa335083700019915d`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1G_20261225.json` (SHA-256
`c6c52d2c496f3109691ca9727ae183d150a8b53f021a73024a826c6fe5bc35b7`); window tag
`core-readiness-20261225-w1g`; fresh seeds `20270268`, `20270269`,
`20270270`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270268, 20270269, 20270270 | 90 |
| 4-6 | 64 | crash | 20270268, 20270269, 20270270 | 120 |
| 7-9 | 64 | pause | 20270268, 20270269, 20270270 | 120 |
| 10 | 2048 | none | 20270268 | 240 |
| 11 | 4096 | none | 20270268 | 360 |
| 12-13 | 2048 | none | 20270269, 20270270 | 240 |
| 14-15 | 4096 | none | 20270269, 20270270 | 360 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, `max_inflight=128`, 2 DB +
2 work workers per shard; cell IDs include `-db2-w2-r1-i128-lwa1`). Same
guards, reconciliation, metrics, and stop rules as W1f.

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692 at
assignment), no `.git`, at `/var/tmp/pding/a7/trees/core-w1g-<execution-head8>`; write `TREE_HEAD`;
verify manifest SHA-256
`c6c52d2c496f3109691ca9727ae183d150a8b53f021a73024a826c6fe5bc35b7`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`,
`research/core_polling == 16d7e95f103cc0011db363fa335083700019915d`,
`research/v1_scale == aaf66a8362a455be1f23278a177587615a8c4c3d`, and
`src/mansio_v1 == fef7e4aeacc1f48492550bce1bd0fde70294417d`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1g \
MANSIO_A7_SOURCE_HEAD=e163bb7da2eee2bca417b721cca5acf88d20456a \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=16d7e95f103cc0011db363fa335083700019915d \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1G_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-e163bb7d-16d7e95f -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim. W1g is candidate-only completion/resource
evidence; matched baseline and larger-N windows remain separate frozen gates
after clean W1g.

## Post-run outcome (added after W1g ended, 2026-12-25)

Docs-only record; frozen manifest, pins, archive, and raw evidence unchanged.
W1g ended at 2026-12-25T15:17:30Z UTC with slot `rc=0`, 15/15 cells clean
(stop rule never triggered). Execution head `6ea0c15b`; archive
`/var/tmp/pding/a7/trees/core-w1g-6ea0c15b`; raw root
`/var/tmp/pding/a7/raw/core-readiness-e163bb7d-16d7e95f` (15 cell JSONs;
concatenated SHA-256 `bd632ebea101b869a0c236cef12147cac483aa38d404dcd01437ce8b12fdc7d9`).

- N=64 preflight (9/9 clean, 768/768 each, seeds 20270268–70):
  normal wall 34.01–38.04 s / 20.69–23.03 tps / 21.90–22.89 ms CPU/task /
  302–303 MiB RSS; crash (SIGKILL t≈10.04 s, respawn t≈15.06 s) 34.02–38.05 s /
  20.32–23.07 tps with 3–6 multi-claim tasks reconciled and stale 0; pause
  (SIGSTOP t≈10.03 s, SIGCONT t≈22.04 s) 35.00–39.03 s / 19.81–22.11 tps with
  7–8 stale ACKs rejected and 7–8 multi-claim tasks reconciled. All fault
  events verified.
- N=2048 (3 seeds, all drained 24576/24576): run_wall 60.08/61.04/62.09 s,
  wall_to_last_ack 59.27/60.59/61.73 s, 414.65/405.63/398.11 tps, CPU
  18.15/18.00/18.03 ms/task, sampled RSS 454/453/449 MiB, claimed_max
  1023/1023/1024 (8 shards × 128), host_cpu_limited=true (shard CPU p50
  ~8.3/12), zero wrong/missing/multi-claim/stale.
- N=4096 (3 seeds, all drained 49152/49152): run_wall 119.11/116.13/113.14 s,
  wall_to_last_ack 118.33/115.31/112.42 s, 415.38/426.25/437.22 tps, CPU
  19.47/18.88/18.80 ms/task, sampled RSS 599/598/596 MiB, claimed_max
  1023/1022/1024, host_cpu_limited=true (shard CPU p50 8.61/12), zero
  wrong/missing/dependency/double-accept/multi-claim/stale; claim logs
  49152/49152 with no orphans.
- Headroom/limits: host MemAvailable ~239 GB before/after; 5 threads/shard
  (guard 32); RSS peak 599 MiB (guard 8192 MiB); WAL 649 MB at end; producer
  lag max 82.07 s at N=4096; ready-wait p99 up to 29.85 s; host CPU limited
  (~8.6 of 12 allowed cores used by 8 shards). Candidate-only evidence; no
  matched `mansio` baseline, no 8192/16384, no superiority claim.
