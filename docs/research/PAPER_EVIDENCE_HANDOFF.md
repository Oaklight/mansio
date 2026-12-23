# Paper evidence handoff (engineering side)

Execution rule (owner, 2026-12-23): all formal experiments, benchmarks, performance and real-model runs execute only on lambda10; pding-x1 is for development, light unit tests, analysis and paper builds. See `EXECUTION_HOST_POLICY.md`. — updated 2026-12-23

Only items with a stated check are listed as verified. Paper repo: `~/projects/mansio-paper-system-rewrite` (it already integrates Stage A/B).

| item | status | where | check / note |
|---|---|---|---|
| Stage A original, 144 cells, lambda10, src `3bd4c64` | `已验证` | `main` (PR #647 merge `c832f39`), `research/v1_scale/results/{summary,verdicts}.json`, README | analyzer + verdict script on all 144 raw cells; raw archive sha256 `5bfc1543...d06a`; harness issues disclosed in README |
| Stage B free-model arms (A=8; 32/128 blocked) | `已验证` | `research/v1_scale/results/stage_b/` | oracle re-verification 48/48 per arm |
| Post-optimization Stage A (A6, src `9441b16`, PR #645; control src `f6d2e9b`) | `已完成`, `已验证` (96/96 cells, `verdicts_a6.py`) | `research/v1_scale/A6_RESULTS.md`, `results/a6_verdicts.json`; raw archive sha256 `082a85674d306e2e8c39b564a8287e9c34baf0d9d1b4752a028f2ad39d49dc84` (lambda10) | O1 supported; O2 supported (ceiling 256 at H=0 and 20N); O3 headline met at H=0 vs `indexed_pl`; O4 better than original src; O5 supported (crash now measured). C0 overlap sensitivity computed: two verdict fields change, no headline |
| Stage C0 live calibration (4 routes, 49 calls) | `已完成`, token usage `已验证` by ledger completeness | `research/v1_scale/results/stage_c/c0/` | calibration only; USD figures are estimates on assumed rates; billed amount and cap compliance in real dollars `未确认`; workload too easy for a quality claim; A6 overlap flagged and recomputed; no visible interference (descriptive) |
| Stage C0b code gates (agent never acks a failed call; children reaped in `finally`; offline dry arms incl. kill + cross-model handoff; price-independent token caps) | `已完成`, `已验证` offline | `research/v1_scale/stage_c/{agent_c,run_arm_c}.py`, `tests/test_stage_c_arms.py` (24 tests pass) | fake transport only; no live call; live mode refuses without owner approval env and lambda10 |
| Stage C0b live run | `部分完成`: arm S 12/12 verified; P4 refused by token cap; H4/H4x not run | `results/stage_c/c0b/` | 12 of 24 settled calls were HTTP 200 without usage, strictly alternating with normal calls across both processes (origin `未确认`; see c0b/README.md), phantom reservation charges exhausted the cap; no parallel or handoff claim possible |
| Independent A6 verification | `已验证` | `verify_a6_independent.py`, `results/a6_independent_verification.txt` | separate implementation reproduces O1-O5, overlap sensitivity and per-cell sha256 (14 checks) |
| PR review record | exact-head independent review `未确认`/absent | `REVIEW_RECORD_647_649.md` | reviews ran in the author session on earlier heads of #647/#649; GitHub shows none |
| C0 evidence audit | `已验证` | `stage_c/audit_c0.py` (13 checks pass), overlap recomputed from lambda10 raw | USD still estimate-basis |

Do not cite from this table: any C0 dollar figure as a cost; any Stage C result as evidence about 32/128/1024 agents.

Raw data retained, nothing deleted: lambda10 `raw-l10/` (Stage A original, tar sha256 `5bfc1543...d06a`), `raw-a6/` (A6, 96 cells, tar sha256 above), `c0-live-dec23/` (C0), `c0b-results/` and agent logs (C0b), `c0-estimates.json`. Local copies: `/var/tmp/pding/mansio-v1-scale/l10-archive*`.
