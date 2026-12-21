# RQ2 real-model overlap competition (bounded)

Status: harness predeclared; final model results are filled from committed raw
JSON after the bounded buttercup run and monolith seed-subset replication.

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

- 3 projects x 2 chains x 2 stages = 12 dependent tasks per trial; each chain is
  `stage0 -> stage1`. Stage 0 asks the model: `Compute (x * mul + add) mod 101.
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
- Per-trial budget: at most 16 model attempts and 6,000 total tokens
  (`ModelCaller` budget); trial scheduler timeout 90 s, drain idle 0.2 s;
  suite budget 900 s. Host-run hard bounds: 320 attempts / 125,000 tokens;
  configuration validates planned cells x trial caps fit within global bounds.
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
  --agents 8 --projects 3 --chains 2 --stages 2 \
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

### Status: `已验证` (bounded live model-backed runs on buttercup and monolith)

Both live runs exited 0 with the live provider check passed before trials
(gateway `/health` HTTP 200 `ready=true`, `/v1/models` HTTP 200 with 45 models
and `inkling-2-small` present, preflight chat returned `0` with 61 tokens).
Run code commit: `b164388856beef452607c5d31ccad95d85fb2696` (`source_dirty:false`
in both raw artifacts). Both ran on single CPU 0, `nice 19`, `/tmp` tmpfs.

| Host | Kernel / Python / SQLite | Seeds | Trials | Calls (attempts) | Trial tokens | Suite elapsed | Preflight |
| --- | --- | --- | --- | --- | --- | --- | --- |
| oaklight.buttercup | 7.3.4+deb13-amd64 / 3.13.5 / 3.46.1 | 20261221,20261222,20261223 | 18 | 216 | 26,798 | 63.681 s | 1 call / 61 tokens |
| oaklight.monolith | 7.2.15-arch1-1 / 3.14.10 / 3.54.1 | 20261221,20261222 | 12 | 144 | 18,175 | 38.565 s | 1 call / 61 tokens |

Correctness (exact oracle, both hosts and both protocols): all 216/216
buttercup tasks and 108/108 chains, and all 144/144 monolith tasks and 72/72
chains verified. Zero model failures/retries, invalid/missing/unknown outputs,
missing-parent tasks, cross-project membership claims, requested-project
mismatches, duplicate acknowledgements, definite dependency violations, or
dead letters. No lease expiry was triggered. Trial tokens exclude the separate
preflight call.

Bounded per-host run bounds were not exceeded: buttercup 216/320 calls and
26,798/125,000 tokens; monolith 144/320 calls and 18,175/125,000 tokens.
`cost_usd` is `null` (gateway provides no price); `api_key_recorded=false`.
No API key appears in either artifact; remote mode-0600 key files were removed
and their absence checked.

#### Per-protocol medians across all trials

| Metric | Buttercup minimal_queue_app | Buttercup mansio | Monolith minimal_queue_app | Monolith mansio |
| --- | --- | --- | --- | --- |
| Jain completions | 0.75 | 0.75 | 0.75 | 0.75 |
| Gini completions | 0.25 | 0.25 | 0.25 | 0.25 |
| Zero-work agents | 2 | 2 | 2 | 2 |
| Task wait p50 / p95 (ms) | — / 6.8311 | — / 9.5334 | — / 1.4895 | — / 2.1059 |
| Starvation gap mean / max (ms) | 1923.5918 / 3468.573 | 2087.5859 / 3495.2686 | 1825.5975 / 3186.692 | 1846.0217 / 3218.0733 |
| Wall max (ms) | 3468.573 | 3495.2686 | 3186.692 | 3218.0733 |
| Throughput (tasks/s) | 3.4596 | 3.4332 | 3.7657 | 3.7294 |
| Model API latency p50 / p95 (ms) | 445.2663 / 610.8991 | 442.2846 / 711.9089 | 430.9186 / 528.1752 | 432.6327 / 528.5435 |
| Model call-wall p95 (ms) | 1635.4337 | 1828.2212 | 1597.197 | 1611.8905 |
| Tokens per verified task | 124.1667 | 124.1667 | 124.5 | 125.0833 |
| Protocol CPU (ms) | 372.6018 | 546.9783 | 86.954 | 132.5615 |

Per-overlap-ratio medians (Jain/Gini remain 0.75/0.25 for every host × protocol
× ratio; every ratio had 3 buttercup trials and 2 monolith trials):

| Host | Ratio | Baseline wait95 / starve max (ms) | Mansio wait95 / starve max (ms) | Baseline / Mansio API p95 (ms) |
| --- | --- | --- | --- | --- |
| buttercup | 0.25 | 6.8311 / 3548.6997 | 8.7052 / 3457.2129 | 615.9873 / 566.7294 |
| buttercup | 0.5 | 6.5471 / 3468.573 | 10.0045 / 3495.2686 | 610.8991 / 736.8966 |
| buttercup | 1.0 | 7.3979 / 3203.2156 | 9.5334 / 3500.2527 | 536.5469 / 711.9089 |
| monolith | 0.25 | 1.5569 / 3135.9024 | 2.3162 / 3276.7492 | 532.3492 / 560.0493 |
| monolith | 0.5 | 1.5961 / 3220.7019 | 1.951 / 3262.7307 | 557.0178 / 628.8333 |
| monolith | 1.0 | 1.4123 / 3144.1807 | 2.0013 / 3211.5516 | 528.1752 / 521.9193 |

Paired `(seed, ratio)` cells (`mansio - minimal_queue_app`; 9 cells buttercup,
6 monolith; descriptive bootstrap median 95% CIs from 5,000 resamples):

- **Fairness:** Jain, Gini, and zero-work agents tied at 0 in all 15 pairs.
- **Buttercup:** wait95 +2.3999 ms [1.0154, 3.4574], favors baseline in 8/9;
  wait50 +0.5412 ms [0.4064, 0.8398], baseline 9/9; CPU +196.0564 ms
  [90.0895, 264.8173], baseline 8/9. Starvation max +128.6512 ms
  [-416.6209, 297.0371] (3/6), starvation mean +32.6956 ms
  [-135.458, 281.0846] (3/6), throughput -0.1326 tasks/s
  [-0.3179, 0.4723] (3/6), API p95 +23.0978 ms [-82.8648, 273.7038] (3/6),
  call-wall p95 +60.6625 ms [-60.4063, 324.9712] (2/7), tokens total
  +0 [0, 54] (1/4, 4 ties).
- **Monolith:** wait95 +0.53815 ms [0.34255, 0.82245], baseline 6/6; wait50
  +0.11665 ms [0.09995, 0.13125], baseline 6/6; starvation mean +19.11885 ms
  [1.74285, 152.60185], baseline 6/6; CPU +45.8008 ms [31.18035, 68.1614],
  baseline 6/6. Starvation max +103.6878 ms [-22.12705, 168.6857] (2/4),
  throughput -0.12065 tasks/s [-0.19335, 0.026] (2/4), API p95 +9.09855 ms
  [-7.8356, 91.9967] (3/3), call-wall p95 +12.33035 ms [-58.77695, 171.0627]
  (3/3), tokens total +11.5 [-37, 76] (1/5).
- **Outlier:** buttercup `minimal_queue_app` seed `20261223` ratio `0.25` had a
  single long provider tail (API p95 2765.5 ms; starvation max 5281.8 ms). It is
  retained, not filtered.
- **Interpretation:** bounded negative/no-benefit result for Mansio on this
  workload. Both protocols pass the exact oracle and have identical completion
  fairness indices. Mansio pays higher CPU and task-wait p95 (and modestly
  higher median starvation/mean on monolith, largely consistent with lease/ACK
  adapter overhead); it shows no Jain/Gini/starvation advantage. Small paired
  cell counts, shared provider variance, and arithmetic tasks prevent a general
  fairness or performance claim.

#### Reproducibility artifacts

Raw/summary artifacts and `SHA256SUMS` live in
`research/model_overlap/results/`. Both raw files embed `command_argv`,
`script_sha256`, dependency SHA-256 map, gateway/preflight metadata, host
metadata, and per-trial raw prompts/expected/outcomes/usage/latency. Raw
artifact records `lease_ms=120000`, `max_tokens=512`, `max_rpm=240`,
`max_tpm=40000`, `max_model_attempts=2`, `trial_max_calls=16`,
`trial_max_tokens=6000`, `max_attempts=3`, `call_timeout_s=30`,
`timeout_s=90`, `global_concurrency=4`, `per_model_concurrency=2`.

- `buttercup-model_overlap.json` sha256
  `aa68f7f50c5cc36120ce509932ed2e835d1ab544e413045f12236afd27392874`
- `buttercup-model_overlap_summary.json` sha256
  `00219b537e4f4cd9466fba1e8540cbd56cb058bfa64a7f450004fd470e200b53`
- `monolith-model_overlap.json` sha256
  `e247d8af656f0c4b293862f0199d9e06eeeeb6b6e4b02f1e11fd732d4c21031f`
- `monolith-model_overlap_summary.json` sha256
  `882ce9fc8673989bc4a7de6fb4afe314e2f560252b7adcc601bd38892465d3a4`
- `SHA256SUMS` sha256
  `dd16f15f379b09cbd70375653803ca23524d68feb297ea3f6e30b9dfa8b59624`

**Superseded diagnostic runs (not final evidence).** Commit `852cc06` with
`lease_ms=5000`, `max_tokens=128` produced 18 truncated responses and stale
claims on buttercup; the harness failed closed and that output was discarded.
Commit `793b4fc` with `lease_ms=120000`, `max_tokens=512`, `max_rpm=120` had a
~28 s admission-wait outlier on trial seed `20261222` ratio `0.5` caused by the
120 RPM rolling-window burst cap; `max_rpm=240` was committed as `b164388` and
both hosts were rerun from clean trees. Only the `b164388` artifacts above are
reported.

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
