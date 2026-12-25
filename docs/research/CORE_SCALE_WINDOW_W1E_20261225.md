# Core matched-scale window W1e — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests remain unchanged.

## Prior outcomes and reason for W1e

- W1 (4185cac0): pre-cell RecursionError in provenance wrapper.
- W1b (3d24d33e): cell 1 non-clean 767/768, empty-project rotation starvation;
  fixed by production head 5ca7dca5 (`idle_rotation_s=1.0`).
- W1c (1e5a31ab): cell 1 drained 768/768 clean, stopped on spurious harness
  `end_reason=None`; fixed before W1d.
- W1d (f0ceaf22): N=64 normal seeds 20270259–61 all protocol_clean=True
  768/768; crash seed 20270259 stopped at harness output validation
  (`candidate metrics missing: shard0.out.json`) because the SIGKILLed
  shard0's last periodic dump lacked the candidate metrics keys
  (`dump_errors`, readiness/elastic placeholders). Evidence preserved at
  `/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-e0db7fbf/`.

Harness fix in this PR: candidate shard initializes the complete periodic
snapshot metrics shape (`readiness={"scan_errors": 0}`,
`elastic={"errors": 0}`, `dump_errors=[]`) via `initial_extra()`, and
`validate_output_files` keeps strict key and counter checks (no missing-key weakening); final shutdown dump still writes
full counters. Production is unchanged from 5ca7dca5.

## Exact pins

- Production integration head: `5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9`;
  `src/mansio_v1` tree `b6c0136fd80aa199591879ad604af98ba7bb2664`.
- Baseline harness tree `research/v1_scale`:
  `fd96b3f451a9870a1a08b8dcec103544c25b8308`.
- Canonical harness tree `research/core_polling`: `fbeceb7cc8ad2a1d89646dc8377414a6dbdfab12`. Exact frozen
  harness head is the archived merge commit of this PR (recorded in #692 at
  W1e assignment); `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`,
  `MANSIO_A7_HARNESS_TREE == fbeceb7cc8ad2a1d89646dc8377414a6dbdfab12`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1E_20261225.json` (SHA-256
`72d06743fda3ad7252b4c0bfebdcb39c1c56af7e22e3fc66c3f3e866d582f805`); window tag `core-readiness-20261225-w1e`; fresh seeds `20270262`,
`20270263`, `20270264`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-fbeceb7c/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270262, 20270263, 20270264 | 90 |
| 4-6 | 64 | crash | 20270262, 20270263, 20270264 | 120 |
| 7-9 | 64 | pause | 20270262, 20270263, 20270264 | 120 |
| 10 | 2048 | none | 20270262 | 240 |
| 11 | 4096 | none | 20270262 | 360 |
| 12-13 | 2048 | none | 20270263, 20270264 | 240 |
| 14-15 | 4096 | none | 20270263, 20270264 | 360 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, 2 DB + 2 work workers per
shard). Same guards, reconciliation, metrics, and stop rules.

## Archive and pre-run verification

```
git archive --format=tar <frozen-merged-head> | ssh lambda10 \
  "test ! -e <fresh-tree> && mkdir -p <fresh-tree> && tar -x -C <fresh-tree>"
printf '%s\n' <frozen-merged-head> | ssh lambda10 "cat > <fresh-tree>/TREE_HEAD"
```
Verify manifest SHA-256 `72d06743fda3ad7252b4c0bfebdcb39c1c56af7e22e3fc66c3f3e866d582f805`, `TREE_HEAD == MANSIO_A7_HARNESS_HEAD`, and
`research/core_polling == fbeceb7cc8ad2a1d89646dc8377414a6dbdfab12` before cells.

## Command shape

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1e \
MANSIO_A7_SOURCE_HEAD=5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=fbeceb7cc8ad2a1d89646dc8377414a6dbdfab12 \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1E_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-5ca7dca5-fbeceb7c \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-5ca7dca5-fbeceb7c -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim.
