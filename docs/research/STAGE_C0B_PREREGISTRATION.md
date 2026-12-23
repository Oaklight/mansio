# Stage C0b — matched serial vs parallel vs heterogeneous-with-handoff (prepared, not run)

Status: `未开始`. Frozen before any run. No spend is authorized by this file; it only sizes the next step from the C0 calibration (`research/v1_scale/results/stage_c/c0/`). Scope guard: `AUTHOR_MOTIVATION_SCALE_ADDENDUM.md`.

## Question
On the C0 multi-module jobs, does running the same 12 tasks on a Mansio queue with several agents cut wall-clock against one serial agent, and can a task orphaned by a killed agent be finished by an agent on a different model? Quality differences are out of scope: C0 showed the workload is too easy to separate the tiers (46/48 verified).

## Design (same 3 jobs / 12 tasks, same prompts, sandbox oracle, `max_tokens` 4096 to avoid `finish_reason=length`)
| arm | agents | models | purpose |
|---|---|---|---|
| S | 1 | luna | serial matched comparator |
| P4 | 4 | luna | parallel, same model |
| H4 | 4 | luna x2, haiku, flash-lite | heterogeneous fleet, continuity across models |
| H4x | 4 | as H4 | one agent SIGKILLed after its first claim; lease 25 s; the orphan must be finished by another agent (cross-model if the survivor differs) |
One repeat per arm; the two comparisons that carry a claim (S vs P4, H4x handoff) get a second repeat only if the cap below still allows it. Execution only on lambda10, only the four owner routes, flash 3.8 not used.

## Measured and reported
Wall-clock per arm; launched vs actually in-flight agents (1 s samples); calls, input/output/reasoning tokens per model (ledger); HTTP status counts; verified tasks by hidden-test oracle; resume delay and model pair for the handoff; duplicate acks (must be 0). Dollar figures are labelled estimates unless a billed amount is supplied.

## Spend control (no expansion)
- Same ledger/governor and the same owner cap: 1.00 USD total, 0.90 enforced, estimate basis, C0 already counted (0.0726).
- Added token cap that does not depend on prices: at most 20,000 input and 30,000 output+reasoning tokens for the whole of C0b. Expected use from the C0 profile: about 4 arms x 12-13 calls, about 15k input and 20-25k output tokens. Worst case at a flat 5/25 USD per Mtok is 0.85 USD for C0b alone. Any arm that would pass either cap is not started.
- The governor reserves `max_tokens` before each call; a failed call without a usable code block is never acked (see code gates).

## Code gates before the first call (status 2026-12-23: all three `已完成` offline, `已验证` by `tests/test_stage_c_arms.py`; no live call made)
1. New Stage C agent and arm runner built on `governed_chat`; unlike the Stage B agent it does not ack on a failed call (the lease handles retry), and the arm runner terminates all children in `finally`.
2. Offline dry test of all four arms with the fake transport, including a simulated kill, passes.
3. Reasoning tokens are recorded separately and the estimate is reported both ways (completion only; completion plus reasoning).

## Allowed claims
Only for these 12 tasks, these routes, at most 4 concurrent agents: measured wall-clock ratio S/P4 and S/H4, handoff observed or not, token counts. No claim about quality, 32/128 agents, price or cost in real dollars, or cross-harness handoff (not tested here).

## Not in this step
Harder workload level, 32/128 agents, the integrator routes (`gpt-6.2-sol`, `claude-sonnet-5.5`, `gemini-4-hydrogen`): each needs a separate owner decision because it adds spend.
