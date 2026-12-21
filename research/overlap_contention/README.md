# RQ2 overlap-contention scaling experiment (bounded, real model)

Status: completed bounded live study; results verified on Buttercup and
Monolith (PR #620 draft). Predeclared design retained below; this study extends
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
  ratios/protocols are run: 6 paired `(seed, ratio)` cells or 12 protocol
  trials per shape, with 6/6 trial order balance per shape).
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

### Status: `已验证` (bounded live runs on Buttercup and Monolith)

Run code commit: `20f0859913d39150b64abffab7f337af1f8818f8` (`source_dirty:false`
in both raw artifacts). Both hosts exited 0 after live preflight
(`/health` HTTP 200 `ready=true`, `/v1/models` 200 with 45 models including
`inkling-2-small`, preflight chat `0`/61 tokens). Hosts: Buttercup Linux
7.3.4+deb13-amd64, Python 3.13.5, SQLite 3.46.1, 16 CPU; Monolith Linux
7.2.15-arch1-1, Python 3.14.10, SQLite 3.54.1, 12 CPU. Both ran
`taskset -c 0 nice -n 19`, `cpu_affinity=[0]`, `nice=19`, `/tmp` tmpfs.

| Host | Trials | Tasks verified | Chains verified | Model attempts | Trial tokens | Suite elapsed | Per-trial budget utilization |
| --- | --- | --- | --- | --- | --- | --- | --- |
| oaklight.buttercup | 48/48 | 1344/1344 | 672/672 | 1344 | 163,265 | 351.502 s | 0.5675-0.6379 |
| oaklight.monolith | 48/48 | 1344/1344 | 672/672 | 1344 | 163,170 | 348.328 s | 0.5675-0.6494 |

**Correctness (H1 verified, both hosts):** 48/48 trials all-verified and
within trial budgets per host; 0 model failures/retries, invalid/missing/
unknown/wrong outputs, missing-parent tasks, cross-project membership claims,
requested-project mismatches, duplicate claim/completion/done events, definite
dependency violations, observation overlaps, done errors, or dead letters.
Zero-work agents were 0 in all 96 trials. Protocol order was balanced exactly:
`minimal_queue_app` first 12/24 cells and `mansio` first 12/24 on each host.
Host global actual use was 1344/2700 attempts (49.8%) and 163,265/280,000 tokens
(58.3%) Buttercup, 163,170/280,000 (58.3%) Monolith. `cost_usd=null`; no API
key recorded or present in artifacts; remote key files removed and temp dirs
cleaned.

**Per-shape/ratio medians (baseline = `minimal_queue_app`, M = `mansio`):**

| Host | Shape | Overlap | Jain (B/M) | Gini (B/M) | Wait p95 ms (B/M) | Wait p99 ms (B/M) | Starvation max ms (B/M) | Tasks/s (B/M) | CPU ms (B/M) | API p95 ms (B/M) | Tokens (B/M) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| buttercup | small | 0.25 | 1.0 / 1.0 | 0.0 / 0.0 | 4.2716 / 2.6383 | 4.2716 / 2.6383 | 1459.2159 / 1202.7329 | 3.3781 / 3.4158 | 144.0597 / 178.1414 | 578.4878 / 552.0705 | 975.0 / 975.0 |
| buttercup | small | 1 | 1.0 / 1.0 | 0.0 / 0.0 | 4.7486 / 6.0851 | 4.7486 / 6.0851 | 1207.0383 / 1179.3105 | 3.4035 / 3.4187 | 154.7894 / 208.8436 | 515.3408 / 572.7905 | 975.0 / 975.0 |
| buttercup | medium | 0.25 | 0.9474 / 0.9474 | 0.125 / 0.125 | 2740.7811 / 2524.9636 | 3628.2041 / 3410.8011 | 2348.2699 / 2202.6219 | 3.8271 / 3.927 | 543.4075 / 809.2426 | 569.6285 / 545.7494 | 3028.0 / 3040.0 |
| buttercup | medium | 1 | 0.973 / 1.0 | 0.0729 / 0.0 | 1884.3815 / 1990.7599 | 2627.403 / 2152.6599 | 2271.9242 / 2240.5404 | 3.722 / 3.847 | 553.5061 / 921.8219 | 580.8447 / 552.8284 | 2936.0 / 2936.0 |
| buttercup | wide | 0.25 | 0.96 / 0.96 | 0.1146 / 0.1146 | 8976.6413 / 8729.0802 | 10796.8303 / 9770.7154 | 2684.3213 / 2178.6357 | 3.8192 / 3.97 | 930.7569 / 1592.6867 | 625.1959 / 571.3841 | 5813.0 / 5813.0 |
| buttercup | wide | 1 | 0.9931 / 0.9931 | 0.0365 / 0.0365 | 7277.9076 / 7103.2197 | 8494.9815 / 9413.54 | 2185.9519 / 2288.1207 | 3.9647 / 3.8285 | 779.1191 / 1523.4082 | 569.9493 / 560.35 | 5848.0 / 5813.0 |
| buttercup | large | 0.25 | 0.9078 / 0.9275 | 0.151 / 0.1458 | 3367.2712 / 2757.8029 | 5379.616 / 3250.3328 | 3046.2168 / 3135.7908 | 3.9014 / 3.9331 | 711.0801 / 1439.4698 | 540.0337 / 538.0273 | 3824.0 / 3824.0 |
| buttercup | large | 1 | 0.9697 / 0.9697 | 0.0833 / 0.0833 | 2032.8184 / 2151.1791 | 2334.4152 / 2552.8331 | 3082.4463 / 3101.5051 | 4.0074 / 3.9945 | 713.1838 / 1455.8708 | 548.0648 / 568.4686 | 3824.0 / 3825.0 |
| monolith | small | 0.25 | 1.0 / 1.0 | 0.0 / 0.0 | 1.0432 / 1.3884 | 1.0432 / 1.3884 | 1415.3987 / 1169.8242 | 3.0644 / 3.5422 | 44.9787 / 51.2815 | 751.2586 / 545.1093 | 984.0 / 975.0 |
| monolith | small | 1 | 1.0 / 1.0 | 0.0 / 0.0 | 1.0617 / 1.3468 | 1.0617 / 1.3468 | 1260.4695 / 1223.792 | 3.4368 / 3.3912 | 48.0484 / 58.3262 | 557.3418 / 540.57 | 975.0 / 975.0 |
| monolith | medium | 0.25 | 0.9474 / 0.9474 | 0.125 / 0.125 | 3059.6366 / 2577.8106 | 3985.4959 / 3090.4931 | 2361.4183 / 2117.3709 | 3.9146 / 3.9472 | 125.3319 / 192.5658 | 528.9745 / 582.8922 | 2936.0 / 2936.0 |
| monolith | medium | 1 | 1.0 / 0.973 | 0.0 / 0.0729 | 2186.0599 / 2201.5263 | 2468.662 / 2624.4585 | 2185.9642 / 2152.3279 | 3.9195 / 3.8855 | 122.4804 / 227.2376 | 535.0516 / 532.0625 | 2936.0 / 2936.0 |
| monolith | wide | 0.25 | 0.9536 / 0.96 | 0.1198 / 0.1146 | 8477.462 / 8280.6167 | 10233.564 / 10277.229 | 2269.2757 / 2202.4999 | 3.9443 / 3.9529 | 245.1065 / 436.411 | 580.1468 / 565.1077 | 5813.0 / 5813.0 |
| monolith | wide | 1 | 0.9863 / 0.9863 | 0.0625 / 0.0625 | 7472.6562 / 7042.3374 | 9169.2929 / 8848.8409 | 2380.4524 / 2248.0576 | 3.9882 / 3.9911 | 238.3813 / 462.3261 | 565.8797 / 596.4198 | 5842.0 / 5813.0 |
| monolith | large | 0.25 | 0.9275 / 0.9275 | 0.1458 / 0.1458 | 3099.8851 / 3141.5737 | 4031.8302 / 3645.7946 | 3104.8772 / 3568.3695 | 3.9704 / 3.6847 | 179.9107 / 444.2106 | 574.3162 / 722.5945 | 3824.0 / 3824.0 |
| monolith | large | 1 | 0.9697 / 0.9697 | 0.0833 / 0.0833 | 2122.1316 / 2344.0005 | 2687.0774 / 2420.7395 | 3120.9311 / 3094.3096 | 3.959 / 3.9783 | 191.4598 / 464.7151 | 570.782 / 542.1237 | 3832.0 / 3824.0 |

**Paired `(shape, seed, overlap_ratio)` cells (24 pairs/host):**

| Host | Metric (Mansio - baseline) | Median delta | 95% bootstrap CI | Favors M/B/tie (of 24) |
| --- | --- | --- | --- | --- |
| buttercup | Jain | 0.0 | [0.0, 0.0] | 5/0/19 |
| buttercup | Gini | 0.0 | [0.0, 0.0] | 5/0/19 |
| buttercup | Wait p50 | 0.5534 | [-0.36635, 2.6926] | 7/17/0 |
| buttercup | Wait p95 | -1.0001 | [-215.8175, 57.9934] | 13/11/0 |
| buttercup | Wait p99 | 0.3114 | [-271.1694, 91.6119] | 12/12/0 |
| buttercup | Starvation mean | -51.6827 | [-122.9354, -11.9769] | 18/6/0 |
| buttercup | Starvation max | -59.1628 | [-120.1939, 62.2805] | 13/11/0 |
| buttercup | Throughput | 0.0025 | [-0.0594, 0.0999] | 12/12/0 |
| buttercup | CPU | 484.5594 | [174.3666, 660.4129] | 0/24/0 |
| buttercup | API p95 | -7.6815 | [-36.278, 13.8803] | 13/11/0 |
| buttercup | Tokens | 0.0 | [0.0, 0.0] | 3/5/16 |
| buttercup | Token budget util | 0.0 | [0.0, 0.0] | 3/5/16 |
| monolith | Jain | 0.0 | [0.0, 0.0] | 3/4/17 |
| monolith | Gini | 0.0 | [0.0, 0.0] | 3/4/17 |
| monolith | Wait p50 | 0.1378 | [0.0868, 1.0656] | 7/17/0 |
| monolith | Wait p95 | 0.0359 | [-425.0826, 21.03325] | 12/12/0 |
| monolith | Wait p99 | -22.5952 | [-253.7258, 0.3779] | 13/11/0 |
| monolith | Starvation mean | -4.5208 | [-133.5488, 24.1135] | 14/10/0 |
| monolith | Starvation max | -28.5647 | [-129.5088, 29.5689] | 14/10/0 |
| monolith | Throughput | 0.0141 | [-0.0456, 0.144] | 13/11/0 |
| monolith | CPU | 136.5201 | [60.2675, 225.0417] | 1/23/0 |
| monolith | API p95 | -5.5561 | [-33.9161, 49.177] | 12/12/0 |
| monolith | Tokens | 0.0 | [0.0, 0.0] | 7/6/11 |
| monolith | Token budget util | 0.0 | [0.0, 0.0] | 7/6/11 |

**Findings (negative/mixed result for Mansio fairness advantage):**

- **H2 not supported / falsified as a consistent advantage.** Jain/Gini
  medians mostly tie (paired median delta 0; Buttercup Mansio 5/baseline 0/
  ties 19 cells, Monolith Mansio 3/baseline 4/ties 17). The handful of
  Buttercup fairness improvements are small and shape-specific (medium
  overlap=1 Jain +0.027 [0.027, 0.053], 3/0; large overlap=0.25 Jain +0
  [0,0.020], 1/0), while Monolith medium overlap=1 reverses small fairness
  direction (Jain delta -0.027, baseline 2/1).
- **P95/P99 tail waits do not improve consistently with overlap or queue
  depth.** Overall paired P99 delta is +0.31 ms [-271.17, 91.61] (12/12 split)
  on Buttercup and -22.60 ms [-253.73, 0.38] (13/11) on Monolith. High-depth
  Buttercup `wide` overlap=1 is worse for Mansio (+738.42 ms [637.39, 918.56],
  baseline 3/3), while Buttercup `medium` overlap=1 is better (-591.81 ms
  [-1117.57, -463.74], Mansio 3/3); Monolith shows a different mix (`medium`
  overlap=0.25 -253.73 ms [-1391.67, -45.17] Mansio 3/3; `small` overlap=0.25
  +0.345 ms [0.097, 0.472] baseline 3/3). Pooled all-task P99s (Buttercup
  baseline/Mansio = 8976.64/9413.54 ms; Monolith 9169.06/8939.69 ms) reflect
  mixed tail behavior and include workload-scale differences.
- **Starvation:** Buttercup overall mean starvation delta -51.68 ms
  [-122.94, -11.98] (Mansio 18/6), max delta -59.16 ms [-120.19, 62.28]
  (13/11); Monolith mean delta -4.52 ms [-133.55, 24.11] (14/10), max -28.56
  ms [-129.51, 29.57] (14/10). Small mean improvement does not replicate
  consistently across hosts/shapes; per-shape CIs mostly span zero.
- **Throughput and tokens:** throughput paired deltas are near zero and mixed
  (Buttercup +0.0025 [-0.0594, 0.0999] tasks/s 12/12; Monolith +0.0141
  [-0.0456, 0.1440] 13/11). Tokens are effectively matched (protocol totals
  81,624 vs 81,641 Buttercup; 81,647 vs 81,523 Monolith; paired median delta
  0 with CI [0,0] due ties/mixed cells); all 96 trials within per-trial
  2x-call/200-token-per-task caps.
- **CPU overhead is robust:** Mansio CPU higher in every Buttercup cell
  (median +484.56 ms [174.37, 660.41], baseline 24/24) and in 23/24 Monolith
  cells (median +136.52 ms [60.27, 225.04], baseline 23/1). Per-shape CPU
  favors baseline 6/6 on Buttercup for all shapes and 6/6 for Monolith
  medium/wide/large (small 5/1).
- **API latency:** paired API p95 differences are small/mixed (Buttercup
  -7.68 ms [-36.28, 13.88], 13/11; Monolith -5.56 ms [-33.92, 49.18], 12/12)
  and do not explain a fairness claim; CPU/task-wait measures include local
  protocol overhead.

**Reproducibility artifacts (`research/overlap_contention/results/`):**

- `buttercup-contention.json` sha256
  `e6fc1d061cf74b34817b081ec0a75a91e1414dc715cf380578149f3eba94505f`
- `buttercup-contention_summary.json` sha256
  `aaa6531f3389d845968cad22b5a11f0c2444f3cbb99b5d861828d9a0ce4c740f`
- `monolith-contention.json` sha256
  `4baff97597e6dc9eb0411f96aaeb80dad25169a8fd785d9d4c1e9cf1ba718e79`
- `monolith-contention_summary.json` sha256
  `a4bf2ba9abfbf5fe5458ed0c6309f59869123772f21b04737f86ae122e600bbf`
- `SHA256SUMS` sha256
  `e974ded6b91307951ee749eca1ac733075009d9058912b21de47614abc98e86d`
  (4/4 verified; recorded dependency SHA-256 map matches current tree).


## Limitations

- Two-stage modular arithmetic exact oracle is not SWE task quality or
  long-horizon collaboration; shapes are bounded to <=48 tasks/trial.
- Completion fairness has a ceiling effect because tasks/agent is integral for
  `small`/`medium`/`wide` (2/3/6), reducing fairness sensitivity; only `large`
  has fractional 2.67 tasks/agent.
- Zero-work absence depends on nonzero model-call latency (real calls ~0.5 s);
  roots >= agents is necessary but synthetic instantaneous tasks can still be
  re-claimed by one fast worker before others wake (covered by a simulated-
  latency regression test; live raw runs had zero work agents 0/96).
- 3 seeds and 2 overlap densities per shape; paired strata have small cell
  counts (3-24 cells), shared provider/gateway variance, and descriptive CIs.
- Queue depth, agent/project scale, and pending-root contention are varied via
  four shapes, not a full orthogonal factorial; cross-shape comparisons retain
  workload-size confounds.
- Local SQLite WAL reference backend only; no PostgreSQL/multi-host/failover/
  replication/NFS claim.
- No dollar price exposed by gateway (`cost_usd=null`); token/call budgets are
  proxies. CPU measured per-process, not total host CPU.
