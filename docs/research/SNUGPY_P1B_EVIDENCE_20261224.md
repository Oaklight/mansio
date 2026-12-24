# SnugPy P1b live evidence 2026-12-24

Source: lambda10 `/var/tmp/pding/snugpy-flagship/logs/p1b-evidence-20261224.md` (verbatim copy; run dirs under `/var/tmp/pding/snugpy-flagship/runs/`).
Status: live pilot evidence, not a citable result until the corresponding groups complete and gates are evaluated.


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
