# Stage C0 live calibration (lambda10, 2026-12-23 00:11-00:14 CST)

Run once by the owner: `run_c0 --estimated-rates --jobs 3`, four routes, 12 tasks per route (serial per route, the four routes in parallel), code `9f24374`. Nothing here was re-run.

## Files (separated by what they are)
| file | content | basis |
|---|---|---|
| `c0-result.json`, `ledger.jsonl`, `run.log` | per-task results and per-call ledger (no prompt text, headers or keys; grep-checked) | measured |
| `c0-usage-accounting.json` | tokens, latency, USD under the assumed rates, sensitivity | tokens measured; USD is arithmetic on assumptions |
| `c0-rate-assumptions.json` | planning rates used for the in-run cap (sha256 `12cca962...c93f2`) | **assumption, not a provider price, not billed** |
| `a6_overlap.json` | A6 cells that overlapped this run | measured |

## Completeness (checked)
Ledger 102 lines = 4 owner-smoke preloads + 49 reserves + 49 settles; every reserve has a settle; 49 calls, 49 HTTP 200, 0 non-200, 0 timeouts. `usd_basis` = estimate. `run.log` has the single summary line only.

## Outcomes
| route | verified | repairs | calls | in tok | out tok | reasoning tok (reported) | latency p50 / max s |
|---|---|---|---|---|---|---|---|
| mansio/gpt-6-luna | 12/12 | 0 | 12 | 3571 | 4999 | 1288 | 3.7 / 6.0 |
| mansio/claude-haiku-5.5 | 12/12 | 0 | 12 | 2091 | 10144 | 3986 | 4.7 / 6.9 |
| mansio/gemini-3.5-flash-lite | 10 verified of 11 attempted; 1 failed hidden tests (`j2-s0`); 1 skipped without a call (`j2-s3`, dependency not verified) = 12 task slots | 0 | 11 | 3287 | 4260 | 0 | 1.7 / 3.3 |
| mansio/gemini-3.8-flash (comparator) | 12/12 | 2 | 14 | 5064 | 13070 | 14116 | 10.1 / 15.3 |
Task slots: 48 = 46 verified + 1 failed hidden tests + 1 skipped (dependency). Totals: 14,013 input, 32,473 output, 19,390 reasoning tokens (as reported); wall 140 s. Two Flash 3.8 calls ended `finish_reason=length` at `max_tokens=2048` and were repaired.

## What this does and does not show
- Difficulty: three of four routes passed every task. This workload does not separate the tiers; do not use it for a quality claim. A harder level is needed for any quality or repair comparison (owner decision, adds spend).
- Token profile for planning: about 290 input and 400-850 output tokens per call (Flash 3.8: about 1,090 output plus 1,180 reasoning).
- **Dollar figures are estimates.** At the planning rates the ledger total is 0.0726 USD (including preloads). Billed amount: `未确认` (no invoice or gateway statement was available to me).
- **Reasoning accounting is unresolved.** For Flash 3.8 the reported reasoning tokens (14,116) exceed the reported completion tokens (13,070), so reasoning is probably not included in `completion_tokens` for that route; if it is billed as output, its estimate doubles (0.053 -> 0.106; all four routes 0.073 -> 0.128 at the planning rates). Whether Luna/Haiku include reasoning in completion tokens is `未确认`.
- **Cap compliance in real dollars is `未确认`.** The 1 USD cap was enforced against the planning rates. Measured tokens would reach 0.27 USD at a flat 1/5 USD per Mtok (in/out+reasoning), 0.82 at 3/15 and 1.37 at 5/25. The cap holds in real dollars only if actual average rates are below about 3.7/18.5 (linear interpolation of the three points).

## Audit (2026-12-23)
`python research/v1_scale/stage_c/audit_c0.py research/v1_scale/results/stage_c/c0` runs 13 checks (ledger completeness, result/ledger agreement, token totals, cap on assumed rates, secrets scan): all pass. The A6 overlap was recomputed from the lambda10 raw cells and matches `a6_overlap.json`; the three overlapped cells show no visible deviation from their non-overlapped sibling seed (descriptive, n=1).
