# Core matched-scale window W1f — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests remain unchanged.

## Pre-launch re-pin (no W1f cell data)

Before W1f launched, main advanced via merged research PR #704 (changes only
`research/v1_scale/snugpy/**` and tests), so the frozen baseline harness tree
is re-pinned from `fd96b3f4` to
`8e7abd3f775f88c99c0ee04c8e31369604f1aa98`, candidate harness tree to
`{tree}`, and the fresh root to `core-readiness-5ca7dca5-{tree[:8]}`. Production
head/src tree are unchanged (5ca7dca5 / b6c0136f). No W1f cell ran before this
re-pin; this is a documented prospective re-freeze, not a results amendment.

## Prior outcomes and reason for W1f

- W1 (4185cac0): pre-cell RecursionError in provenance wrapper.
- W1b (3d24d33e): cell 1 non-clean 767/768, empty-project rotation starvation;
  fixed by production head 5ca7dca5 (`idle_rotation_s=1.0`).
- W1c (1e5a31ab): cell 1 drained 768/768 clean, stopped on spurious harness
  `end_reason=None`.
- W1d (f0ceaf22): 3 normal N=64 cells clean 768/768; crash cell stopped on
  periodic snapshot metrics keys (fixed by shard `initial_extra()`).
- W1e (3ac76491): 3 normal N=64 cells (seeds 20270262–64) clean 768/768; crash
  cell 1 stopped on harness `KeyError('fault_log')` because base
  `analyze_cell` output does not include `fault_log` (base `run_cell` adds it
  after analysis). Raw evidence preserved at
  `/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-fbeceb7c/`.

Harness fix in this PR: `protocol_issues` tolerates absent `fault_log` (no
KeyError); `fault_event_issues()` runs on the full post-`run_cell` result in
`_execute_cell` and requires SIGKILL+respawn for crash cells and
SIGSTOP+SIGCONT for pause cells; periodic sampler also refreshes
`dump_errors` so killed-shard snapshots carry live readiness/elastic/dump
counters (sampler already refreshed readiness/elastic). Production unchanged
from 5ca7dca5.

## Exact pins

- Production integration head: `5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9`;
  `src/mansio_v1` tree `b6c0136fd80aa199591879ad604af98ba7bb2664`.
- Baseline harness tree `research/v1_scale`:
  `8e7abd3f775f88c99c0ee04c8e31369604f1aa98`.
- Canonical harness tree `research/core_polling`: `a73d70072696d91bc5e8a2550cf13cda14da4e87`. Exact frozen
  harness head is the archived merge commit of this PR (recorded in #692 at
  W1f assignment); `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`,
  `MANSIO_A7_HARNESS_TREE == a73d70072696d91bc5e8a2550cf13cda14da4e87`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1F_20261225.json` (SHA-256
`d363956b677fb974c4ceb111f881ca64568cdd581cf2b57d2738ed26ca0f28f0`); window tag `core-readiness-20261225-w1f`; fresh seeds `20270265`,
`20270266`, `20270267`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-5ca7dca5-a73d7007/`. One `slot.sh` job,
`A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1`, no model calls.

Fixed order; stop at first non-clean cell; maximum 15 cells:

| order | N | fault | seeds | cap_s |
|---:|---:|---:|---|---:|
| 1-3 | 64 | normal | 20270265, 20270266, 20270267 | 90 |
| 4-6 | 64 | crash | 20270265, 20270266, 20270267 | 120 |
| 7-9 | 64 | pause | 20270265, 20270266, 20270267 | 120 |
| 10 | 2048 | none | 20270265 | 240 |
| 11 | 4096 | none | 20270265 | 360 |
| 12-13 | 2048 | none | 20270266, 20270267 | 240 |
| 14-15 | 4096 | none | 20270266, 20270267 | 360 |

Candidate-only (`mansio_readiness`, 8 shards, H=0, poll/min 20 ms, max
fallback 1 s, idle rotation 1.0 s, lease 8000 ms, 2 DB + 2 work workers per
shard). Same guards, reconciliation, metrics, and stop rules.

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692),
no `.git`; write `TREE_HEAD`; verify manifest SHA-256 `d363956b677fb974c4ceb111f881ca64568cdd581cf2b57d2738ed26ca0f28f0`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`, and `research/core_polling == a73d70072696d91bc5e8a2550cf13cda14da4e87`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1f \
MANSIO_A7_SOURCE_HEAD=5ca7dca5400f9413796a32ed1cb7d9dc98bf89f9 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=a73d70072696d91bc5e8a2550cf13cda14da4e87 \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1F_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-5ca7dca5-a73d7007 \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-5ca7dca5-a73d7007 -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No baseline-comparison, CPU-regression, superiority, 8192, 16384,
resource-scaling, or general claim.
