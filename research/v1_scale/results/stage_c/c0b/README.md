# Stage C0b live run (lambda10, 2026-12-23 07:14-07:16 UTC) — halted after arm P4

Code frozen at `df60ac1` (`src` tree `9441b16...`, clean), run once by the queued job after A6 and the exit probe had finished (`c0b-queue.log`). Estimated-rate basis (rates unverified); routes `mansio/*`; cumulative ledger preloaded with the C0 spend (0.072618 USD). No key, header or prompt text is in these files (grep-checked).

| arm | end | wall s | tasks verified | calls | notes |
|---|---|---|---|---|---|
| S (1 agent, luna) | `all_done` | 54.0 | 12/12 | 23 (12 main + 11 repair) | 0 empty acks, 0 children left |
| P4 (4 agents, luna) | `agents_exited` | 6.0 | 0/12 | 1 | all 4 agents refused by the token cap; 4 releases, 0 acks, 0 empty acks |
| H4, H4x | not run | | | | halt rule (any arm not `all_done`) |
No parallel-vs-serial or handoff claim can be made from this run: only the serial arm completed.

## What went wrong (measured, cause `未确认`)
- In arm S, 12 of 24 settled calls (11 `main` calls and one more) returned **HTTP 200 in 0.53-1.4 s with no `usage` and no usable content**; each was followed immediately by a normal `repair` call that returned usage and a correct module. Only the first call of the arm (`j0-s0` main) was normal. In C0 (same routes, 2048 tokens, 49 calls) this never occurred. The response body was not logged, so whether the gateway returned an error object, an empty choice list or something else is unknown; hypotheses (alternating upstream route, burst limiter, a gateway incident between 00:11 and 07:15 UTC) are untested.
- The governor charged each such call at its full reservation (4096 output tokens, 0.025 USD at the planning rates in total) because billing is unknown: 49,152 "phantom" output tokens of the 51,156 committed by arm S. This exhausted the 56,000-token global cap, so P4 was refused before it could run. Real metered use in the whole run: 12 calls, 3,781 input, 4,913 output, 1,187 reasoning tokens, 0.0028 USD at the planning rates.
- Cumulative ledger at halt: 0.1006 USD on estimated rates (cap 1.00, enforced 0.90). No cap was exceeded.
- The first-run S wall-clock (54 s) includes the 11 wasted fast calls and the repair path, so it is not a clean serial comparator.

## Evidence kept
`S.json`, `P4.json`, `ledger-c0b.jsonl`, `c0b-queue.log`. Raw per-agent logs stay on lambda10 (`c0b-results/`).

## Next step (needs owner approval; not started)
Code change, offline-tested: record the response shape (status, top-level keys, error code, content length; no content) for any 200 without usage, count such calls as anomalies and stop an agent after three, and report phantom reservations separately from metered tokens. Then a capped diagnostic of a few calls to learn what the anomalous responses are, before any re-run of P4/H4/H4x under a new frozen commit and an amendment.

## Review notes (PR #649)
The frozen run code (`df60ac1`) issued a paid `repair` call after every anomalous 200 and counted anomalies only cumulatively; the review flagged both. Fixed afterwards (no repair after an anomaly, release instead; halt after 3 consecutive or 8 total anomalies) and tested offline; the queue script now aborts (exit 7/8) instead of continuing when A6 or the exit probe ends abnormally. Neither abnormal path occurred in this run (`A6_DONE` and `probe rc=0` were present). Any re-run needs a new frozen commit and an amendment.
