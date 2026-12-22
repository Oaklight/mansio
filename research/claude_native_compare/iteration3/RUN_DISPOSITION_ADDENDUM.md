# Run disposition addendum — cleanup-leak incident after Buttercup trial 2

Status: written after Buttercup trials 1–2 and before any further live trial.
This records an observed harness defect and its predeclared disposition; it
does not retroactively change protocol v4 or the frozen host-replication
addendum.

## What happened

Frozen commit `9d8a483414391504cb3edbd14adffc55c79ac508` was preflighted PASS
on both hosts and used for Buttercup trials in this order:
N K_claim, N K_handoff, M K_claim, M K_handoff (seed 20261221).

- Trial 1 (`N_K_claim_seed20261221`) completed: raw classification `failed`,
  `failure_category=budget_exceeded` (152,158 tokens > 150,000), `probe_valid=true`
  (structured claim observed; sender process group SIGKILLed), oracle false,
  completion false, handoff false, cost unknown/null. Its pre-kill/final
  `ListAgents` output listed exactly one peer (the matching receiver); no
  residual session was present during trial 1.
- After trial 1, `Session.cleanup()` killed only the tmux session name and
  `run_trial()` never cleaned up the resumed sender. The resumed trial-1
  sender process (`--name it3-n-k_claim-s-bc60d`, session id
  `32ad1b43-2678-46e1-a1b3-40f5f869141a`) and its tmux session stayed alive.
- Trial 2 (`N_K_handoff_seed20261221`) then ran while that old sender was
  alive. Its sender and receiver `ListAgents` results listed **two** peers,
  including the stale `it3-n-k_claim-s-bc60d`, instead of only the matching
  peer. Trial 2 addressed the correct receiver and produced raw
  `trial_result.json` (`failed`, `budget_exceeded`, 157,606 tokens > 150,000,
  `probe_valid=true`, handoff evidence true, oracle false, completion false,
  cost unknown/null), but its peer topology was contaminated by the stale
  session.
- The harness was stopped during pre-launch setup of the next trial. The
  partial directory `M_K_claim_seed20261221` contains only `cli_init.json`,
  `identities.json`, `prompts/` and `run/input.json`; no model session was
  launched and no transcript exists. All leftover tmux sessions and claude
  processes on Buttercup were killed and verified absent.

## Disposition (no post-hoc success reassignment)

- Trial 1 is retained as a valid `failed` (`budget_exceeded`) trial; its raw
  files and result are unchanged.
- Trial 2 is retained byte-for-byte in the raw archive, but is marked
  **contaminated/invalid for the matched comparison**
  (`probe_valid=false`, `failure_category=environment_harness_contamination`)
  in the sanitized results and analysis. Its original raw result stays intact
  as evidence; it is not counted as a success.
- The aborted pre-launch M K_claim preparation is preserved as an aborted
  pre-launch attempt (not a live model trial) and moved aside before the
  M K_claim trial is run; no raw file is overwritten.
- Live trial budget: trial 1 (live) + trial 2 (live, contaminated) + the
  remaining six trials below = **8 live trial starts total**, the preregistered
  maximum. Therefore Buttercup N K_handoff is **not replaced** (the protocol
  allows replacement only for `no_claim_observed`, not for a harness leak).
  The composite analysis reports Buttercup N K_handoff as invalid/contaminated,
  with Monolith N K_handoff as its only valid replicate.

## Harness fix and continuation plan

A new frozen commit fixes cleanup and isolation in
`research/claude_native_compare/iteration3/recovery_harness.py`:

1. `Session.cleanup()` kills the tmux session and then finds/kills every
   matching claude process group for the exact session id (SIGTERM, then
   SIGKILL; returns signaled/remaining pids).
2. `run_trial()` snapshots and cleans up `sender_resume` as well as sender and
   receiver in `finally`, records per-session cleanup reports and remaining
   pids, and forces `probe_valid=false`/`harness_cleanup_leak` if any remain.
3. `run_trial()` refuses to launch if any residual `it3-` claude process is
   already alive before launch.
4. Preflight records cleanup reports and requires a new `cleanup_ok` gate
   (no residual `it3-` claude processes).
5. Harness sets `umask 077` and mode 0700 on the raw out-root.

Before further live trials, preflight must PASS at this new frozen commit on
both hosts. Remaining live trials, in order, at the same seed `20261221`:
Buttercup M K_claim, Buttercup M K_handoff, Monolith N K_claim, Monolith
N K_handoff, Monolith M K_claim, Monolith M K_handoff. Raw archives stay
mode 0700; sanitized results and manifests stay separate from old `results/`
and `results_iteration2/`.

## Preflight at 75f1008 preserved as failed negative evidence

The first preflight at `75f100881231e4cf82e229a2d5202e90f80307ec` on Buttercup
returned `pass=false`: every substantive gate was true (`print_ok`,
`model_equal` with `muse-spark-bf16`, `native_interactive_tools`,
`native_claim_and_send_observable`, `mansio_interactive_bash`,
`mansio_cli_claim_handoff_ack`) but the new `cleanup_ok` gate was false with
one residual PID. That PID was the preflight command's own `bash -c` wrapper,
whose command line contains the working path `/tmp/mansio-it3-code-75f1008`
and module path `claude_native_compare`; the substring test (`"it3-"` and
`"claude"` anywhere in cmdline) false-positived on it. The failed preflight
directory `/tmp/mansio-it3-preflight-75f1008` is preserved as negative
evidence and is not counted as PASS.

The matching helpers are tightened in the next frozen commit: a process is a
claude process only when argv[0]'s basename is exactly `claude`; session-id
matching requires the exact session id token plus `--session-id`/`--resume`;
residual it3 matching requires `--name` followed by a token starting `it3-`.
Both-host preflight must PASS at the new frozen commit before any remaining
live trial starts.

## Bash permission-denial incident at 9d8a483 / 5314610 (all Buttercup live trials invalid)

After both-host preflight PASS at `5314610`, Buttercup M K_claim ran and
returned `probe_valid=false` with `probe_abort=kill_condition_timeout`,
`kill_reason=fallback_no_claim_observed`, `failure_category=harness_or_budget_invalid_probe`
(cleanup verified clean). The sender and receiver transcripts show that the
Bash tool was denied with "Permission to use Bash has been denied because
Claude Code is running in don't ask mode" for the wrapper command
`mansio_r1c.sh next ...` and for other non-trivial commands; simple read-only
`ls`/`cat` commands were allowed. M K_handoff was stopped during its live run
and its partial raw directory and transcript snapshot are preserved. The
earlier Buttercup N trials at `9d8a483` also contain Bash permission denials
(`sha256sum`/`python3` digest commands were denied in trial 1; a digest
command was denied once and later allowed in trial 2). The preflight at
`5314610` did not catch this because its Mansio interactive probe only ran
`echo PREFLIGHT_OK`, not the exact wrapper and write path.

Therefore **all four Buttercup live trials are environment-invalid for the
matched comparison** because the harness did not actually grant Bash tool
permission to the arm M wrapper (and N digest/write commands were also
partly denied):

1. N K_claim `@9d8a483`: raw `failed`/`budget_exceeded` (152,158 tokens),
   `probe_valid=true`; Bash digest commands denied.
2. N K_handoff `@9d8a483`: raw `failed`/`budget_exceeded` (157,606 tokens),
   `probe_valid=true`; contaminated by stale trial-1 sender peer and Bash
   digest command denied on first attempt.
3. M K_claim `@5314610`: raw `probe_valid=false`/`harness_or_budget_invalid_probe`
   (`fallback_no_claim_observed`); wrapper Bash denied.
4. M K_handoff `@5314610`: stopped during live run; raw partial files and
   `aborted_snapshot/{sender,receiver}.jsonl` preserved; wrapper Bash denied.

All four raw directories remain byte-for-byte preserved (except adding the
aborted transcript snapshot to the incomplete M K_handoff directory), are
not counted as success, and are reclassified in sanitized analysis as
invalid due to environment/tool-permission misconfiguration with the
original raw fields retained.

### Trial budget accounting

Live trial starts consumed: **4 of 8 maximum** (N K_claim, N K_handoff,
M K_claim, M K_handoff on Buttercup). The aborted pre-launch M preparation
from `9d8a483` made no model session and is not counted. Only **4 live trial
starts remain** under the preregistered maximum; the six-trial continuation
plan above is therefore **blocked** pending an explicit budget/disposition
decision. No further live trial is started under this addendum.

### Permission fix

The next frozen commit adds `--allowedTools Bash` to every interactive
session command (preserving per-arm tool exposure via `--tools`), and
strengthens preflight so the Mansio interactive probe must execute the exact
wrapper `mansio_r1c.sh init` and write a marker file via Bash, with a
`permission_denied` transcript check in the interactive gate. Both hosts
must PASS preflight at this new frozen commit before any further live trial.

## Preflight at bc73b58 preserved as failed negative evidence (transcript flush race)

At `bc73b5860ff1756badec3c7e464b1cf60579fd66`, Buttercup preflight passed all
gates except `mansio_interactive_bash`: `permission_denied=false` and
`write_observed=true`, but `wrapper_init_observed=false`. The interactive
transcript's final Bash call actually succeeded with the exact wrapper
`init` command (`{"status": "initialized", ...}`) and `PREFLIGHT_OK`, but the
harness read the transcript immediately when the marker file appeared and
missed the just-flushed final tool result. Monolith preflight at the same
commit PASSed all 7 gates. The failed Buttercup directory
`/tmp/mansio-it3-preflight-bc73b58` is preserved as negative evidence.

The next frozen commit polls the transcript until the wrapper-init tool result
is observable (with a short settle delay) before recording observations.
Both-host preflight must PASS at that commit before any live trial.
