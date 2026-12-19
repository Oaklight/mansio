# Controlled multi-model coordination experiments (Mansio v1 research)

Date: 2026-12-19
Host: `lambda10` (Linux 5.15.0-177-generic x86_64; script directory on ext4,
results directory on NFSv4). The experiment makes no live SQLite writes.
Invocation was pinned to `taskset -c 0`, `nice -n 19`, and
`ulimit -t 120 -v 2097152 -n 256 -f 131072`. These are bounded fixed-work
trials against the Rosetta chat-completions gateway through the existing
lambda10 user tunnel; no sustained load was run, and shared-host policy/quota
remains `未确认`.

## Model ID verification (Rosetta `/v1/models`, no keys exposed)

`GET /v1/models` returned 43 models. Every result file records the requested
presence, run-model presence, metadata subset, and direct chat probe for each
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
API IDs were run and are labeled separately. This is recorded in every result
JSON (`models_api.requested_presence`, `models_api.missing_requested_models`,
`models_api.id_mapping_note`, `models_api.direct_probes`), with no silent
substitution under the requested spelling.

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
  result JSON `prompt_templates`). Tools: none (`tools: []`). Same role order
  in full pipelines: router -> planner -> worker -> verifier.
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
  advisory: a failed or empty advisory stage is recorded in
  `advisory_failures` and `coordination.*_failures`, and the pipeline
  continues with the fallback (no hint / no plan / worker answer as final
  answer). A failed or empty worker sets `failed_stage` and the task is not
  completed. Final verification always uses the independent oracle on
  `final_answer`.
- **Accounting**: every logical call records prompt hash, model requested and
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
`807a49b05a3da815fb1532668741817db92d42894276008ed5642213524e5f00` from repo
commit `3eb949d947eb2cf95d637e74c0bd583aa6229361`. Gateway version:
`0.14.1` (gateway and core). Gateway `/health` reported `status=degraded`,
`ready=true` at start and end of every suite, because the gateway reported one
critical provider in its global pool (`/health/ready` returned 503 with
`critical_providers=1` before the runs). Calls to the probe models still
succeeded: 846/846 logical calls succeeded, 0 call failures, 2 timeouts and
2 retries (both `team4_ergo` planner attempts that timed out at 45 s and
succeeded on retry), 0 empty responses, 0 truncated responses, 0 allocated or
actual context-budget violations, 189,385 total tokens.

Across 23 arms / 414 task-runs: **414/414 completed and 414/414 verified
(1.0000 completion and verified yield in every arm)**. USD cost is `null`
everywhere because the gateway publishes no price/cost field.

### Worker-only homogeneous baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `worker_only_ergo` | worker=ergo | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 3403 | 189.056 | 931.3/1978.5 | 2189.864/3094.630 | 2189.942/3094.708 | 10.39 | null |
| `worker_only_flash` | worker=nemochonk-flash | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 1880 | 104.444 | 741.2/1125.9 | 1482.968/2012.298 | 1483.044/2012.377 | 7.19 | null |
| `worker_only_inkling` | worker=inkling-2-small | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 2714 | 150.778 | 1057.3/2157.0 | 2297.979/3645.324 | 2298.058/3645.398 | 12.17 | null |
| `worker_only_muse` | worker=muse-spark-open | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 5699 | 316.611 | 3801.2/4672.2 | 7532.898/8492.351 | 7532.984/8492.421 | 32.74 | null |
| `worker_only_nano` | worker=nemochonk-nano | single | 1.0000 | 1.0000 | 18 | 0 | 0/0 | 1965 | 109.167 | 667.8/849.7 | 1335.411/1491.469 | 1335.486/1491.557 | 6.40 | null |

### Homogeneous 4-role team baselines

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `team4_ergo` | planner=ergo, router=ergo, verifier=ergo, worker=ergo | single | 1.0000 | 1.0000 | 72 | 0 | 2/2 | 19871 | 1103.944 | 1509.8/25824.3 | 5085.689/45321.694 | 29209.994/98667.521 | 207.02 | null |
| `team4_flash` | planner=nemochonk-flash, router=nemochonk-flash, verifier=nemochonk-flash, worker=nemochonk-flash | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 12102 | 672.333 | 997.7/2447.7 | 2161.208/5617.695 | 8808.804/13091.290 | 45.49 | null |
| `team4_inkling` | planner=inkling-2-small, router=inkling-2-small, verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 15238 | 846.556 | 1346.6/2213.9 | 2672.970/3655.649 | 10889.428/11979.625 | 52.24 | null |
| `team4_muse` | planner=muse-spark-open, router=muse-spark-open, verifier=muse-spark-open, worker=muse-spark-open | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 30680 | 1704.444 | 3810.0/9877.5 | 7565.033/14675.692 | 33496.304/43440.973 | 166.32 | null |
| `team4_nano` | planner=nemochonk-nano, router=nemochonk-nano, verifier=nemochonk-nano, worker=nemochonk-nano | single | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 12480 | 693.333 | 912.3/1602.6 | 1817.299/2648.081 | 7651.536/9477.856 | 35.70 | null |

### Role allocation / mixed-team ablations

| arm | role allocation | type | completion | verified yield | calls | call failures | retries/timeouts | tokens total | tokens / verified | attempt p50/p95 ms | call p50/p95 ms | task wall p50/p95 ms | arm wall s | USD cost |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- | --- | ---: | --- |
| `mixed_full_nano_muse_inkling_ergo` | planner=muse-spark-open, router=nemochonk-nano, verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 72 | 0 | 0/0 | 21633 | 1201.833 | 1086.8/18532.4 | 1356.573/19692.018 | 18353.295/43548.267 | 104.68 | null |
| `planner_inkling__worker_inkling` | planner=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7058 | 392.111 | 1365.5/2312.8 | 2710.477/3881.303 | 5439.517/7118.127 | 26.76 | null |
| `planner_muse__worker_inkling` | planner=muse-spark-open, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 13378 | 743.222 | 2635.7/10878.2 | 2635.959/18325.143 | 15782.895/21715.700 | 76.18 | null |
| `router_inkling__worker_inkling` | router=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 6835 | 379.722 | 1102.5/1886.1 | 2243.491/3501.193 | 4444.830/6573.435 | 22.32 | null |
| `router_nano__worker_inkling` | router=nemochonk-nano, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 5813 | 322.944 | 864.4/1527.6 | 1189.980/2491.003 | 2320.066/3349.185 | 12.13 | null |
| `worker_inkling__verifier_ergo` | verifier=ergo, worker=inkling-2-small | heterogeneous | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7152 | 397.333 | 1270.8/5585.0 | 1431.967/7351.005 | 4038.888/8813.474 | 24.75 | null |
| `worker_inkling__verifier_inkling` | verifier=inkling-2-small, worker=inkling-2-small | single | 1.0000 | 1.0000 | 36 | 0 | 0/0 | 7211 | 400.611 | 1325.6/2187.0 | 2568.059/4417.371 | 5185.605/8086.756 | 25.81 | null |

### Coordination quality

Counts are over the 18 tasks in each arm. `advisory_failures` includes
router/planner/verifier failed or empty responses; final runs had zero.

| arm | router accuracy | router parse failures | planner nonempty | verifier PASS | verifier FIX | fix correct/wrong | verifier parse failures | broke/recovered | advisory failures |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- | --- |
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
worker answer. No verifier repair was exercised, so the verifier's ability to
fix a wrong worker answer or avoid breaking a correct one is not measured by
this task set; all tested worker answers were already correct under the final
shared configuration. On this workload the extra coordination stages added
token and latency overhead but did not increase verified yield.

### Scale ladder with explicit rate limits

Limiter wait columns are the target model's FIFO queue wait (`p50/p95/max`
ms); `call p50/p95` includes queue wait plus provider latency.

| arm | model | global concurrency | per-model concurrency | peak inflight | limiter queue wait p50/p95/max ms | wall s | throughput tasks/s | attempt p50/p95 ms | call p50/p95 ms | tokens / verified | completion / verified |
| --- | --- | ---: | ---: | ---: | --- | ---: | ---: | --- | --- | ---: | --- |
| `scale_c1__worker_only_inkling-2-small` | inkling-2-small | 1 | 1 | 1 | 0.009/0.013/0.013 | 21.59 | 0.8335 | 1173.8/1654.6 | 1174.107/1654.793 | 151.278 | 1.0/1.0 |
| `scale_c1__worker_only_nemochonk-nano` | nemochonk-nano | 1 | 1 | 1 | 0.009/0.010/0.010 | 16.63 | 1.0823 | 812.5/1485.2 | 812.763/1485.439 | 108.056 | 1.0/1.0 |
| `scale_c4__worker_only_inkling-2-small` | inkling-2-small | 4 | 4 | 4 | 0.009/299.047/299.047 | 7.47 | 2.4105 | 1483.7/2655.1 | 1509.577/2655.284 | 154.778 | 1.0/1.0 |
| `scale_c4__worker_only_nemochonk-nano` | nemochonk-nano | 4 | 4 | 4 | 0.010/299.457/299.457 | 4.06 | 4.4339 | 721.2/1087.2 | 744.664/1087.337 | 110.889 | 1.0/1.0 |
| `scale_c8__worker_only_inkling-2-small` | inkling-2-small | 8 | 4 | 4 | 1278.256/1882.351/1882.351 | 7.25 | 2.4820 | 1258.0/2236.8 | 2566.089/3754.207 | 156.389 | 1.0/1.0 |
| `scale_c8__worker_only_nemochonk-nano` | nemochonk-nano | 8 | 4 | 4 | 719.349/1049.670/1049.670 | 3.71 | 4.8455 | 718.2/919.5 | 1440.679/1799.936 | 111.556 | 1.0/1.0 |

Concurrency 1 -> 4 reduced wall time and increased throughput on both models
(inkling 0.83 -> 2.41 tasks/s; nano 1.08 -> 4.43 tasks/s). Concurrency 8
exceeds the explicit per-model concurrency cap of 4: peak in-flight stayed 4,
queue waits increased to ~0.7-1.9 s, and call p50/p95 latency increased
(inkling 1.51/2.66 -> 2.57/3.75 s; nano 0.74/1.09 -> 1.44/1.80 s), while wall
time changed by less than 10% (inkling 7.47 -> 7.25 s; nano 4.06 -> 3.71 s).
All cells verified 18/18 with zero failures/timeouts.

### Key comparisons (final matched runs)

- **Verified yield and completion**: 1.0 (18/18) in every final arm; no model
  or team outperformed another on this bounded task set once the shared
  configuration gave reasoning models enough budget. This task set is too
  easy to separate model accuracy.
- **Worker-only efficiency**: `nemochonk-flash` and `nemochonk-nano` gave the
  lowest tokens/verified (104.4 and 109.2) and fastest attempt p50 latency
  (741.2 and 667.8 ms); `inkling-2-small` 150.8 tokens/verified, 1057.3 ms;
  `ergo` 189.1, 931.3 ms; `muse-spark-open` 316.6, 3801.2 ms. Arm wall time
  also reflects per-model queueing: `worker_only_nano` 6.40 s,
  `worker_only_flash` 7.19 s, `worker_only_ergo` 10.39 s,
  `worker_only_inkling` 12.17 s, `worker_only_muse` 32.74 s.
- **Team overhead**: 4-role homogeneous teams used 4.4x-6.4x more tokens per
  verified result than their worker-only baseline (`flash` 672.3 vs 104.4;
  `nano` 693.3 vs 109.2; `inkling` 846.6 vs 150.8; `ergo` 1103.9 vs 189.1;
  `muse` 1704.4 vs 316.6) and had much longer task walls. `team4_muse` took
  166.32 s arm wall / 33.5 s p50 task wall versus 32.74 s arm wall for
  `worker_only_muse`; `team4_flash` 45.49 s versus 7.19 s.
- **Role choices**: substituting `nemochonk-nano` as router reduced
  tokens/verified (322.9 vs 379.7) and arm wall (12.13 vs 22.32 s) versus
  `inkling-2-small` router with the same router accuracy (1.0). Substituting
  `muse-spark-open` as planner increased tokens/verified (743.2 vs 392.1) and
  arm wall (76.18 vs 26.76 s) versus `inkling-2-small` planner. Verifier
  substitution `ergo` vs `inkling-2-small` was similar in tokens (397.3 vs
  400.6) and arm wall (24.75 vs 25.81 s), but `ergo` verifier call p95 was
  higher (7.35 vs 4.42 s). The full mixed team used 1201.8 tokens/verified
  and 104.68 s arm wall, more than homogeneous `team4_flash` (672.3, 45.49 s)
  or `team4_nano` (693.3, 35.70 s). In the mixed team, planner `muse` was the
  latency bottleneck (10.19 s p50 per planner call; 10,526 of 21,633 tokens).
  On this workload, cheaper small-model roles dominated when yields tied.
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
   and 45 s timeouts. Every result now records `gateway_health` start/end
   snapshots; the preflight fails closed on non-200, non-JSON, unready, or
   unexpected status responses. Final runs used gateway `0.14.1`, which
   reported `status=degraded` (`ready=true`) throughout because of one
   critical provider in the gateway's global provider pool (`/health/ready`
   returned 503, `critical_providers=1`). The preflight allows a ready
   gateway reporting `degraded` (from any provider, including ones this probe
   does not call) and records exact status; final runs had 0 failed calls and
   2 timeouts in one arm that succeeded on retry. Exact degraded cause is
   `未确认` from public `/health` data alone.
4. **Advisory stage failure discarding a worker result**: before the fix, an
   empty/failed router, planner, or verifier marked the entire task failed.
   Router, planner, and verifier are now advisory: failures are recorded in
   `advisory_failures` and coordination failure counts, and the pipeline
   falls back (empty hint/plan, or worker answer as final answer) so a usable
   worker answer is not discarded. Worker failure still marks the task
   incomplete. Final matched runs had 0 advisory failures. Earlier
   development reruns of `team4_ergo` observed an empty verifier response on
   one hard task and a wrong verifier FIX on one task; those anomalies did not
   recur in the final matched runs and are not included in the tables above.
5. **Model ID mismatch**: requested `nemohonk-*` IDs are absent (404); actual
   API IDs `nemochonk-*` were verified and labeled separately rather than
   silently substituted.
6. **Response-model alias**: `muse-spark-open` returns `model:
   "muse-spark-bf16"` in chat responses; recorded per call.
7. **Completion metric**: empty-content HTTP 200 responses are classified as
   empty stage failures (`*_empty`) rather than completed tasks, and
   `failed_stage_counts`/`empty_responses`/`truncated_responses` are recorded.

## Limitations

- 18 tasks, one fixed seed, and all final arms 18/18 verified: accuracy does
  not discriminate models; conclusions are about token, latency, and
  coordination overhead on easy deterministic tasks.
- One run per arm; no repeated-seed variance estimate. Shared gateway,
  tunnel, and concurrent external traffic can move latency p50/p95.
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
  `807a49b05a3da815fb1532668741817db92d42894276008ed5642213524e5f00`,
  repo commit `3eb949d947eb2cf95d637e74c0bd583aa6229361`).
- `summarize_results.py`: summary generator (SHA-256
  `11648d4783f336a283e7ac5e66b4c1db26a4063cda1ac0745744d67f64e4e0ae`).
- `results/multimodel-worker-only.json`: 5 homogeneous worker baselines (90 calls).
- `results/multimodel-team4.json`: 5 homogeneous 4-role team baselines (360 calls).
- `results/multimodel-ablation.json`: 7 role-ablation/mixed arms (288 calls).
- `results/multimodel-scale.json`: 6 explicit-rate-limit scale cells (108 calls).
- `results/multimodel-summary.json`: derived per-arm metrics from the four files.
- Every result JSON embeds script SHA-256, repo commit, config, prompt
  templates, task set, oracle description, model API verification metadata
  and direct probes, gateway health start/end, system/node/kernel and
  filesystem provenance, all calls, and all per-task outcomes. No credentials
  or API key files are included.
