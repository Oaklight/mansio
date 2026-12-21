# RQ2 real-model overlap competition (bounded)

Status: harness corrected and rerun predeclared after independent review found
the initial 2-chain workload structurally forced fixed zero-work agents (6 root
chains for 8 agents). Final results are filled from committed raw JSON after the
bounded buttercup run and monolith seed-subset replication.

## Question and hypotheses

RQ2 asks whether dependency-aware project isolation and assignment-aware
scheduling improve fairness/starvation/correctness when real model-backed
agents overlap across projects. This experiment runs the same 8-agent x
3-project workload through two matched protocols and varies the fraction of
agents belonging to two projects (**overlap ratio**):

- `minimal_queue_app`: reviewed #606 single-table `MinimalQueueB` minimal
  queue + application-level `BipartiteScheduler` dependency/project protocol.
- `mansio`: real `MailboxQueue` over the public L1 Mailbox API + same
  `BipartiteScheduler`.

Both use the same agent membership, tasks, prompts, model, rate limiter, lease
(120000 ms: model calls can exceed a 5 s lease; no lease expiry is injected),
timeout, warmup barrier, and simulated control flow. Only the queue/adapter
changes. No protocol is intentionally weakened.

- **H2.1 (correctness/isolation).** For both protocols, all tasks complete with
  exact oracle verification (0 wrong/missing/duplicate), 0 cross-project
  membership claims or requested-project mismatches, and only blocked/dependent
  ordering allowed. Any semantic model error is reported, not retried.
- **H2.2 (fairness under varying overlap).** Across 3+ seeds and overlap ratios
  0.25/0.5/1.0, Mansio is compared with the matched minimal queue + app
  protocol on Jain index, Gini, zero-work agents, starvation completion gap,
  and task p95 waiting. Fairness is measured; if the minimal baseline matches
  or beats Mansio, report the negative result.
- **H2.3 (tokens/latency/cost trade-off).** Both protocols are compared at
  matched model/rate/token budgets on model latency, task latency p95, total
  tokens, tokens per verified task, calls, retries, failures, and `cost_usd`
  (`null` if gateway exposes no price; no invented cost).

## Model-backed workload and exact oracle

- 3 projects x 4 chains x 2 stages = 24 dependent tasks per trial (12 initial
  chain roots >= 8 agents, so every agent has initially claimable work); each
  chain is `stage0 -> stage1`. Stage 0 asks the model: `Compute (x * mul + add) mod 101.
  Reply with only the integer result.` Stage 1 receives the **actual** stage-0
  integer output in `Compute (prev * mul + add) mod 101...`. The oracle
  independently computes exact integers for both stages; output must parse as a
  bare integer and equal the oracle. Invalid/non-integer outputs fail (no
  semantic retry); transport/5xx/429/timeout retries are bounded by the shared
  model client.
- Real model: `inkling-2-small` at the public Rosetta gateway
  `https://rosetta.service.oaklight.top`, `temperature=0`,
  `reasoning_effort=low`, `max_tokens=512`, seed per task derived from trial
  seed and task id. No model prompt/output is fabricated; raw JSON stores each
  task's prompt, expected/outcome, verified flag, attempts, usage, and latency.
- Seeds: buttercup `20261221,20261222,20261223` (3 seeds x 3 overlap ratios x 2
  protocols = 18 trials, 216 logical task calls max before retries). Monolith
  replication uses the same committed scripts and seed subset
  `20261221,20261222` (12 trials, 144 logical task calls). Overlap ratios
  request 2/4/8 multi-project agents respectively via `membership_for_overlap`.

## Bounded rate/cost controls

- Global concurrency cap 4; per-model concurrency 2; minimum start interval
  0.2 s; max 240 requests/min and 40,000 tokens/min via the reviewed
  `FairRateLimiter`; max 2 model attempts per logical call (bounded retry on
  transport/429/5xx/truncation only); call timeout 30 s; retry-after capped
  15 s.
- Per-trial budget: at most 32 model attempts and 6,000 total tokens
  (`ModelCaller` budget; 24 logical calls/trial fit the 32-call cap); trial
  scheduler timeout 90 s, drain idle 0.2 s; suite budget 900 s. Host-run hard
  bounds: 600 attempts / 120,000 tokens; configuration validates planned cells
  x trial caps fit within global bounds. The runner rejects workloads where
  `projects * chains < agents` to prevent structurally forced zero-work agents.
- Preflight: before trials the runner checks gateway `/health`, `/v1/models`
  requested-model presence, and a single minimal chat call; if blocked it
  writes a `blocked` manifest and exits 2 without trials (then use a controlled
  CPU alternative and mark scope). No secrets are written: key is read from
  `--api-key-file` (remote mode-0600 temp file removed after run) or env; raw
  JSON records `api_key_recorded=false` only.
- No Lambda10 load; real calls run only on buttercup and the monolith seed
  subset. Cost is reported as tokens/calls; `cost_usd=null` unless explicit
  provider pricing exists.

## Metrics and analysis

- Correctness: exact oracle verified tasks/chains, pass rate, wrong/missing/
  unknown, duplicate completions/claims/done, membership cross-project claims,
  requested-project mismatches, definite dependency violations and separately
  classified return-window overlaps, done errors, dead letters, redelivery.
- Fairness: per-agent verified completions -> Jain index and Gini; zero-work
  agents; min/max completions; starvation proxy = longest interval without a
  verified completion from post-warmup start (zero-work agents get wall time);
  task waiting p50/p95/max (claim-return minus dependency ACK-return).
- Model/performance: `model_api_latency_p50/p95` (sum of HTTP attempt latency
  per logical call, excludes admission/retry sleeps), `model_call_wall_p50/p95`
  (wall from before generate to after, includes limiter/retries), admission
  wait p95, total prompt/completion/reasoning/total tokens, tokens per verified
  task, calls, attempts, retries, failures, status/error counts, wall ms,
  throughput, CPU ms, queue snapshot.
- Analysis unit: `(seed, overlap_ratio)` paired cells (`mansio - baseline`),
  not individual tasks; bootstrap median CIs resample paired cells with 5,000
  samples (`rng_seed=20261221`), descriptive only. Per-ratio and per-protocol
  medians/totals are also reported without claiming significance from a small
  seed count. Raw/summary SHA-256 and script/dependency hashes are recorded.

## Commands

```bash
# Preflight/provider check is performed by the runner before trials.
# On buttercup (and monolith with --seeds 20261221,20261222), from a fresh
# checkout of the exact code commit, using a mode-0600 key file:
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/model_overlap/run_overlap_model.py \
  --out research/model_overlap/results/model_overlap.json \
  --seeds 20261221,20261222,20261223 \
  --overlap-ratios 0.25,0.5,1.0 \
  --protocols minimal_queue_app,mansio \
  --agents 8 --projects 3 --chains 4 --stages 2 \
  --api-key-file /tmp/mansio-model-key-<unique> \
  --model inkling-2-small

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 research/model_overlap/analyze.py \
  --in research/model_overlap/results/model_overlap.json \
  --out research/model_overlap/results/model_overlap_summary.json
```

The exact remote fetch uses the recorded committed source SHA; temporary
checkout/key/output directories are removed after artifacts are copied back;
keys are never printed or committed.

## Results

### Status: `已验证` (bounded live model-backed runs, corrected 4-chain design)

The first 2-chain design was rejected after independent review: 6 root chains
for 8 agents forced the same `(2,2,2,2,2,2,0,0)` completion multiset, Jain
0.75, Gini 0.25, two zero-work agents, and `starvation_gap_max_ms == wall_ms`
in every trial. Its fairness/starvation comparison was structurally
uninformative and is superseded. The corrected design uses 3 projects x 4
chains x 2 stages = 24 tasks/trial (12 root chains >= 8 agents), rotates
protocol order across cells (`minimal_queue_app` first 5/9 buttercup and 3/6
monolith cells), and rejects workloads where `projects * chains < agents`.
In this run zero-work agents were 0 in all 30 trials, Jain ranged
0.9474-1.0, Gini 0.0-0.125, and starvation max was independent of wall time.

Both live runs exited 0 after passing live provider preflight (`/health` 200
`ready=true`; `/v1/models` 200 with 45 models including `inkling-2-small`;
preflight chat returned `0`, 61 tokens). Run code commit:
`5031fe0c1da2750424ea57cde3b92f20329e17cf` (`source_dirty:false` in both raw
artifacts). Both ran on CPU 0, `nice 19`, `/tmp` tmpfs.

| Host | Kernel / Python / SQLite | Seeds | Trials | Calls (attempts) | Trial tokens | Suite elapsed | Preflight |
| --- | --- | --- | --- | --- | --- | --- | --- |
| oaklight.buttercup | 7.3.4+deb13-amd64 / 3.13.5 / 3.46.1 | 20261221,20261222,20261223 | 18 | 432 | 53,303 | 112.367 s | 1 call / 61 tokens |
| oaklight.monolith | 7.2.15-arch1-1 / 3.14.10 / 3.54.1 | 20261221,20261222 | 12 | 288 | 35,725 | 74.105 s | 1 call / 61 tokens |

Correctness (exact oracle, both hosts/protocols): buttercup 432/432 tasks and
216/216 chains verified; monolith 288/288 tasks and 144/144 chains. Zero model
failures/retries, invalid/missing/unknown outputs, missing-parent tasks,
cross-project membership claims, requested-project mismatches, duplicate
ACKs/completions/claims, definite dependency violations, or dead letters.
No lease expiry. Trial tokens exclude the separate preflight call. Bounded
host limits (600 calls / 120,000 tokens) were not exceeded: buttercup
432 calls / 53,303 tokens; monolith 288 calls / 35,725 tokens.
`cost_usd=null` (no gateway price); `api_key_recorded=false`; no API key in
artifacts and remote mode-0600 key files were removed and verified absent.

#### Per-protocol medians across all trials

| Metric | Buttercup minimal_queue_app | Buttercup mansio | Monolith minimal_queue_app | Monolith mansio |
| --- | --- | --- | --- | --- |
| Jain completions | 0.973 | 0.973 | 0.9474 | 0.9602 |
| Gini completions | 0.0729 | 0.0729 | 0.125 | 0.099 |
| Zero-work agents | 0 | 0 | 0 | 0 |
| Task wait p50 / p95 (ms) | 139.2858 / 2721.137 | 10.3327 / 2371.5044 | 1.6722 / 2614.1395 | 89.5801 / 2292.6811 |
| Starvation gap mean / max (ms) | 2017.1424 / 2154.7967 | 1998.5066 / 2206.2026 | 1926.5036 / 2100.0538 | 1954.1923 / 2414.76 |
| Wall max (ms) | 6178.9662 | 6209.1965 | 5955.4415 | 6307.884 |
| Throughput (tasks/s) | 3.8841 | 3.8652 | 4.0299 | 3.8051 |
| Model API latency p50 / p95 (ms) | 450.0352 / 565.1917 | 451.0513 / 557.4544 | 437.9694 / 549.8723 | 439.0213 / 588.6957 |
| Model call-wall p95 (ms) | 1996.9364 | 2112.9152 | 1999.7342 | 2120.5863 |
| Admission wait p95 (ms) | 1564.993 | 1615.177 | 1569.871 | 1514.625 |
| Tokens per verified task | 122.3333 | 122.3333 | 124.3958 | 124.0 |
| Protocol CPU (ms) | 503.0165 | 801.6869 | 144.91 | 251.7178 |

Per-overlap-ratio medians (3 buttercup / 2 monolith trials per cell):

| Host | Ratio | Baseline wait95 / starve max (ms) | Mansio wait95 / starve max (ms) | Baseline / Mansio API p95 (ms) | Baseline / Mansio Jain |
| --- | --- | --- | --- | --- | --- |
| buttercup | 0.25 | 2770.2373 / 2252.2518 | 2958.3825 / 2217.0354 | 559.8454 / 567.3577 | 0.9474 / 0.9474 |
| buttercup | 0.5 | 2726.8187 / 2128.846 | 2663.915 / 2206.2026 | 537.4859 / 561.4686 | 0.973 / 0.973 |
| buttercup | 1.0 | 1890.4212 / 2154.7967 | 1815.3518 / 2174.2781 | 578.9084 / 549.4086 | 0.973 / 0.973 |
| monolith | 0.25 | 2859.865 / 2588.4578 | 2631.53 / 2442.3992 | 606.0973 / 588.6957 | 0.9474 / 0.9474 |
| monolith | 0.5 | 2489.9327 / 2186.7733 | 2431.1757 / 2664.5655 | 601.6438 / 599.1747 | 0.9602 / 0.973 |
| monolith | 1.0 | 2182.6145 / 1961.6673 | 2211.7923 / 2291.1726 | 534.8575 / 567.7324 | 0.9602 / 0.9602 |

Paired `(seed, ratio)` cells (`mansio - minimal_queue_app`; 9 buttercup, 6
monolith; descriptive 5,000-resample bootstrap median 95% CIs):

- **Fairness:** zero-work agents tied 0 in all 15 cells. Buttercup Jain/Gini
  delta 0 [0, 0], Mansio favored 1 cell/ties 8; monolith Jain delta 0
  [-0.0128, 0.0256] (Mansio 2, baseline 1, ties 3), Gini delta 0
  [-0.0521, 0.0260]. Small mixed/near-tie fairness differences, no consistent
  Mansio advantage.
- **Buttercup:** CPU +320.5433 ms [284.3094, 395.2035], baseline 9/9; wait50
  +3.5436 ms [-247.4721, 63.4495] (baseline 5/4); wait95 +2.074 ms
  [-399.6987, 678.9716] (baseline 5/4); starvation max -35.2164 ms
  [-101.5035, 268.0882] (Mansio 5/4); starvation mean -18.3088 ms
  [-175.1568, 69.3559] (Mansio 5/4); throughput -0.0015 tasks/s
  [-0.2072, 0.1042]; API p95 -28.7699 ms [-32.0642, 32.2084]; call-wall p95
  +43.6802 ms [-41.3244, 119.0172]; tokens total 0 [-2, 2] (ties 5).
- **Monolith:** CPU +106.8079 ms [82.8272, 123.88205], baseline 6/6; wait50
  +27.90985 ms [0.2078, 266.93215], baseline 6/6; wait95 -58.75705 ms
  [-321.45845, 122.3013] (Mansio 4/2); starvation max +249.11325 ms
  [-146.0586, 558.1841] (baseline 4/2); starvation mean -48.53565 ms
  [-78.86795, 184.5244] (Mansio 5/1); throughput -0.01325 tasks/s
  [-0.3255, 0.03105]; API p95 +2.2605 ms [-34.6039, 45.34755]; call-wall p95
  +46.7635 ms [-54.78345, 291.80395]; tokens total 0 [-21, 10.5] (ties 3).
- **Interpretation:** bounded mixed/inconclusive fairness result. The corrected
  workload has real completion variation and no fixed zero-work agents, but
  paired Jain/Gini differences are small and mostly ties/CI-spanning-zero.
  Mansio has clear CPU overhead, worse monolith task-wait p50, and no
  consistent task-wait p95, starvation, throughput, token, or API-latency
  advantage. CIs are descriptive over few paired cells.

#### Reproducibility artifacts

Raw/summary artifacts and `SHA256SUMS` live in
`research/model_overlap/results/`. Raw files embed argv, provenance, script/
dependency SHA-256 map, gateway/preflight, host metadata, and per-task
prompts/expected/outcomes/usage. Recorded config: `chains=4`, `lease_ms=120000`,
`max_tokens=512`, `max_rpm=240`, `max_tpm=40000`, `max_model_attempts=2`,
`trial_max_calls=32`, `trial_max_tokens=6000`, `max_attempts=3`,
`call_timeout_s=30`, `timeout_s=90`, `global_concurrency=4`,
`per_model_concurrency=2`, `global_max_calls=600`, `global_max_tokens=120000`.

- `buttercup-model_overlap.json` sha256
  `e7db51b28445c23e0815785ddab47d6411d9eacf4b42d002e29c36a29d34399d`
- `buttercup-model_overlap_summary.json` sha256
  `3aaa340d942cf2c0733afa2fe5991005c6f7e039301f6c06ce9f0d6ad0cdbd89`
- `monolith-model_overlap.json` sha256
  `cdb69b22197c080cb7324a333abf895ba93a975e766ca5158b22dcea713ec68a`
- `monolith-model_overlap_summary.json` sha256
  `c90f9a521f7327bf4be79308ec59a9cb6c69756f00104bde5f4ef560ad6ee773`
- `SHA256SUMS` sha256
  `f7b665ef7c5334afd486d9bd6cfd58c9bb0b288b4ee0f1e74f1091265cc59477`

**Superseded diagnostic runs (not final evidence).** The initial 2-chain run
at `71613e2` (run tree `b164388`) had structurally forced zero-work agents
and was superseded by independent review. Earlier diagnostics: `852cc06`
(lease 5000 ms, max_tokens 128) failed closed on 18 truncated responses/stale
claims; `793b4fc` (max_rpm 120) had a ~28 s rolling-window admission stall.
Only the `5031fe0` artifacts above are reported.

## Limitations

- Real shared gateway output/latency/token variance is part of the measurement;
  seeds are workload/model seeds, not a guarantee of identical provider output.
  Three seeds (monolith two-seed subset) and 2x3 or 1x3 overlap ratios are a
  bounded study, not a universal fairness or capacity claim.
- Exact oracle is small two-stage modular arithmetic; it is not software-agent
  task quality, multi-turn long-horizon collaboration, or SWE hidden tests.
- Credit/cost pricing is unavailable from the gateway (`cost_usd=null`); tokens
  and calls are cost proxies, not dollar cost.
- Local SQLite WAL reference backend only; no remote/shared DB or multi-host
  topology claim. PG loopback PR #611 is separate.
- Rate limiter caps and shared gateway contention can dominate tail latency;
  report both API latency and call wall time, and treat paired CIs as
  descriptive with small cell counts.
