# N3 prospective execution and evidence protocol

Status: **engineering specification only; no launch or A7 assignment**. The
lifecycle-accounting clarification is prospective, precedes N3 data, and does
not change Core metric definitions or the schema version. Formal
runs require lambda10 through `/var/tmp/pding/a7/slot.sh`, one exclusive
coordinated A7 window, exact archived heads, fresh output roots, and a frozen
manifest. No models, paid fallback, local formal substitute, rates, or secrets.
Stop at the first non-clean cell; never retry, repeat-to-pass, retune mid-window,
or overwrite raw evidence.

## Ownership and required Core change

N3 may not edit `research/core_polling`, `research/v1_scale`, or
`src/mansio_v1`. Core must first land and CI-test the minimal factorial arms and
`n3_cost` export described here under a separately frozen head. N3's offline
analyzer consumes only merged Core JSON; it does not emulate a missing arm or
counter. Exact production, baseline, Core harness, workload/oracle, archive,
window tag, output root, and manifest hashes must be filled in a new window
freeze record before assignment. Pin-only PR #742 merged at `b07190c941f46910d8116918cdc54840a73bf867`;
its exact source pins are `2816290b82903cfd32aa70fa558e8bc636d245c8` / `9a42e2171f8ddb2210fe74b96d6255a4355b830d` /
`b867f9c00e496d1c20ec6e0667626851bb91e2b8`, and the assigned candidate harness head/tree are
`b07190c941f46910d8116918cdc54840a73bf867` / `cc763f019fd3966b709c2323cfe0cebac3007c63`.
The N3A window record and manifest are frozen pending a non-overlapping A7 assignment; N3 does not
edit Core. Because the assigned Core head predates the N3-owned window files, the archive must
overlay only those N3-owned files and record their hashes while preserving the assigned Core trees.


The four factorial arms are exactly:

| arm | ReadinessHub | ElasticScheduler | role |
|---|---|---|---|
| `mansio` | off | off | off/off and semantic-equivalent thread-per-agent baseline |
| `mansio_elastic_only` | off | on | factorial |
| `mansio_readiness_only` | on | off | factorial |
| `mansio_readiness` | on | on | combined candidate |

The baseline remains the frozen Stage-A public L1 contract, workload, oracle,
seeds, config, and host window. It is not pooled with candidate-only historical
W1g/W1h2/W1i results. For factorial cells, Core must implement and export the
same effective `max_inflight` bound in all four arms, including off/off; a null
baseline bound makes that factorial group incomplete rather than silently
ignoring the axis. Non-factorial semantic-baseline cells may use null.

## Exact minimal Core-owned merged-cell schema

Each merged Core result must contain `cell`, `cell_id`, `counts.verified`,
`protocol_clean`, `resources.cpu_per_verified_task_ms`, `ready_wait_ms.p99`,
`backlog.ready_mean`, `backlog.claimed_max`, `concurrency`, `recovery`, and the
following object. Unknown additional diagnostics are allowed but are not N3
inputs.

```json
{
  "schema_version": 1,
  "verified_tasks": 1536,
  "arm": {
    "readiness": true,
    "elastic": true,
    "local_write_admission": false
  },
  "axes": {
    "registered_n": 128,
    "active_n": 128,
    "overlap": 0.25,
    "ready_tasks": 12.5,
    "arrival": "uniform",
    "history": 0,
    "cpu_cores": 12,
    "shards": 8,
    "db_workers": 2,
    "work_workers": 2,
    "max_inflight": 128,
    "faults": 0
  },
  "cpu_ms_per_verified_task": {
    "idle": 1.0,
    "readiness": 2.0,
    "dispatch": 3.0,
    "txn": 4.0,
    "dependency": 5.0,
    "recovery": 6.0
  },
  "total_cpu_ms_per_verified_task": 21.0,
  "reconciliation": {
    "shard_cpu_ms_per_verified_task": 12.0,
    "producer_cpu_ms_per_verified_task": 6.0,
    "parent_monitor_cpu_ms_per_verified_task": 3.0,
    "producer_write_arrival_cpu_ms_per_verified_task": {
      "write_txn": 1.0,
      "arrival_dispatch": 0.5
    },
    "unattributed_cpu_ms_per_verified_task": 0.0
  },
  "lifecycle": {
    "cpu_ms_per_verified_task": 2.0,
    "startup_import": 0.8,
    "dump_serialization": 0.7,
    "parent_monitor": 0.5
  },
  "ready_wait_p99_ms": 100.0
}
```

`active_n` counts distinct agents claiming at least one task; `overlap` is
`claimed_simultaneous_max / registered_n`; `ready_tasks` is the mean of Core's
ready series; `history` is history per agent; `faults` counts fault-log events.
`max_inflight` is a positive integer or JSON `null` when unbounded/not
applicable; factorial groups require equal non-null values. All numeric measurements must be finite and nonnegative except that
`overlap` must be in [0,1]. `verified_tasks` must equal `counts.verified` and be
positive. Component sum and total must agree within 0.000001 ms/task. Shard plus
producer CPU must agree with Core's CPU/task within 0.001 ms/task; shard plus
producer plus parent-monitor CPU must agree with the six-component total within
0.001 ms/task. Producer write CPU is a subset of `txn`, arrival CPU a subset of
`dispatch`, and their sum cannot exceed producer CPU. `unattributed_cpu_ms_per_verified_task`
must be exactly zero. Instrumentation begins at the earliest module entry and
partitions shard+producer+parent CPU exhaustively. Interpreter startup/import,
periodic/final dump serialization, sampler/harness setup, and parent
monitor-loop/sampling CPU are `dispatch` lifecycle work, never idle/zero.
Producer durable write CPU is in `txn`; producer arrival dispatch CPU is in
`dispatch`; GC/CPU remains in the executing region. Top-level `n3_cost.lifecycle`
is an optional additive diagnostic with `cpu_ms_per_verified_task`,
`startup_import` (including sampler/harness setup), `dump_serialization`, and
`parent_monitor`. Its `cpu_ms_per_verified_task` subtotal equals the three subparts
within 0.001 ms/task, is included in `dispatch`, and is reported separately and
as a dispatch sensitivity alongside the unadjusted dispatch value. Existing
Core metrics, including `resources.cpu_per_verified_task_ms`, are unchanged.
`reconciliation` retains exactly its five schema-v1 keys; lifecycle diagnostics
are not inserted there. Unknown extra top-level `n3_cost` diagnostics are tolerated.
New formal cells must include top-level lifecycle diagnostics;
the offline reader remains
backward-compatible with schema-v1 JSON that predates this clarification, but
marks lifecycle sensitivity unavailable rather than inventing zeros. The analyzer
rejects malformed or unreconciled exports rather than inferring zeros.

## Frozen cell plan

Common controls: 12 CPUs (`taskset -c 0-11 nice -n 10`), eight shards unless a
resource block explicitly varies shards, lease 8000 ms, FULL WAL,
`synchronous=FULL`, H=0 unless the history axis explicitly varies it, work mean
2.0 s, window 20.0 s, poll 20 ms, `max_inflight=128` except explicitly varied calibration/admission blocks, local write
admission off unless its block explicitly enables it, stop-on-first-non-clean. Caps include
the base stagger. Every formal cell uses a fresh seed and a fresh output root.

The following is the frozen **cell template**, not permission to launch. The
window freeze record must instantiate it with the exact Core head and list every
resulting cell ID before slot assignment.

| block | cells per seed | N / factors | seeds | cap per cell (s) | stop/escalation |
|---|---:|---|---|---:|---|
| N3A calibration | 4 arms x 2 N | N=128,256; combined vs baseline interleaved | 20270300-02 | 240,480 | all clean before N3B; W1j remains separate negative context |
| N3A axis calibration | 1 combined arm x 8 configurations | N=512; six arrival uniform/bursty/skewed x history 0/20 combinations, plus uniform/H=0 at max_inflight=64 and 256 | 20270303-05 | 600 | clean; no outcome-based configuration selection |
| N3A held-out | 4 arms x 2 configurations | N=1024; arrival uniform and bursty; history 0 | 20270306-08 | 900 | clean; locked before outcomes |
| N3B factorial | 4 arms x 2 N | N=256,1024; all other factors matched | 20270310-12 | 480,900 | clean at N=256 before N=1024 |
| N3C admission | combined arm x 6 configurations | N=1024; max_inflight=32,64,128,256; then local write admission off/on at max_inflight=128 | 20270314-16 | 900 | report envelope; no default selected |
| N3C resources | combined + baseline x 4 one-factor blocks | N=1024; db_workers=1/2/4, work_workers=1/2/4, shards=4/8, affinity=4/12 CPUs | 20270318-20 | 900 | one factor per labeled block; interleaved baseline |
| N3D recovery | combined and baseline x crash/pause | N=256; fresh fault cells | 20270322-24 | 480 | X1/X4 correctness and durable-log reconciliation mandatory |

The N3A window contains 48 calibration cells (24 small-N factorial + 24 axis) and
24 held-out cells, satisfying the model's minimum counts. Exact IDs and the explicit
split are in `N3_MANIFEST_20261225.json` and `N3_SPLIT_20261225.json`; no random
split is permitted. Later blocks require separate manifests/splits. Additional
calibration coverage for CPU/workers/faults must be explicitly planned before
claiming H_N3.1 validation across all axes; N3A does not claim it. CPU affinity is
not executable under Core's fixed 12-CPU formal guard and requires a separate Core
amendment/window. N3A was launched at 2026-12-25T21:27:11Z under window
`core-readiness-20261225-n3a` and stopped rc=1 at 22:26:19Z with 48/72 clean cells plus
cell 49 `harness_error`; see `docs/research/N3_OUTCOME_20261225.md`. Coord-core's
read-only evidence copy has 1,869 `SHA256SUMS` entries; its manifest SHA-256 is
`cc4db80a4fd401640f84e90f16b56fb8abe91d10bc43c07f5a2fde2c28b92be5` (all entries
verified with rc=0).

## Post-run outcome records

N3A's preserved failure and feasibility assessment are in
`docs/research/N3_OUTCOME_20261225.md`. The outcome does not alter the frozen N3A
manifest, authorize a retry, or validate H_N3.1.

## Acceptance and output files

All cells must be drained and fully verified with zero wrong/missing/dependency/
double-accepted/unexpected-error/dead results, valid output and claim-log
reconciliation, and no guard breach. `host_cpu_limited`, infeasible early stops,
and every invalid cell are disclosed. Preserve raw JSON, child outputs, claim
logs, logs, manifest, slot record, and `SHA256SUMS`.

N3-owned files are exactly:

- `docs/research/N3_COST_MODEL.md`
- `docs/research/N3_PROTOCOL.md`
- `docs/research/N3_WINDOW_*.md`, `docs/research/N3_MANIFEST_*.json`, and
  `docs/research/N3_SPLIT_*.json` when a window is actually frozen
- `docs/research/N3_OUTCOME_*.md` for preserved post-run outcomes; these do not amend
  frozen cells or turn incomplete evidence into a validation
- `docs/research/N3_CALIBRATION_DESCRIPTIVE_*.json` and `.md` for bounded calibration-only
  descriptive artifacts with no held-out or H_N3.1 claim
- `docs/research/N3_AMENDMENT_N256_*.md`, `N3_WINDOW_N256_*.md`,
  `N3_MANIFEST_N256_*.json`, and `N3_SPLIT_N256_*.json` for the prospective N=256
  configuration-held-out amendment; these do not authorize launch
- `docs/research/N3_POST_FREEZE_PIN_*.md` for the separate post-merge execution-head/tree
  record required before any N=256 A7 assignment
- `docs/research/N3B_FULL_ANALYSIS_*.json` and `docs/research/N3B_OUTCOME_*.md` for bounded
  N=256 fit/validation artifacts and outcomes; these preserve negative results and do not
  authorize launch or broader claims
- `research/scale_analysis/__init__.py`, `analysis.py`, `__main__.py`
- `research/scale_analysis/tests/test_analysis.py`

After a merged Core window, run offline only:

```
python -m research.scale_analysis RAW_ROOT --split SPLIT_JSON --output N3_SUMMARY.json
```

The analyzer emits cost validation, per-seed factorial effects, admission
in-flight envelope, and one-factor resource table. Resource rows retain the arm
and all dynamic axes in their matching key; if dynamic conditions differ, they
are not presented as a matched one-factor comparison. The analyzer performs no
network or live execution and writes no result into the raw root.

For the preserved N3A calibration subset only, use a **separate 48-cell directory**
(or an explicit declared-ID view), never the 49-cell raw/evidence root, and opt in:

```
python -m research.scale_analysis CALIBRATION_48_ROOT \
  --split docs/research/N3_SPLIT_20261225.json \
  --calibration-only --output N3_CALIBRATION_DESCRIPTIVE.json
```

This mode requires exactly the 48 declared clean calibration IDs and emits only
per-cell/grouped descriptive tables and hashes with scope
`calibration_only_descriptive_no_held_out_no_H_N3.1_claim`. It performs no fitting,
MAPE/Spearman, held-out prediction, H_N3.1/H_N3.2 verdict, or superiority claim.
The 49-cell root, missing/extra IDs, and duplicate IDs are rejected; the default
full-analysis path is unchanged.
