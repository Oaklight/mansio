# RQ2 arrival/skew/overlap discrimination experiment (bounded, real model)

Status: predeclared design and harness; final results are filled from committed
raw JSON after bounded Buttercup and Monolith live runs. This study targets the
null/mixed result of #617/#620 (uniform burst arrivals, flat service times, and
integer tasks/agent ceilings) with a discriminating 2x2x2 factorial workload:
nonuniform arrival waves, deterministic skewed service holds, and overlap
competition.

## Questions, hypotheses, and predeclared outcomes

RQ2 asks whether Mansio's dependency-aware project isolation/scheduling produces
fairness or tail-wait benefits under overlapping agent-project contention.

- **H1 (correctness/isolation invariant).** Across every arrival mode
  (`burst`/`staggered`), service mode (`uniform`/`skewed`), overlap density
  (`0.25`/`1.0`), seed, and protocol, all 24 tasks/12 chains must pass the exact
  oracle with zero invalid/missing/wrong/unknown outputs, zero membership
  leaks, mismatched requested projects, duplicate claims/completions/done,
  definite dependency violations, or dead letters. Any violation falsifies H1.
- **H2 (contention-sensitive fairness/tail advantage).** If Mansio's queue/
  protocol yields a benefit under heterogeneous contention, then relative to
  the matched independent minimal-queue + app-protocol baseline, paired
  `mansio - baseline` deltas for Jain/Gini, task-wait P95/P99, starvation,
  throughput, and CPU should be more favorable in `skewed`, `staggered`, and
  overlap=1.0 conditions. Predeclared interaction contrasts on paired deltas:
  - `skewed - uniform`
  - `staggered - burst`
  - `overlap 1.0 - overlap 0.25`
  For wait/starvation/CPU (lower better), a Mansio advantage under increased
  contention requires negative interaction contrasts; for Jain (higher better)
  requires positive; Gini (lower) negative. A null, mixed-sign, CI-spanning,
  or baseline-favoring result falsifies H2 as a consistent advantage; report it
  without claiming equivalence to universal absence.
- **H3 (matched resource/budget overhead).** Both protocols execute the same
  task graph/prompts, arrivals, deterministic service holds, model, token/call
  budgets, rate limits, timeouts, lease, and CPU affinity. Report CPU, tokens,
  trial budget utilization, and host totals; no unsupported performance claim.
- **Manipulation check (positive control).** The workload must visibly realize
  the factors: staggered arrivals add root batches at ~0/2/4 s with actual
  timestamps recorded; skewed holds introduce nonzero deterministic service
  holds (70% 0 ms / 20% 750 ms / 10% 2500 ms per task) with matching values
  across protocols; overlap memberships produce the requested multi-project
  fraction. If factors do not realize, label the run invalid/blocked rather
  than interpreting a null.

## Factors and matched workload

Fixed task workload: 8 agents x 3 projects x 4 chains x 2 dependent stages =
12 roots / 24 tasks per trial; deterministic two-stage modular arithmetic with
strict bare-integer parsing and independent exact oracle.

| Factor | Levels | Implementation |
| --- | --- | --- |
| Arrival mode | `burst`, `staggered` | `burst`: all roots available at t=0. `staggered`: per project, 2 roots at 0 ms, 1 at ~2000 ms, 1 at ~4000 ms; deterministic seed jitter +/-300 ms per chain; dependent stage enqueued with root and dependency-gated. All batch additions recorded relative to timed start. |
| Service mode | `uniform`, `skewed` | `uniform`: 0 ms hold. `skewed`: deterministic per task-id hold 0/750/2500 ms with 70/20/10% buckets; worker sleeps while holding its claim before the model call. Matched task property across protocols; recorded per task as `service_hold_ms` and separated from model API latency. |
| Overlap density | 0.25, 1.0 | Balanced `membership_for_overlap` (2 vs 8 multi-project agents). |
| Seeds | 20261221, 20261222, 20261223 | 3 seeds. |
| Protocols | `minimal_queue_app`, `mansio` | Independent #606 single-table `MinimalQueueB` + app protocol vs real `MailboxQueue` over public L1; both use the same custom single-flight round-robin app worker loop so staggered arrivals do not early-drain. |

The single-flight worker loop is common to both protocols to avoid trigger
differences from `BipartiteScheduler` drain-idle termination under arrival gaps;
project rotation, task selection, readiness, hold, and timing definitions are
matched. Protocol order rotates deterministically across the 24 paired
`(arrival, service, ratio, seed)` cells per host: 12 cells run baseline first
and 12 cells run Mansio first (48 protocol trials total).

## Bounded model / resource protocol

- Real model: `inkling-2-small` via public Rosetta gateway
  `https://rosetta.service.oaklight.top`, temperature 0, reasoning effort low,
  max_tokens 512, max 2 attempts/logical call (transport/5xx/truncation only),
  call timeout 30 s, trial scheduler timeout 120 s, lease 120000 ms.
- Global concurrency 4; per-model concurrency 2; minimum start interval 0.2 s;
  max 240 RPM / 40,000 TPM via reviewed `FairRateLimiter`.
- Matched per-trial budget: 48 attempts (`24*2`) and 4,800 tokens (`24*200`),
  identical for both protocols; host bounds 2400 attempts / 240,000 tokens
  (planned worst case 48 trials x 24 tasks x 2 = 2304 attempts, 230,400
  tokens); suite budget 1800 s. `cost_usd=null` (gateway exposes no price).
- Preflight `/health`, `/v1/models` requested model, and minimal chat call;
  blocked gateway writes blocked manifest and exits 2. API key never recorded;
  remote key file mode 0600 removed after run.
- No Lambda10 load; Buttercup first, then Monolith with same committed scripts;
  local SQLite WAL reference only; no multi-host topology claim.

## Metrics and analysis

- Correctness: exact oracle tasks/chains, failure/invalidation counts,
  membership leaks, requested-project mismatches, duplicates, dependency
  violations vs observation overlaps, dead letters.
- Fairness: per-agent verified completions -> Jain, Gini, zero-work agents,
  min/max completions.
- Tails/wait: task wait p50/p95/p99/max (claim-return minus max dependency
  ACK-return or actual root add time, whichever later; post-warmup timed start),
  starvation gap mean/max (max interval without verified completion from post-
  start; zero-work gets wall time), throughput tasks/s, wall ms, CPU ms.
- Workload realization and budget: arrival span/waves, actual add timestamps,
  service hold total/mean/max/nonzero count, model API/call/service wall
  latencies, calls/attempts/retries/failures, prompt/completion/reasoning/total
  tokens, tokens per verified task, trial call/token budget utilization.
- Inference unit: paired `(arrival_mode, service_mode, overlap_ratio, seed)`
  cells for `mansio - baseline`; overall n=24 pairs/host, factor strata n=12,
  condition n=3. Bootstrap median CIs use 5,000 resamples of paired cells or
  paired interaction contrasts; descriptive, not a significance claim. Pooled
  all-task wait quantiles are additionally reported per protocol/condition.

## Commands

```bash
# Run on Buttercup, then Monolith, from clean committed checkout with a
# mode-0600 API key file at /tmp/.../key:
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/overlap_arrival_skew/run_arrival.py \
  --out /tmp/overlap_arrival_skew.json \
  --seeds 20261221,20261222,20261223 \
  --arrival-modes burst,staggered \
  --service-modes uniform,skewed \
  --overlap-ratios 0.25,1.0 \
  --protocols minimal_queue_app,mansio \
  --api-key-file /tmp/.../key \
  --global-max-calls 2400 --global-max-tokens 240000 --suite-budget-s 1800

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 research/overlap_arrival_skew/analyze_arrival.py \
  --in research/overlap_arrival_skew/results/buttercup-arrival_skew.json \
  --out research/overlap_arrival_skew/results/buttercup-arrival_skew_summary.json
```

Tests:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 -m pytest research/overlap_arrival_skew/tests/test_arrival_skew.py -o addopts='' -q
```

## Results

<!-- ARRIVAL_SKEW_RESULTS -->

## Limitations

- Two-stage arithmetic exact oracle is not SWE task quality or long-horizon
  multi-turn collaboration; workload is bounded to 24 tasks/trial.
- Deterministic service holds simulate worker-side service-time skew; they are
  not model reasoning latency (reported separately) and are matched task
  properties, not failure injection.
- Arrival waves are deterministic bursty nonuniform arrivals, not a stochastic
  Poisson/online workload; staggered batches are added by a producer thread and
  all-or-nothing per chain.
- 3 seeds x 2x2x2 conditions; per-condition n=3 paired cells, interaction n=12;
  shared provider/gateway variance; descriptive bootstrap CIs.
- Custom common worker loop replaces BipartiteScheduler drain for both
  protocols; absolute metrics may differ from #620, comparisons are matched
  within this run.
- Local SQLite WAL reference only; no PostgreSQL/multi-host/failover/NFS
  claim; `cost_usd=null`; CPU is process CPU, not host total.
