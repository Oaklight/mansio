# Controlled multi-model coordination experiments (Mansio v1 research)

Date: 2026-12-19
Host: `lambda10` (Linux 5.15.0-177-generic x86_64; script directory on ext4,
results directory on NFSv4). The experiment makes no live SQLite writes.
Invocation was pinned to `taskset -c 0`, `nice -n 19`, and
`ulimit -t 120 -v 2097152 -n 256 -f 131072` (external shell wrappers; recorded
as narrative only, not embedded in the script). These are bounded fixed-work
trials against the Rosetta chat-completions gateway through the existing
lambda10 user tunnel; no sustained load was run, and shared-host policy/quota
remains `未确认`.

## Model ID verification (Rosetta `/v1/models`, no keys exposed)

`GET /v1/models` returned 43 models. Every result file records requested
presence, run-model presence, metadata subset, and direct chat probes for each
name (`models_api` in each JSON). No API key or credential is written to
results or logs.

| requested ID | in `/v1/models` | direct probe result | run in experiments |
| --- | --- | --- | --- |
| `inkling-2-small` | yes | 200 | yes |
| `muse-spark-open` | yes | 200 (response `model` is `muse-spark-bf16`) | yes |
| `ergo` | yes | 200 | yes |
| `nemohonk-flash` | **no** | 404 `Unknown model` | no |
| `nemohonk-nano` | **no** | 404 `Unknown model` | no |
| `nemochonk-flash` | yes | 200 | yes, labeled separately |
| `nemochonk-nano` | yes | 200 | yes, labeled separately |

The requested IDs `nemohonk-flash` and `nemohonk-nano` are not configured by
the API. The API exposes `nemochonk-flash` and `nemochonk-nano`; those exact
API IDs were run and are labeled separately. Recorded in every result JSON
(`models_api.requested_presence`, `models_api.missing_requested_models`,
`models_api.id_mapping_note`, `models_api.direct_probes`), with no silent
substitution under the requested spelling.

### Direct-probe accounting (separate from matrix totals)

Each suite runs 5 direct probes once (one per requested model, before matrix
arms and before limiter/budget setup): 3 return HTTP 200 (`inkling-2-small`,
`muse-spark-open`, `ergo`) and 2 return HTTP 404 (`nemohonk-flash`,
`nemohonk-nano`). Probes use `max_tokens=8`, `temperature=0`, `tools=[]`,
`max_attempts=1`. Each probe result records request parameters, attempts,
latency, response model, and parsed usage. Per suite: 5 calls, 3 successful,
2 failed (404), 222 prompt tokens, 24 completion tokens, 19 reasoning tokens,
246 total tokens. Across four suites: 20 calls, 984 total tokens. These are
explicitly **outside** matrix totals: top-level `direct_probe_accounting`
summarizes them and `models_api.direct_probes` holds per-probe usage; they are
not included in `totals.calls` or `totals.total_tokens`. Matrix-grand totals
in the summary JSON also list `direct_probe_calls`, `direct_probe_failed_calls`,
and `direct_probe_total_tokens` separately.

## Controlled design

- **Workload**: 18 deterministic tasks (`task_id` `t00`..`t17`), 6 categories
  (`arith`, `unit`, `string`, `json`, `logic`, `code`) x 3 difficulty levels
  (easy/medium/hard), fixed seed `20261219`. Same task list for every arm.
- **Verification oracle**: exact normalized match against each task's
  deterministic expected value (strip whitespace, matching surrounding
  quotes/backticks, one trailing period; logic answers case-insensitive).
  Independent of the model verifier role.
- **Prompts/tools/context**: one prompt template per role, identical across
  arms and models: `router`, `planner`, `worker`, `verifier` (templates in
  result JSON `prompt_templates`). Tools: none (`tools: []`). Role order in
  full pipelines: router -> planner -> worker -> verifier.
- **Generation config** (identical for all models/roles/arms):
  `temperature=0`, `seed=20261219`, `frequency_penalty=0.5`,
  `reasoning_effort="low"`, `max_tokens=1024`,
  `context_budget_tokens=2048` (input+output allowance per request;
  `allocated = prompt_tokens + max_tokens`, `actual = prompt_tokens +
  completion_tokens`; 0 allocated or actual violations in final runs).
- **Concurrency / explicit rate limits**: main suites used global task
  concurrency 4, per-model concurrency 2, per-model minimum start interval
  0.1 s, and `max_calls=1500`. Scale suite used global concurrency 1/4/8,
  per-model concurrency `min(global, 4)`, same 0.1 s minimum interval and
  `max_calls=1500`. Admission uses a FIFO ticket/condition limiter; per-call
  `queue_wait_ms`, `interval_wait_ms`, and `concurrency_wait_ms` are recorded,
  along with peak in-flight and per-model peaks.
- **Retry rules**: per logical call, `max_attempts=2` total; retry only on
  timeout/network error and HTTP 429/5xx with 1.0 s backoff, same model,
  prompt, seed and parameters. No retry on answer content or other 4xx.
  Timeout 45 s per HTTP attempt.
- **Stage semantics**: worker is required. Router, planner, and verifier are
  advisory: failed or empty advisory stages are recorded in `advisory_failures`
  and `coordination.*_failures`, and the pipeline falls back (no hint / no
  plan / worker answer as final answer). A failed or empty worker sets
  `failed_stage` and the task is not completed. Final verification always uses
  the independent oracle on `final_answer`.
- **Accounting**: every matrix call records prompt hash, model requested and
  returned, attempt latencies/status/errors, usage (prompt/completion/total/
  reasoning tokens), finish reason, and content up to 1000 chars. Per task:
  stage statuses, advisory failures, answers, oracle verification, router
  correctness, planner non-empty, verifier action/fix outcomes, tokens, wall
  time.
- **Cost**: Rosetta `/v1/models` exposes no price/cost field and chat
  completions return no cost. USD cost and USD per verified result are
  recorded as `null` (not invented); token usage and `tokens_per_verified_result`
  are reported as cost proxies.

## Arms

- 5 worker-only homogeneous baselines (`worker_only_<model>`).
- 5 homogeneous 4-role team baselines (`team4_<model>`: router=planner=worker=verifier=same model).
- 7 role-ablation / mixed arms around worker `inkling-2-small`:
  - planner effect: `planner_inkling__worker_inkling`, `planner_muse__worker_inkling`
  - verifier effect: `worker_inkling__verifier_inkling`, `worker_inkling__verifier_ergo`
  - router effect: `router_inkling__worker_inkling`, `router_nano__worker_inkling`
  - full mixed team: `mixed_full_nano_muse_inkling_ergo` (router=`nemochonk-nano`, planner=`muse-spark-open`, worker=`inkling-2-small`, verifier=`ergo`)
- 6 scale cells for `inkling-2-small` and `nemochonk-nano`, worker-only, global concurrency 1/4/8.

## Results (final matched runs)

All four files were produced by the same script SHA-256
`132377f17e0e56f56372eea8cbf8e1a62bcb4de0d9a0c1cf451c6d433c79cf60` from repo
commit `ea210cda11b69fb69fd406eb0047fa5de7577e0c` (`summarize_results.py`
SHA-256 `55d6a545ae7c32b486fd893a15afb1d8dd703c1a0340556413edb89022901a89`).
Gateway version: `0.14.1` (gateway and core). Gateway `/health` reported
`status=degraded`, `ready=true` at start and end of every suite because the
gateway reported one critical provider in its global pool (`/health/ready`
returned 503 with `critical_providers=1` before runs). Calls to the probe
models still succeeded: **846/846 matrix logical calls succeeded, 0 failed
calls, 0 retries, 0 timeouts, 0 empty responses, 0 truncated responses, 0
allocated or actual context-budget violations, 190,228 matrix total tokens**.
Direct probes add 20 calls / 984 tokens outside matrix totals (see above).

Across 23 arms / 414 task-runs: **414/414 completed and 414/414 verified
(1.0000 completion and verified yield in every arm)**. USD cost is `null`
everywhere because the gateway publishes no price/cost field.

### Worker-only homogeneous baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `worker_only_ergo` | worker=ergo | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 3334 | 185.222 | 1430.3/5162.8 | 3418.949/6840.997 | 3419.006/6841.049 | 19.35 | null |
| `worker_only_flash` | worker=nemochonk-flash | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 1895 | 105.278 | 837.6/1437.9 | 1671.522/2371.545 | 1671.586/2371.621 | 8.62 | null |
| `worker_only_inkling` | worker=inkling-2-small | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 2684 | 149.111 | 1179.7/1620.3 | 2372.670/2832.312 | 2372.757/2832.397 | 11.53 | null |
| `worker_only_muse` | worker=muse-spark-open | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 5667 | 314.833 | 3774.3/4671.9 | 7011.695/8365.801 | 7011.772/8365.867 | 32.25 | null |
| `worker_only_nano` | worker=nemochonk-nano | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 2022 | 112.333 | 733.5/973.1 | 1455.704/1837.644 | 1455.787/1837.729 | 7.29 | null |

### Homogeneous 4-role team baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `team4_ergo` | planner=ergo, router=ergo, verifier=ergo, worker=ergo | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 19525 | 1084.722 | 2053.6/10781.6 | 4802.642/13551.673 | 23188.606/59755.697 | 148.98 | null |
| `team4_flash` | planner=nemochonk-flash, router=nemochonk-flash, verifier=nemochonk-flash, worker=nemochonk-flash | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 12160 | 675.556 | 981.5/2283.1 | 2197.761/3373.965 | 8784.465/10869.690 | 42.93 | null |
| `team4_inkling` | planner=inkling-2-small, router=inkling-2-small, verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 15139 | 841.056 | 1398.5/2226.6 | 2699.792/3987.143 | 11345.436/14029.977 | 53.60 | null |
| `team4_muse` | planner=muse-spark-open, router=muse-spark-open, verifier=muse-spark-open, worker=muse-spark-open | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 31551 | 1752.833 | 3277.4/9003.3 | 6642.547/15410.692 | 32501.806/37690.933 | 158.56 | null |
| `team4_nano` | planner=nemochonk-nano, router=nemochonk-nano, verifier=nemochonk-nano, worker=nemochonk-nano | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 12871 | 715.056 | 929.5/1674.2 | 1860.247/2815.793 | 7730.291/8997.139 | 36.48 | null |

### Role allocation / mixed-team ablations

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `mixed_full_nano_muse_inkling_ergo` | planner=muse-spark-open, router=nemochonk-nano, verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 21296 | 1183.111 | 1770.6/10561.3 | 1770.808/15549.541 | 17518.267/20895.968 | 82.72 | null |
| `planner_inkling__worker_inkling` | planner=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7045 | 391.389 | 2592.1/4526.2 | 5103.448/7137.155 | 9941.759/15920.704 | 49.84 | null |
| `planner_muse__worker_inkling` | planner=muse-spark-open, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 13750 | 763.889 | 4033.7/12524.8 | 4033.937/19207.228 | 15444.036/24302.798 | 83.49 | null |
| `router_inkling__worker_inkling` | router=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6786 | 377.000 | 1923.6/2971.1 | 4183.450/5479.411 | 7737.009/9176.326 | 38.44 | null |
| `router_nano__worker_inkling` | router=nemochonk-nano, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6147 | 341.500 | 1589.4/3999.5 | 2302.478/6227.117 | 4844.103/11807.230 | 26.76 | null |
| `worker_inkling__verifier_ergo` | verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6771 | 376.167 | 1760.0/3553.5 | 1968.336/4698.201 | 4723.672/7012.841 | 22.86 | null |
| `worker_inkling__verifier_inkling` | verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6760 | 375.556 | 2053.4/4980.5 | 3974.240/8562.732 | 8332.628/14342.229 | 43.59 | null |

### Coordination quality

Counts are over the 18 tasks in each arm. `advisory failures` counts failed or
empty router/planner/verifier responses; final runs had zero.

| arm | router accuracy | router parse failures | planner nonempty | verifier PASS | verifier FIX | fix correct/wrong | verifier parse failures | broke/recovered | advisory failures |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- | ---: |
| `team4_ergo` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `team4_flash` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `team4_inkling` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `team4_muse` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `team4_nano` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `mixed_full_nano_muse_inkling_ergo` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `planner_inkling__worker_inkling` | n/a | 0 | 1.0 | 0 | 0 | 0/0 | 0 | 0/0 | 0 |
| `planner_muse__worker_inkling` | n/a | 0 | 1.0 | 0 | 0 | 0/0 | 0 | 0/0 | 0 |
| `router_inkling__worker_inkling` | 1.0 | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 | 0 |
| `router_nano__worker_inkling` | 1.0 | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 | 0 |
| `worker_inkling__verifier_ergo` | n/a | 0 | n/a | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `worker_inkling__verifier_inkling` | n/a | 0 | n/a | 18 | 0 | 0/0 | 0 | 0/0 | 0 |
| `worker_only_*` (5 arms) | n/a | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 | 0 |
| `scale_*` (6 arms) | n/a | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 | 0 |

Router category accuracy was 1.0 and planner output non-empty in all arms
with those roles; every verifier returned a parseable PASS on the first
worker answer. No verifier repair was exercised, so verifier ability to fix a
wrong worker answer or avoid breaking a correct one is not measured by this
task set; all tested worker answers were already correct under the final
shared configuration. On this workload the extra coordination stages added
token and latency overhead but did not increase verified yield.

### Scale ladder with explicit rate limits

Limiter wait columns are the target model's FIFO queue wait (`p50/p95/max`
ms); `call p50/p95` includes queue wait plus provider latency.

| arm | model | global concurrency | per-model concurrency | peak inflight | limiter queue wait p50/p95/max ms | wall s | throughput tasks/s | attempt p50/p95 ms | call p50/p95 ms | tokens / verified | completion / verified |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | --- | ---: | --- |
| `scale_c1__worker_only_inkling-2-small` | inkling-2-small | 1 | 1 | 1 | 0.010/0.011/0.011 | 39.59 | 0.4546 | 2155.8/3446.6 | 2155.979/3446.862 | 159.056 | 1.0/1.0 |
| `scale_c1__worker_only_nemochonk-nano` | nemochonk-nano | 1 | 1 | 1 | 0.009/0.010/0.010 | 12.89 | 1.3961 | 701.9/1046.4 | 702.104/1046.606 | 110.278 | 1.0/1.0 |
| `scale_c4__worker_only_inkling-2-small` | inkling-2-small | 4 | 4 | 4 | 0.009/302.693/302.693 | 10.78 | 1.6703 | 1634.2/4875.7 | 1634.434/4875.894 | 160.611 | 1.0/1.0 |
| `scale_c4__worker_only_nemochonk-nano` | nemochonk-nano | 4 | 4 | 4 | 34.716/299.346/299.346 | 3.98 | 4.5245 | 694.4/1046.2 | 777.091/1046.400 | 111.111 | 1.0/1.0 |
| `scale_c8__worker_only_inkling-2-small` | inkling-2-small | 8 | 4 | 4 | 1543.729/2416.990/2416.990 | 13.62 | 1.3217 | 1602.0/7555.5 | 3337.228/9719.119 | 171.889 | 1.0/1.0 |
| `scale_c8__worker_only_nemochonk-nano` | nemochonk-nano | 8 | 4 | 4 | 707.801/1439.118/1439.118 | 4.27 | 4.2159 | 719.9/1168.5 | 1427.949/2130.932 | 110.667 | 1.0/1.0 |

Concurrency 1 -> 4 reduced wall time and increased throughput on both models
(inkling 0.45 -> 1.67 tasks/s; nano 1.40 -> 4.52 tasks/s). Concurrency 8
exceeds the explicit per-model concurrency cap of 4: peak in-flight stayed 4,
queue waits increased to ~0.7-2.4 s, and call p50/p95 latency increased
(inkling 1.63/4.88 -> 3.34/9.72 s; nano 0.78/1.05 -> 1.43/2.13 s), while wall
time worsened (inkling 10.78 -> 13.62 s; nano 3.98 -> 4.27 s). All cells
verified 18/18 with zero failures/timeouts. The concurrency-1 inkling cell in
this run had unusually high attempt latency (p50 2.16 s vs c4 1.63 s) on the
shared gateway, which makes its wall improvement from c1 to c4 look larger
than provider latency alone would explain.

### Key comparisons (final matched runs)

- **Verified yield and completion**: 1.0 (18/18) in every final arm; no model
  or team outperformed another on this bounded task set once the shared
  configuration gave reasoning models enough budget. This task set is too
  easy to separate model accuracy.
- **Worker-only efficiency**: `nemochonk-flash` and `nemochonk-nano` gave the
  lowest tokens/verified (105.3 and 112.3) and fastest attempt p50 latency
  (837.6 and 733.5 ms); `inkling-2-small` 149.1 tokens/verified, 1179.7 ms;
  `ergo` 185.2, 1430.3 ms; `muse-spark-open` 314.8, 3774.3 ms. Arm wall time
  also reflects per-model queueing: `worker_only_nano` 7.29 s,
  `worker_only_flash` 8.62 s, `worker_only_inkling` 11.53 s,
  `worker_only_ergo` 19.35 s, `worker_only_muse` 32.25 s.
- **Team overhead**: 4-role homogeneous teams used about 5.6x-6.4x more
  tokens per verified result than their worker-only baseline (`flash` 675.6 vs
  105.3; `nano` 715.1 vs 112.3; `inkling` 841.1 vs 149.1; `ergo` 1084.7 vs
  185.2; `muse` 1752.8 vs 314.8) and had longer task walls. `team4_muse` took
  158.56 s arm wall / 32.5 s p50 task wall versus 32.25 s arm wall for
  `worker_only_muse`; `team4_flash` 42.93 s versus 8.62 s.
- **Role choices**: substituting `nemochonk-nano` as router reduced
  tokens/verified (341.5 vs 377.0) and arm wall (26.76 vs 38.44 s) versus
  `inkling-2-small` router with the same router accuracy (1.0). Substituting
  `muse-spark-open` as planner increased tokens/verified (763.9 vs 391.4) and
  arm wall (83.49 vs 49.84 s) versus `inkling-2-small` planner. Verifier
  substitution `ergo` vs `inkling-2-small` was similar in tokens (376.2 vs
  375.6) and arm wall (22.86 vs 43.59 s) with no verifier differences (all
  PASS). The full mixed team used 1183.1 tokens/verified and 82.72 s arm wall,
  more than homogeneous `team4_flash` (675.6, 42.93 s) or `team4_nano` (715.1,
  36.48 s). In the mixed team, planner `muse` remained the token/latency
  bottleneck (10,382 of 21,296 tokens; 12.56 s p50 planner call). On this
  workload, cheaper small-model roles dominated when yields tied.
- **Latency definitions**: "attempt p50/p95" is final successful HTTP attempt
  latency (provider call only); "call p50/p95" includes per-model FIFO
  limiter queue wait and attempt latency plus retries; "task wall" is
  end-to-end per task (all stages and queueing); "arm wall" is suite section
  wall time. High p95 call/task values reflect FIFO queueing under the
  explicit per-model concurrency limit, not only provider latency.

## Defects investigated and fixed (matched baselines rerun)

1. **Reasoning-budget truncation and empty stage content**: early harness
   configurations with `max_tokens=256`/`512`, no `reasoning_effort` setting,
   and vague router/planner prompts produced empty content after reasoning
   tokens hit the limit (`finish_reason=length`). Probes showed providers honor
   `reasoning_effort="low"`. Final configuration uses `reasoning_effort="low"`,
   `max_tokens=1024`, context budget 2048, explicit router category
   definitions including the JSON-task precedence rule, and a one-sentence
   planner prompt. All matched suites were rerun; final runs have 0 empty or
   truncated responses and 0 completed-call failures.
2. **Unfair semaphore queueing**: the first harness used
   `threading.Semaphore` per model plus a sleep for the minimum interval.
   Reviewer analysis and local admission-order tests showed semaphores are not
   FIFO, so later tasks could take slots while early tasks waited, and the
   old `limiter_wait_ms` recorded only the interval sleep. Replaced with a
   FIFO ticket/condition `ModelLimiter` and separate `queue_wait_ms`,
   `interval_wait_ms`, `concurrency_wait_ms` per call; local admission-order
   test confirmed tasks were admitted in arrival order. All four suites were
   rerun under the fixed limiter; earlier latency/queue numbers were
   retracted and are not used here.
3. **Gateway health and restarts**: intermediate runs hit an HTTP 521 gateway
   restart/upgrade window (gateway/core `0.14.1.dev4` -> `dev5` -> `0.14.1`)
   and 45 s timeouts. Every result records `gateway_health` start/end
   snapshots; the preflight fails closed on non-200, non-JSON, unready, or
   unexpected status responses. Final runs used gateway `0.14.1`, which
   reported `status=degraded` (`ready=true`) throughout because of one
   critical provider in the gateway's global provider pool (`/health/ready`
   returned 503, `critical_providers=1`). The preflight allows a ready gateway
   reporting `degraded` and records exact status; final runs had 0 failed
   calls and 0 retries/timeouts (an earlier matched run under the same degraded
   state had 2 timeouts in `team4_ergo` planner that succeeded on retry).
   Exact degraded cause is `未确认` from public `/health` data alone.
4. **Advisory stage failure discarding a worker result**: before the fix, an
   empty/failed router, planner, or verifier marked the entire task failed.
   Router, planner, and verifier are now advisory: failures are recorded in
   `advisory_failures` and coordination failure counts, and the pipeline
   falls back (empty hint/plan, or worker answer as final answer) so a usable
   worker answer is not discarded. Worker failure still marks the task
   incomplete. Final matched runs had 0 advisory failures. Earlier development
   reruns of `team4_ergo` observed an empty verifier response on one hard task
   and a wrong verifier FIX on one task; those anomalies did not recur in the
   final matched runs and are not included in the tables above.
5. **Model ID mismatch**: requested `nemohonk-*` IDs are absent (404); actual
   API IDs `nemochonk-*` were verified and labeled separately rather than
   silently substituted.
6. **Direct-probe accounting**: direct availability probes previously called
   `/v1/chat/completions` before budget/limiter setup and recorded neither
   usage nor call counts. They now record request parameters, attempts,
   latency, response model, and token usage per probe, and are summarized in
   top-level `direct_probe_accounting` explicitly outside matrix totals; the
   four suites were rerun under the updated script and summary regenerated.
7. **Response-model alias**: `muse-spark-open` returns `model:
   "muse-spark-bf16"` in chat responses; recorded per call.
8. **Completion metric**: empty-content HTTP 200 responses are classified as
   empty stage failures (`*_empty`) rather than completed tasks, and
   `failed_stage_counts`/`empty_responses`/`truncated_responses` are recorded.

## Limitations

- 18 tasks, one fixed seed, and all final arms 18/18 verified: accuracy does
  not discriminate models; conclusions are about token, latency, and
  coordination overhead on easy deterministic tasks.
- One run per arm; no repeated-seed variance estimate. Shared gateway,
  tunnel, and concurrent external traffic can move latency p50/p95 (e.g.,
  scale concurrency-1 inkling latency was unusually high in this run).
- Gateway status was globally `degraded` (one critical provider in the pool)
  during final runs; exact affected provider `未确认`. All calls to the probe
  models succeeded, but latency may be affected.
- No USD cost or USD per verified result is available (`null`); tokens per
  verified result is only a proxy.
- Verifier repair and verifier harm are not exercised by final runs (all
  worker answers were already correct and every verifier returned PASS).
- Bounded fixed-work trials only; no sustained load; shared-host policy/quota
  remains `未确认`.

## Provenance and files

- `multimodel_probe.py`: harness (stdlib only; SHA-256
  `132377f17e0e56f56372eea8cbf8e1a62bcb4de0d9a0c1cf451c6d433c79cf60`, repo
  commit `ea210cda11b69fb69fd406eb0047fa5de7577e0c`).
- `summarize_results.py`: summary generator (SHA-256
  `55d6a545ae7c32b486fd893a15afb1d8dd703c1a0340556413edb89022901a89`).
- `results/multimodel-worker-only.json`: 5 homogeneous worker baselines (90 matrix calls + 5 direct probes).
- `results/multimodel-team4.json`: 5 homogeneous 4-role team baselines (360 matrix calls + 5 direct probes).
- `results/multimodel-ablation.json`: 7 role-ablation/mixed arms (288 matrix calls + 5 direct probes).
- `results/multimodel-scale.json`: 6 explicit-rate-limit scale cells (108 matrix calls + 5 direct probes).
- `results/multimodel-summary.json`: derived per-arm metrics from the four files.
- `results/SHA256SUMS`: SHA-256 manifest for the five result/summary JSON files.
- Every result JSON embeds script SHA-256, repo commit, config, prompt
  templates, task set, oracle description, model API verification metadata
  and direct probes, direct-probe accounting, gateway health start/end,
  system/node/kernel and filesystem provenance, all matrix calls, and all
  per-task outcomes. No credentials or API key files are included.

## Publication normalization

Upstream provider identifiers were normalized to `upstream-provider-1`/`upstream-provider-2`; tunnel constants in `multimodel_probe.py` now use `MANSIO_ROSETTA_TUNNEL_*` env vars with placeholder defaults; result `script_sha256` values updated to the normalized probe; `results/SHA256SUMS` regenerated. Measurements unchanged. `summarize_results.py` now asserts that each suite's `totals.calls` and per-arm `aggregate.calls` equal the recorded call list and that `grand_totals.calls` equals the recomputed matrix total, so direct-probe calls remain separate from matrix totals.
