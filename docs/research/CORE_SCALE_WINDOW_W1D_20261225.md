# Core matched-scale window W1d — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. W1/W1b/W1c records and manifests remain unchanged.

## Prior outcomes and reason for W1d

- W1 (`core-readiness-01856df3-2189481f`, 4185cac0): pre-cell `RecursionError`
  in provenance wrapper; no workload cell ran.
- W1b (`core-readiness-01856df3-9b25b4c4`, 3d24d33e): cell 1 stopped non-clean
  (767/768, `j00191-s3` stranded because empty-project waiters never rotated);
  fixed by PR #700 (`idle_rotation_s=1.0`, production head 5ca7dca5).
- W1c (`core-readiness-5ca7dca5-da135ba2`, 1e5a31ab): cell 1 (N=64 normal seed
  20270256) **drained 768/768** with 0 wrong/missing/dependency/double-ACK/
  errors, coverage non-zero, claim logs reconciled, and stopped only because
  the harness `protocol_issues` checked `end_reason`/`status` keys that base
  `analyze_cell` output does not contain (`end_reason=None` spurious issue).
  W1c evidence preserved at
  `/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-da135ba2/`.

Harness fix in this PR: `protocol_issues` treats absent `status`/`end_reason`
keys as acceptable (base run_cell adds them after analysis) and instead
requires `final_status` all `acked` matching `n_tasks`; explicit non-ok/other
end_reason still fails. Regression tests added. Production code is unchanged
from 5ca7dca5.

## Exact pins

- Production integration head: `5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9`;
  `src/mansio_v1` tree `b6c0136fd80aa199591879ad604af98ba7bb2664`.
- Baseline harness tree `research/v1_scale`:
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`.
- Canonical harness tree `research/core_polling`: `e0db7fbf005a696d90b74a844f66d6779a66aac4`. Exact frozen
  harness head is the archived merge commit of this PR (recorded in #692 at
  W1d assignment); `MANSIO_A7_HARNESS_HEAD` equals archived `TREE_HEAD` and
  `MANSIO_A7_HARNESS_TREE` equals `e0db7fbf005a696d90b74a844f66d6779a66aac4`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1D_20261225.json` (SHA-256
`6452ec6e5c7d9c7c244dfe6894071014380ea0dbc9bc9ad1c708a5b26d6e1c9a`); window tag `core-readiness-20261225-w1d`; fresh seeds `20270259`,
`20270260`, `20270261`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-e0db7fbf/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270259, 20270260, 20270261 | 90 |
| 4-6 | 64 | crash | 20270259, 20270260, 20270261 | 120 |
| 7-9 | 64 | pause | 20270259, 20270260, 20270261 | 120 |
| 10 | 2048 | none | 20270259 | 240 |
| 11 | 4096 | none | 20270259 | 360 |
| 12-13 | 2048 | none | 20270260, 20270261 | 240 |
| 14-15 | 4096 | none | 20270260, 20270261 | 360 |

All cells candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms,
max fallback 1 s, idle rotation 1.0 s, lease 8000 ms, 2 DB + 2 work workers
per shard). Same rules, guards, crash-log reconciliation, and metrics.

## Archive and pre-run verification

Fresh archive from the exact frozen merged head (recorded in #692), no `.git`:

```
git archive --format=tar <frozen-merged-head> | ssh lambda10 \
  "test ! -e <fresh-tree> && mkdir -p <fresh-tree> && tar -x -C <fresh-tree>"
printf '%s\n' <frozen-merged-head> | ssh lambda10 "cat > <fresh-tree>/TREE_HEAD"
```

Before cells verify manifest SHA-256 `6452ec6e5c7d9c7c244dfe6894071014380ea0dbc9bc9ad1c708a5b26d6e1c9a`, `TREE_HEAD ==
MANSIO_A7_HARNESS_HEAD`, and `research/core_polling` hashes to `e0db7fbf005a696d90b74a844f66d6779a66aac4`.

## Command shape

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1d \
MANSIO_A7_SOURCE_HEAD=5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=e0db7fbf005a696d90b74a844f66d6779a66aac4 \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1D_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-5ca7dca5-e0db7fbf \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-5ca7dca5-e0db7fbf -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim. Separate frozen protocols/windows for
matched mansio gates, 8192/16384, resource and fault blocks after W1d.
