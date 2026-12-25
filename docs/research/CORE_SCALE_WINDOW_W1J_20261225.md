# Core matched small-N CPU/task gate W1j — frozen before data, 2026-12-25

Status: **prospective; no formal cell has been executed or queued for this
window**. Earlier window records/manifests and all raw evidence remain
unchanged and preserved. This is the shared Core #692 / N3 #726 small-N
baseline/CPU gate.

## Purpose and prior context

W1g (`6ea0c15b`), W1h2 (`41c85a06`), and W1i (`47eac7fd`) established
candidate-only completion/scale evidence at N=2048/4096/8192/16384 logical
agents (all clean; raw preserved under
`/var/tmp/pding/a7/raw/core-readiness-*`). They made no matched baseline,
CPU/task, or superiority claim. The frozen protocol (`PROTOCOL.md`) requires
a separate small-N diagnostic/CPU gate: interleaved `mansio` and
`mansio_readiness`, N=128/256, H=0, three fresh seeds, fixed 12 CPUs. The
original X3 CPU limit (1.10×) and the #656 failure (measured small-N CPU/task
regression 2.1–2.3× on an earlier head) remain; this protocol grants no
waiver. The candidate intentionally replaces thread-per-agent idle execution
with asyncio logical agents; this is the declared comparator, not an isolated
polling-only comparison. No paid budget, no live models; lambda10 A7 only.

## Exact pins

- Production integration head: `c360c3f16908e9efd1068abcb144003623a09598`;
  `src/mansio_v1` tree `2c0d62b0fa3f79e543313929b0857a1e8b46d333` (#718
  ElasticScheduler baseline-parity ACK lock retry; Mailbox default 10 s
  timeout, lease 8000 ms unchanged).
- Baseline harness tree `research/v1_scale`:
  `2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`.
- Canonical harness tree `research/core_polling`:
  `bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.
- Exact execution harness head: the archived merge commit of this W1j freeze
  PR (recorded in #692 at assignment). This freeze PR changes only
  `docs/research/`; no pinned code/harness tree changes.
  `MANSIO_A7_HARNESS_HEAD == TREE_HEAD`, and
  `MANSIO_A7_HARNESS_TREE == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`.

## Window, cells, and bound

Manifest: `docs/research/CORE_SCALE_MANIFEST_W1J_20261225.json` (SHA-256
`ff341fa9663d038fb42f656e2bf22380beaca84f28826528209379b37354c3f0`); window tag
`core-readiness-20261225-w1j`; fresh seeds `20270280`, `20270281`,
`20270282`; fresh output root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1j/`. One `slot.sh`
job, `A7_MAX_RUN_S=5400`, `ulimit -n 65536`, cores 0-11, nice 10, gate
`MANSIO_V1_LOCAL_WRITE_ADMISSION=1` (applied to both arms through the same
production `MansioSystem` queue path), no model calls.

Fixed order; stop at first non-clean cell; maximum 12 cells. Within each
(N, seed) pair the arms are interleaved adjacent (`mansio` then
`mansio_readiness`); arms are not pooled across N:

| order | N | seed | arm | cap_s |
|---:|---:|---:|---|---:|
| 1 | 128 | 20270280 | mansio | 240 |
| 2 | 128 | 20270280 | mansio_readiness | 240 |
| 3 | 128 | 20270281 | mansio | 240 |
| 4 | 128 | 20270281 | mansio_readiness | 240 |
| 5 | 128 | 20270282 | mansio | 240 |
| 6 | 128 | 20270282 | mansio_readiness | 240 |
| 7 | 256 | 20270280 | mansio | 480 |
| 8 | 256 | 20270280 | mansio_readiness | 480 |
| 9 | 256 | 20270281 | mansio | 480 |
| 10 | 256 | 20270281 | mansio_readiness | 480 |
| 11 | 256 | 20270282 | mansio | 480 |
| 12 | 256 | 20270282 | mansio_readiness | 480 |

Common cell config: H=0, 8 shards, uniform arrival, `poll_s=0.02`, lease
8000 ms, work mean 2.0 s, window 20.0 s, no fault. `mansio_readiness` adds
explicit `db_workers=2`, `work_workers=2`, `readiness_max_interval_s=1.0`,
`max_inflight=128` (cell IDs include `-db2-w2-r1-i128-lwa1`). `mansio` cells
are base `Cell` (`-k8-nofault-...`) using the frozen thread-per-agent shard.
`cap_s` is measured from t0; t0 includes base stagger `5+n/24` (~10 s at
N=128, ~16 s at N=256). Expected total ~12–20 min inside 5400 s.

## Primary metric and predeclared gate

Primary metric is `resources.cpu_per_verified_task_ms` (shard CPU seconds per
verified task) from each cell. Report every seed and pair; for each N compute
the median across the three seeds for each arm and the ratio
`median(candidate) / median(baseline)`. **Pass criterion (predeclared):**
all 12 cells clean (drained, all tasks verified, zero wrong/missing/
dependency/double-accept/errors/dead, valid coverage/output/claim logs, no
resource-guard breach, claim-hit p99 < 8 s lease) AND the candidate/baseline
median CPU/task ratio ≤ 1.10 at both N=128 and N=256. If either N exceeds
1.10×, record the gate FAILED with all seeds and metrics; do not retune,
repeat, or replace seeds, and grant no waiver. Also report throughput,
peak-5s, wall, claim/done and ready-wait p50/p95/p99, RSS, threads,
producer lag, `host_cpu_limited`, and all cell errors for transparency.
Any non-clean cell stops the window immediately and is reported as measured.

## Archive, verification, and command shape

Create a fresh archive from the exact frozen merged head (recorded in #692 at
assignment), no `.git`, at `/var/tmp/pding/a7/trees/core-w1j-<execution-head8>`;
write `TREE_HEAD`; verify manifest SHA-256
`ff341fa9663d038fb42f656e2bf22380beaca84f28826528209379b37354c3f0`,
`TREE_HEAD == MANSIO_A7_HARNESS_HEAD`,
`research/core_polling == bb84e2696228ab20d0330a01cf0e0ba3d046fa6d`,
`research/v1_scale == 2c081ac4c58c8e67b88df1c2b2cf6e02d1a9b9b7`, and
`src/mansio_v1 == 2c0d62b0fa3f79e543313929b0857a1e8b46d333`.

```
MANSIO_V1_LOCAL_WRITE_ADMISSION=1 PYTHONPATH=src:. PYTHONDONTWRITEBYTECODE=1 \
MANSIO_A7_WINDOW_GO=core-readiness-20261225-w1j \
MANSIO_A7_SOURCE_HEAD=c360c3f16908e9efd1068abcb144003623a09598 \
MANSIO_A7_HARNESS_HEAD=<exact archived merge commit> \
MANSIO_A7_HARNESS_TREE=bb84e2696228ab20d0330a01cf0e0ba3d046fa6d \
exec taskset -c 0-11 nice -n 10 /homes/pding/ml_lab/envs/pyco/bin/python3.12 \
  -m research.core_polling.runner matrix \
  --manifest docs/research/CORE_SCALE_MANIFEST_W1J_20261225.json \
  --out /var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1j \
```
inside archived tree via `/var/tmp/pding/a7/slot.sh
core-readiness-c360c3f1-bb84e269-w1j -- bash -c ...` with `ulimit -n 65536`.

## Not claimed / next gates

No scale-superiority or general claim; this is the small-N CPU/task gate
shared with N3 #726. Matched scale baseline, resource scaling, factorial
readiness/elastic ablation (needs separate Core-owned harness arms after N3
protocol), max_inflight/write-admission sweep, fault/tail blocks, and
promotion/limits remain separate frozen gates/windows. Paper I manuscript
edits remain with paper-rewrite only.

## Post-run outcome (added after W1j ended, 2026-12-25)

Docs-only record; frozen manifest, pins, archive, and raw evidence unchanged.
W1j ended at 2026-12-25T18:28:55Z UTC with slot `rc=0`, 12/12 cells clean
(stop rule never triggered). Execution head `48f347ca`; archive
`/var/tmp/pding/a7/trees/core-w1j-48f347ca`; raw root
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1j` (12 cell JSONs;
concatenated SHA-256
`70e2a6b5cd06e888cf655911cc8dddd2acbb8bdb506aa528ec6d9b2f24476511`).

**Predeclared small-N CPU/task gate: FAILED.** All 12 cells were
correctness-clean (drained, all verified, zero errors/wrong/missing/
dependency/double-accept/dead; claim logs intact; `host_cpu_limited=false` in
every cell), but both N values exceeded the predeclared 1.10× median
candidate/baseline limit:

| N | arm | CPU/task per seed (ms) | median (ms) | throughput (tps) | RSS (MiB) | verified |
|---:|---|---|---:|---|---|---:|
| 128 | mansio | 15.007 / 16.990 / 13.807 | 15.007 | 43.7–48.5 | 298–300 | 1536 |
| 128 | mansio_readiness | 30.216 / 27.167 / 29.691 | 29.691 | 39.9–44.7 | 310–313 | 1536 |
| 256 | mansio | 12.648 / 15.741 / 13.346 | 13.346 | 90.3–93.4 | 357–361 | 3072 |
| 256 | mansio_readiness | 36.140 / 35.587 / 35.870 | 35.870 | 85.5–87.6 | 321–322 | 3072 |

- Median ratios candidate/baseline: N=128 **1.978×**, N=256 **2.688×**; both
  exceed 1.10×. This reproduces the magnitude of the prior #656 2.1–2.3×
  small-N CPU/task regression on the current merged head and preserves the
  original failed X3 verdict. No waiver, retune, repeat, or promotion claim.
- Candidate scale evidence remains candidate-only (W1g N2048/4096, W1h2 N8192,
  W1i N16384 all clean); matched scale baseline, resource/factorial cost model
  (N3 #726), fault/tail blocks, and promotion/limits remain separate gates.
- Raw evidence preserved; W1j is the shared #692/#726 small-N CPU gate.
