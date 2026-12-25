# N3 prospective per-verified-task CPU cost model

Status: **prospective; no N3 formal cell has been executed or queued**. This is
the H_N3.1 protocol for Paper I #726. Logical agents are not real models.
The lifecycle-accounting clarification below is prospective and precedes N3
data; it does not change Core's existing metric definitions or schema version.
Core owns `research/core_polling`, `research/v1_scale`, and `src/mansio_v1`;
N3 owns only this document, `N3_*`, and `research/scale_analysis/**`.

## Preserved shared result

Core W1j is the shared small-N CPU gate, not an N3 rerun. Its 12/12 cells were
correctness-clean, but the predeclared 1.10x CPU/task gate **FAILED**: arm-median
ratios were 1.9784925x at N=128 and 2.6877161x at N=256. Raw root:
`/var/tmp/pding/a7/raw/core-readiness-c360c3f1-bb84e269-w1j`. Preserve the
negative result. W1j predates the `n3_cost` export below and is context only;
it is not pooled into calibration, held-out validation, or a superiority claim.

## Unit, components, and exhaustive accounting

For each clean cell and each component `j`, export

```
c_j = component CPU seconds attributed to shard/producer/parent work / verified_tasks
```

in **milliseconds per verified task**. The six required components are:

| component | attributable work |
|---|---|
| `idle` | CPU actually spent waiting for readiness, arrival, dependencies, or available workers; lifecycle/bootstrap/coordination CPU is never assigned here. |
| `readiness` | ReadinessHub scans, SQL lookups/parsing, hint handling, and notification work. |
| `dispatch` | claim polling/submission, scheduler queueing, wakeups, worker dispatch, and harness/worker dispatch bootstrap+coordination. This includes interpreter startup/import, periodic/final dump serialization, sampler/harness setup, and the parent monitor loop/sampling. |
| `txn` | result fetch, ACK/release transactions, commits, and mailbox writes. |
| `dependency` | dependency readiness/result dependency resolution not already counted in `txn`. |
| `recovery` | stale fencing, reclaim/replay, lock retry, pause/crash recovery, and related cleanup. |

Instrumentation starts at the earliest module entry and covers the full process
lifecycle. Regions are disjoint and exhaustive: interpreter startup/import,
periodic/final dump serialization, sampler/harness setup, and parent
monitor-loop/sampling CPU are lifecycle dispatch work, never idle or zero.
Producer durable enqueue/write CPU is included in `txn`; producer
arrival/enqueue dispatch CPU is included in `dispatch`. Garbage-collection and
other CPU time remain inside the region executing when they occur; they are not
a separate unaccounted bucket.

The reconciliation object separately reports shard, producer, and parent-monitor
CPU per verified task, plus the producer write/arrival subset. A separate optional
top-level `n3_cost.lifecycle` diagnostic reports `cpu_ms_per_verified_task` (the lifecycle
subtotal), `startup_import` (including sampler/harness setup), `dump_serialization`,
and `parent_monitor`. The reconciliation object retains exactly its five existing
keys; unknown extra top-level `n3_cost` diagnostics are tolerated. Lifecycle CPU is a subset
of `dispatch`, not an additional component. Analysis reports dispatch with and
without this subtotal as a sensitivity diagnostic; it never subtracts lifecycle
CPU from Core's existing metrics. The six components sum to shard+producer+parent
within 0.001 ms/task; shard+producer reconciles to Core's unchanged
`resources.cpu_per_verified_task_ms` within 0.001 ms/task.
`unattributed_cpu_ms_per_verified_task` must be exactly zero. Missing, negative,
non-finite, or unattributed CPU is invalid; it is never silently labeled zero or
idle. Parent monitor CPU is included explicitly, not hidden or discarded.

## Axes and arm identity

Every cell exports the exact `n3_cost` object specified in
`docs/research/N3_PROTOCOL.md`. At minimum the analysis axes are:

- registered N (`cell.n`) and active N (distinct logical agents claiming work);
- overlap (`claimed_simultaneous_max / registered_n`), mean ready tasks, and
  arrival mode (`uniform`, `bursty`, or `skewed`);
- history per agent, physical CPU cores, shard count, DB workers, work workers,
  and bounded in-flight limit (`null` when not applicable);
- fault-event count and explicit readiness/elastic/local-write-admission flags.

`registered_n` is never substituted for `active_n`. Resource and admission axes
are experimental factors, not silently retuned defaults.

## Frozen fit and validation rule

The offline analyzer standardizes non-intercept features using calibration
statistics only and fits ridge linear models (ridge=1.0) independently for each
of the six components and for ready-wait p99. Features are log1p registered N,
active N, ready tasks, CPU cores, DB workers, work workers, shards and
max-inflight (null maps to zero only in this declared numeric encoding),
overlap, history and fault count, two arrival indicators, and the readiness and
elastic indicators. CPU predictions are clipped at zero. No held-out outcome is
used for feature selection, scaling, coefficients, or tolerance amendment.

The split is explicit cell-ID membership in the window manifest; all seeds of a
configuration stay in the same partition. Before seeing outcomes, require at
least 48 calibration cells and 24 held-out cells spanning every declared axis.
The held-out acceptance rule is:

1. median absolute percentage error (MAPE) of total CPU <=20%, maximum cell
   APE <=35%, and Spearman rank correlation >=0.90;
2. median component APE <=25% for every component with positive observed CPU;
3. ready-wait-p99 MAPE <=35%.

Ties use average ranks. Zero-observation components are reported separately and
do not receive a fabricated error. Failure of any rule falsifies H_N3.1 for this
head; preserve the result and amend only prospectively. Report every seed and
component, not only a pooled median.

## Controls and interpretation

H_N3.2 uses the 2x2 arms `mansio` (off/off), `mansio_elastic_only` (off/on),
`mansio_readiness_only` (on/off), and `mansio_readiness` (on/on), matched by N,
seed, workload, resources, host, and cap. Main effects and interaction are
reported per seed for throughput, CPU/task, and ready-wait p99. A main effect is
detectable at >=10% of the off/off baseline; additive combined-arm explanation
requires interaction <=10% of baseline. Correctness invariants must remain clean.

H_N3.3 reports bounded `max_inflight` and opt-in local write admission as a
tradeoff envelope. It selects no default. H_N3.4 reports one-factor resource
changes and interleaved semantic-equivalent `mansio` comparisons separately.
Candidate-only cells cannot support comparative or superiority claims.
