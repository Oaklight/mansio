# Stage C (paid real-model scaling) — proposal only, no spend

Status: `未开始`. Nothing in this file has been run or charged. Authorization so far: plan only
(budget ceiling about 350 USD in total). Scope guard: `AUTHOR_MOTIVATION_SCALE_ADDENDUM.md` (heterogeneous
personal fleet with task continuity; verifiable multi-module decomposition with wall-clock reduction; small,
demonstrative; no browser handoff; no quota circumvention). Free-model Stage B results stay as they are.

## 0. Items I need from the owner before any call
1. Route and key for each provider (Rosetta is free-approved only; paid routes were excluded earlier). Keys stay in env, never in files or command lines.
2. The exact GPT and Gemini model IDs the account may use. I only know the Claude IDs (`claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`, `claude-fable-5-2`); GPT/Gemini IDs and all current prices are `未确认`.
3. Per-account rate limits (RPM/TPM/concurrency) as shown by the provider; the plan never exceeds them.
4. Whether CLI harnesses (subscription accounts) are in scope; if so they run inside their own quota, never rotated.
5. Destination of "send verified results to paper" (file path or repo) — `未确认`.

Routes (Rosetta catalog, `mansio/` prefix): workers `mansio/gpt-6-luna`, `mansio/claude-haiku-5.5`,
`mansio/gemini-3.5-flash-lite`; comparator `mansio/gemini-3.8-flash`; integrator options (not used in C0)
`mansio/gpt-6.2-sol`, `mansio/claude-sonnet-5.5`, `mansio/gemini-4-hydrogen`. Alias smoke checks are owned by the
owner and are not repeated here. The C0 cost gate (verified price file, hard cap incl. probes) is unchanged.

## 1. Model tiers (three roles, by price class)
| Tier | Role | Class | Share of calls |
|---|---|---|---|
| T1 | worker, bulk module tasks | small/cheap (Haiku-class, Flash-class, mini-class) | ~70% |
| T2 | worker for hard modules, repair | mid (Sonnet-class, mid GPT, Pro-class Gemini) | ~25% |
| T3 | integrator/judge only, few calls | frontier (Opus/Fable-class, top GPT) | ≤5% |
Price table: one versioned JSON snapshot taken from the provider price pages on the run day, hashed and stored with results. Cost = measured tokens × snapshot price; no price is assumed in this plan.

## 2. Workload difficulty
Stage B was too easy (48/48 verified at every arm, no quality signal). Stage C uses multi-module jobs: a job is 3–6 modules with typed interfaces, an integration step that needs every module, and hidden tests per module and for the whole job. Difficulty is calibrated in C0: choose the level at which the serial T2 pass rate is 40–80%, so that failures, repair and handoff can show. Oracle: hidden tests run in the existing sandbox; artifact hashes recorded. Jobs, seeds and prompts are frozen before C1.

## 3. Token and cost accounting (per call, append-only ledger)
Record: provider, model id, request id, input tokens, output tokens, cached-input tokens, reasoning tokens (as the provider reports them), latency, HTTP status, retry index, tier, agent id, job/task id. No prompt text, no headers, no keys. Reported separately: uncached input, cached input, output, reasoning, retried/failed calls (failed calls still billed where the provider bills them). A budget governor reserves `max_tokens × price` before each call and refuses the call if the stage cap would be exceeded; a global kill switch stops all agents. Daily reconciliation against the provider usage page; any gap > 5% is reported.

## 4. Concurrency
Report launched vs actively in-flight agents (sampled each second). Ramp 8 → 32 → 128 → higher (256 only if gated), each step run only after the previous step is verified and its measured tokens/task project the next step under its cap. Per-provider ceiling = min(account limit, verified clean level from a short probe). Stop the step if 429/5xx exceeds 1% of calls over a 60 s window; back off, never rotate accounts or keys.

## 5. Staged caps (USD, hard)
| Stage | What | Cap |
|---|---|---|
| C0 | calibration + price snapshot + probe | 15 |
| C1 | 8 agents, serial vs parallel, mixed tiers, crash arm | 25 |
| C2 | 32 agents | 60 |
| C3 | 128 agents | 110 (only if C2 verified and projection ≤ cap) |
| C4 | higher (256) | 90 (only if C3 verified, else unused) |
| reserve | reruns, reconciliation gaps | 50 |
Total ceiling 350. Unused cap is not rolled forward without a new decision. Each stage ends with a short report; the next stage starts only after the owner reads it.

## 6. Matched serial comparator
Same job set, same model per tier, same prompts and sandbox, one agent, tasks in dependency order. At C1 and C2 the serial arm runs the full job set. At C3 a full serial run is too long, so the serial arm runs a fixed stratified subset of jobs (declared before the run) and is compared per job; this is labelled a subset comparison. Wall-clock reduction is reported as (serial or projected-from-subset) / parallel with both times shown.

## 7. Two kinds of handoff, measured separately
- **Cross-model handoff**: one harness (this repo's agent), different models. An agent on model X is killed or its lease lapses; an agent on model Y resumes the task from Mansio artifacts. Measured: resume delay, quality of the resumed result, extra tokens. Stage B already showed this once with free models.
- **Cross-harness handoff**: different runtimes (e.g. this agent loop vs a vendor CLI adapter) on the same Mansio queue. Only claimed if the adapter exists, is tested on the same oracle and runs in its own authorized account and quota. Browser-based handoff, shared sessions and quota workarounds are out of scope and not claimed.
A result in one kind is never used as evidence for the other.

## 8. Claims allowed after Stage C
Only what ran: tasks, tiers, concurrency actually reached, measured tokens and cost with price snapshot, verified/failed counts, 429/5xx counts, wall-clock vs the matched serial comparator, and the handoff cases observed. No claim about higher concurrency than reached, other workloads, or other providers.
