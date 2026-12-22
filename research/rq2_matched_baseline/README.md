# RQ2 deterministic matched baseline — balanced membership, equal capacity

Status: **已完成 / 已验证 (bounded deterministic experiment; Buttercup run and
Monolith replication on frozen commit `e5f75a0318d890038df36bd9c9695d02cf686df7`,
source_dirty=false; independent review pending).** No paid model or network
calls were used. Existing `research/overlap_fairness`, `model_overlap`,
`overlap_contention`, and `overlap_arrival_skew` artifacts are unchanged.

Protocol and audit: `PREREGISTRATION.md`, `docs/research/RQ2_OVERLAP_FAIRNESS_AUDIT.md`.
Membership graph: regular 6 agents × 3 projects (every agent degree 2, every
project degree 4, each project pair has 2 agents; seed-shuffled but always
regular). Workloads: 48 tasks (16/project, 160 ms simulated work/project) for
`uniform` (10/10/10/10 ms stages) and `stage_skew` (4/12/12/12 ms stages).
Protocols: `minimal_project`, `fair_sqlite`, `mansio` (compliant) and
`minimal_global` (unisolated positive control), same scheduler/work/lease.

## Hypothesis verdicts (predeclared decision rules)

| Hypothesis | Buttercup | Monolith | Evidence |
| --- | --- | --- | --- |
| **H1** correctness/isolation | **supported** | **supported** | 60/60 compliant trials (3 protocols × 5 seeds × 2 profiles/host) verified 48/48 exact once, 0 isolation violations, 0 correctness violations; `minimal_global` had membership violations in 10/10 trials/host (cross-project claims 150 BC / 190 MO; requested-project mismatches 315 BC / 334 MO) |
| **H2** balanced service/liveness | **supported** | **supported** | Every compliant trial: each project 16/48 verified service completions (share 0.3333), zero-work agents 0; observed max per-project starvation gap max 36.4 ms BC / 23.4 ms MO, below preregistered 100 ms uniform / 120 ms stage_skew thresholds |
| **H3** Mansio vs `minimal_project` | **falsified** | **falsified** | Median paired deltas (Mansio − minimal_project, 10 paired cells/host): max per-project starvation gap +2.25 ms BC [−1.06, 3.79], +0.47 ms MO [−0.57, 2.31]; wait p95 +4.17 ms BC [−4.66, 7.00], +0.22 ms MO [−3.90, 4.20]; throughput −3.22 tasks/s BC [−8.43, 1.86], −2.17 MO [−5.16, 0.81]. Sign conditions (starvation<0, wait_p95<0, throughput>=0) not met on either host |

## Per-host medians (10 trials/protocol; raw per-trial trees in JSON)

| Host | Protocol | Verified | Tasks/s | Wait p95 ms | Max project starvation gap ms | Jain | Gini | CPU ms | Isolation violations | Correctness violations |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| buttercup | minimal_project | 48 | 144.04 | 21.13 | 17.26 | 0.9897 | 0.0486 | 65.67 | 0 | 0 |
| buttercup | fair_sqlite | 48 | 144.84 | 24.56 | 18.18 | 0.9897 | 0.0556 | 72.21 | 0 | 0 |
| buttercup | mansio | 48 | 140.75 | 25.43 | 19.35 | 0.9846 | 0.0625 | 157.07 | 0 | 0 |
| buttercup | minimal_global | 48 | 145.65 | 46.71 | 15.20 | 0.9846 | 0.0625 | 70.02 | 47 (median/trial) | 0 |
| monolith | minimal_project | 48 | 151.62 | 23.69 | 16.15 | 0.9923 | 0.0451 | 15.44 | 0 | 0 |
| monolith | fair_sqlite | 48 | 149.01 | 20.74 | 17.43 | 0.9846 | 0.0625 | 15.71 | 0 | 0 |
| monolith | mansio | 48 | 146.76 | 21.65 | 16.32 | 0.9897 | 0.0556 | 55.94 | 0 | 0 |
| monolith | minimal_global | 48 | 150.64 | 41.87 | 12.26 | 0.9846 | 0.0625 | 15.94 | 54 (median/trial) | 0 |

Per-project medians for every compliant protocol/host are 16 completions and
service share 0.3333; per-project starvation gap medians were 12.3–17.1 ms
across projects/hosts (per-project wait p95 medians 20.2–40.99 ms). Raw
per-profile per-project values are in the raw JSON and `summary.json`.
CPU paired deltas also favor `minimal_project` (Mansio +93.70 ms BC
[85.33, 100.45]; +41.08 ms MO [39.37, 42.11]); paired deltas vs `fair_sqlite`
are reported descriptively in `summary.json` (H3 was predeclared against
`minimal_project` only).

**Interpretation:** On a regular balanced membership graph with equal
per-project capacity/workload, project-isolated protocols preserve exact
correctness and isolation (H1), and all compliant protocols provide equal
per-project service with low starvation (H2). The preregistered Mansio
improvement hypothesis H3 is falsified on both hosts: Mansio did not reduce
per-project starvation or wait p95 and had slightly lower verified throughput
and higher CPU than the matched `minimal_project` baseline. No superiority,
seed-variance, or universal fairness claim is made; n=5 seeds × 2 profiles per
host on local SQLite WAL, single CPU affinity/nice, deterministic simulated
work only. Bootstrap intervals are descriptive, not significance tests.

**Note on equal-capacity fixed share (preplanned analysis clarification).**
The main experiment's equal per-project workload (16/48 tasks, 0.3333 share)
means terminal `service_completions`/`service_share` equal verified completion
counts trivially when all tasks verify and cannot independently prove
fairness. H2's equal-share check is therefore a *liveness/completeness* guard
only; fairness is assessed via timing-based per-project service metrics
(wait p95, starvation gaps), agent Jain/Gini, throughput, and latency.
Supplementary unbalanced/bursty loads (`PREREGISTRATION_SUPPLEMENT.md`) make
per-project share informative under uneven offered load.

## Commands (exact frozen commit, both hosts)

Remote clean checkouts fetched `e5f75a0318d890038df36bd9c9695d02cf686df7`
with `--depth=1` and ran:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/rq2_matched_baseline/runner.py \
  --out "$base/raw.json" \
  --seeds 20261221,20261222,20261223,20261224,20261225 \
  --profiles uniform,stage_skew \
  --protocols minimal_global,minimal_project,fair_sqlite,mansio
```

Local analysis:
`python3 research/rq2_matched_baseline/analyze.py --raw results/buttercup-raw.json --raw results/monolith-raw.json --out results/summary.json --preregistration-commit e5f75a0318d890038df36bd9c9695d02cf686df7`.

## Artifacts and provenance

- `results/buttercup-raw.json` sha256
  `55e02e4269700a8569366839d16763a7442a34cc7fba7d5aa9dd356f4c1a0c0b`
  (40 trials, host `buttercup`, source commit frozen, dirty=false)
- `results/monolith-raw.json` sha256
  `32c71301c04f29353e77d02f6bad5e2768b84d83e58f92ebee668b0d059dfbdf`
  (40 trials, host `monolith`, source commit frozen, dirty=false)
- `results/summary.json`: hypothesis verdicts, per-protocol medians,
  per-project service/starvation metrics, paired deltas/bootstrap CIs,
  membership graph checks, raw SHA-256s.
- `results/SHA256SUMS`: checksums of the three result artifacts.
- Local raw archive (outside git, mode 0700 dirs / 0600 files):
  `/tmp/mansio-rq2-matched-raw/{buttercup,monolith}-raw.json` (identical
  hashes). Remote temporary checkouts were removed after copying; no secrets
  or paid/model calls were involved.

## Limitations

- Deterministic simulated work (sleep + tiny CPU loop) and local SQLite WAL;
  no model quality, token/cost, network, shared-DB, or multi-host topology
  claim. No Lambda10 load.
- Single CPU affinity (`taskset -c 0`), nice 19, 5 seeds × 2 deterministic
  profiles per host; fixed 48-task DAG and 6-agent regular graph. Timing
  ratios may differ on other hardware/filesystems/loads.
- Per-project starvation gap is a pre-completion-gap proxy and excludes
  trailing idle after the last completion; task wait uses post-return
  timestamps; dependency-order overlaps are reported separately from definite
  violations. Bootstrap intervals are descriptive with small n.
- Protocol implementation effort differs; CPU/wall differences are part of
  the matched baseline trade-off and are not hidden.

## Supplementary small-scale experiment (unbalanced / bursty loads)

Preregistered in `PREREGISTRATION_SUPPLEMENT.md` at frozen commit
`a3fec5fe46f1216695bdb6459b92277382204318`; executed on the same
Buttercup/Monolith hosts with the same matched baselines, timing, and
deterministic producer for bursty arrivals.

| Profile | Chains per project | Tasks (per-project) | Arrival | Per-project total work |
| --- | --- | --- | --- | --- |
| `supplement_unbalanced` | 6, 3, 3 | 48 (24/12/12) | eager | 240 ms / 120 ms / 120 ms |
| `supplement_bursty` | 4, 4, 4 | 48 (16/16/16) | staggered waves 0/800/1600 ms | 160 ms each |

| Profile | Protocol | Verified | Tasks/s | Wait p95 ms | Max project starvation gap ms | Isolation violations |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| supplement_unbalanced | minimal_project | 48 | 141.63 | 42.92 | 16.93 | 0 |
| supplement_unbalanced | fair_sqlite | 48 | 140.41 | 45.71 | 19.84 | 0 |
| supplement_unbalanced | mansio | 48 | 139.21 | 44.95 | 17.67 | 0 |
| supplement_unbalanced | minimal_global | 48 | 145.06 | 45.88 | 15.61 | 39 (median) |
| supplement_bursty | minimal_project | 48 | 12.97 | 1606.21 | 813.38 | 0 |
| supplement_bursty | fair_sqlite | 48 | 12.98 | 1597.79 | 816.13 | 0 |
| supplement_bursty | mansio | 48 | 12.96 | 1602.80 | 816.45 | 0 |
| supplement_bursty | minimal_global | 48 | 12.96 | 1597.52 | 822.06 | 44 (median) |

**Hypothesis verdicts (supplement, per host).**
- **H1s: supported** on both hosts (30/30 compliant verified 48/48, 0 isolation/correctness violations; `minimal_global` 10/10 membership violations/host: Buttercup 150/315 cross/mismatch totals, Monolith 190/334).
- **H2s: falsified** — max per-project starvation gap in `supplement_bursty` is ≈800–1530 ms (all 15/15 bursty trials/host exceed the preregistered 100 ms threshold; deterministic inter-wave gaps 800 ms dominate), while `supplement_unbalanced` satisfies the gap threshold. Equal-share completion counts (24/12/12 or 16/16/16) are trivial under full verification; the violation is timing-based, not total share.
- **H3s: falsified** — paired `mansio - minimal_project` median deltas (10 supplement cells/host): max project starvation +1.29 ms BC [−0.01, 6.03] / +2.37 ms MO, wait p95 +1.76 ms BC / +1.06 ms MO, throughput −0.15 BC / −0.03 MO; CPU higher in every cell on both hosts. No matched improvement.

Raw supplement artifacts are in `results_supplement/` (Buttercup
`9e13768c...`, Monolith `a01aa91...`; both 40 trials, frozen source
`a3fec5f`, dirty=false).

## Equal-capacity fixed-share caveat (analysis of H3 negative result)

In the main balanced experiment each compliant trial has a fixed terminal
service share of exactly 16/48 = 1/3 when all 48 tasks verify; that share
therefore cannot independently prove fairness or per-project service quality.
Fairness is instead assessed via timing-based per-project service starvation
gaps and waiting latency, agent Jain/Gini, zero-work agents, throughput, and
CPU, as done for H3 (which was falsified). The supplement makes the share
informative under uneven offered load (24/12/12) and time-bursty arrival,
confirming that share tracks offered load correctly in `supplement_unbalanced`
and that burst-induced starvation is not bounded by the main-experiment
threshold.

