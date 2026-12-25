# Core matched-scale first window (W1) — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. This record freezes the first candidate-only window for #692 item 3
over the canonical matched harness in `research/core_polling/`; the full
prospective protocol remains `research/core_polling/PROTOCOL.md`.

## Exact pins

- Production integration head: `01856df3ca02bd3046a9166246bdb99a19f26e34`
  (main CI run `51778971304` passed); `src/mansio_v1` tree
  `bc61bbd51d74b6bfb82be8f2211359e488412cac`.
- Frozen baseline harness tree `research/v1_scale`:
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`.
- Canonical harness: PR #697 / `research/core_polling` tree
  `2189481fc86ebb31027b5ce064642c28bc71bd3c` (runner/protocol commit
  `93d923ef`, shard/tests commit `6c19269a`, lint commit `d9846129`, slot-lock fix `c4a97ec2`, protocol-count fix `62ae3e14`, crash-log reconciliation `5fd2d8e1`, plus this
  freeze record and manifest outside the harness tree). The exact frozen
  harness head is the archived merge commit of PR #697 recorded in #692 at
  window assignment; the runner requires `MANSIO_A7_HARNESS_HEAD` to equal the
  archived `TREE_HEAD` and `MANSIO_A7_HARNESS_TREE` to equal the tree hash
  above. Any later code/test edit creates a new head and invalidates the
  window; no silent rebase.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_20261225.json`; window tag
`core-readiness-20261225-w1`; fresh seeds `20270250`, `20270251`, `20270252`
(not used by A4 20270120-22, A5 20270130-32, E0/K 20270140-49, or other known
series). Fresh output root:
`/var/tmp/pding/a7/raw/core-readiness-01856df3-2189481f/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls or paid routes.

Fixed order; stop at the first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270250, 20270251, 20270252 | 90 |
| 4-6 | 64 | crash | 20270250, 20270251, 20270252 | 120 |
| 7-9 | 64 | pause | 20270250, 20270251, 20270252 | 120 |
| 10 | 2048 | none | 20270250 | 240 |
| 11 | 4096 | none | 20270250 | 360 |
| 12-13 | 2048 | none | 20270251, 20270252 | 240 |
| 14-15 | 4096 | none | 20270251, 20270252 | 360 |

`PROTOCOL.md` is corrected here and in the harness to "maximum 6 scale cells",
matching the explicitly enumerated six cells (three seeds x two sizes); the
manifest order is normal x three seeds, then crash x three seeds, then pause x
three seeds. All cells are candidate-only
(`mansio_readiness`, 8 shards, H=0, poll/min interval 20 ms, max fallback 1 s,
lease 8000 ms, 2 DB workers + 2 work workers per shard, page 64, scan bounds
256/128/256). Arms are not pooled; no comparative performance claim is made in
W1.

## Exact command shape (run inside `slot.sh` on lambda10)

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 \
PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1 \
MANSIO_A7_SOURCE_HEAD=01856df3ca02bd3046a9166246bdb99a19f26e34 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=2189481fc86ebb31027b5ce064642c28bc71bd3c \
exec taskset -c 0-11 nice -n 10 \
  /homes/pding/ml_lab/envs/pyco/bin/python3.12 -m research.core_polling.runner \
  matrix --manifest docs/research/CORE_SCALE_MANIFEST_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-01856df3-2189481f \
```
with `ulimit -n 65536` and `cd` into the archived tree, launched through
`/var/tmp/pding/a7/slot.sh core-readiness-01856df3-2189481f -- bash -c ...`.

## Archive, manifest pin, and pre-run verification

Before launch, create a fresh archive from the exact frozen merged main head
(recorded in #692 at W1 assignment), with no `.git` directory:

```
git archive --format=tar <frozen-merged-head> | ssh lambda10 \
  "rm -rf <fresh-tree> && mkdir -p <fresh-tree> && tar -x -C <fresh-tree/>" 
printf '%s\n' <frozen-merged-head> | ssh lambda10 "cat > <fresh-tree>/TREE_HEAD"
```

Then on lambda10 verify the manifest and hashes before any cell:
`sha256sum -c` against the pinned manifest SHA-256
`3aadf2e4e8708926896fff614b11b3cb1219c8e533caa2ef5b3d7009aa22e0f7` (docs/research/CORE_SCALE_MANIFEST_20261225.json),
`TREE_HEAD` equals `MANSIO_A7_HARNESS_HEAD`, and `research/core_polling`
hashes to the frozen tree above. The runner rechecks source/harness tree
hashes, clean tree, window tag, inherited A7 lock descriptor plus exclusive
FLOCK, MemAvailable, CPU affinity, and nice before creating any output.

Crash cells additionally require `claim_log_integrity` reconciliation: every
durable `(task_id, fence)` row must match its shard output, duplicates are
rejected, torn JSON is allowed only on the killed shard0 log's unterminated
final line, non-crash orphans are rejected, and crash orphans must map to
final DB rows that are `acked`.

## Pass and stop rules

The runner fails closed on wrong host/window/source/harness/affinity/nice,
missing A7 flock, MemAvailable < 6 GiB, existing/malformed/missing child
output, scan/scheduler/dump errors, gap in required dependency coverage
(non-zero intra edges, inter edges, mixed tasks), claim-hit p99 >= 8 s lease,
threads > 32/shard, sampled RSS > 8 GiB, non-drained cells, any wrong/missing/
dependency/double-ACK counter, dead letters, errors, or unexplained
claims without ACK records. Any failure stops the window and is reported as
measured; no retune, repeat, or replacement seed. Expected fault-cell stale
ACKs/reclaims are disclosed, not counted as success.

## Not claimed / next gates

This window makes no baseline-comparison, CPU-regression, superiority, 8192,
16384, resource-scaling, or general claim. Matched `mansio` comparisons
(small-N CPU/task gate and same-window interleaved baseline cells), 8192, then
16384, and separate resource-scaling/fault blocks require separate frozen
protocols and explicit coordinator windows after W1.
