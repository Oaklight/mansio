# Stage C1 preparation — same-workload 8 / 32 / 128 agents (not started, no spend)

Status: `未开始`. Needs a separate owner decision on spend; nothing here authorizes a call. Builds on C0 (calibration) and C0b (matched 1/4-agent arms); do not start before C0b has reported.

## Design
One fixed workload W (same jobs, prompts, sandbox oracle, route per tier) run with 8, 32 and 128 agents on one Mansio queue; agents differ, work does not. A serial comparator runs a fixed stratified subset of 25% of the jobs (declared before the run) and the full-W serial time is projected from it, labelled as projected. Execution only on lambda10, only the `mansio/` routes, the C0b ledger/governor and agent (no ack on failure, children reaped).

Parallelism bound: each job is 3 independent module tasks plus 1 integrator, so at most 3 x (jobs) tasks are runnable at once; agents above that idle. 128 agents therefore need W >= 43 jobs (about 172 tasks) to be meaningfully busy; the arm report shows launched vs in-flight, so idle agents are visible rather than hidden.

## Projected token use (from the C0 Luna profile: about 298 input and 524 output+reasoning tokens per task; a projection, not a measurement)
| W | tasks | input tok | output+reasoning tok | USD at planning rates | USD at a flat 3/15 per Mtok |
|---|---|---|---|---|---|
| 24 jobs | 96 | 28.6k | 50.3k | 0.03 | 0.84 |
| 96 jobs | 384 | 114k | 201k | 0.11 | 3.36 |
Each arm costs one such row. 8/32/128 on W=96 jobs is about 1.0M tokens in total including the serial subset; at planning rates that is small, at a flat 3/15 it is about 10 USD. The planning rates are unverified, so the real-dollar range is wide and the cumulative 1 USD estimated cap would be exhausted by the 24-job variant of a single arm at the high rate.

## Gates before any run
1. C0b results reviewed (wall-clock ratio, handoff, empty acks = 0, token/cost agreement between ledger and gateway if the owner can supply a statement).
2. Owner sets a new cap in USD and in tokens (price-independent), or supplies verified rates.
3. Capacity probe for 32 and 128 concurrent calls on the chosen routes within the owner's rate limits (a separate, capped probe); 128 only if 32 is clean (429/5xx under 1% over 60 s).
4. Offline dry run of the 128-agent arm with the fake transport (process count, file descriptors, SQLite write contention) on lambda10 only after A6 has finished.
5. The post-A6 result for write-lock queueing at high agent counts is read first: the perf report lists it as open for >= 16 agents.

## Claims allowed
Only what ran: tasks, routes, agents launched and actually in flight, wall-clock ratio against the serial subset (projected for full W), tokens, estimated cost with its basis, verified counts. No claim about 1024 agents, other workloads or providers, or real dollars without a billed amount.
