# Core matched-scale window W1b — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. This supersedes the W1 window record after W1's pre-cell harness
failure; the W1 record (`CORE_SCALE_WINDOW_20261225.md`) and its manifest are
preserved unchanged.

## W1 outcome and reason for W1b

W1 launched on merged head `4185cac0` at 2026-12-25T12:28:2xZ and stopped on
cell 1 with `status=harness_error`, `RecursionError: maximum recursion depth
exceeded` from the candidate provenance wrapper (`provenance()` called itself
through the monkeypatched `base_runner.provenance`). No shard/producer process
or workload cell ran; only the harness_error JSON exists in
`/var/tmp/pding/a7/raw/core-readiness-01856df3-2189481f/` (raw evidence
preserved). W1 seeds 20270250-20270252 were attempted only as that failed
harness cell and are not reused.

Fix (commit `fc1b15fe`): capture the original provenance function at import
(`_BASE_PROVENANCE`) instead of recursing, with a regression test. All harness
logic is unchanged otherwise.

## Exact pins

- Production integration head: `01856df3ca02bd3046a9166246bdb99a19f26e34`;
  `src/mansio_v1` tree `bc61bbd51d74b6bfb82be8f2211359e488412cac`.
- Baseline harness tree `research/v1_scale`:
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`.
- Canonical harness tree `research/core_polling`:
  `9b25b4c48374649b06a8d3cea869156f45b2d4df`. Exact frozen harness head is the archived merge commit of this
  PR (recorded in #692 at W1b assignment); the runner requires
  `MANSIO_A7_HARNESS_HEAD` to equal archived `TREE_HEAD` and
  `MANSIO_A7_HARNESS_TREE` to equal the tree above. No code/test edits after
  freeze.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1B_20261225.json` (SHA-256
`40a9fde86616872db41fdab6cd352950638d04eeb94875141892df8bcd0c7683`); window tag `core-readiness-20261225-w1b`; fresh seeds `20270253`,
`20270254`, `20270255`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-01856df3-9b25b4c4/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270253, 20270254, 20270255 | 90 |
| 4-6 | 64 | crash | 20270253, 20270254, 20270255 | 120 |
| 7-9 | 64 | pause | 20270253, 20270254, 20270255 | 120 |
| 10 | 2048 | none | 20270253 | 240 |
| 11 | 4096 | none | 20270253 | 360 |
| 12-13 | 2048 | none | 20270254, 20270255 | 240 |
| 14-15 | 4096 | none | 20270254, 20270255 | 360 |

All cells are candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min
interval 20 ms, max fallback 1 s, lease 8000 ms, 2 DB workers + 2 work workers
per shard). Same pass/stop rules, crash-log reconciliation, guards, and
metrics as `research/core_polling/PROTOCOL.md` and W1. No comparative
performance claim in W1b.

## Archive and pre-run verification

Create a fresh archive from the exact frozen merged head (recorded in #692 at
W1b assignment), no `.git`:

```
git archive --format=tar <frozen-merged-head> | ssh lambda10 \
  "test ! -e <fresh-tree> && mkdir -p <fresh-tree> && tar -x -C <fresh-tree>"
printf '%s\n' <frozen-merged-head> | ssh lambda10 "cat > <fresh-tree>/TREE_HEAD"
```

Before any cell verify on lambda10: manifest SHA-256 `40a9fde86616872db41fdab6cd352950638d04eeb94875141892df8bcd0c7683` via
`sha256sum -c`, `TREE_HEAD` equals `MANSIO_A7_HARNESS_HEAD`, and
`research/core_polling` hashes to `9b25b4c48374649b06a8d3cea869156f45b2d4df`. The runner rechecks source/harness
tree hashes, clean tree, window tag, inherited A7 fd plus exclusive FLOCK,
MemAvailable, affinity, nice, output integrity, and crash reconciliation.

## Command shape

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1b \
MANSIO_A7_SOURCE_HEAD=01856df3ca02bd3046a9166246bdb99a19f26e34 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=9b25b4c48374649b06a8d3cea869156f45b2d4df \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1B_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-01856df3-9b25b4c4 \
```
inside the archived tree through `/var/tmp/pding/a7/slot.sh
core-readiness-01856df3-9b25b4c4 -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim. Matched `mansio` gates, 8192/16384, and
resource/fault blocks require separate frozen protocols and explicit windows
after W1b.
