# SnugPy P1b live evidence 2026-12-24

Source: lambda10 `/var/tmp/pding/snugpy-flagship/logs/p1b-evidence-20261224.md` (verbatim copy; run dirs under `/var/tmp/pding/snugpy-flagship/runs/`).
Status: live pilot evidence. The 1-agent and 4-agent D0 groups are complete; the 8-agent D0 group (p1b-cells12) is in progress.


Frozen matrix pin dcec2b00528a2d931910fec46d58b0cc97a1308f9787287e3a97eb26677e8fed unchanged.
Runtime pin 70d8780457c342e15e411515488d0a6512e57204. Baseline interpreter 10195690f343ffeb576c20e89f4ef5a499d6c6baa632d1d124bab4fa65349312.

## 1-agent D0 group (MIXED MODEL - do not cite as single-model)
| cell | run | model | stop_reason | accepted | verified | model calls |
| A1 n=1 D0 | p1b-cells7 | mansio/nemochonk-flash | max_explore | 0 | 0 | 144 (all 200) |
| A2 n=1 D0 | p1b-cells7 | mansio/nemochonk-flash | max_explore | 1 | 0 | 144 (all 200) |
| A3 n=1 D0 | p1b-cells7 | mansio/nemochonk-flash | halt_error_burst (502 x1, 521 x3) | 0 | 0 | 98 |
| A3 n=1 D0 | p1b-cells8 | mansio/nemochonk-flash | operator stop (sustained 502, ~105s apart, no 60s burst) | - | - | 4x200 + 15x502, no summary |
| A3 n=1 D0 | p1b-cells9 | mansio/nemochonk-nano | max_explore | 0 | 0 | 144 (all 200) |
| A4 n=1 D0 | p1b-cells9 | mansio/nemochonk-nano | max_explore | 0 | 0 | 142 (all 200) |

A2 accepted=1 verified=0: evidence classes no_gain x7, gate:full_regression x1 (T4 full gate rejected).
All completed cells: prompt_leaks 0, key_leak_files [], accounting_ok true, lost_tasks [], burst_halt false (except A3 cells7).

## Lane history (free routes only; no paid calls)
- post-reboot: flash 200/200 ~1s, ergo 503, nano 200/200 ~0.8s
- after cells7 A3 halt: flash TimeoutError x2 then recovered 200 ~1s; ergo 503; nano 200
- during cells8: flash sustained 502 (~105s apart); re-probe flash 200 20s + TimeoutError 60s; ergo 503; nano 200/200 ~0.9s
- model change flash -> nano recorded here and in lane-health-postreboot.txt; new run ids used each time (cells8, cells9, cells11)

## Groups
- p1b-cells10: abandoned before any cell (invalid id A1:4:D0; A1 exists only at n=1). Dir removed.
- p1b-cells11: 4-agent D0 group A2/A3/A4 n=4, model mansio/nemochonk-nano (single model within group).

Reports: logs/report-p1b-cells7.json, logs/report-p1b-cells9.json (p1_report with committed P0 heldout-record).

## verified=0 diagnosis (A2 n=1 D0, p1b-cells7, flash)
8 proposals, all family F3/F1. T3 interleaved timing: 7x no_gain (value 0.0, verdict negative); 1x positive (hash eea1f3db5c7ff36a, family F1, value +0.006915576058162184) -> accepted=1. That candidate then failed T4 full gate: evidence cls=gate:full_regression, verdict negative -> verified=0.
Conclusion: verified=0 is a legitimate negative oracle result (positive T3 timing did not survive the full regression gate), not a harness fault. Same pattern to be checked per cell in later groups.

## 4-agent D0 group (p1b-cells11, single model mansio/nemochonk-nano)
| cell | stop_reason | accepted | verified | model calls | proposals | T3 evidence |
| A2 n=4 D0 | max_explore | 0 | 0 | 275 (all 200) | 21 (F3 x16, F1 x5) | 21x no_gain (value 0.0) |
| A3 n=4 D0 | max_explore | 0 | 0 | 288 (all 200) | 9 (F3 x6, F1 x3) | 9x no_gain (value 0.0) |
| A4 n=4 D0 | max_explore | 0 | 0 | 286 (all 200) | 9 | 9x no_gain (value 0.0) |
Observation: at n=4 every proposal so far is T3 no_gain (zero measured gain); no T3-positive candidate has appeared in this group yet. Negative yield evidence, not a harness fault (all calls 200, checks green).

## Amendment 7 (merged PR #678, head 94ec810) and its effect on this evidence
- Finding: p1_report on p1b-cells11 gave G5_no_heldout_leak=false with prompt_leaks=0 in every cell. Cause: process-mode agN.cfg.json carried leak_terms (agent-readable), and leak_scan also covered the harness-written MANIFEST_P1.json pin file.
- Fix: cfg files no longer carry leak_terms (agent recomputes the same set in-process from the committed P0 record); leak_scan skips only MANIFEST_P1.json. Verified live on p1b-cells12: ag0.cfg.json contains no leak_terms.
- Caveat for the groups above: p1b-cells7/9/11 are PRE-Amendment-7. Their agN.cfg.json files do contain the held-out terms (4 files with hits in cells11, no other file). prompt_leaks=0 in every completed cell, so no term reached a rendered prompt. Their adapter pin differs from the post-amendment adapter by design; do not mix pre- and post-amendment cells in one gate evaluation.
- p1b-cells12 (8-agent D0, nano) is the first post-Amendment-7 group; an isolation sampler (logs/isolation-p1b-cells12.txt) records affinities for the G6 operator evidence file.
