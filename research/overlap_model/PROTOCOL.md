# N2 overlapping coordination — prospective matched-control protocol

Status: **FROZEN BEFORE FORMAL DATA (2026-12-25)**.  This protocol freezes the
model, arms, cells, seeds, metrics, acceptance rules, and stop rules before any
formal cell.  It authorizes offline development tests only in this change.  No
formal lambda10/A7 run is claimed or launched here.

## 1. Hypotheses declared in advance

- **H_N2.1 (membership authority).** With durable membership enforced at the
  claim path, a non-member identity cannot claim through the public queue API;
  legitimate members claim normally.  Falsified by a non-member claim, a
  legitimate-member failure, or broken isolation.
- **H_N2.2 (durable single-flight).** Two processes sharing an agent identity
  cannot concurrently hold claims in durable mode; the process-local control
  permits the concurrent-claim baseline.  Falsified by concurrent durable
  claims, lost recovery/liveness, or failure to release/recover after a crash.
- **H_N2.3 (dependency scope).** Undeclared cross-project `requires` cannot
  silently make a task runnable; declared release-edge artifacts are required,
  verified, and scoped.  Falsified by an undeclared runnable dependency,
  blocked declared edge, bad artifact acceptance, or private-payload leak.
- **H_N2.4 (overlap interaction / matched controls).** Under balanced and
  skewed membership overlap with equal per-project capacity, enforced
  protocols maintain zero isolation violations and expected makespan/liveness
  behavior relative to matched controls.  No stable fairness/tail/throughput
  advantage over `minimal_project` is expected.  An isolation violation,
  deadlock/livelock, unmodeled interaction, or stable advantage falsifies the
  corresponding declared expectation.  A negative fairness result is retained,
  not hidden.

The existing H3 fairness result is **falsified** and remains prominent.  This
protocol does not rerun broad fairness sweeps or rewrite historical H1/H2/H3,
bursty, CPU, wait, or tail results.

## 2. Fixed workload and membership

Reuse `research/rq2_matched_baseline/workload.py` unchanged:

- 3 projects `p0,p1,p2`; base overlapping graph has 6 logical agents, each of
  degree 2 and each project of degree 4; each project pair has two agents.
- 48 tasks: 4 chains × 4 stages per project, 16 tasks/project.
- Profiles `uniform` (10/10/10/10 ms stages) and `stage_skew`
  (4/12/12/12 ms stages), 160 ms simulated work/project; deterministic hash
  oracle; no model or network calls.
- Seeds: `20261221,20261222,20261223,20261224,20261225`.
- Lease 5000 ms, max attempts 3, timeout 30 s, drain idle 200 ms; the same
  `BipartiteScheduler` and work function are used for every arm.
- Per-project active-claim capacity is 4 for the durable research arms; agent
  capacity is one by single-flight.  The core deterministic workload has no
  external oracle or paid resource.  Named `oracle`/write-admission capacity is
  covered by offline guard tests; adding a formal scarce-resource cell requires
  a prospective amendment, not an implicit change.

## 3. Arms and matched controls

| Arm | Fixed semantics |
| --- | --- |
| `enforced` | Durable membership + durable cross-process single-flight + scoped dependencies + declared resource capacities. |
| `static` | Same queue/work/capacity, but static scheduler assignments; durable membership and durable single-flight are explicitly disabled. |
| `process_local` | Durable membership/dependencies/resources, but durable single-flight disabled; this is the single-flight control against `enforced`. |
| `minimal_project` | Existing semantically matched per-project queue baseline. |
| `minimal_global` | Intentional unisolated positive control; expected membership violations, never a compliant arm. |
| `skewed` | Same six agents/projects and 48-task workload, but uneven agent degrees (3/2/2/1/2/2) with four members/project; durable enforcement is enabled. |
| `disjoint_pool` | 12 logical agents, one project each, four per project; same 48-task workload and per-project capacity.  This preserves project membership capacity but changes global worker count, so it is an isolation control, not a global-capacity equivalence claim. |

`enforced` versus `process_local` changes only durable single-flight.
`enforced` versus `static` changes durable membership and single-flight together;
the separate probes isolate those mechanisms.  No arm silently falls back to
an in-memory authority when durable enforcement is requested.

## 4. Frozen cells and caps

1. **Core matched cells:** `enforced,static,process_local,minimal_project,
   minimal_global` × `uniform,stage_skew` × the five seeds = 50 trials.
2. **Skewed overlap cell:** `skewed` × `uniform` × the five seeds = 5 trials.
3. **Disjoint control:** `disjoint_pool` × `uniform` × the five seeds = 5 trials.
4. **Guard probes:** one membership probe, process-local and durable
   cross-process single-flight probes, and one dependency/release-edge probe
   per formal window.  These are deterministic SQLite/process probes, not model
   calls.

The skewed cell is a single predeclared shape, not a new sweep.  No
supplement/bursty/unbalanced profile, broad fairness sweep, live model arm,
or additional seed is included.  The only permitted formal host is lambda10,
in one exclusive coordinator-assigned A7 window, with `A7_MAX_RUN_S` and one-job
concurrency enforced by the coordinator.  Offline X1/development runs are
labeled `offline` and cannot produce formal verdicts.

## 5. Metrics and analysis unit

The unit is `(host, profile, seed, arm)`; paired deltas use `(profile, seed)`.
Report every seed, median, paired delta, CPU, wait/tail, per-project service,
starvation, throughput, isolation violations, deadlocks/timeouts, and
starvation.  The raw task/event rows retain claim/done start and return
 timestamps so definite dependency violations are distinguished from recorder
observation overlap.  Bootstrap intervals, if added later, must be labeled
descriptive and predeclared; they are not significance tests.

Primary correctness oracle: 48/48 exact-once verified tasks, all ACKed, no
wrong/missing/duplicate/unknown completion, no done error, dead letter, or
redelivery.  `minimal_global` is evaluated for expected violations, not held to
the compliant-arm isolation requirement.

## 6. Acceptance and stop rules

- For each compliant arm (`enforced`, `process_local`, `minimal_project`, and
  `disjoint_pool`), require exact-once verification, zero isolation/correctness
  violations, all ACKed, and no timeout.  `static` is reported as a baseline,
  not as durable membership evidence.
- H_N2.1 requires the membership probe to deny non-members across reopen and
  admit members.  H_N2.2 requires zero concurrent durable claims, a positive
  process-local control, and clean recovery/liveness.  H_N2.3 requires all
  dependency probe checks to pass.
- H_N2.4 requires clean compliant trials and the expected positive-control
  violations.  A stable enforced advantage is defined before analysis as
  `wait_p95 < 0`, `max_project_starvation_gap < 0`, and `tasks_per_s > 0` in
  **every** paired cell versus `minimal_project`; if observed, report it as an
  unexpected falsification of the no-stable-advantage expectation.
- Stop the formal job on the first non-clean compliant trial, infrastructure
  error, deadlock, or window-cap expiry.  Preserve the partial raw artifact and
  mark the cell failed; do not silently rerun or tune.  Expected
  `minimal_global` violations do not stop the job.
- No post hoc metric rescue.  Any metric derived after data is labeled post hoc
  and the original verdict remains unchanged.

## 7. Formal execution and raw layout

The coordinator must assign the A7 window before either command uses `--formal`.
Both entry points refuse a non-lambda10 host or a missing window identifier.
No command in this change launches a model, allocates a window, or uses rates.

```bash
# Run only in the assigned lambda10/A7 window; one job, bounded externally.
PYTHONPATH=src:. python3 research/overlap_model/probe.py \
  --formal --a7-window "$A7_WINDOW" \
  --out research/overlap_model/results/<host>/probes.json
PYTHONPATH=src:. python3 research/overlap_model/runner.py \
  --formal --a7-window "$A7_WINDOW" \
  --seeds 20261221,20261222,20261223,20261224,20261225 \
  --profiles uniform,stage_skew \
  --arms enforced,static,process_local,minimal_project,minimal_global \
  --out research/overlap_model/results/<host>/raw.json
# Separate skewed and disjoint controls use --profiles uniform --arms skewed
# and --arms disjoint_pool, respectively.
PYTHONPATH=src:. python3 research/overlap_model/analyze.py \
  --raw research/overlap_model/results/<host>/raw.json \
  --probe research/overlap_model/results/<host>/probes.json \
  --out research/overlap_model/results/<host>/summary.json \
  --preregistration-commit "$FROZEN_COMMIT" --checksums
```

Raw JSON includes source commit/dirty state, command, script SHA-256 map, host,
configuration, membership graphs, all trials/tasks/events/metrics, and probe
results.  `summary.json` contains per-host and across-host N2 verdicts plus the
retained historical H3 reference.  `SHA256SUMS` covers raw, probe, and summary
files.  Formal artifacts are not present in this change; an offline smoke
artifact, if present, is explicitly labeled `offline` and has `not_run` formal
verdicts.

## 8. Preservation and handoff

Keep `docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md` and
`research/rq2_matched_baseline/` unchanged.  Hand the model, protocol, PR, and
any blockers to Paper I coordination (#723).  The paper-rewrite track remains
the sole writer of manuscript changes.
