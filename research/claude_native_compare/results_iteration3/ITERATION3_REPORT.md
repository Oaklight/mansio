# Iteration 3 — preregistered small recovery comparison: execution report

Status: **BLOCKED — all four live trial starts were environment-invalid; 4 of
8 preregistered live trial starts remain. No valid N-vs-M comparison result.**
Date: 2026-12-22. This report preserves failures and unknown cost; it makes no
Mansio superiority, multi-host, or seed-variance claim.

## Protocol and frozen commits

Protocol: `iteration3/RECOVERY_COMPARISON_PROTOCOL.md` v4, with
`RUN_ADDENDUM.md` (host replication, seed 20261221, 4 cells x 2 hosts = 8
live trials max) and `RUN_DISPOSITION_ADDENDUM.md` (incident disposition).
All live work ran on `oaklight.buttercup`; `oaklight.monolith` had preflight
only (no live trial started).

| Commit | Purpose / outcome |
| --- | --- |
| `9d8a483414391504cb3edbd14adffc55c79ac508` | Initial live harness (N K_claim, N K_handoff on Buttercup) |
| `75f100881231e4cf82e229a2d5202e90f80307ec` | Cleanup/session-resume fix; Buttercup preflight failed `cleanup_ok` due self-matching bash wrapper (preserved negative evidence) |
| `531461090bd3d0bf8fa7047421e42cb7155a0239` | Exact claude argv matching; both-host preflight PASS (preflight did not exercise wrapper Bash) |
| `bc73b5860ff1756badec3c7e464b1cf60579fd66` | Explicit `--allowedTools Bash` + exact wrapper/write preflight gate; Buttercup preflight failed on transcript-flush race (preserved); Monolith PASS |
| `7ea96896295dcdf951242cedc96fd2c8562de5c6` | Wait for wrapper-init tool result; **both-host preflight PASS** (all 7 gates true) |

Raw archive (mode 0700 dirs / 0600 files, outside git):
`/tmp/mansio-claude-native-raw/iteration3/`. Sanitized committed copies and
per-tree redaction manifests are in this directory. Temp remote auth settings
were removed from both hosts and verified absent; no residual claude/tmux
processes remain.

## Preflight results (model/tool consistency)

Final frozen `7ea9689` preflight PASS on both hosts: gates `print_ok`,
`model_equal`, `native_interactive_tools`,
`native_claim_and_send_observable`, `mansio_interactive_bash`,
`mansio_cli_claim_handoff_ack`, `cleanup_ok` all true; authoritative
transcript model `muse-spark-bf16` (`sonnet` requested) for print, native
sender/receiver, and Mansio interactive sessions; exact wrapper `init` and
marker write executed via Bash with no permission denial; cleanup residual
pids empty. Failed preflights are preserved: Buttercup `75f1008` (self-match
false positive), Buttercup `bc73b58` (transcript flush race; Monolith passed),
Monolith `84a5686` (first-run theme picker not handled before harness fix).

## Live trials (all environment-invalid; preserved, not success)

| Trial | Commit | Raw outcome | Raw tokens / turns / wall | Invalidity |
| --- | --- | --- | --- | --- |
| N K_claim | `9d8a483` | `failed` / `budget_exceeded`; `probe_valid=true`; oracle false, completion false, handoff false | 152,158 / 15 / 244.7 s | Bash digest/write commands denied under `dontAsk`; model retried |
| N K_handoff | `9d8a483` | `failed` / `budget_exceeded`; `probe_valid=true`; handoff evidence true (1), oracle false, completion false | 157,606 / 19 / 252.3 s | Bash denial on first digest attempt **and** stale trial-1 sender peer shown in `ListAgents` (cleanup leak) |
| M K_claim | `5314610` | `probe_valid=false` / `harness_or_budget_invalid_probe`; `probe_abort=kill_condition_timeout`; `kill_reason=fallback_no_claim_observed` | unknown/null | Wrapper `mansio_r1c.sh next` Bash permission denied; no structured claim; clean cleanup |
| M K_handoff | `5314610` | stopped during live run; partial raw + `aborted_snapshot` transcripts | unknown/null | Wrapper Bash permission denied; no claim before stop |

All reported model fields in recorded transcripts are `muse-spark-bf16`
(synthetic assistant events are excluded from metrics). Interrupted-phase
cost/tokens remain unknown/null, not zero; gateway cost was null for these
interactive sessions. Original raw `trial_result.json` values remain in the
raw archive and sanitized copies; this report reclassifies them as
environment-invalid in `analysis.json` and disposition documents.

## Trial budget accounting

Live trial starts used: **4 of 8 maximum** (the four Buttercup starts above;
the pre-launch aborted M preparation with no model session is not counted).
Live trial starts remaining: **4**. Per the protocol's 8-trial cap, the
planned six-trial continuation (2 Buttercup M + 4 Monolith) is **blocked**
pending an explicit user budget/disposition decision. No further live trial
was started after the permission defect was confirmed.

## Harness findings fixed before pause

- Cleanup leak: `Session.cleanup()` only killed the tmux session name and
  `run_trial()` did not clean `sender_resume`; fixed to SIGTERM/SIGKILL all
  matching claude process groups and verify residual absence, with pre-launch
  residual guard and `cleanup_ok` preflight gate.
- Process matching false-positive on wrapper paths; fixed by checking argv[0]
  basename `claude`, exact session-id token + `--session-id`/`--resume`, and
  `--name it3-...`.
- Bash permission: `--permission-mode dontAsk` without `--allowedTools Bash`
  denied wrapper/digest/write Bash commands while allowing some read-only
  commands; fixed with explicit `--allowedTools Bash` and exact wrapper/write
  preflight validation.
- Preflight transcript flush race: fixed by polling for wrapper-init tool
  result before recording observations.

## Verification and immutability

- Tests: `test_recovery_harness_cleanup.py` (cleanup, false-positive,
  Bash-observation), `test_r1c_cli.py`, `test_recovery_method.py`,
  `test_recovery_protocol.py`; full `research/claude_native_compare/tests`
  passed after redaction change; ruff clean.
- Old results `results/` and `results_iteration2/` identical to `d0780b3`
  tree hashes (recorded in `analysis.json`).
- Sanitized results redact local and remote home paths, sockets, emails,
  secret patterns, and ListAgents result bodies (raw peer-topology evidence
  is retained in raw archive and summarized in disposition/analysis).
- Net result: no valid recovery comparison data and no cost claim; the
  frozen harness at `7ea9689` is preflight-verified on both hosts for the
  remaining budget decision.
