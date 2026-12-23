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

## Amendment C0b-A1 (2026-12-23, before any C0b call)
Owner authorized the live run and kept the cumulative 1.00 USD estimated cap (0.90 enforced) with measured token recording; price verification waived. Changes and protocol, frozen before execution:
1. **One ledger for all four arms** (`--ledger`, one file). The C0 spend (0.072618 USD, estimate basis) is preloaded once. Unsettled reservations (a SIGKILLed worker) stay charged at their reserved price and worst-case tokens for the rest of the experiment; nothing resets between arms.
2. **`max_tokens` 4096** per call (reservation also 4096). Global token caps raised to 25,000 input and 56,000 output+reasoning: the C0 profile predicts about 31k output+reasoning in total (about 15k input), 4 agents in flight can hold 16,384 reserved output tokens, so refusals can start only above about 39.6k settled, 28% over the expectation. Tested in `tests/test_stage_c_arms.py`. The dollar cap on estimated rates is unchanged and still binds first.
3. **Order and halting**: S, P4, H4, H4x, sequentially, one repeat each. The sequence halts if an arm ends for any reason other than `all_done` (budget refusal, 429, agents exited); no later arm is started.
4. **Isolation from other work on lambda10**: the one-shot job (`stage_c/queue_c0b.sh`, tmux `v1scale-C0b`) starts only after A6 has finished (`A6_DONE`) and the existing graceful-exit latency probe has written `probe rc=`; bounded waits are logged, never skipped silently. A lock file and a `c0b.started` marker prevent a second start; the runner refuses to overwrite an existing arm result.
5. **Key handling**: the key is read from the owner's `.env` (one entry only) and sent once over `ssh -T` stdin to a mode-600 FIFO; it exists only in the job's process environment. Not in files, arguments or logs. `ROSETTA_CONNECT_TO=127.0.0.1:18443`.
6. **Reporting**: per-arm wall-clock, in-flight, tokens (reasoning separate), estimate USD both ways (completion only and plus reasoning), calls and HTTP statuses, verified counts, empty acks (must be 0), handoffs, children left running (must be 0), host load at each arm start. Provenance: git head, `src` tree, price-file sha256.

## Amendment C0b-A2 (2026-12-23, before any C0b2 call): rerun of all four arms after the Luna anomaly was reported fixed
Context. The first C0b run (S and P4 only) is invalid: Luna returned HTTP 200 without usage on every second call (`results/stage_c/c0b/README.md`; the validity marker `INVALID_ARMS.md` is added by PR #650; all old C0b files are kept unchanged). The owner then reported, as an operations confirmation, that the cause was a model setting on one upstream lane and that it is fixed. This is `未确认` by us: it is user-provided and we did not verify it ourselves. We do not diagnose the root cause any further. The recovery gate below is our own check that responses are normal now.
1. **Owner approval** (2026-12-23): a small recovery validation, then a rerun of ALL arms (S, P4, H4, H4x) on lambda10. No other spend is approved.
2. **New independent directory** `/var/tmp/pding/mansio-v1-scale/c0b2-results` with its own ledger `ledger-c0b2.jsonl`, lock `c0b2.lock`, marker `c0b2.started`, log `c0b2-queue.log`. Old C0b files are not touched.
3. **Recovery gate** (`stage_c/recovery_check.py`, before any arm): 8 consecutive Luna calls, 2 Haiku, 2 Flash-Lite, prompt "Reply with the single word OK.", `max_tokens` 512. Pass only if every call is HTTP 200 with usage and no anomaly shape. On failure no arm starts and the failure is reported as is. Only call shapes and token counts are recorded.
4. **Cumulative budget unchanged**: 1.00 USD cap (0.90 enforced), estimate basis, price verification waived. The new ledger is preloaded once with 0.10056 USD, the ledger-charged total of C0 plus the invalid C0b (the anomalous calls were charged at their full reservation). Recovery-gate calls and all arms count against the same ledger. Token caps stay 25,000 input / 56,000 output+reasoning for this rerun (a fresh token count: the 49,152 phantom tokens of the invalid run are not carried over, because those calls produced no output; their dollar charge is carried).
5. **Everything else is as in C0b and Amendment A1**: workload (3 jobs, 12 tasks), arms, seeds, lease 25 s, `max_tokens` 4096, halting rule, key handling, no repair call after an anomalous 200, anomaly halt after 3 consecutive or 8 total. The queue also halts if an arm has 0 verified tasks. The verdict and claim definitions are not changed. The first run's result is not replaced and not mixed in.
6. **Provenance**: frozen at the merged #649 head `6bc9d6d` (`src/mansio_v1` tree `9441b16…`, the A6 source), plus this amendment, `recovery_check.py` and `queue_c0b2.sh` only. The queue refuses a dirty tree, a different src tree, existing results, or another running Stage C process.
7. **Reporting additions** (from the independent review of #649): USD is reported both ways (completion only, and plus reasoning tokens), computed from the ledger settle rows.
