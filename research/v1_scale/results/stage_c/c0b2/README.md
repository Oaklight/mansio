# Stage C0b2: rerun of all four arms (lambda10, 2026-12-23 08:32-08:35 UTC)

Protocol: `docs/research/STAGE_C0B_PREREGISTRATION.md`, Amendment C0b-A2 (frozen before any call). Code frozen at `7e54e53` (`src/mansio_v1` tree `9441b16…`, the A6 source; clean). One run per arm, executed once by `stage_c/queue_c0b2.sh` in tmux `v1scale-C0b2`. A read-only check beforehand found no other Stage C process and no `c0b2` file. Routes `mansio/gpt-6-luna`, `mansio/claude-haiku-5.5`, `mansio/gemini-3.5-flash-lite` only. Estimate-basis rates (`c0-rate-assumptions.json`, price verification waived by the owner). The invalid first C0b run (`../c0b/`, marked invalid by `INVALID_ARMS.md` in PR #650) is unchanged and not mixed in.

Context `未确认`: the owner reported that the Luna anomaly came from a model setting on one upstream lane and is fixed. We did not verify that. What we measured is below.

## Recovery gate: `已验证` (method: 12 consecutive tiny calls, 8 Luna, 2 Haiku, 2 Flash-Lite; scope: this moment only)
All 12 calls returned HTTP 200 with usage, no anomaly shape. Luna pattern `OOOOOOOO` (the invalid run showed `OXOX…`). Latencies 1.1-2.9 s. `recovery.json`.

## Arms (all `all_done`, 12/12 verified by the hidden-test oracle)
| arm | agents (models) | wall s | calls | max in flight | releases | empty acks | handoffs | children left |
|---|---|---|---|---|---|---|---|---|
| S | 1 (luna) | 53.04 | 12 | 1 | 0 | 0 | 0 | 0 |
| P4 | 4 (luna x4) | 19.53 | 12 | 4 | 0 | 0 | 0 | 0 |
| H4 | 4 (luna x2, haiku, flash-lite) | 16.52 | 12 | 4 | 0 | 0 | 0 | 0 |
| H4x | as H4, haiku agent `a2` SIGKILLed 0.50 s in | 30.53 | 12 | 3 | 0 | 0 | 1 | 0 |

- **Wall-clock ratios (one run per arm, 3 jobs / 12 tasks):** S/P4 = 2.72, S/H4 = 3.21. H4x took 1.85x the H4 wall-clock.
- **Handoff (H4x):** task `j0-s1` was started by `a2` (haiku, killed), then finished by `a3` (flash-lite) after 25.03 s, which is the 25 s lease. This is a cross-model handoff inside one harness. Resume delay is lease-bound by design.
- **Anomalies:** 0 in 60 settled calls (48 arm calls + 12 recovery calls; all HTTP 200 with usage). 0 repair calls, 0 non-200 at arm level. The `non200: 1` for Haiku in `H4x.json` `ledger.by_model` is the killed agent's unsettled reservation, not an HTTP error.
- **Provenance:** each arm JSON has `git_head=7e54e53…`, `src_tree=9441b16…`, `dirty=false`, `usd_basis=estimate`.

## Tokens and estimated dollars (`ledger-c0b2.jsonl`, 61 reserves, 60 settles)
- The one unsettled reservation is the killed haiku agent's call (`j0-s1:main`). It stays charged at its full reservation (4096 output tokens, 0.0021 USD).
- Settled tokens, this rerun including the recovery gate: luna 43 calls (10,905 in / 14,960 out / 3,837 reasoning); haiku 6 calls (623 / 2,422 / 472); flash-lite 11 calls (2,896 / 3,880 / 0). Total 14,424 in, 21,262 out, 4,309 reasoning.
- Estimated USD of this rerun, settled calls: 0.0204 completion-only, 0.0226 with reasoning tokens priced at the output rate.
- **Cumulative ledger (estimate basis): 0.1231 USD** = preload 0.10056 (C0 + invalid C0b) + this rerun, with the unsettled reservation. Cap 1.00, enforced 0.90. Committed tokens 14,675 in / 29,667 out+reasoning against caps 25,000 / 56,000.
- Billed amounts and cap compliance in real dollars are `未确认`.

## Allowed claims and limits
- Only for these 12 tasks, these routes, at most 4 concurrent agents, one run per arm. No variance estimate; the ratios are single measurements.
- Wall-clock includes model latency, which varies by call (1-3 s per tiny call here); the 4 agents share one gateway. The result does not show scheduler scaling, quality, or real-dollar cost, and does not test cross-harness handoff.
- The anomaly of the first C0b run did not recur. We did not diagnose it; whether it is fixed upstream is the owner's statement.
