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

Pending corrected rerun (24 tasks/trial). The earlier 2-chain run is retained in
history as a superseded diagnostic because 6 root chains for 8 agents forced the
same `(2,2,2,2,2,2,0,0)` completions, Jain 0.75/Gini 0.25 and two zero-work
agents in every trial; its fairness/starvation comparison is structurally
uninformative. Final corrected artifacts replace it.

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
