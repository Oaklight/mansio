# Stage C0b live run (lambda10, 2026-12-23 07:14-07:16 UTC) — halted after arm P4

Code frozen at `df60ac1` (`src` tree `9441b16...`, clean), run once by the queued job after A6 and the exit probe had finished (`c0b-queue.log`). Estimated-rate basis (rates unverified); routes `mansio/*`; cumulative ledger preloaded with the C0 spend (0.072618 USD). No key, header or prompt text is in these files (grep-checked).

| arm | end | wall s | tasks verified | calls | notes |
|---|---|---|---|---|---|
| S (1 agent, luna) | `all_done` | 54.0 | 12/12 | 23 (12 main + 11 repair) | 0 empty acks, 0 children left |
| P4 (4 agents, luna) | `agents_exited` | 6.0 | 0/12 | 1 | 1 Luna call (anomalous, kept at full reservation); the 4 agents then exited with 4 releases, 0 acks, 0 empty acks. Refusal by the token cap is inferred from the ledger (55,252 of 56,000 tokens committed after that call), not logged |
| H4, H4x | not run | | | | halt rule (any arm not `all_done`) |
No parallel-vs-serial or handoff claim can be made from this run: only the serial arm completed.

## What went wrong (measured; origin `未确认`)
Root cause analysed only from the existing ledgers and logs; no new call was made.
- **Fact 1.** Over the whole run, 12 of 24 settled calls (11 of 23 in arm S, 1 of 1 in arm P4; all on `mansio/gpt-6-luna`) returned HTTP 200 in 0.53-1.4 s with no `usage` and no usable content. The frozen client did not log the response body, so what the response contained is unknown.
- **Fact 2.** The 24 Luna calls of the whole run (arm S: 23, arm P4: 1; two separate processes) alternate strictly: `OXOXOXOXOXOXOXOXOXOXOXOX` (O = normal with usage, X = 200 without usage). The first call was normal, every second call was anomalous, including the single P4 call that came 1.31 s after S ended.
- **Fact 3.** The pattern is confounded with call kind by the agent design: every anomalous call was a `main` call and the call after each anomaly was the `repair` call (11 repair calls, all normal; the only normal `main` call was the first one). The existing logs cannot separate "every second request fails" from "main calls fail, repair calls succeed".
- **Excluded by the logs:** a client-side minimum-spacing rule. Gaps before anomalous calls were 0.0-0.06 s (S) and 1.31 s (P4); in C0 the same route had 12 normal calls with gaps of 0.09-0.11 s (and 45 same-model gaps down to 0.003 s across the four routes, 0 anomalies). Not shown to be caused by `max_tokens` (the first `main` call in S used the same 4096 and was normal); prompt content and host load are not excluded, because prompts were not logged and the C0 host load was not recorded (load at C0b start was 8.6/17/17.8). Only Luna was used in S and P4.
- **Changed between C0 and C0b:** C0 (06:11-06:14 UTC) had 0 anomalies in 12 Luna calls; C0b (07:14-07:15 UTC) had 12 of 24. Something on the gateway/route side or in the request (4096 vs 2048 `max_tokens` is the only request parameter that differed) changed in between. Which one is `未确认`; discriminating needs new calls with body-shape logging, which have not been authorized.
- **Accounting consequence (certain):** the governor charged each anomalous call at its full 4096-token reservation because billing is unknown: 45,056 phantom output tokens in arm S (11 x 4096; 49,152 = 12 x 4096 over the whole run). Arm S committed 51,156 output+reasoning tokens (45,056 phantom + 4,913 output + 1,187 reasoning); 55,252 were committed after the one P4 call. The 56,000-token global cap left no room for further 4096 reservations, so the P4 agents were most likely refused by it (inferred; no log line). Real metered use over the whole run: 12 calls, 3,781 input, 4,913 output, 1,187 reasoning tokens (0.0028 USD at the planning rates).
- Cumulative ledger at halt: 0.1006 USD on estimated rates (cap 1.00, enforced 0.90); no cap exceeded.

## Corrections after independent review (2026-12-23)
The three accounting/scope statements above were corrected after an independent review of PR #650 found the original wording inconsistent with `S.json` and the ledger. The numbers in the ledger and result files are unchanged.

## Evidence kept
`S.json`, `P4.json`, `ledger-c0b.jsonl`, `c0b-queue.log`. Raw per-agent logs stay on lambda10 (`c0b-results/`).

## Next step (needs owner approval; not started)
Code change, offline-tested: record the response shape (status, top-level keys, error code, content length; no content) for any 200 without usage, count such calls as anomalies and stop an agent after three, and report phantom reservations separately from metered tokens. Then a capped diagnostic of a few calls to learn what the anomalous responses are, before any re-run of P4/H4/H4x under a new frozen commit and an amendment.

## Review notes (PR #649)
The frozen run code (`df60ac1`) issued a paid `repair` call after every anomalous 200 and counted anomalies only cumulatively; the review flagged both. Fixed afterwards (no repair after an anomaly, release instead; halt after 3 consecutive or 8 total anomalies) and tested offline; the queue script now aborts (exit 7/8) instead of continuing when A6 or the exit probe ends abnormally. Neither abnormal path occurred in this run (`A6_DONE` and `probe rc=0` were present). Any re-run needs a new frozen commit and an amendment.
