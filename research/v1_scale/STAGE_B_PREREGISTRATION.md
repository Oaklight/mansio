# Stage B preregistration — small real-model module pipeline on lambda10

Status: **FROZEN BEFORE ANY STAGE B AGENT RUN** (2026-12-22). Scope is deliberately small
(author addendum `docs/research/AUTHOR_MOTIVATION_SCALE_ADDENDUM.md`): one verifiable
multi-module workload, three real-agent arms plus one continuity/fault arm. All real-model
runs execute on lambda10 (node-local ext4 DB), models via Rosetta through the existing
TLS tunnel, key in process environment only. No GPT/Claude/paid route; models limited to
`inkling-2-small`, `nemochonk-nano`, `nemochonk-flash` (approved free set; the gateway exposes no
price, so `cost_usd` is unavailable and tokens are the cost proxy).

## Capacity gate (from `STAGE_B_PROBE_PREREGISTRATION.md`, run on lambda10)

Probe (179 calls, all HTTP 200, zero 429/5xx/timeouts): verified clean concurrency
inkling 4, nano ≥12 (call-capped), flash 4, ergo 8, muse-spark-open 1; Σ = 29 < 32, so the
aggregate test was not run and the frozen rule gives **A = 8**. The 32 and 128 steps are
therefore **blocked** (reason: verified aggregate capacity 29 < 32 at probe time; non-clean
levels were latency-inflation, not throttling). 1,024 real agents: not attempted. Stage B
runs at most 8 simultaneously active agents; "active" is measured, not assumed.

## Workload (deterministic, seed 20261222)

3 overlapping projects, 8 agent identities each in 2 projects. 12 jobs (4 per project), 48
tasks, all enqueued at t=0 (ready width 12 ≥ 8). Job = chain s0→s1→s2→s3 of Python function
modules; s3 additionally requires the s2 artifact of a job in a neighbouring project (artifact
exchange across projects). Stage text: s0 implements a seeded filter/affine map on int lists;
s1 applies the s0 artifact then keeps the k largest; s2 reduces s1 modulo M; s3 combines own and
neighbour s2 (`(own*A + other) % M`). The artifact is the full Python module text stored as
the ack result; dependents receive dependency artifacts verbatim in the prompt and must
include them. Constants appear only in s0's own prompt, so downstream tasks need the artifact.

Agent loop (independent OS process each, own SQLite connection to the production
`MailboxQueue`, lease 90 s, poll 0.5 s): claim → read dependency artifacts → model call
(`temperature=0`, `max_tokens=1024`, timeout 40 s, one retry on timeout/429/5xx) → extract
code → run 3 public example tests in a network-less sandbox → at most one repair call with the
failure text → ack with the artifact. The agent never sees hidden tests.

## Oracle (exact, post-hoc)

Each artifact is executed in a sandbox (`unshare -rn`, empty env, rlimits, 5 s timeout) on
20 hidden seeded inputs and compared with the reference chain. `verified_e2e` = all 20 equal.
Also recorded: `verified_given_upstream` (task correct and all dependencies verified).

## Arms (frozen; each ≤ 120 model calls cap, ≤ 400k tokens cap, 25 min wall cap)

| arm | agents | models | repeats | purpose |
| --- | --- | --- | --- | --- |
| `serial_nano` | 1 | nano | 1 | serial control, same tasks and prompts |
| `par8_nano` | 8 | nano ×8 | 2 | matched model, parallel |
| `par8_mixed` | 8 | inkling×2, nano×4, flash×2 | 2 | heterogeneous fleet (per-model ≤ verified caps) |
| `crash8_mixed` | 8 | as mixed | 1 | at the first sample where a nano agent and a flash agent each hold a claim and ≥25% of tasks are acked, SIGKILL both processes; survivors continue; no respawn |

Stop rules: any HTTP 429 → stop the arm after in-flight calls drain and report; cap breach →
stop and report; one retry of a harness failure at most; no replication beyond the table.

## Metrics (frozen)

Per arm: wall time to all tasks acked and to last verified; verified_e2e count/48;
verified_given_upstream; model calls, retries, 429/5xx/timeouts, prompt/completion tokens
(per model); actual simultaneous in-flight calls (max, time-weighted mean) vs launched agents;
claimed-row maximum; critical-path estimate = longest chain sum of observed task durations;
speedup = serial wall / arm wall (descriptive, no significance claim with n ≤ 2); integration
overhead = s3 duration share; duplicate/rework = extra claim events + repair calls; crash arm:
orphaned tasks, delay from kill to reclaim, model/process of original vs resumer, final artifact
verified, duplicate acked count (must be 0), stale acks rejected.

## Claims allowed

Only what the run shows: this workload, these models, ≤ 8 active agents, one host. No claim
about 32/128/1024 real agents, about cost, or about cross-provider/browser handoff (the
continuity arm is cross-process and cross-model within one gateway only). Model quality
differences are descriptive.
