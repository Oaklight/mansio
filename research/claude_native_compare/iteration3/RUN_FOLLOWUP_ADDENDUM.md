# Follow-up run addendum — remaining 4 live trials on Buttercup only

Status: frozen before the follow-up live trials (2026-12-22), after the
cleanup/permission incidents and before any remaining live trial. This does not
alter protocol v4 or earlier raw results.

## Decision and allocation

- Strict live trial cap preserved: **8 total live trial starts maximum**.
  Four starts were already used by the environment-invalid Buttercup trials
  at `9d8a483` / `5314610`; those raw runs remain preserved and are not
  counted as success.
- The **remaining 4 live starts are all allocated to `oaklight.buttercup`**:
  N K_claim, N K_handoff, M K_claim, M K_handoff, seed `20261221`, one
  replicate per cell.
- Frozen code commit remains `7ea96896295dcdf951242cedc96fd2c8562de5c6`
  (unchanged; the same commit that passed both-host preflight with all 7
  gates true including `cleanup_ok`, `model_equal`, and exact wrapper Bash
  execution).
- **No live trial is run on `oaklight.monolith`** in this follow-up. No
  Monolith reproduction or cross-host claim is made; the pre-existing
  Monolith preflight PASS is only a preflight result.
- Raw invalid trials stay at `/tmp/mansio-it3-raw/buttercup` (preserved,
  not overwritten). Follow-up valid trials use a separate raw root
  `/tmp/mansio-it3-raw/buttercup-followup`.

## Pre-run confirmation

Before the first follow-up trial: verify no residual claude/`it3-` processes
or tmux sessions on Buttercup; verify synced code hash matches the frozen
`7ea9689` harness; verify the temp auth settings file is mode 0600 and absent
values are never logged; verify raw root mode 0700. Auth temp settings are
removed and verified absent after the trials.

## Seed/host deviation (explicit)

Protocol v4 originally described 2 arms x 2 kill phases x 2 seeds (8 trials).
`RUN_ADDENDUM.md` replaced the second within-host seed with host replication
(4 cells x 2 hosts x seed `20261221`). Because four live starts were consumed
by environment-invalid trials, this follow-up uses **one host (Buttercup), one
seed (`20261221`), one replicate per cell**. Therefore:

- no within-host seed-variance claim;
- no cross-host/Monolith reproduction claim;
- results are a single-host, single-seed, 4-cell matched recovery comparison
  at frozen `7ea9689`, with total live starts = 8/8.
