# Core matched-scale window W1c — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. W1 and W1b records/manifests remain unchanged.

## Prior outcomes and reason for W1c

- W1 (`core-readiness-01856df3-2189481f`, head 4185cac0) failed pre-cell on
  cell 1 with `RecursionError` from the candidate provenance wrapper; no
  shard/producer/workload cell ran.
- W1b (`core-readiness-01856df3-9b25b4c4`, head 3d24d33e) stopped on cell 1
  (N=64 normal seed 20270253) non-clean: end_reason=cap at 90s, 767/768
  verified, 1 pending never claimed (`j00191-s3`/p014), zero wrong/missing/
  dependency/double-ACK/errors. Root cause: all 8 p014-member agents ended
  their last claim in p014 and rotated to wait on their other empty projects;
  readiness emits no hint for empty/blocked projects, so without a rotation
  bound they never returned to p014 after its dependencies ACKed. Raw evidence
  preserved at `/var/tmp/pding/a7/raw/core-readiness-01856df3-9b25b4c4`.

Fix PR #700 merged as production head
`5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9`: `ElasticScheduler` gained
`idle_rotation_s=1.0` (positive-validated) bounding `subscription.wait()`;
on timeout the agent rotates to its next project. Regression test with real
ReadinessHub+MailboxQueue covers an agent on [empty P0, ready P1]. Harness
`protocol_issues` also no longer reports a missing `status` key as an issue.

## Exact pins

- Production integration head: `5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9`;
  `src/mansio_v1` tree `b6c0136fd80aa199591879ad604af98ba7bb2664`.
- Baseline harness tree `research/v1_scale`:
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`.
- Canonical harness tree `research/core_polling`: `da135ba2ad098ff073dfe27f11cf03162811a9eb`. Exact frozen
  harness head is the archived merge commit of this PR (recorded in #692 at
  W1c assignment); `MANSIO_A7_HARNESS_HEAD` must equal archived `TREE_HEAD`
  and `MANSIO_A7_HARNESS_TREE` must equal `da135ba2ad098ff073dfe27f11cf03162811a9eb`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1C_20261225.json` (SHA-256
`9924a7c520d873635072fff984b74d0b267c22769e405dc75649054fd6a71155`); window tag `core-readiness-20261225-w1c`; fresh seeds `20270256`,
`20270257`, `20270258`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-da135ba2/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270256, 20270257, 20270258 | 90 |
| 4-6 | 64 | crash | 20270256, 20270257, 20270258 | 120 |
| 7-9 | 64 | pause | 20270256, 20270257, 20270258 | 120 |
| 10 | 2048 | none | 20270256 | 240 |
| 11 | 4096 | none | 20270256 | 360 |
| 12-13 | 2048 | none | 20270257, 20270258 | 240 |
| 14-15 | 4096 | none | 20270257, 20270258 | 360 |

All cells are candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min
interval 20 ms, max fallback 1 s, idle rotation 1.0 s, lease 8000 ms, 2 DB
workers + 2 work workers per shard). Same pass/stop rules, crash-log
reconciliation, guards, and metrics as `research/core_polling/PROTOCOL.md`
and W1.

## Archive and pre-run verification

Create a fresh archive from the exact frozen merged head (recorded in #692 at
W1c assignment), no `.git`:

```
git archive --format=tar <frozen-merged-head> | ssh lambda10 \
  "test ! -e <fresh-tree> && mkdir -p <fresh-tree> && tar -x -C <fresh-tree>"
printf '%s\n' <frozen-merged-head> | ssh lambda10 "cat > <fresh-tree>/TREE_HEAD"
```

Before any cell verify on lambda10: manifest SHA-256 `9924a7c520d873635072fff984b74d0b267c22769e405dc75649054fd6a71155` via
`sha256sum -c`, `TREE_HEAD` equals `MANSIO_A7_HARNESS_HEAD`, and
`research/core_polling` hashes to `da135ba2ad098ff073dfe27f11cf03162811a9eb`. The runner rechecks source/harness
tree hashes, clean tree, window tag, inherited A7 fd plus exclusive FLOCK,
MemAvailable, affinity, nice, output integrity, and crash reconciliation.

## Command shape

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1c \
MANSIO_A7_SOURCE_HEAD=5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=da135ba2ad098ff073dfe27f11cf03162811a9eb \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1C_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-5ca7dca5-da135ba2 \
```
inside the archived tree through `/var/tmp/pding/a7/slot.sh
core-readiness-5ca7dca5-da135ba2 -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim. Matched `mansio` gates, 8192/16384, and
resource/fault blocks require separate frozen protocols and explicit windows
after W1c.
