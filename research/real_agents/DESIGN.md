# Real persistent multi-turn tool-agent scale track (offline design)

Status 2026-12-23: design `进行中`; code `未开始`; no model call, no live run, nothing queued. Base: `origin/main` `70d87804`.
Boundary agreed with scale-eval (owner of Stage D, `run_d`, controller, oracle, store, analyze_d, SnugPy docs): this directory
is a NEW driver/runner for the asyncio-identity track. It imports nothing from `research/v1_scale/stage_d` until scale-eval
sends a reviewed SHA (their interfaces still change). Until then it is coded against the spec and the `agent_d` event schema.

## 1. Question
Do N logical agent identities (16/32/64/128, then 256+), each making real model calls and real tool calls over several turns,
keep verified yield and bounded queue cost when the number of identities is larger than the number of in-flight model calls?
This separates three quantities that process-per-agent harnesses tie together: agents N, model in-flight cap L, oracle slots S.

## 2. Naming (paper session)
intra-project = one project, one DAG. inter-project = M independent projects, no edges. hybrid = per-project DAGs, overlapping
or disjoint pools, optional release edges. Report "verified yield" (oracle accepted, duplicates by hash once), never
"acknowledged" as success. No number from the supervisor deck is a result.

## 3. Execution model
- One *identity* = one agent id with its own claim/fence, transcript, tool workspace, event log. Identities run as asyncio tasks
  in a few shard processes (AgentHub from PR #656 for polling/claim, or a minimal equivalent; PR #656 is an unmerged draft, so
  the runner depends only on a 3-call interface: `claim(agent, project)`, `done(..., claim)`, `release(..., claim)`).
- Model calls go through `InferenceGate`: an in-process `asyncio.Semaphore(L_proc)` in front of the existing cross-process
  limiter. The cross-process limiter stays the HARD cap (scale-eval condition: at most 2 concurrent requests in total across all
  work, 429/5xx burst halt). `L_proc <= L_hard`. Agents waiting for the gate hold no thread and no DB connection.
- Tools (`list/read_file/write_file/run_public_tests/run_lint/submit`) run in a bounded work pool (sandboxed, same semantics as
  Stage D tools). A turn = one model call + one tool call. Max turns per task as in Stage D.
- Failure rules copied from Stage D: a failed or anomalous model call releases the task, never an empty ack; budget/halt
  flags stop all identities; stale-fence ACKs are rejected and counted.

## 4. Arms (reported separately, never merged)
- **I-fresh** (default): stable identity, fresh context per task (task spec + typed upstream records).
- **I-memory** (controlled arm): identity keeps a bounded cumulative memory of its earlier tasks (same cap per identity).
- **Serial context-managed baseline** from scale-eval's Stage D, same projects and seeds. Equal-token-budget and equal-wall-time
  comparisons as in Stage D design section 6.
Topologies: intra / inter / hybrid-overlapping / hybrid-disjoint, as defined by Stage D `spec`. Scale ladder: N = 16, 32, 64,
128, then 256+ only after gates. L stays fixed per ladder (so N/L grows) and is also swept only inside an approved cap.

## 5. Evidence per identity (event schema compatible with `agent_d`)
Same events: `agent_start, claim, call(t0,t1,lim_wait,status,n_in,n_out,usd,anomaly), tool, verdict, ack, release, idle,
agent_exit`. Additions (new keys only, existing keys untouched): `gate_wait_s` on `call`, `turn`, `identity_arm`, `shard`.
A trajectory is reconstructable per agent: ordered claim, (call, tool)xturns, verdict, ack/release. A separate script
checks: every claimed task ends verified/failed/blocked or released; no empty ack; no double ack; fence matches; per-agent
tokens sum to ledger total; max in-flight calls <= L_hard (from call intervals, not from the limiter's own counter).

## 6. Gates before any live step
0 harness error in offline replay with dry transport; in-flight bound holds under 256 identities with a fake slow model;
release-on-failure holds under injected 429/5xx/timeout; cancel/stop leaves no claimed task; trajectory checker passes.
Live needs: (1) written lane agreement with scale-eval and the gateway team (cores, times; not CPUs 0-11/24-35, not A7 dirs, not
36-47 or 12-15 while SnugPy runs), (2) cap above 2 needs a gateway-capacity agreement with the gateway team and the owner,
(3) free routes only: `mansio/nemochonk-flash` primary, `mansio/ergo` secondary (503 in scale-eval probe, re-probe), `nemochonk-nano`
auxiliary; no silent fallback, no paid call. Free-model runs are not capacity evidence.

## 7. Offline test plan (dry/fake transport only)
- InferenceGate: 256 identities, L=2 fake slow model; observed max in-flight (from intervals) == 2; no starvation (every
  identity completes); FIFO-ish fairness bound.
- Failure injection: 429/5xx/timeout releases, burst halts all, no empty ack.
- Stop/cancel mid-call leaves claims released.
- Trajectory checker unit tests including mutants (duplicate ack, missing release, in-flight overrun).
- Memory arm: bounded memory size per identity.

## 8. Open items
`未确认`: reviewed Stage D SHA to import; whether AgentHub (#656) merges; the live lane. See messages with scale-eval.
