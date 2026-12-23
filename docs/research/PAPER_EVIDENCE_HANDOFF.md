# Paper evidence handoff (engineering side) — updated 2026-12-23

Only items with a stated check are listed as verified. Paper repo: `~/projects/mansio-paper-system-rewrite` (it already integrates Stage A/B).

| item | status | where | check / note |
|---|---|---|---|
| Stage A original, 144 cells, lambda10, src `3bd4c64` | `已验证` | `main` (PR #647 merge `c832f39`), `research/v1_scale/results/{summary,verdicts}.json`, README | analyzer + verdict script on all 144 raw cells; raw archive sha256 `5bfc1543...d06a`; harness issues disclosed in README |
| Stage B free-model arms (A=8; 32/128 blocked) | `已验证` | `research/v1_scale/results/stage_b/` | oracle re-verification 48/48 per arm |
| Post-optimization Stage A (A6, src `9441b16`, PR #645) | `进行中` | lambda10 `raw-a6/` (96 cells), preregistration A6 in `PREREGISTRATION.md` | not for the paper until verdicts O1-O5 are computed from lambda10 data |
| Stage C0 live calibration (4 routes, 49 calls) | `已完成`, token usage `已验证` by ledger completeness | `research/v1_scale/results/stage_c/c0/` | calibration only; USD figures are estimates on assumed rates; billed amount and cap compliance in real dollars `未确认`; workload too easy for a quality claim; A6 overlap flagged |
| Stage C0b matched experiment | `未开始` (prepared) | `STAGE_C0B_PREREGISTRATION.md` | needs code gates first |

Do not cite from this table: any C0 dollar figure as a cost; any Stage C result as evidence about 32/128/1024 agents.
