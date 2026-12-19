# Controlled multi-model coordination experiments (Mansio v1 research)

Date: 2026-12-19
Host: lambda10 (node-local ext4 for any temp files; this experiment makes no
live SQLite writes). Invocation was pinned to `taskset -c 0`, `nice -n 19`,
and `ulimit -t 120 -v 2097152 -n 256 -f 131072`. These are bounded fixed-work
trials against the Rosetta chat-completions gateway through the existing
lambda10 user tunnel; no sustained load was run, and shared-host policy/quota
remains `未确认`.

## Model ID verification (Rosetta `/v1/models`, no keys exposed)

`GET /v1/models` returned 43 models and the following exact-ID statuses:

| requested ID | in `/v1/models` | direct probe result | run in experiments |
| --- | --- | --- | --- |
| `inkling-2-small` | yes | 200 | yes |
| `muse-spark-open` | yes | 200 (response `model` field is `muse-spark-bf16`) | yes |
| `ergo` | yes | 200 | yes |
| `nemohonk-flash` | **no** | 404 `Unknown model` | no |
| `nemohonk-nano` | **no** | 404 `Unknown model` | no |
| `nemochonk-flash` | yes | 200 | yes, labeled separately |
| `nemochonk-nano` | yes | 200 | yes, labeled separately |

The requested IDs `nemohonk-flash` and `nemohonk-nano` are not configured by
the API. The API exposes `nemochonk-flash` and `nemochonk-nano`; those exact
API IDs were run and are labeled separately. This is explicitly recorded in
every result JSON (`models_api.requested_presence`,
`models_api.missing_requested_models`, `models_api.id_mapping_note`), with no
silent substitution under the requested spelling. Model metadata and
availability are recorded in each result JSON; no API key or credential is
written to results or logs.

## Controlled design

- **Workload**: 18 deterministic tasks (`task_id` `t00`..`t17`), 6 categories
  (`arith`, `unit`, `string`, `json`, `logic`, `code`) x 3 difficulty levels
  (easy/medium/hard), fixed seed `20261219`. Same task list for every arm.
- **Verification oracle**: exact normalized match against each task's
  deterministic expected value (strip whitespace, matching surrounding
  quotes/backticks, one trailing period; logic answers case-insensitive).
  Independent of model verifier role.
- **Prompts/tools/context**: one prompt template per role, identical across
  arms and models: `router`, `planner`, `worker`, `verifier` (templates in
  result JSON `prompt_templates`). Tools: none (`tools: []`). Same role order
  in full pipelines: router -> planner -> worker -> verifier.
- **Generation config** (identical for all models/roles/arms):
  `temperature=0`, `seed=20261219`, `frequency_penalty=0.5`,
  `reasoning_effort="low"`, `max_tokens=1024`,
  `context_budget_tokens=2048` (input+output; 0 violations in final runs).
- **Concurrency / explicit rate limits**: main suites used global task
  concurrency 4, per-model concurrency 2, per-model minimum start interval
  0.1 s, and `max_calls=1500`. Scale suite used global concurrency 1/4/8,
  per-model concurrency `min(global, 4)`, same 0.1 s minimum interval and
  `max_calls=1500`; actual peak in-flight and limiter waits are recorded.
- **Retry rules**: per logical call, `max_attempts=2` total; retry only on
  timeout/network error and HTTP 429/5xx with 1.0 s backoff, same model,
  prompt, seed and parameters. No retry on answer content or other 4xx.
  Timeout 45 s per HTTP attempt.
- **Accounting**: every logical call records prompt hash, model requested and
  returned, attempt latencies/status/errors, usage (prompt/completion/total/
  reasoning tokens), finish reason, and content up to 1000 chars. Per task:
  stage statuses, answers, oracle verification, router correctness, planner
  non-empty, verifier action/fix outcomes, tokens, wall time.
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

## Results

Final matched runs: gateway `0.14.1.dev5`, all files produced by the same
script SHA-256 `b7b49d9981d85927fd8d0ac38b351c77ed25804b7c12ceafd0ba4d2bf2a8e9f8`.
Across 23 arms / 414 task-runs / 846 calls: **all 18/18 tasks completed and
verified in every arm**, 0 failed calls, 0 retries, 0 timeouts, 0 empty or
truncated responses, 0 context-budget violations, 189,078 total tokens.
Cost is `null` everywhere because the gateway publishes no price/cost field.

### Worker-only homogeneous baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `worker_only_ergo` | worker=ergo | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 3410 | 189.444 | 1446.0/4624.3 | 1811.007/18570.159 | 1811.096/18570.213 | 18.57 | null |
| `worker_only_flash` | worker=nemochonk-flash | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 1807 | 100.389 | 793.6/1011.9 | 823.137/7623.942 | 823.213/7623.994 | 7.63 | null |
| `worker_only_inkling` | worker=inkling-2-small | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 2741 | 152.278 | 1359.4/5474.9 | 1359.627/20338.498 | 1359.704/20338.55 | 20.36 | null |
| `worker_only_muse` | worker=muse-spark-open | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 5678 | 315.444 | 2236.0/2659.8 | 2266.156/20568.098 | 2266.227/20568.15 | 20.57 | null |
| `worker_only_nano` | worker=nemochonk-nano | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 1966 | 109.222 | 719.7/1292.4 | 741.81/7109.826 | 741.887/7109.875 | 7.11 | null |

### Homogeneous 4-role team baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `team4_ergo` | planner=ergo, router=ergo, verifier=ergo, worker=ergo | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 20277 | 1126.5 | 1339.9/4456.8 | 1368.405/8280.757 | 6084.825/65284.227 | 65.29 | null |
| `team4_flash` | planner=nemochonk-flash, router=nemochonk-flash, verifier=nemochonk-flash, worker=nemochonk-flash | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 11860 | 658.889 | 825.6/1499.6 | 845.54/2126.373 | 3754.828/35631.383 | 35.63 | null |
| `team4_inkling` | planner=inkling-2-small, router=inkling-2-small, verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 15382 | 854.556 | 1452.2/2619.3 | 1489.387/5219.225 | 6334.929/63593.024 | 63.61 | null |
| `team4_muse` | planner=muse-spark-open, router=muse-spark-open, verifier=muse-spark-open, worker=muse-spark-open | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 30692 | 1705.111 | 4189.9/9328.4 | 4271.726/10593.482 | 19560.628/184501.58 | 184.50 | null |
| `team4_nano` | planner=nemochonk-nano, router=nemochonk-nano, verifier=nemochonk-nano, worker=nemochonk-nano | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 12485 | 693.611 | 750.4/1191.8 | 761.197/1289.683 | 3334.982/30287.999 | 30.29 | null |

### Role allocation / mixed-team ablations

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `mixed_full_nano_muse_inkling_ergo` | planner=muse-spark-open, router=nemochonk-nano, verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 21221 | 1178.944 | 1221.5/8606.0 | 1375.882/12816.568 | 12787.05/38961.966 | 75.50 | null |
| `planner_inkling__worker_inkling` | planner=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7137 | 396.5 | 1524.1/2771.2 | 1531.459/26197.715 | 3137.579/30350.665 | 30.35 | null |
| `planner_muse__worker_inkling` | planner=muse-spark-open, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 14013 | 778.5 | 3512.0/11474.3 | 3512.21/17447.29 | 13296.464/19827.06 | 66.43 | null |
| `router_inkling__worker_inkling` | router=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7009 | 389.389 | 1180.1/3099.6 | 1205.241/23690.303 | 2563.608/25525.948 | 25.53 | null |
| `router_nano__worker_inkling` | router=nemochonk-nano, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 5553 | 308.5 | 881.2/1532.4 | 1203.304/2391.579 | 2284.361/3148.603 | 12.05 | null |
| `worker_inkling__verifier_ergo` | verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6984 | 388.0 | 1140.2/5106.5 | 1593.117/5373.348 | 4088.278/7582.155 | 20.69 | null |
| `worker_inkling__verifier_inkling` | verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6810 | 378.333 | 1352.2/2031.2 | 1358.745/21629.356 | 2712.896/25441.63 | 25.44 | null |

### Coordination quality

| arm | router accuracy | router parse failures | planner nonempty | verifier PASS | verifier FIX | verifier fix correct/wrong | verifier parse failures | verifier broke/recovered |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- |
| `team4_ergo` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `team4_flash` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `team4_inkling` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `team4_muse` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `team4_nano` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `mixed_full_nano_muse_inkling_ergo` | 1.0 | 0 | 1.0 | 18 | 0 | 0/0 | 0 | 0/0 |
| `planner_inkling__worker_inkling` | n/a | 0 | 1.0 | 0 | 0 | 0/0 | 0 | 0/0 |
| `planner_muse__worker_inkling` | n/a | 0 | 1.0 | 0 | 0 | 0/0 | 0 | 0/0 |
| `router_inkling__worker_inkling` | 1.0 | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 |
| `router_nano__worker_inkling` | 1.0 | 0 | n/a | 0 | 0 | 0/0 | 0 | 0/0 |
| `worker_inkling__verifier_ergo` | n/a | 0 | n/a | 18 | 0 | 0/0 | 0 | 0/0 |
| `worker_inkling__verifier_inkling` | n/a | 0 | n/a | 18 | 0 | 0/0 | 0 | 0/0 |

Router category accuracy reached 1.0 in all router arms after clarifying the
category definitions in the prompt; planner output was non-empty for every
task; every verifier call returned a parseable PASS (no FIX, no parse failure,
no broken/recovered answers), because every worker answer already matched the
oracle under the final shared configuration. Therefore on this task set the
planner/router/verifier stages added coordination and token/latency overhead
but did not increase verified yield; verifier repair behavior was not
exercised (reported as a limitation, not claimed as a fix).

### Scale ladder with explicit rate limits

| arm | model | global concurrency | per-model concurrency | peak inflight | limiter wait p50/p95/max ms | wall s | throughput tasks/s | attempt p50/p95 ms | call p50/p95 ms | tokens / verified | completion / verified |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | --- | ---: | --- |
| `scale_c1__worker_only_inkling-2-small` | inkling-2-small | 1 | 1 | 1 | 0 | 21.06 | 0.8546 | 1088.3/1660.7 | 1088.454/1660.884 | 148.778 | 1.0/1.0 |
| `scale_c1__worker_only_nemochonk-nano` | nemochonk-nano | 1 | 1 | 1 | 0 | 12.40 | 1.4512 | 667.6/917.9 | 667.739/918.025 | 109.333 | 1.0/1.0 |
| `scale_c4__worker_only_inkling-2-small` | inkling-2-small | 4 | 4 | 4 | 98.949/298.593/298.593 | 7.60 | 2.3671 | 1433.3/2198.5 | 1433.445/2213.809 | 150.944 | 1.0/1.0 |
| `scale_c4__worker_only_nemochonk-nano` | nemochonk-nano | 4 | 4 | 4 | 88.896/298.607/298.607 | 3.64 | 4.9393 | 707.0/821.1 | 726.36/996.286 | 109.5 | 1.0/1.0 |
| `scale_c8__worker_only_inkling-2-small` | inkling-2-small | 8 | 4 | 4 | 99.08/298.808/298.808 | 7.35 | 2.4481 | 1381.5/2690.4 | 1618.866/7349.731 | 151.111 | 1.0/1.0 |
| `scale_c8__worker_only_nemochonk-nano` | nemochonk-nano | 8 | 4 | 4 | 69.139/298.691/298.691 | 4.15 | 4.3321 | 755.8/1531.9 | 829.246/4151.876 | 111.056 | 1.0/1.0 |

Concurrency 1 -> 4 reduced wall time and increased throughput on both models
(inkling 0.85 -> 2.37 tasks/s; nano 1.45 -> 4.94 tasks/s). Concurrency 8
hits the explicit per-model concurrency cap of 4 and the 0.1 s start interval:
peak in-flight stayed 4 and wall/throughput were similar to concurrency 4
(limiter waits up to ~299 ms recorded). All cells verified 18/18 with zero
failures/timeouts.

### Key comparisons (final matched runs)

- **Verified yield and completion**: 1.0 (18/18) in every final arm; no model
  or team outperformed another on this bounded task set once the shared
  configuration gave reasoning models enough budget.
- **Worker-only efficiency**: `nemochonk-flash` and `nemochonk-nano` gave the
  lowest tokens/verified (100.4 and 109.2) and fastest p50 attempt latency
  (793.6 and 719.7 ms); `inkling-2-small` 152.3 tokens/verified, 1359.4 ms;
  `ergo` 189.4, 1446.0 ms; `muse-spark-open` 315.4, 2236.0 ms.
- **Team overhead**: 4-role homogeneous teams used 4.3x-5.6x more tokens per
  verified result than their worker-only baseline (`flash` 658.9 vs 100.4;
  `nano` 693.6 vs 109.2; `inkling` 854.6 vs 152.3; `ergo` 1126.5 vs 189.4;
  `muse` 1705.1 vs 315.4) and had much longer task walls. `team4_muse` took
  184.5 s arm wall / 19.6 s p50 task wall versus 20.6 s arm wall for
  `worker_only_muse`; `team4_flash` 35.6 s versus 7.6 s.
- **Role choices**: `router_nano` was cheaper and faster than `router_inkling`
  with the same router accuracy (308.5 vs 389.4 tokens/verified; arm wall
  12.05 vs 25.53 s). `planner_muse` was much more expensive than
  `planner_inkling` (778.5 vs 396.5 tokens/verified; arm wall 66.4 vs 30.4 s).
  Verifier arms were similar in tokens (388.0 ergo vs 378.3 inkling) and all
  returned PASS. The full mixed team cost 1178.9 tokens/verified and 75.5 s
  arm wall, more than homogeneous `team4_flash` (658.9, 35.6 s) or
  `team4_nano` (693.6, 30.3 s). On this workload, cheaper small-model roles
  dominated when yields tied.
- **Latency definitions**: "attempt p50/p95" is provider HTTP attempt latency;
  "call p50/p95" includes per-model rate-limit/semaphore wait; "task wall" is
  end-to-end per task. High p95 call/task values reflect queueing under the
  explicit per-model concurrency=2 limit, not only provider latency.

## Defects investigated and fixed (matched baselines rerun)

1. **Shared budget truncation of reasoning models**: initial runs with
   `max_tokens=256`/`512`, `reasoning_effort` unset and vague router/planner
   prompts caused reasoning tokens to consume the whole budget and return
   empty content (`finish_reason=length`). Examples: 3/90 worker-only calls
   empty at 256 tokens; team4 router/planner empties (e.g., 7/18 router empties
   for inkling in an early run). Investigation showed the providers honor
   `reasoning_effort="low"` and that explicit category definitions and a
   one-sentence planner prompt avoid loops. Final config uses
   `reasoning_effort="low"`, `max_tokens=1024`, budget 2048, and clarified
   router/planner prompts; all suites were rerun matched. Final runs have 0
   empty/truncated responses and 0 completed-call failures.
2. **Gateway restart/upgrade during an intermediate ablation run**: one run
   observed HTTP 521 (`nemochonk-nano` router calls) and 45 s timeouts
   (`inkling-2-small`), including `mixed_full` failing 18/18 router calls.
   `/health` showed gateway/core `0.14.1.dev5` with uptime about 114 s (restart
   had occurred). The harness now records `gateway_health` start/end
   snapshots in every result JSON; all matched suites were rerun on the healthy
   `0.14.1.dev5` service (final totals above: 0 failures/timeouts/retries).
3. **Model ID mismatch**: requested `nemohonk-*` IDs are absent (404); actual
   API IDs `nemochonk-*` were verified and labeled separately rather than
   silently substituted.
4. **Response-model alias**: `muse-spark-open` returns `model:
   "muse-spark-bf16"` in chat responses; recorded per call.
5. **Completion metric**: empty-content HTTP 200 responses are now classified
   as empty stage failures (`*_empty`) rather than completed tasks, and
   `failed_stage_counts`/`empty_responses`/`truncated_responses` are recorded.

## Provenance and files

- `multimodel_probe.py`: harness (stdlib only; SHA-256
  `b7b49d9981d85927fd8d0ac38b351c77ed25804b7c12ceafd0ba4d2bf2a8e9f8`).
- `results/multimodel-worker-only.json`: 5 homogeneous worker baselines (90 calls).
- `results/multimodel-team4.json`: 5 homogeneous 4-role team baselines (360 calls).
- `results/multimodel-ablation.json`: 7 role-ablation/mixed arms (288 calls).
- `results/multimodel-scale.json`: 6 explicit-rate-limit scale cells (108 calls).
- `results/multimodel-summary.json`: derived per-arm metrics from the four files.
- Every result JSON embeds script SHA-256, config, prompt templates, task set,
  oracle description, model API verification metadata, gateway health, all
  calls, and all per-task outcomes. No credentials or API key files are
  included.
