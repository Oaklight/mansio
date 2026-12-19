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
    no cost field, so `cost_usd` and `cost_per_oracle_success_usd` are `null`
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
  KiB, `-n 256`, `-f 65536` KiB), per-trial timeouts (crash workers are
  `SIGKILL`-able subprocesses; steady-state agent threads cancel retries and
  join cleanly), a suite wall budget, and stop conditions: other-user runnable tasks > 4 or
  available memory < 32 GiB. No sustained load, stress, disk-IO, or capacity
  benchmark is run.
- Site-owner policy/quota confirmation remains **未确认**; user-level request
  covers this bounded research. Manifests record `site_policy_checked=true`,
  `site_policy_confirmed=false`, `site_owner_specific_approval="unconfirmed"`,
  and `live_sqlite_on_nfs=false`.
- Every result JSON embeds script SHA-256 hashes, repository commit, mailbox
  source file SHA-256 (the `mailbox_git` field is `{"commit":"unknown","dirty":null}`
  due the path bug documented below; file bytes match the PR #594/main blob), Python/SQLite versions, host snapshot, filesystem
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

## Post-review revision note

An independent review of the first results commit identified an in-process
timeout accounting/thread-join defect, a stale-completion side effect in the
Mansio convenience wrapper (`enqueue` before `ack` without first re-validating
the claim), and documentation inaccuracies. The harness was corrected before
this final run (and a follow-up minor fix recorded at script commit
`2026dd7ccc70` for truncated-retry sleep recording/cancellation): timed-out
trials cancel retries, join all agent threads, and
account for in-flight calls/tokens; `MansioProtocol.complete` calls
`Mailbox.renew` to validate owner/fence/revision/lease before enqueuing the next
stage; the stale probe uses a *differing* stale payload and asserts no premature
next-stage enqueue and correct next-stage input; `analyze_collab.py`
independently recomputes every job chain from `workload.py`; manifests record
full parameters (mailbox commit fields remain `unknown` and are documented
below); and the tests cover Retry-After,
timeout accounting, and stale side effects. All suites and the `t=2048`
diagnostic were rerun at commit `2026dd7ccc70`. Predeclared questions,
hypotheses, and negative-outcome criteria are unchanged. A residual narrow
non-atomicity remains in `MansioProtocol.complete` between the renew, enqueue,
and ack transactions (the Mailbox API has no multi-message transaction); this
is a limitation of the convenience wrapper, not a Mailbox invariant change.

## Results (final bounded run)

Final run: **2026-12-19T16:55:12Z to 17:02:30Z on `lambda10`**, research
scripts at commit `2026dd7ccc70` (clean worktree), Python 3.12.16, SQLite
3.54.1, node-local active root ext4 `/dev/md126p2`, durable results root NFSv4
`sto-240-01.cels.anl.gov:/exports/ml_lab/projects/ml_lab`, mailbox source
`src/mansio_v1/mailbox.py` SHA-256
`5270c108c799fde32b919f681a1f1c0824b9aa075806e641fdeff3acaa9392f1` (the PR
#594 `df84818` / main `e8c6b84` mailbox blob
`6484414fb494c0ba3c2f42b3e56dcfc26942092d`). No safety stop fired; no SQLite
file appeared under committed shared results/logs/artifacts. Gateway/core were
`0.14.1`, `/health` reported `degraded` with `ready=true` at every snapshot
(`errors_last_hour` 0-2 in main-suite snapshots); `/v1/models` returned 200
with 43 model IDs including all five run IDs and neither `nemohonk-flash` nor
`nemohonk-nano` (`legacy_alias_presence=false`). Tooling status: main suites
**已完成**, **已验证** by committed JSONs, manifests, `SHA256SUMS`, local tests,
and independent reviewer recomputation; t2048 diagnostic **已完成**, labeled
separately.

### Core: protocol comparison and agent scaling (`core.json`)

2 seeds x 2 protocols x agents {2,4,8,16}, 6 jobs (18 dependent stages) per
trial, homogeneous `inkling-2-small`, randomized condition order. All 16 trials
completed; 96/96 jobs oracle-verified and independently recomputed; 0 duplicate
stage completions, 0 stale completions, 0 protocol errors, 0 retries, 0
observed HTTP 521, 0 HTTP 429, 0 truncated responses, 0 in-flight calls at
timeout, 0 live threads after join.

| protocol | agents | jobs verified | wall p50 ms | wall p95 ms | tokens/verified | Gini (mean) | zero-completion agents (of 2xN) | queue wait p50/p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `mansio_v1` | 2 | 12/12 | 6499.4 | 7385.5 | 370.6 | 0.000 | 0/4 | 0.01 / 48.1 |
| `sqlite_polling` | 2 | 12/12 | 7168.3 | 7466.7 | 368.1 | 0.000 | 0/4 | 0.03 / 48.3 |
| `mansio_v1` | 4 | 12/12 | 5983.9 | 7035.2 | 370.8 | 0.056 | 0/8 | 660.4 / 1058.6 |
| `sqlite_polling` | 4 | 12/12 | 6827.1 | 7486.1 | 369.8 | 0.056 | 0/8 | 659.2 / 1335.7 |
| `mansio_v1` | 8 | 12/12 | 6230.0 | 6744.7 | 371.3 | 0.250 | 4/16 | 1317.6 / 1809.0 |
| `sqlite_polling` | 8 | 12/12 | 6313.8 | 7347.9 | 368.3 | 0.250 | 4/16 | 1381.8 / 1958.6 |
| `mansio_v1` | 16 | 12/12 | 6799.0 | 10264.0 | 368.5 | 0.625 | 20/32 | 1346.9 / 2125.9 |
| `sqlite_polling` | 16 | 12/12 | 6342.8 | 6397.9 | 371.3 | 0.625 | 20/32 | 1289.0 / 1541.7 |

- **H1a outcome (negative for protocol benefit):** both protocols reached
  100% oracle success with 0 duplicates/stale completions. Tokens per verified
  job differed by at most 0.79%; wall p50 differed by at most 14.1% with
  inconsistent sign (polling slower at 2/4/8 agents, Mansio slower at 16;
  within the predeclared 20% materiality threshold and dominated by
  shared-gateway latency noise). On this bounded steady-state workload Mansio
  v1 did not provide a measurable benefit over a careful shared-SQLite polling
  baseline.
- **H2 outcome:** oracle success stayed 100% and duplicates stayed 0 at all
  agent counts; wall p50 stayed ~6.0-7.2 s because the fixed 18-stage workload
  and explicit 60 RPM/per-model-2 caps dominate. Queue wait p50 grew with
  agents (~1.29-1.35 s at 16 agents, p95 1.54-2.13 s). With only 18 stages, 8
  agents left 2/8 zero-completion per trial and 16 agents left 10/16
  zero-completion per trial on both protocols; the Gini numbers reflect
  fixed-work granularity, not protocol starvation. No protocol-dependent
  fairness difference appeared.

### Model and mixed-role comparison (`models.json`)

4 agents, 3 jobs (9 stages) per trial, 2 seeds, `mansio_v1`, 8 configs, 16
trials. All non-`mixed_inkling_muse_flash` runs used 0 retries. One deterministic
job (`j02` stage 1) in `mixed_inkling_muse_flash` seed `20261220` made
`muse-spark-open` return `finish_reason=length` with empty content on all 4
attempts (1021 reasoning tokens each; 4796 tokens on the failed call); the
downstream `flash` stage received sentinel `ERROR` and failed the job.

| config | stage models (0->1->2) | verified | tokens/verified | wall p50 / max ms | retries | truncated attempts |
| --- | --- | ---: | ---: | --- | ---: | ---: |
| `homogeneous_flash` | flash, flash, flash | 6/6 | 262.0 | 3735.4 / 4508.5 | 0 | 0 |
| `homogeneous_nano` | nano, nano, nano | 6/6 | 284.8 | 4394.9 / 4413.4 | 0 | 0 |
| `mixed_nano_inkling_flash` | nano, inkling, flash | 6/6 | 310.2 | 2930.6 / 2996.3 | 0 | 0 |
| `mixed_flash_inkling_ergo` | flash, inkling, ergo | 6/6 | 366.7 | 4505.9 / 9428.7 | 0 | 0 |
| `homogeneous_inkling` | inkling, inkling, inkling | 6/6 | 380.7 | 3314.7 / 4021.4 | 0 | 0 |
| `homogeneous_ergo` | ergo, ergo, ergo | 6/6 | 471.8 | 9035.6 / 12458.6 | 0 | 0 |
| `mixed_inkling_muse_flash` | inkling, muse, flash | 5/6 | 1591.8 | 9381.6 / 70648.1 | 3 | 4 |
| `homogeneous_muse` | muse, muse, muse | 6/6 | 1138.3 | 15904.6 / 29425.6 | 0 | 0 |

- **H3 outcome (partially negative):** all cheap-model and mixed-cheap
  configurations verified 100%; token cost ordering matches expectation
  (`flash < nano < mixed nano < mixed flash < inkling < ergo < mixed muse`),
  and `mixed_inkling_muse_flash` had the highest tokens/verified (1591.8) and
  largest wall time, while homogeneous `muse` also had the highest wall p50
  (15.9 s) and high tokens/verified (1138.3). However
  `mixed_inkling_muse_flash` seed `20261220` failed one job on deterministic
  1024-cap truncation of `muse` (seed trial 2/3; config total 5/6), so this
  mixed cell did not reach 100%. Homogeneous `muse` verified 6/6 in this run
  (earlier pre-review runs showed the same seed hitting the 1024 cap,
  illustrating provider/output variance at the same budget).
- Model-ID check: `/v1/models` was recorded with 43 IDs; all five configured
  IDs are present; `nemohonk-flash` and `nemohonk-nano` are absent
  (`legacy_alias_presence=false`); `nemochonk-flash`/`nemochonk-nano` are the
  configured IDs used and labeled; no silent substitution.

### Token-budget diagnostic (`models-t2048-diagnostic.json`, not part of matched matrix)

Separate full models-suite rerun at `max_tokens=2048` with the same script,
seeds, controls, and randomized order (16 trials, 48 jobs, 143 logical calls,
24,147 tokens): **47/48 verified**. `homogeneous_muse` verified 6/6 (1098.3
tokens/verified, wall p50 18.0 s / max 26.0 s, 0 retries). `mixed_inkling_muse_flash`
seed `20261220` seed trial stayed 2/3 (config total 5/6): its `j02` stage-1 `muse` call
returned one truncated response (2223 tokens, `retry_sleep_s=1.0`), then timed
out after 30 s on three further attempts (retry sleeps 2 s and 3 s; call wall
129.1 s, captured tokens 2223, cancelled at the 4th attempt); the 120 s trial
timeout joined threads cleanly (`join_wait_ms=10401`, `threads_alive_after_join=0`,
in-flight call accounted, total trial tokens 3525). Thus raising the completion
cap moved the failure to long-latency timeouts; this cell remains sensitive to
token/timeout budgets.

### Gateway HTTP 521 and retry recovery (`fault521.json`)

Synthetic HTTP 521 injected on logical calls 0 and 3 of each trial; both
protocols, 4 agents, 2 jobs, 2 seeds (4 trials). All 4/4 jobs per protocol
verified (8/8 total); exactly 8 synthetic 521 attempts (2 per trial), each
retried successfully; 0 duplicates, 0 protocol errors, 0 observed real HTTP
521, 0 HTTP 429, tokens 1510 (`mansio_v1`) / 1503 (`sqlite_polling`).
`retry_sleep_s` is recorded on retried attempts (synthetic 521 and truncated
response retries). H4 confirmed for the injected fault; observed real gateway
521 incidence was zero in the final run.

### Crash recovery and stale fencing (`crash.json`, `stale.json`)

Crash suite: 4 subprocess agents, 2 jobs, 2 seeds, one agent SIGKILLed either
after claim before the model call (`before_model`) or after the model call
before ack (`after_model`), cross-process model concurrency capped at 2.
`stale` suite: deterministic no-model probes with 150 ms lease, a **differing
stale result** from worker A (`expected+1`), and checks that the rejected stale
attempt neither enqueues the next stage prematurely nor poisons the next-stage
input.

| protocol | crash trials | oracle verified | crashed stalled / timed out | duplicate stage completions | wasted model calls before crash | recovery wall p50 / max ms |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `mansio_v1` | 2 | 4/4 | 0/2 | 0 | 1 | 7493.2 / 8231.9 |
| `sqlite_polling` | 2 | 4/4 | 0/2 | 0 | 1 | 7415.7 / 7985.0 |
| `sqlite_polling_naive` | 2 | 2/4 | 2/2 | 0 | 1 | 25034.3 / 25034.9 (timeout) |

| protocol | stale trials | takeover observed | stale completion rejected | stale side effect prevented | second completion ok | next-stage input correct | naive stale accepted |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `mansio_v1` | 2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | n/a |
| `sqlite_polling` | 2 | 2/2 | 2/2 | 2/2 | 2/2 | 2/2 | n/a |
| `sqlite_polling_naive` | 2 | 0/2 | 0/2 | 0/2 | 0/2 | 0/2 | 2/2 |

- **H1b and H5 confirmed:** both lease/fence protocols recovered every
  crashed job after lease expiry (6 s lease + ~1.4-2.2 s work), zero duplicate
  acked stage completions, zero stale completions; crash jobs' recorded
  dependency checks are consistent for all verified jobs. The after-model crash
  lost one already-spent model call per protocol (wasted=1 over its two seeds)
  and left one unacked stage record, correctly not counted as a completion.
  The naive ablation stalled after the crash (2/4 jobs verified plus 2
  incomplete jobs of 12 total; timed out at 25 s) and accepted the stale
  completion with the wrong next-stage input in both stale trials. With the
  `renew`-before-enqueue validation, both fair protocols rejected the stale
  completion without enqueuing the next stage and preserved the correct
  next-stage input in 4/4 runs.

### Global totals and cost

Final main suites: 489 logical model calls and 500 total attempts (492 real
HTTP 200 attempts, including 4 empty/truncated generation attempts, plus 8
synthetic 521 attempts; 11 retries = 8 synthetic-521 retries + 3 truncated
response retries), 69,925 tokens total; **0 observed real HTTP 521**, 0 HTTP
429, 0 duplicate stage completions, 0 fair stale acceptances, oracle recompute
mismatches 0 across 164 checked jobs in core/models/fault521/crash (96 + 48 + 8
+ 12). `summary.json` reports `inconsistent_completed_dependency_chains=1` in
`models`: exactly the one completed failed job (`mixed_inkling_muse_flash` j02)
whose stage-2 prompt received sentinel `ERROR`; all 47 verified models jobs in
that suite passed every dependency check, and no incomplete jobs remain in the
final models run. `cost_usd` and `cost_per_oracle_success_usd` are `null` with
`cost_status="unavailable"` in every suite with metrics; H6 confirmed (no
pricing data exposed; stale is a no-model probe with no metrics).

### Defensible quantitative summary (committed results only, no new model runs)

All intervals are **trial-level** to avoid pseudoreplication; jobs within a
trial share fate (dependency chain, gateway time, same lease). Success rates
use Wilson 95% intervals; latency/tokens use Hodges–Lehmann median
differences and Cliff's delta with bootstrap CIs.

| Measure | Unit | Mansio v1 | sqlite_polling | delta | Uncertainty (95%) |
| --- | --- | --- | --- | --- | --- |
| Core trials fully verified | trials | 8/8 (100%) | 8/8 (100%) | 0 | Wilson 8/8: 67.6–100% each; job-level 96/96 Wilson 96.2–100% |
| Core tokens / verified | tokens/job | 370.0 median | 368.5 median | +0.4% | Predeclared materiality 20% not met; p50/p95 per agent-level in table above |
| Core wall p50 (trial) | ms | 6772 | 6998 | −226 ms (−3.2%) | HL median diff −101 ms; bootstrap median-diff 95% CI −908 to +692 ms |
| Core effect size (wall) | Cliff's δ | −0.16 | — | negligible–small | 8 vs 8 trials; inconsistent sign across agent levels (see core table) |
| Crash recovery (fair) | trials | 4/4 (100%) | 4/4 (100%) | 0 | Wilson 4/4: 51.0–100% each; pooled fair 8/8 Wilson 67.6–100% |
| Crash recovery (naive) | trials | — | 0/2 (0%) | −100% | Wilson 0/2: 0–65.8%; 2/4 jobs verified, 2 timed out at 25 s |
| Crash recovery wall p50 | ms | 7493 | 7416 | +77 ms | Includes 6 s lease; see crash table for p50/max |
| Stale fencing (fair) | trials | 2/2 rejected | 2/2 rejected | 0 | Wilson 2/2: 34.2–100% each; pooled fair 4/4 Wilson 51.0–100% |
| Stale fencing (naive) | trials | — | 2/2 accepted (stale) | fail | Wrong next-stage input in 2/2 |
| Fault521 recovery | jobs | 4/4 (100%) | 4/4 (100%) | 0 | 8 synthetic 521 attempts, all retried; 0 observed real 521; 0 HTTP 429 |
| Models verified | jobs | — | — | 47/48 (97.9%) | Wilson 89.1–99.6%; one `muse` truncation cell 5/6 |
| Latency p50/p95 (core) | ms | See core table per agent-level | — | — | Attempt p50 ~670 ms, p95 ~1.1–4.0 s by agent level; queue wait p95 grows with contention |

**Reading:** steady-state correctness and fencing strongly favor neither
protocol over the other on this bounded workload (negative for H1a/H2);
recovery/fencing strongly separates fair from naive ablation (H1b/H5). Wall
differences are gateway-noise-dominated (−3% median with CI spanning zero).

**Cost model (explicit):** gateway exposes no pricing; USD fields are `null`
(`cost_status="unavailable"`). Token proxy for main run is 69,925 tokens over
489 logical calls (492 real 200 + 8 synthetic 521 attempts, 11 retries).
No USD cost is imputed. Failure boundary: renew→enqueue→ack remains 3
transactions; crash between renew/enqueue and ack can leave an idempotent
next-stage row and, for a differing payload, raise `IdConflict` (not exercised
outside the stale probe).

### Hypothesis outcomes summary

| Hypothesis | Outcome |
| --- | --- |
| H1a steady-state protocol benefit | **Negative for Mansio benefit**: 100% both, 0 duplicates/stale both, tokens within 0.79%, wall p50 within 14.1% with inconsistent sign (below 20% materiality). |
| H1b crash recovery | **Confirmed for both fair protocols**; naive ablation fails/stalls. |
| H2 agent scaling | **Confirmed** for correctness/no duplicates; wall dominated by rate limits and fixed work; zero-completion counts are workload granularity, identical across protocols. |
| H3 models/mixed roles | **Partially negative**: cheap/mixed-cheap 100%; `mixed_inkling_muse_flash` seed `20261220` seed trial 2/3 (config 5/6) due deterministic 1024-cap truncation of `muse`; t2048 diagnostic shifted that cell to one truncation then 30 s read timeouts (still 5/6). |
| H4 HTTP 521 retry | **Confirmed for synthetic 521** (8/8 recovered, 0 duplicates); no observed real 521 in final run. |
| H5 stale lease/fencing | **Confirmed** for both fair protocols including no next-stage side effect; naive accepts stale and poisons next input/stalls. |
| H6 USD cost | **Confirmed unavailable** (`null`); no fabricated cost. |

### Independent review

- First review at HEAD `29bdb67` (script commit `364d126`) returned **BLOCK**:
  in-process timeout accounting/thread join, stale-completion wrapper side
  effect before ack, and README inaccuracies. Fixes were applied in `ae00012`
  and results rerun.
- Re-review at HEAD `010c2bf` (script commit `ae00012`) returned **PASS** with
  minor items, including truncated-response retry sleep/cancellation.
- Fix in `2026dd7` addressed that item; final re-review at HEAD `232b1f6`
  (script commit `2026dd7`) returned **PASS** with no blockers or major
  findings. Cosmetic wording clarification in `fcf90d4` (`232b1f6`→`fcf90d4`
  results/scripts/SHA256SUMS unchanged); current HEAD `fcf90d4` verified
  `sha256sum -c SHA256SUMS` 20/20 OK and `pytest tests/test_collab.py` 13/13 passed (this worktree). Reviewer
  independently recomputed oracle results (0 mismatches), checksums, script
  hashes, tests (13 passed), stale/crash/fault outcomes, and secret scans; no
  edits or PR state changes were made by the reviewer. The raw review
  transcripts are external session logs, not committed.

### Limitations and threats to validity

- Two seeds, one trial per cell, 3-6 tiny deterministic arithmetic jobs;
  oracle-verified job counts differ by suite: core 96, models 47/48, fault521
  8, crash 10 verified plus 2 incomplete naive jobs (12 total), stale no-model
  probes. Results are bounded functional/recovery evidence, **not** capacity,
  sustained-load, or statistical ranking.
- All task prompts are easy for the tested models (100% core/fault success,
  47/48 models); this workload does not measure model reasoning accuracy
  differences, only dependency, coordination overhead, token/latency, and
  failure behavior.
- Steady-state agents are threads in one pinned process (with clean
  join/cancellation on timeout); only the crash suite uses separate OS
  processes. Steady-state SQLite concurrency therefore exercises thread-level
  connections, while PR #594/#599 tests cover cross-process mailbox behavior.
- Shared Rosetta gateway was `degraded`/ready with changing external traffic
  (`errors_last_hour` 0-2 in main-suite snapshots); pre-run smoke encountered
  HTTP 429 `quota:user_concurrency` ("Retry in 18 seconds") and
  retry/backoff/cancel logic was finalized before the final run. The final run
  saw 0 HTTP 429 and 0 observed real 521, but latency comparisons across trials
  remain subject to shared-gateway noise and provider-output variance (e.g.,
  `homogeneous_muse` verified 6/6 here but showed 1024-cap sensitivity in
  pre-review runs).
- `mixed_inkling_muse_flash` failures are explained by repeated empty truncated
  HTTP 200 responses (1021 reasoning tokens each) at 1024 tokens and by one
  truncated response followed by 30 s read timeouts at 2048 tokens; this is
  evidence of model/gateway budget sensitivity, not a protocol defect. No
  semantic retry of wrong answers was performed.
- `MansioProtocol.complete` is a convenience wrapper over the unchanged PR
  #594 Mailbox API: validate via `renew`, idempotent enqueue of the
  deterministic next stage, then `ack`. This is still three transactions (not
  atomic as one multi-message transaction); a crash between renew/enqueue and
  ack can leave an idempotent next-stage row whose same-body retry succeeds,
  while a *different* result in that narrow window could raise `IdConflict`.
  The differing-payload stale probe tests lease-expired stale completion before
  enqueue, not that narrow crash window.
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
  attempts (including `retry_sleep_s` on every retried attempt and usage),
  stage events, jobs/dependency checks (crash included), agents, protocol
  snapshots, parameters, provenance, gateway snapshots, safety metadata.
  `stale.json` is a deterministic no-model probe: it has no gateway/per-call/job
  metrics and only its probe outcome fields (documented here).
- `results/manifest-*.json` (including `manifest-models-t2048-diagnostic.json`
  for the diagnostic): command, commit pins, script SHA-256, parameter subset
  (14 keys; the full parameter set is in the result JSON `parameters` and
  manifest `command`), resource limits, worktree cleanliness, and run
  timestamps. Result `provenance.mailbox_git` is
  `{"commit":"unknown","dirty":null}` and manifest `mailbox_src_repo` is
  `unknown` because the path field pointed at the checkouts directory rather
  than the repo root; the mailbox file SHA-256 (`5270c108...`) and the main /
  PR #594 blob match (`6484414f...`) are recorded and verify the source bytes.
- `results/summary.json`: generated by the committed `analyze_collab.py`
  (does not edit raw results) and includes independent oracle recomputation
  and dependency-chain checks; `SHA256SUMS` covers every committed result,
  manifest, and log under `results/` and `logs/`.
- Logs: `logs/core-*.log`, `models-*.log`, `fault521-*.log`, `crash-*.log`,
  `stale-*.log` (stale suite prints no per-trial lines, so that log is empty;
  its result JSON is authoritative), `diag-t2048-models-*.log`, and
  `runner-all.out`.
- Local verification: `python3 -m pytest research/collab/tests/test_collab.py
  -q` (13 passed) and `python3 -m py_compile research/collab/*.py`; script
  SHA-256 values in every result/manifest match the committed scripts; all
  committed result jobs were independently re-checked against the Python
  oracle by `analyze_collab.py` (`summary.json` checks) and by the reviewer
  with 0 mismatches. No API key or Bearer credential is present in committed
  results, manifests, or logs.
