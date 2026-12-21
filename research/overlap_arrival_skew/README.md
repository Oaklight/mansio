# RQ2 arrival/skew/overlap discrimination experiment (bounded, real model)

Status: completed bounded live run on Buttercup and Monolith (provider-stall
caveat documented below; predeclared design retained). This study targets the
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

### Status: `已验证` (complete bounded run on both hosts, with provider-stall caveat)

Run code commit: `5fde11a5210aa31b17a415d10a1c3c31a51ed6bb` (`source_dirty:false`
on both hosts). Both hosts exited 0 after live preflight (`/health` 200 ready,
`/v1/models` 45 models including `inkling-2-small`, preflight `0`; 61 tokens
Buttercup / 59 Monolith). Hosts: Buttercup Linux 7.3.4+deb13-amd64, Python
3.13.5, SQLite 3.46.1, 16 CPU; Monolith Linux 7.2.15-arch1-1, Python 3.14.10,
SQLite 3.54.1, 12 CPU; both CPU 0, `nice 19`, `/tmp` tmpfs.

| Host | Trials | Tasks / chains verified | Attempts | Trial tokens | Suite elapsed | Retries / failures |
| --- | --- | --- | --- | --- | --- | --- |
| oaklight.buttercup | 48/48 | 1152/1152 / 576/576 | 1153 | 143,931 | 432.066 s | 1 / 0 |
| oaklight.monolith | 48/48 | 1152/1152 / 576/576 | 1153 | 145,385 | 672.362 s | 1 / 0 |

**Correctness (H1 verified):** all 2304 tasks / 1152 chains across hosts passed
the exact oracle; 0 wrong/missing/unknown/invalid, membership leaks, requested-
project mismatches, duplicate claims/completions/done, definite dependency
violations, observation overlaps, done errors, or dead letters; raw snapshots
show `dead_letters=0`, `redelivered_tasks=0`, and all tasks acked in all 96
trials (summary does not aggregate snapshot fields). All 96 trials were within
per-trial budget (48 attempts / 4,800 tokens). Host totals 1153/2400 attempts
and 143,931/145,385 of 240,000 tokens; `cost_usd=null`; no API key recorded;
remote key files and temp dirs removed.

**Starvation metric definition/caveat:** `starvation_gap_max_ms` and mean are
**pre-completion gaps** (start to first verified completion and between
successive verified completions; zero-work agents receive wall time); they omit
the trailing idle interval after an agent's last completion. Recomputing with
the trailing gap adds >1 ms to the max metric in 15/48 Buttercup and 12/48
Monolith trials, with largest increases 1520.28 ms and 3784.99 ms; overall
medians/H2 interpretation are unchanged. Raw data allow recomputation; committed
summary metrics retain the predeclared pre-completion-gap proxy.

**Factor realization (manipulation check):** burst trials had arrival span 0
and added timing 0; staggered trials had planned/project-balanced waves and
observed `added_rel_ms` <= ~4233 ms with arrival span 4068-4232 ms; uniform
holds total 0; skewed holds totaled 9000-10250 ms across 24 tasks with 5-9
nonzero tasks (0/750/2500 ms buckets); overlap membership realized 0.25/1.0.
Protocol order balanced 12/12 first-position cells per host. Zero-work agents
were 0 in 46/48 Buttercup and 45/48 Monolith trials (the remaining 2/3 trials,
all staggered conditions, had one agent with zero completions due arrival
gaps).

#### Per-condition medians (baseline / Mansio)

| Host | Condition (arrival:service:overlap) | Jain (B/M) | Gini (B/M) | Wait p95 ms (B/M) | Wait p99 ms (B/M) | Starvation max ms (B/M) | Tasks/s (B/M) | CPU ms (B/M) | Tokens (B/M) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| buttercup | `burst:skewed:0.25` | 0.9474 / 0.9474 | 0.125 / 0.125 | 2712.8706 / 2172.2857 | 3998.802 / 3892.4113 | 4190.8745 / 3412.0118 | 3.2569 / 3.2605 | 648.3112 / 1412.6721 | 2957.0 / 3018.0 |
| buttercup | `burst:skewed:1` | 0.9474 / 0.9474 | 0.125 / 0.125 | 1977.9272 / 1904.9664 | 2403.0269 / 2146.2265 | 3984.3171 / 4131.6681 | 3.3353 / 3.6122 | 658.5463 / 1065.8231 | 2937.0 / 2969.0 |
| buttercup | `burst:uniform:0.25` | 0.9474 / 0.9474 | 0.125 / 0.125 | 3408.7488 / 3383.4483 | 3735.9669 / 4102.0994 | 2299.6895 / 2349.6805 | 3.8649 / 3.6465 | 474.2255 / 1073.9417 | 2988.0 / 2907.0 |
| buttercup | `burst:uniform:1` | 1.0 / 0.973 | 0.0 / 0.0729 | 2137.7961 / 1962.6573 | 2904.7236 / 2199.9182 | 2950.9137 / 2151.7319 | 3.6326 / 3.8523 | 483.439 / 837.8115 | 2957.0 / 3070.0 |
| buttercup | `staggered:skewed:0.25` | 0.9 / 0.878 | 0.1667 / 0.1979 | 22126.3759 / 7.6164 | 22969.0795 / 45.2515 | 29709.386 / 5664.1061 | 0.6784 / 3.7122 | 1509.9049 / 2109.3412 | 2997.0 / 2977.0 |
| buttercup | `staggered:skewed:1` | 0.9 / 0.9 | 0.1667 / 0.1667 | 8.3252 / 7.1357 | 9.4503 / 10.9575 | 5865.9136 / 7574.1708 | 3.1456 / 3.1687 | 1161.7764 / 2817.7789 | 3002.0 / 2963.0 |
| buttercup | `staggered:uniform:0.25` | 0.9 / 0.9 | 0.1667 / 0.1667 | 7.8257 / 9.5346 | 238.6508 / 241.3654 | 3555.0932 / 3735.3925 | 3.9633 / 3.8257 | 1021.7639 / 1855.2997 | 3015.0 / 2936.0 |
| buttercup | `staggered:uniform:1` | 0.9 / 0.9 | 0.1667 / 0.1667 | 6.5238 / 6.5574 | 99.6159 / 143.2192 | 4063.7345 / 3807.1519 | 3.7223 / 3.7801 | 1207.8192 / 2363.8154 | 2942.0 / 3012.0 |
| monolith | `burst:skewed:0.25` | 0.9231 / 0.9474 | 0.1562 / 0.125 | 4037.0062 / 3847.3022 | 8137.5586 / 4123.3734 | 7839.1672 / 4472.7135 | 1.7864 / 2.9148 | 191.994 / 389.7366 | 2989.0 / 3087.0 |
| monolith | `burst:skewed:1` | 0.973 / 0.9474 | 0.0729 / 0.125 | 2041.268 / 2843.2473 | 2503.6365 / 4166.1423 | 4111.8261 / 4760.2425 | 3.0699 / 2.7635 | 187.9285 / 565.7086 | 2999.0 / 2997.0 |
| monolith | `burst:uniform:0.25` | 0.9474 / 0.9474 | 0.125 / 0.125 | 2655.5276 / 2876.1016 | 3761.7819 / 3307.8685 | 2210.4498 / 2710.4983 | 4.0893 / 3.5245 | 139.0549 / 351.825 | 3080.0 / 2932.0 |
| monolith | `burst:uniform:1` | 0.973 / 0.973 | 0.0729 / 0.0729 | 2063.0837 / 3593.2995 | 2854.0637 / 26057.3311 | 2456.6775 / 36718.054 | 3.6305 / 0.5934 | 152.0796 / 994.5921 | 3067.0 / 2933.0 |
| monolith | `staggered:skewed:0.25` | 0.878 / 0.8182 | 0.1979 / 0.2292 | 233.4401 / 88.5242 | 620.968 / 657.9834 | 4406.9741 / 6976.047 | 3.0525 / 3.2142 | 182.4073 / 413.386 | 3049.0 / 3017.0 |
| monolith | `staggered:skewed:1` | 0.9 / 0.9 | 0.1667 / 0.1667 | 7046.9248 / 7.1124 | 10076.2884 / 71.9694 | 25288.6201 / 5580.6728 | 0.7636 / 2.9981 | 614.5501 / 698.0463 | 2899.0 / 3046.0 |
| monolith | `staggered:uniform:0.25` | 0.9 / 0.878 | 0.1667 / 0.1979 | 898.554 / 379.4487 | 1146.7313 / 1496.4042 | 4347.7682 / 6791.1234 | 3.2618 / 2.385 | 168.7797 / 415.7676 | 3086.0 / 3058.0 |
| monolith | `staggered:uniform:1` | 0.9231 / 0.9 | 0.1562 / 0.1667 | 354.3874 / 6.525 | 711.3454 / 702.6775 | 5003.6623 / 5736.0922 | 2.8321 / 2.0557 | 201.6012 / 530.1727 | 2934.0 / 2958.0 |

#### Paired `(arrival, service, overlap, seed)` cells (24 pairs/host)

| Host | Metric (Mansio - baseline) | Median delta | 95% bootstrap CI | Favors M/B/tie (24) |
| --- | --- | --- | --- | --- |
| buttercup | Jain | 0.0 | [-0.021951, 0.0] | 4/8/12 |
| buttercup | Gini | 0.0 | [0.0, 0.03125] | 4/8/12 |
| buttercup | Wait p50 | 1.1587 | [0.9531, 1.6956] | 4/20/0 |
| buttercup | Wait p95 | -21.6936 | [-290.8541, 0.0006] | 16/8/0 |
| buttercup | Wait p99 | -17.0282 | [-306.05345, 95.548] | 13/11/0 |
| buttercup | Starvation mean | -6.9995 | [-138.5524, 111.6991] | 12/12/0 |
| buttercup | Starvation max | -172.2036 | [-696.4857, 75.6965] | 15/9/0 |
| buttercup | Throughput | 0.075 | [0.0136, 0.2598] | 17/7/0 |
| buttercup | CPU | 720.8449 | [479.3649, 992.5927] | 1/23/0 |
| buttercup | API p95 | 4.4919 | [-65.5524, 49.5946] | 11/13/0 |
| buttercup | Tokens | -0.5 | [-25.5, 61.0] | 12/11/1 |
| monolith | Jain | 0.0 | [-0.025605, 0.012145] | 8/11/5 |
| monolith | Gini | 0.0 | [-0.015625, 0.041667] | 9/11/4 |
| monolith | Wait p50 | 0.2463 | [0.00745, 0.8796] | 7/17/0 |
| monolith | Wait p95 | -108.2998 | [-378.4047, 220.574] | 13/11/0 |
| monolith | Wait p99 | -290.5018 | [-1363.6138, 539.6024] | 15/9/0 |
| monolith | Starvation mean | -45.2615 | [-2138.6148, 209.9607] | 12/12/0 |
| monolith | Starvation max | -44.8652 | [-2775.8208, 2772.3855] | 14/10/0 |
| monolith | Throughput | 0.1583 | [-0.1535, 0.5282] | 13/11/0 |
| monolith | CPU | 253.2267 | [212.7701, 348.3647] | 2/22/0 |
| monolith | API p95 | -76.0072 | [-2296.9678, 117.39175] | 15/9/0 |
| monolith | Tokens | -20.5 | [-105.0, 26.0] | 15/9/0 |

**Provider degradation and rerun disposition:** live calls during this run
had intermittent multi-second stalls. `model_api_latency_p95_ms > 5000 ms`
occurred in 2 Buttercup trials and 12 Monolith trials, with maxima 27,963 ms
and 25,985 ms respectively and max wall times 82,061 / 82,254 ms; one retry
occurred per host (no failures). A clean rerun attempt was blocked by a 30 s
preflight timeout, and a second attempt encountered `lease_expired` during a
provider stall >120 s and was aborted/cleaned; no replacement result was
fabricated. The complete raw artifacts above are preserved and reported with
this provider-variance caveat.

**Predeclared interaction contrasts on paired deltas (median [95% CI], M/B/ties):**

- Buttercup:
  - `skewed - uniform`: Jain -0.0027 [-0.0341, 0.0135] (3/6/3), Gini 0.0052
    [-0.0260, 0.0365] (3/6/3), wait95 -87.58 ms [-1199.89, 68.31] (7/5/0),
    wait99 +16.96 ms [-3086.44, 320.94] (6/6/0), starvation max -53.11 ms
    [-2491.03, 1168.36] (7/5/0), CPU +155.32 ms [-178.67, 367.77] (4/8/0),
    throughput +0.0751 [-0.2869, 1.1301] tasks/s (6/6).
  - `staggered - burst`: Jain 0.0 [-0.0551, 0.0134] (4/5/3), wait95 +77.21 ms
    [-898.77, 372.74] (5/7/0), wait99 -58.49 ms [-1893.07, 928.41] (6/6/0),
    starvation max +6.77 ms [-559.00, 796.64] (6/6/0), throughput -0.1286
    [-0.3387, -0.0517] (2/10) and CPU +496.88 ms [126.00, 1171.94] (2/10),
    both baseline-favoring.
  - `overlap 1.0 - 0.25`: Jain 0.0 [-0.0366, 0.0243] (5/5/2), wait95 -0.04 ms
    [-439.29, 785.21] (6/6), wait99 +47.79 ms [-733.22, 933.86] (6/6),
    starvation max +32.39 ms [-745.08, 2066.66] (6/6), CPU +68.15 ms
    [-369.68, 748.36] (6/6).
- Monolith:
  - `skewed - uniform`: Jain -0.0219 [-0.0313, 0.0115] (3/7/2), wait95
    -1884.40 ms [-6316.26, 2495.69] (9/3), wait99 -5733.43 ms
    [-19625.17, 765.45] (8/4), starvation max -12533.21 ms
    [-28373.52, -1772.85] (9/3), CPU -4.63 ms [-477.61, 167.61] (6/6).
  - `staggered - burst`: Jain -0.0134 [-0.0756, 0.0128] (4/7/1), wait95
    -5491.23 ms [-10359.42, -238.89] (10/2), wait99 -8972.41 ms
    [-22578.15, 1041.28] (8/4), starvation max -11065.28 ms
    [-30149.10, 3224.65] (7/5), CPU +88.74 ms [-94.66, 247.28] (4/8).
  - `overlap 1.0 - 0.25`: Jain -0.0006 [-0.0371, 0.0359] (6/6), wait95
    -329.02 ms [-6290.99, 4135.77] (7/5), wait99 +868.87 ms
    [-5338.76, 6826.51] (5/7), starvation max +415.24 ms
    [-12296.09, 9980.98] (4/8), CPU +163.36 ms [30.97, 602.56] (2/10).

**Post-hoc outlier sensitivity (`results/outlier_sensitivity.json`, not
predeclared; includes input raw SHA-256s and script hash):** dropping paired
cells where either protocol has model API p95 `>5000 ms` removes 2/24
Buttercup cells and 11/24 Monolith cells; thresholds 10000/20000 leave 22/2
and 17/7 or 21/3. Pooled overall paired medians remain mixed: Buttercup
Jain/Gini delta 0 (M4/B6/ties12), wait95 -1.73 ms (14/8), wait99 +1.28 ms
(11/11), starvation max -146.92 ms (13/9), throughput +0.0692 (15/7), CPU
+734.47 ms (0/22); Monolith Jain -0.0231 (5/7/1), wait95 +0.538 ms (6/7),
wait99 -130.14 ms (8/5), starvation max -35.74 ms (8/5), throughput +0.155
(7/6), CPU +242.46 ms (0/13). Interaction sensitivity at >5000 ms (n=4 matched
contrast groups on Monolith; n=10 on Buttercup): Buttercup wait95 contrasts
all CIs span zero (skew-uniform -0.30 ms [-959,278], staggered-burst +102.5
[-173.8,540.5]); Monolith skew-uniform wait95 -777.3 ms [-2813.2,-145.5]
(n=4) and staggered-burst -111.0 ms [-252.6,1989.0] (CI spans zero). At
threshold 10000/20000, Monolith skew-uniform wait95 CIs span zero (-599
[-2813,11593], n=5; -956 [-6691,5137], n=9), staggered-burst remains
CI-spanning, and wait99/starvation interactions have wide CIs. Thus apparent
Monolith tail interaction signals are not robust across thresholds/small n,
do not replicate on Buttercup, and cannot support H2.

**Interpretation (no unsupported claim):** H1 verified and H3 matched-budget
plus CPU overhead replicated (Buttercup CPU baseline 23/24, Monolith 22/24).
H2 is **not supported**: predeclared fairness interactions are zero/mixed and
CI-spanning; isolated apparent Monolith tail/starvation interactions are not
robust across provider-stall exclusion thresholds (small n, wide CIs) and do
not replicate on Buttercup; CPU overhead is consistently against Mansio. The
run cannot establish a Mansio fairness/tail advantage, and provider variability
is an explicit confounding threat rather than protocol behavior.

**Artifacts (`research/overlap_arrival_skew/results/`):**

- `buttercup-arrival_skew.json` sha256 `b69e8b662df2549772acfae554d31e016c94357bc918a1c9d6edf6a147167a34`
- `buttercup-arrival_skew_summary.json` sha256 `2e721bfe0a54ea14b682c848ee84ca397f04170f52282f471fd6a6dae4d46cd6`
- `monolith-arrival_skew.json` sha256 `889a2617f77ebb86800f316edb560c8b3fb1c44f055ec5060dd4ddb94fedd8ac`
- `monolith-arrival_skew_summary.json` sha256 `8069bacb3c8fb3bff6489bb3a47040eba7922f007c3abd862f1aa0857604702d`
- `outlier_sensitivity.json` sha256 `4dbe0b1210080f1166a3a85a5e0fa341c62ef02fbd22884e6ba6afc116b73a85`
- `SHA256SUMS` sha256 `d54cebd1bd0ce31163599af060764b88e1b3c0ee8f45dab6cd646a3f2d59df27` (5/5 verified)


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
- Starvation metrics are pre-completion-gap proxies and exclude trailing idle
  after the last completion (see caveat above); raw data permit recomputation.
- `run_arrival.py` preserves the run-commit source bytes for provenance;
  scoped `ruff check research/overlap_arrival_skew` passes both PATH CLI
  0.15.20 and repo `python3 -m ruff` 0.17.8 via a pyproject per-file E402
  ignore for the intentionally frozen runner. Repo-wide Ruff has unrelated
  pre-existing findings. Formatting/lint-only changes were not applied to the
  run scripts post-run to avoid invalidating recorded SHA-256s.
- Custom common worker loop replaces BipartiteScheduler drain for both
  protocols; absolute metrics may differ from #620, comparisons are matched
  within this run.
- Local SQLite WAL reference only; no PostgreSQL/multi-host/failover/NFS
  claim; `cost_usd=null`; CPU is process CPU, not host total.
