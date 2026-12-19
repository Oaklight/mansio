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

## Results

_Pending bounded lambda10 execution. This section will be updated from the
committed result JSONs; no result values are asserted before the run._
