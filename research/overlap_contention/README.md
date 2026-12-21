# RQ2 overlap-contention scaling experiment (bounded, real model)

Status: predeclared design and harness; final results are filled from committed
raw JSON after bounded Buttercup and Monolith live runs. This study extends
#617 (whose corrected 8x3 single-shape result was mixed/inconclusive) to vary
agent/project scale, queue depth/backlog, and overlap density.

## Questions and falsifiable hypotheses

RQ2 asks whether dependency-aware project isolation and assignment-aware
scheduling improve fairness/tail behavior/correctness under overlapping
agent-project contention when workload scale and queue depth change.

- **H1 (correctness/isolation invariant).** For every shape, overlap density,
  seed, and protocol, all tasks and dependency chains pass the exact oracle,
  with zero invalid/missing/wrong/unknown outputs, zero cross-project
  membership claims, zero requested-project mismatches, zero duplicate ACKs/
  completions, zero definite dependency violations, and zero dead letters.
  Any violation falsifies H1.
- **H2 (fairness/tail advantage under greater contention).** If Mansio's
  L1/L2 protocol improves fairness, then relative to the matched independent
  minimal-queue + app-protocol baseline its paired Jain-index/Gini improvement
  and reduction in P95/P99 task wait and starvation should be largest at full
  overlap density (1.0) and deeper/high-contention shapes (`wide`, `large`).
  Conversely, a near-zero or baseline-favoring paired effect falsifies the
  claimed advantage; any such negative/mixed result is reported.
- **H3 (matched budget/overhead trade-off).** Both protocols use matched task
  graphs, prompts, model, token/call limits, rate limits, timeouts, lease, and
  CPU affinity. Mansio's CPU overhead and token/attempt budget use are measured
  across shapes; no unmeasured cost or latency advantage is assumed.

## Shapes and factors

Workload shapes are declared in `shapes.py` and use the same deterministic
two-stage arithmetic chains/exact oracle as #617 (`projects`, `chains`
independent roots per project, `stages=2` dependent tasks per chain). Every
shape has at least one initially claimable root chain per agent
(`projects * chains >= agents`) to prevent structurally forced zero-work.

| Shape | Agents | Projects | Chains/project | Roots | Tasks | Tasks/agent | Contention/backlog role |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `small` | 4 | 2 | 2 | 4 | 8 | 2.0 | low scale, shallow queue |
| `medium` | 8 | 3 | 4 | 12 | 24 | 3.0 | moderate scale/queue |
| `wide` | 8 | 3 | 8 | 24 | 48 | 6.0 | same scale, 2x queue depth/backlog |
| `large` | 12 | 4 | 4 | 16 | 32 | 2.67 | high agent/project scale, many-project contention |

- **Overlap density:** 0.25 (few multi-project agents) vs 1.0 (all agents
  multi-project), via `membership_for_overlap` balanced across projects.
- **Queue depth/contention:** `wide` keeps agents/projects fixed while doubling
  roots and tasks vs `medium`; `large` increases agents/projects; all shapes
  share the same global/per-model concurrency and rate controls so pending
  roots/agent demand varies against a fixed service cap.
- **Seeds:** `20261221,20261222,20261223` (3 seeds). Protocol execution order
  rotates deterministically across cells so baseline/Mansio order is balanced
  (6/6 first-position per shape over 12 cells/shape when all shapes/seeds/
  ratios/protocols are run).
- **Protocols (matched):** `minimal_queue_app` (#606 independent single-table
  `MinimalQueueB` queue + application-level `BipartiteScheduler` dependency/
  project protocol) vs `mansio` (real `MailboxQueue` over public L1 Mailbox +
  same public scheduler). Both see identical tasks, prompts, membership, model,
  rate limits, lease 120000 ms, timeout, and CPU affinity.

## Bounded model/rate/cost protocol

- Live model: `inkling-2-small` at public Rosetta gateway
  `https://rosetta.service.oaklight.top`, temperature 0, reasoning effort low,
  max_tokens 512, max 2 transport/5xx/truncation attempts per logical call,
  call timeout 30 s, trial scheduler timeout 90 s, drain idle 0.2 s.
- Global concurrency 4; per-model concurrency 2; minimum start interval 0.2 s;
  max 240 requests/min and 40,000 tokens/min via reviewed `FairRateLimiter`.
- Per-trial budget: `tasks * 2` model attempts and `tasks * 200` tokens (so
  each shape's cap scales with its task count; matched across protocols in the
  same shape/cell). Host-run hard bounds: 2700 attempts / 280,000 tokens; the
  runner validates planned worst-case calls/tokens fit before calling gateway.
- Preflight checks `/health`, `/v1/models` requested model presence, and one
  minimal chat call; blocked gateways write a blocked manifest and exit 2.
- API key read from `--api-key-file` or env, never recorded; remote key files
  mode 0600 and removed after runs. `cost_usd=null` (gateway exposes no price).
- No Lambda10 load; Buttercup live run first, then Monolith reproduction with
  the same committed scripts; no multi-host topology claim.

## Metrics and analysis

- Correctness: exact oracle verified tasks/chains, wrong/missing/unknown,
  duplicates (claims/completions/done), membership leaks, requested-project
  mismatches, definite dependency violations vs separately counted observation
  overlaps, model failures/retries, dead letters.
- Fairness: per-agent verified completions -> Jain index, Gini, zero-work
  agents, min/max completions.
- Tail/starvation: task wait p50/p95/**p99**/max (claim-return minus dependency
  ACK-return, roots ready at post-warmup timed start), per-trial starvation gap
  mean/max from post-start verified completions (zero-work gets wall time).
- Performance/budget: throughput tasks/s, wall ms, CPU ms, model API latency
  p50/p95, call-wall p50/p95, admission-wait p95, calls/attempts/retries,
  prompt/completion/reasoning/total tokens, tokens per verified task, trial
  call/token budget utilization, host global budget totals.
- Analysis unit: paired `(shape, seed, overlap_ratio)` cells for
  `mansio - minimal_queue_app`, with descriptive 5,000-resample bootstrap
  median CIs; per-shape, per-ratio, and per-shape-ratio strata are reported
  without task-level pseudoreplication. Per-trial p99 uses 8-48 task waits, so
  pooled all-task wait quantiles per protocol/shape/ratio are reported too and
  treated descriptively.

## Commands

Preflight runs inside the runner. From a clean checkout of the committed run
code on each host, with a mode-0600 key file at `/tmp/.../key`:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. taskset -c 0 nice -n 19 \
  python3 research/overlap_contention/run_contention.py \
  --out /tmp/contention/model_overlap_contention.json \
  --shapes small,medium,wide,large \
  --seeds 20261221,20261222,20261223 \
  --overlap-ratios 0.25,1.0 \
  --protocols minimal_queue_app,mansio \
  --api-key-file /tmp/contention/key

PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 research/overlap_contention/analyze_contention.py \
  --in research/overlap_contention/results/buttercup-contention.json \
  --out research/overlap_contention/results/buttercup-contention_summary.json
```

Tests:

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src:. \
  python3 -m pytest research/overlap_contention/tests/test_contention.py -o addopts='' -q
```

## Results

<!-- CONTENTION_RESULTS -->

## Limitations

- Two-stage modular arithmetic exact oracle is not SWE task quality or
  long-horizon collaboration; shapes are bounded to <=48 tasks/trial.
- 3 seeds and 2 overlap densities per shape; paired strata have small cell
  counts (3-24 cells), shared provider/gateway variance, and descriptive CIs.
- Queue depth, agent/project scale, and pending-root contention are varied via
  four shapes, not a full orthogonal factorial; cross-shape comparisons retain
  workload-size confounds.
- Local SQLite WAL reference backend only; no PostgreSQL/multi-host/failover/
  replication/NFS claim.
- No dollar price exposed by gateway (`cost_usd=null`); token/call budgets are
  proxies. CPU measured per-process, not total host CPU.
