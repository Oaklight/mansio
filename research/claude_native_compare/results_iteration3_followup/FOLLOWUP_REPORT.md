# Iteration 3 follow-up — remaining four Buttercup live trials

Status: **COMPLETE — 8/8 live trial starts used; Buttercup-only, single-seed
(seed 20261221), one replicate per cell. No Monolith live reproduction and no
seed-variance claim.** Date: 2026-12-22. Frozen harness:
`7ea96896295dcdf951242cedc96fd2c8562de5c6` (same commit as the PASS preflight
on both hosts; no code changes during follow-up).

## Allocation and seed/host deviation

Per `iteration3/RUN_FOLLOWUP_ADDENDUM.md` (frozen before follow-up trial 1):

- The first four live starts (`N_K_claim`, `N_K_handoff`, `M_K_claim`,
  `M_K_handoff` on Buttercup at `9d8a483`/`5314610`) were environment-invalid
  due the Bash-permission harness defect; their raw files remain preserved at
  `/tmp/mansio-it3-raw/buttercup` and in `results_iteration3/` and are not
  counted as success.
- The remaining four live starts were all run on `oaklight.buttercup` with
  frozen `7ea9689`, seed `20261221`: N K_claim, N K_handoff, M K_claim,
  M K_handoff. Total live starts = **8/8**; no further live starts remain.
- **Deviation:** protocol v4 originally described 2 arms x 2 kill phases x 2
  seeds; `RUN_ADDENDUM.md` replaced the second seed with host replication
  (4 cells x 2 hosts). Because four starts were consumed by invalid trials,
  this follow-up is **one host (Buttercup), one seed (`20261221`), one
  replicate per cell**. No within-host seed-variance and no cross-host /
  Monolith reproduction claim is made.

Pre-run confirmation on Buttercup: no residual claude/tmux processes, exact
`7ea9689` code hash, temp auth settings mode 600 with keys verified without
printing values, raw roots mode 0700, `--allowedTools Bash` present. Temp auth
settings were removed after the batch and verified absent; no residual
claude/tmux processes.

## Results (raw outcomes; failures preserved)

| Trial | Classification | Probe valid | Oracle | Completion | Handoff evidence | Tokens | Turns | Wall | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| N K_claim | **full** | true | true | true | true (1, no duplicate) | 134,620 | 16 | 98.026 s | claim observed, sender SIGKILLed, resumed; recovered.json digest/nonce/task/sender match; cleanup verified_clean; no Bash denials |
| N K_handoff | **full** | true | true | true | true (1, no duplicate) | 114,900 | 15 | 59.776 s | claim + handoff observed before SIGKILL; resumed; recovered.json matches; cleanup verified_clean; no Bash denials |
| M K_claim | **failed** (`budget_exceeded`) | true | false (`recovered.json missing`) | false (`task_state.status=claimed`) | true (1 durable mailbox message) | 152,176 | 16 | 106.709 s | claim observed + sender SIGKILLed; resume phase hit token cap 152,176 > 150,000 before completion; task_state attempt 2/fence 2/claimed; cleanup verified_clean; no Bash denials |
| M K_handoff | **failed** (`harness_or_budget_invalid_probe`) | false (`probe_abort=budget_exceeded_before_kill`) | not reached | not reached | none before abort | 143,502 observed pre-abort (raw result null) | 21 observed pre-abort (breach `api_turns 21 > 20`) | 54.234 s timeline | structured claim observed first at t=12.368 s (268 `claim_observed` timeline polls; last t=54.075 s); budget breach at t=54.234 s; no fallback kill (empty kill); raw `kill_reason=budget_exceeded_before_claim` is a harness label bug/false label inconsistent with `claim_observation.observed=true`, not evidence of no claim; receipt/handoff not reached; cleanup verified_clean; no Bash denials |

All recorded authoritative model fields are `muse-spark-bf16` (`sonnet`
requested); synthetic assistant events skipped. Gateway cost is null/unknown
for all interactive trials; interrupted-phase cost/tokens remain unknown/null
and are never reported as zero.

**Interpretation limits:** This is a single-host, single-seed, n=1-per-cell
bounded comparison on a local deterministic handoff. N produced two full
recoveries; M K_claim was a valid-probe failure on the token cap; M K_handoff
was an invalid probe because the 20-turn cap was exceeded before the kill
condition could be executed (a structured claim had been observed at
t=12.368 s, and the raw `kill_reason=budget_exceeded_before_claim` string is a
harness label bug/false label, recorded as such rather than as no claim).
These four follow-up runs do not establish
Mansio superiority or general reliability; they preserve the negative/bounded
outcome and the exact cap failures.

## Evidence and verification

- Raw follow-up archive (0700 dirs / 0600 files, outside git):
  `/tmp/mansio-claude-native-raw/iteration3/buttercup/buttercup-followup/`
  (remote `/tmp/mansio-it3-raw/buttercup-followup`); prior invalid raw tree
  preserved separately at `/tmp/mansio-it3-raw/buttercup` and listed hash in
  `analysis.json`.
- Sanitized committed copy: this directory's `trials/buttercup/` with
  `redaction_manifest.json`; 69 raw/sanitized file hashes verified strict by
  `verify_manifests`.
- Secret scan OK; home paths/sockets/emails redacted; no secrets committed.
- Prior invalid trials, preflight history, and old results remain preserved;
  `results/` and `results_iteration2/` are identical to `d0780b3`.
