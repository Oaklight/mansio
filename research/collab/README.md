# Dependent multi-agent collaboration research (Mansio v1, lambda10)

Status: **进行中** — harness and predeclared questions committed before the
bounded lambda10 run. No production change is proposed. Results below are
filled from committed result JSONs after execution.

## Why this experiment exists

Earlier Mansio v1 research measured message-queue microbenchmarks (R0-R4),
model-assisted plan assignment (R5), independent-task model pipelines (R6,
PR #601), and fairness under write contention (PR #599). None of those tested
**real agents collaborating through genuinely dependent multi-step work** or a
direct alternative implementation (shared SQLite polling). This experiment asks
whether Mansio v1's mailbox core provides a measurable benefit and whether the
coordination behavior holds with 2/4/8/16 real model-backed agents.

## Predeclared research questions and hypotheses

These questions, hypotheses, and negative-outcome criteria were committed
before the run. All decisions use the committed raw result JSONs and the
independent Python oracle.

- **RQ1 (protocol benefit).** Under identical dependent tasks, real model
  agents, seeds, and safety bounds, does the Mansio v1 mailbox (`mansio_v1`)
  achieve higher oracle-verified success, fewer duplicate/stale completions, or
  better recovery than an independent shared-SQLite polling baseline
  (`sqlite_polling`) with leases and fences?
  - **H1a (steady state).** Both protocols reach 100% oracle success on
    dependent jobs with 0 duplicate stage completions and 0 stale completions.
    Token counts are workload-identical (same prompts per stage); wall and queue
    latency may differ. **Negative outcome:** either protocol has oracle success
    below 100% or any duplicate/stale completion; or one protocol shows a
    material (>20% in either direction) wall/tokens-per-success difference.
  - **H1b (crash recovery).** After one agent is SIGKILLed after claiming a
    stage and before acking, `mansio_v1` and `sqlite_polling` recover after the
    lease expires, complete all jobs correctly, and record no duplicate final
    results; the `sqlite_polling_naive` ablation (no lease recovery/fencing)
    stalls and fails to complete the crashed job. **Negative outcome:** either
    fair protocol fails to recover correctly, duplicates occur, or the naive
    ablation also recovers.
- **RQ2 (agent-count scaling).** With 2/4/8/16 real `inkling-2-small` agents
  and fixed work (6 jobs = 18 dependent stages per trial), how do wall time,
  oracle success, tokens per verified result, attempted/completed counts, and
  allocation fairness (completion Gini, zero-work agents) change?
  - **H2.** Oracle success remains 100% and duplicate completions stay 0 at all
    agent counts; adding agents does not reduce oracle correctness, and wall
    time reflects the explicit model rate/concurrency caps plus claim
    contention. With 16 agents and 18 stages, some agents may complete zero
    items; fairness is reported as measured, not assumed. **Negative outcome:**
    oracle success falls, duplicates/stale completions appear, or no
    coordination effect is observable at any agent count.
- **RQ3 (model and mixed-role comparison).** At fixed 4 agents, compare 5
  homogeneous model pipelines (`inkling-2-small`, `muse-spark-open`, `ergo`,
  `nemochonk-flash`, `nemochonk-nano`) and 3 mixed-role pipelines
  (`flash→inkling→ergo`, `nano→inkling→flash`, `inkling→muse→flash`) on oracle
  success, tokens per verified result, latency, retries, and failures.
  - **H3.** On this small deterministic dependent workload all pipelines may
    reach 100% oracle success; cheaper/smaller models should use fewer tokens
    and lower latency per verified result than `muse-spark-open`, while mixed
    pipelines with a `muse` middle stage show its latency/token penalty.
    **Negative outcome:** any pipeline fails oracle verification, or model
    choice/mixing has no observable token/latency difference, or a mixed pipeline
    dominates homogeneous baselines. Directory resolution for `nemohonk-*`:
    the API exposes `nemochonk-flash`/`nemochonk-nano`; those exact IDs are run
    and labeled; the absent `nemohonk-*` spelling is not silently substituted.
- **RQ4 (gateway failure and retries).** How do agents behave when the gateway
  returns HTTP 521 or transport/5xx errors? The client bounds retries on
  408/429/5xx (including 521), timeouts, malformed responses, empty/truncated
  HTTP 200 generation responses, and bounded Retry-After hints; it does not
  semantically retry a wrong answer.
  - **H4.** Synthetically injected HTTP 521 on selected logical calls is
    retried and recovered with 100% oracle success and 0 duplicates; any
    observed real gateway 521 is counted separately. **Negative outcome:** a
    retry loop fails to recover, exhausts the budget, or creates duplicate
    completions/finals.
- **RQ5 (leases and fencing).** Does a stale completion from a worker whose
  lease expired get rejected after takeover?
  - **H5.** `mansio_v1` and `sqlite_polling` reject the stale completion after
    another worker takes over (attempt=2), and the second worker completes
    successfully; the naive ablation does not take over and accepts the stale
    completion. **Negative outcome:** a fair protocol accepts a stale
    completion, fails to allow takeover, or the naive ablation matches them.
- **RQ6 (USD cost).** What is the dollar cost per verified result?
  - **H6.** Rosetta `/v1/models` exposes no pricing fields and responses carry
    no cost field, so `cost_usd` and `cost_per_verified_result_usd` are `null`
    with `cost_status="unavailable"`; token counts are reported as the cost
    proxy and no USD value is invented. **Negative outcome:** if pricing data
    is found, report it; otherwise keep null.

### Pre-run revision note

Smoke runs before the final bounded run exposed shared-gateway contention
(HTTP 429 `quota:user_concurrency` with a "Retry in 18 seconds" hint) and empty
truncated `muse` responses at the 1024-token cap. The harness was updated
before the final runs to use 4 logical attempts, parse/cap Retry-After waits at
25 s, retry empty/truncated HTTP 200 responses, and add a cross-process `flock`
slot limiter for crash worker processes. The predeclared questions,
hypotheses, negative-outcome criteria, and task design are unchanged. Smoke
results are not part of the committed results.

## Protocols under test

All protocols expose the same agent work-queue operations and use only
node-local ext4 SQLite files.

1. **`mansio_v1`** — real `mansio_v1.mailbox.Mailbox` from the PR #594 source
   tree (blob `6484414fb494c0ba3c2f42b3e56dcfc26942092d` on main/PR #594).
   A stage is a message with deterministic id `<job>-s<stage>`, recipient
   `work`. `claim` leases the oldest pending message; `complete` enqueues the
   next deterministic stage message (idempotent replay, fixed harness sender)
   and then `ack`s the current claim with exact owner/fence/revision/unexpired
   lease. Lease expiry is recovered by `claim`; `ack` from a stale worker raises
   `StaleFence`.
2. **`sqlite_polling`** — independent shared-table polling baseline in the
   harness: one `collab_tasks` table and one `collab_finals` table in SQLite
   WAL (`synchronous=FULL`, busy timeout 10 s). Agents poll for the oldest
   pending row or expired claimed row, claim it in `BEGIN IMMEDIATE`
   (incrementing attempt/fence), and on completion validate owner/attempt/fence
   and an unexpired lease before marking done, inserting the deterministic next
   stage row, and recording the final. It is intentionally a reasonable fair
   baseline, not a strawman.
3. **`sqlite_polling_naive`** — explicitly labeled ablation used only in the
   crash and stale suites: same polling table with no lease recovery and no
   fence/lease checks on completion. It demonstrates the failure modes that the
   lease/fencing mechanisms prevent.

## Dependent workload and oracle

- `jobs` independent jobs, each a 3-stage dependent chain (`stage0 -> stage1 ->
  stage2`). Each stage prompt asks the model for an exact integer result
  (`Compute (n * a + b) mod m ...`, final stage adds a constant).
- Stage 1 receives only the actual stage-0 model output substituted into its
  prompt; stage 2 receives only the stage-1 output. The worker builds the next
  stage payload from the actual parsed result, and the harness records the input
  value parsed from each prompt and checks it equals the previous stage result
  (`dependency_checks`).
- The oracle computes the exact recursive integer chain in Python. Oracle
  success means the final stored answer equals the expected final integer.
  Wrong intermediates propagate and fail; invalid/non-integer model content is
  recorded and passed as `ERROR`, which fails downstream oracle verification
  rather than hanging.
- Jobs and coefficients depend deterministically on the seed (`20261219`,
  `20261220` by default). Condition order is shuffled deterministically and
  recorded. Generation parameters: `temperature=0`, `seed=<trial seed>`,
  `reasoning_effort="low"`, `max_tokens=1024`, 4 logical attempts max on
  retryable transport/5xx errors, empty/truncated HTTP 200 responses, and
  HTTP 429 honoring a bounded parsed `Retry-After` hint (capped at 25 s), with
  linear backoff (1 s x attempt), per-call timeout 30 s. Wrong integer answers
  are never retried semantically.
- Fair FIFO admission limiter: global concurrency 4, per-model concurrency 2,
  minimum start interval 0.05 s, 60 requests/min and 30,000 tokens/min caps;
  queue/interval/concurrency wait times are recorded per attempt. Model work is
  sequential per agent; agents are threads in one pinned process for
  steady-state suites and separate OS subprocesses for the crash suite. The
  crash suite caps cross-process model concurrency at 2 with `flock` slot files
  (released automatically when a crashed worker dies).

## Suites

| Suite | Design | Default bounded settings |
| --- | --- | --- |
| `core` | `mansio_v1` vs `sqlite_polling` x agents 2/4/8/16 x 2 seeds, homogeneous `inkling-2-small`, randomized order | 6 jobs/trial (18 stages), 16 trials, 120 s trial timeout, 900 s suite budget |
| `models` | 5 homogeneous + 3 mixed-role pipelines at 4 agents, `mansio_v1`, 2 seeds | 3 jobs/trial (9 stages), 16 trials |
| `fault521` | Synthetic HTTP 521 injected on logical call indices 0 and 3, both protocols, 4 agents, 2 seeds | 2 jobs/trial (6 stages), 8 trials |
| `crash` | 4 OS subprocess agents, one SIGKILL after claim (`before_model`) or after model call before ack (`after_model`); protocols `mansio_v1`, `sqlite_polling`, `sqlite_polling_naive`, 2 seeds | 2 jobs/trial, lease 6 s, crash timeout 25 s |
| `stale` | Deterministic no-model takeover check: A claims, lease expires, B claims, A attempts stale completion, B completes | lease 150 ms, 2 seeds x 3 protocols |

## Safety, provenance, and layout

- Durable results/logs go under NFS (`$MANSIO_SHARED_ROOT/results/collab-v1`,
  `.../logs/collab-v1`); every live SQLite database, WAL sidecar, temp file, and
  crash worker directory stays under node-local ext4 active root
  (`/var/tmp/$USER/mansio-v1/active`). The runner fails closed unless shared is
  NFS and active is ext4.
- Runs use `taskset -c 0`, `nice -n 19`, outer ulimits (`-t 300`, `-v 2097152`
  KiB, `-n 256`, `-f 65536` KiB), per-trial `SIGKILL`-able worker timeouts, a
  suite wall budget, and stop conditions: other-user runnable tasks > 4 or
  available memory < 32 GiB. No sustained load, stress, disk-IO, or capacity
  benchmark is run.
- Site-owner policy/quota confirmation remains **未确认**; user-level request
  covers this bounded research. Manifests record `site_policy_checked=true`,
  `site_policy_confirmed=false`, `site_owner_specific_approval="unconfirmed"`,
  and `live_sqlite_on_nfs=false`.
- Every result JSON embeds script SHA-256 hashes, repository commit, mailbox
  source SHA-256/commit, Python/SQLite versions, host snapshot, filesystem
  types, condition order, parameters, gateway health and `/v1/models` presence
  before/after, and per-call/per-agent/per-job records. The API key is read from
  an env var (or key file) in memory only; it is never written to JSON, logs,
  commands, or results.

## Reproduction

```bash
cd research/collab
MANSIO_ROSETTA_API_KEY=... ./run_collab.sh all
# or a bounded subset:
MANSIO_ROSETTA_API_KEY=... ./run_collab.sh stale
MANSIO_ROSETTA_API_KEY=... MANSIO_COLLAB_SEEDS=20261219 \
  MANSIO_COLLAB_AGENT_COUNTS=2 ./run_collab.sh core
python3 analyze_collab.py --results-dir results
```

The committed `results/` directory contains the raw suite JSONs, manifests,
logs, `summary.json`, and `SHA256SUMS` copied from lambda10. Local deterministic
tests (`python3 -m pytest research/collab/tests/test_collab.py -q`) make no
network/model calls and check the workload oracle, both protocol state machines,
retry/521 behavior, stale-completion rejection, and metrics.

## Results (final bounded run)

Final run: **2026-12-19T16:02:59Z to 16:12:23Z on `lambda10`**, research
scripts at commit `364d126c230d` (worktree clean), Python 3.12.16, SQLite
3.54.1, node-local active root ext4 `/dev/md126p2`, durable results root NFSv4
`sto-240-01.cels.anl.gov:/exports/ml_lab/projects/ml_lab`, mailbox source
`src/mansio_v1/mailbox.py` SHA-256
`5270c108c799fde32b919f681a1f1c0824b9aa075806e641fdeff3acaa9392f1` (the PR
#594 `df84818` / main `e8c6b84` mailbox blob
`6484414fb494c0ba3c2f42b3e56dcfc26942092d`). No safety stop fired; no SQLite
file appeared under committed shared results/logs/artifacts. Gateway/core were
`0.14.1`, `/health` reported `degraded` with `ready=true` and
`errors_last_hour=0` at every start/end snapshot; `/v1/models` returned 200 and
listed all five run models. Status words: main suites **已完成**, **已验证**
(committed JSONs, manifests, SHA-256 checks, and `summary.json`); diagnostic
**已完成**, labeled separately.

### Core: protocol comparison and agent scaling (`core.json`)

2 seeds x 2 protocols x agents {2,4,8,16}, 6 jobs (18 dependent stages) per
trial, homogeneous `inkling-2-small`, randomized condition order. All 16 trials
completed; 96/96 jobs oracle-verified; 0 duplicate stage completions, 0 stale
completions, 0 protocol errors, 0 retries, 0 observed HTTP 521, 0 HTTP 429, 0
truncated responses.

| protocol | agents | jobs verified | wall p50 ms | wall p95 ms | tokens/verified | Gini (mean) | zero-completion agents (of 2xN) | queue wait p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `mansio_v1` | 2 | 12/12 | 6626.1 | 7037.5 | 372.7 | 0.000 | 0/4 | 0.02 / 47.9 |
| `sqlite_polling` | 2 | 12/12 | 6625.9 | 6714.0 | 368.0 | 0.000 | 0/4 | 0.02 / 48.5 |
| `mansio_v1` | 4 | 12/12 | 6477.4 | 7099.7 | 369.8 | 0.056 | 0/8 | 692.3 / 882.9 |
| `sqlite_polling` | 4 | 12/12 | 6876.6 | 7314.7 | 367.5 | 0.056 | 0/8 | 714.7 / 1179.4 |
| `mansio_v1` | 8 | 12/12 | 6639.5 | 7108.8 | 369.4 | 0.250 | 4/16 | 1459.3 / 1679.2 |
| `sqlite_polling` | 8 | 12/12 | 6530.4 | 6822.2 | 366.7 | 0.250 | 4/16 | 1451.7 / 1556.8 |
| `mansio_v1` | 16 | 12/12 | 6752.7 | 7137.8 | 371.9 | 0.625 | 20/32 | 1482.9 / 1664.7 |
| `sqlite_polling` | 16 | 12/12 | 6392.0 | 6441.4 | 372.8 | 0.625 | 20/32 | 1364.0 / 1477.3 |

- **H1a outcome (negative for protocol benefit):** both protocols reached
  100% oracle success with 0 duplicates/stale completions. Tokens per verified
  job differed by at most 1.4% and wall p50 by at most 7.1% in either direction
  (no consistent Mansio advantage); the token difference is shared-model
  variance, not workload. On this bounded steady-state workload Mansio v1 did
  not provide a measurable benefit over a careful shared-SQLite polling
  baseline.
- **H2 outcome:** oracle success stayed 100% and duplicates stayed 0 at all
  agent counts; wall p50 stayed roughly 6.4-6.9 s because the fixed 18-stage
  workload and explicit 60 RPM/per-model-2 caps dominate. Queue wait grew with
  agents (p50 ~1.36-1.48 s at 16 agents). With only 18 stages, 8 agents left
  2/8 zero-completion per trial and 16 agents left 10/16 zero-completion per
  trial on both protocols; the Gini numbers reflect fixed-work granularity,
  not protocol starvation. No protocol-dependent fairness difference appeared.

### Model and mixed-role comparison (`models.json`)

4 agents, 3 jobs (9 stages) per trial, 2 seeds, `mansio_v1`, 8 configs, 16
trials. All non-`muse` runs used 0 retries. Two `muse`-role runs failed on one
deterministic stage prompt at the 1024-token completion cap: the model returned
`finish_reason=length` with empty content on all 4 attempts (1021 reasoning
tokens each).

| config | stage models (0->1->2) | verified | tokens/verified | wall p50 ms | retries | truncated attempts |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `homogeneous_flash` | flash, flash, flash | 6/6 | 259.0 | 3887.6 | 0 | 0 |
| `homogeneous_nano` | nano, nano, nano | 6/6 | 283.0 | 3605.2 | 0 | 0 |
| `mixed_nano_inkling_flash` | nano, inkling, flash | 6/6 | 311.0 | 3229.2 | 0 | 0 |
| `mixed_flash_inkling_ergo` | flash, inkling, ergo | 6/6 | 358.3 | 6442.5 | 0 | 0 |
| `homogeneous_inkling` | inkling, inkling, inkling | 6/6 | 379.5 | 4128.7 | 0 | 0 |
| `homogeneous_ergo` | ergo, ergo, ergo | 6/6 | 459.2 | 11348.1 | 0 | 0 |
| `mixed_inkling_muse_flash` | inkling, muse, flash | 5/6 | 1590.2 | 69943.9 | 3 | 4 |
| `homogeneous_muse` | muse, muse, muse | 5/6 | 2173.6 | 120024.0 | 3 | 4 |

- **H3 outcome (negative outcome triggered for one role):** all cheap-model
  and mixed-cheap configurations verified 100%; token cost ordering matches
  expectation (`flash < nano < mixed nano < mixed flash < inkling < ergo`), and
  all-`muse` and `muse`-middle had the highest tokens and latency. However,
  one deterministic job (`j02` stage 1) made `muse-spark-open` hit the
  1024-token cap with empty content on four consecutive attempts in both its
  affected trial cells. In `mixed_inkling_muse_flash` the downstream flash stage
  received the sentinel `ERROR`, failing the job; in `homogeneous_muse` the
  120 s trial timeout ended the trial before stage 2. These failures are
  recorded as model/generation-budget failures, not protocol errors; no HTTP
  4xx/5xx or 429 occurred in the final run. `summary.json` reports
  `inconsistent_dependency_chains: 2` for `models`: these are exactly the two
  failed jobs whose sentinel `ERROR` was propagated into stage 2 (non-integer
  input), not a mismatch in any verified numeric chain (all 46 verified jobs
  passed every dependency check).
- Model-ID check (same as prior research): requested `nemohonk-*` spelling is
  absent; `nemochonk-flash`/`nemochonk-nano` are the configured IDs and are
  used and labeled; no silent substitution.

### Token-budget diagnostic (`models-t2048-diagnostic.json`, not part of matched matrix)

Separate full models-suite rerun at `max_tokens=2048` with the same script,
seeds, controls, and randomized order: 16 trials, 48 jobs, 47/48 verified
(143 logical calls, 22,669 tokens). `homogeneous_muse` seed `20261220`
recovered to 6/6 at 1224.5 tokens/verified and 29.4 s p50 wall; but
`mixed_inkling_muse_flash` seed `20261220` stayed at 2/3 because its `j02`
stage-1 `muse` call now timed out after 30 s on all 4 attempts (132.8 s
cumulative, 0 tokens returned), hitting the 120 s trial timeout. Thus raising
the completion cap moved the `muse` failure mode from deterministic truncation
to long-latency timeout; this cell remains sensitive to budget/timeout choices.

### Gateway HTTP 521 and retry recovery (`fault521.json`)

Synthetic HTTP 521 injected on logical calls 0 and 3 of each trial; both
protocols, 4 agents, 2 jobs, 2 seeds (4 trials). All 4/4 jobs per protocol
verified (8/8 total); exactly 8 synthetic 521 attempts (2 per trial), each
retried successfully; 0 duplicates, 0 protocol errors, 0 observed real HTTP
521, tokens 1503 (`mansio_v1`) / 1505 (`sqlite_polling`). H4 confirmed for the
injected fault; observed real gateway 521 incidence was zero in the final run.

### Crash recovery and stale fencing (`crash.json`, `stale.json`)

Crash suite: 4 subprocess agents, 2 jobs, 2 seeds, one agent SIGKILLed either
after claim before the model call (`before_model`) or after the model call
before ack (`after_model`), cross-process model concurrency capped at 2.
`stale` suite: deterministic no-model takeover probes with 150 ms lease.

| protocol | crash trials | oracle verified | crashed stalled / timed out | duplicate stage completions | wasted model calls before crash | recovery wall p50 / max ms |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `mansio_v1` | 2 | 4/4 | 0/2 | 0 | 1 | 7377.4 / 8142.2 |
| `sqlite_polling` | 2 | 4/4 | 0/2 | 0 | 1 | 6761.4 / 8117.2 |
| `sqlite_polling_naive` | 2 | 2/4 | 2/2 | 0 | 1 | 25023.8 / 25032.4 (timeout) |

| protocol | stale trials | takeover observed | stale completion rejected | second completion ok | naive stale accepted |
| --- | ---: | ---: | ---: | ---: | ---: |
| `mansio_v1` | 2 | 2/2 | 2/2 | 2/2 | n/a |
| `sqlite_polling` | 2 | 2/2 | 2/2 | 2/2 | n/a |
| `sqlite_polling_naive` | 2 | 0/2 | 0/2 | 0/2 | 2/2 |

- **H1b and H5 confirmed:** both lease/fence protocols recovered every
  crashed job after lease expiry (~6 s lease + ~0.8-2.1 s work; recovery wall
  measured from crash marker to all finals), with zero duplicate acked stage
  completions and zero stale completions. The after-model crash lost exactly
  one already-spent model call per protocol (wasted=1 across its two seeds)
  and left one unacked stage record, correctly not counted as a completion.
  The naive ablation stalled after the crash (2/4 jobs verified; timed out at
  25 s) and accepted the stale completion in both stale trials.

### Global totals and cost

Final main suites: 488 logical model calls and 502 total attempts (494 real
HTTP 200 attempts, including 8 empty/truncated generation attempts, plus 8
synthetic 521 attempts; 14 retries = 8 synthetic-521 retries + 6 truncated
response retries), 73,791 tokens total; **0 observed real HTTP 521**, 0 HTTP
429, 0 duplicate completions, 0 stale acceptances. `cost_usd` and
`cost_per_oracle_success_usd` are `null` with `cost_status="unavailable"` in
every result; H6 confirmed (no pricing data exposed; tokens are the only proxy).

### Hypothesis outcomes summary

| Hypothesis | Outcome |
| --- | --- |
| H1a steady-state protocol benefit | **Negative for Mansio benefit**: 100% both, 0 duplicates/stale both, tokens within 1.4%, wall p50 within 7.1% both directions. |
| H1b crash recovery | **Confirmed for both fair protocols**; naive ablation fails/stalls. |
| H2 agent scaling | **Confirmed** for correctness/no duplicates; wall dominated by rate limits and fixed work; zero-completion counts are workload granularity, identical across protocols. |
| H3 models/mixed roles | **Partially negative**: cheap models and mixed-cheap pipelines 100%; `muse` hit deterministic 1024-cap truncation in 2 cells (1 timeout, 1 downstream error); t2048 diagnostic moved failure to 30 s timeout in one cell. |
| H4 HTTP 521 retry | **Confirmed for synthetic 521** (8/8 recovered, 0 duplicates); no observed real 521 in final run. |
| H5 stale lease/fencing | **Confirmed** for both fair protocols; naive accepts stale/stalls. |
| H6 USD cost | **Confirmed unavailable** (`null`); no fabricated cost. |

### Limitations and threats to validity

- Two seeds, one trial per cell, 3-6 tiny deterministic arithmetic jobs; 48-96
  oracle-verified jobs per suite. Results are bounded functional/recovery
  evidence, **not** capacity, sustained-load, or statistical ranking.
- All task prompts are easy for the tested models (100% success except the
  `muse`-cap failure); this workload does not measure model reasoning accuracy
  differences, only dependency, coordination overhead, token/latency, and
  failure behavior.
- Steady-state agents are threads in one pinned process; only the crash suite
  uses separate OS processes. Steady-state SQLite concurrency therefore
  exercises thread-level connections, while prior PR #594/#599 tests cover
  cross-process mailbox behavior.
- Shared Rosetta gateway was `degraded`/ready with changing external traffic;
  pre-run smoke encountered HTTP 429 `quota:user_concurrency` ("Retry in 18
  seconds") and retry/backoff logic was added before the final run. The final
  run saw 0 HTTP 429, but latency comparisons across trials remain subject to
  shared-gateway noise, and the smoke runs are not part of the results.
- `muse` failures are explained as 1024-cap truncation (empty content, 1021
  reasoning tokens) in the main matrix and 30 s read timeouts in the t2048
  diagnostic; this is evidence of model/gateway budget sensitivity, not a
  protocol defect. No semantic retry of wrong answers was performed.
- USD cost is unavailable from `/v1/models` and completion responses; token
  count is a proxy only. Site-owner policy/quota approval remains **未确认**;
  this run relies on user-level bounded-research authorization and stayed
  within 1 CPU/nice 19/ulimits and stop conditions. No production changes,
  PR #594-#601 modifications, or sustained load were performed.

### Files, provenance, and verification

- `collab_harness.py`, `model_client.py`, `protocols.py`, `workload.py`,
  `analyze_collab.py`, `run_collab.sh`, `tests/test_collab.py`: harness,
  protocols, analyzer, runner, and local tests.
- `results/core.json`, `models.json`, `fault521.json`, `crash.json`,
  `stale.json`, `models-t2048-diagnostic.json`: raw per-trial data, calls,
  attempts (with retry_sleep_s/usage), stage events, jobs, agents, protocol
  snapshots, parameters, provenance, gateway snapshots, safety metadata.
- `results/manifest-*.json` (including `manifest-models-t2048-diagnostic.json`
  for the diagnostic): command, commit pins, script SHA-256, resource limits,
  worktree cleanliness, and run timestamps. The manifest helper's
  `parameters` env map is empty because those env vars were not passed to the
  helper subprocess; the complete parameters are in the manifest `command`
  line and the authoritative result JSON `parameters`.
- `results/summary.json`: generated by the committed `analyze_collab.py`
  (does not edit raw results); `SHA256SUMS` covers every committed result,
  manifest, and log under `results/` and `logs/`.
- Logs: `logs/core-*.log`, `models-*.log`, `fault521-*.log`, `crash-*.log`,
  `stale-*.log`, `diag-t2048-models-*.log`, and `runner-all.out`.
- Local verification: `python3 -m pytest research/collab/tests/test_collab.py
  -q` (9 passed) and `python3 -m py_compile research/collab/*.py`; script
  SHA-256 values in every result/manifest match the committed scripts; all
  committed result jobs were independently re-checked against the Python
  oracle by `analyze_collab.py` (`summary.json` checks). No API key or Bearer
  credential is present in committed results, manifests, or logs.
