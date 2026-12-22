# Preregistered protocol v4 — small matched recovery comparison with native cross-session messaging

Status: **PREREGISTERED — LIVE FOLLOW-UP COMPLETE (8/8 live starts used).**
Four early Buttercup starts were environment-invalid (Bash permission
harness defect; preserved in `RUN_DISPOSITION_ADDENDUM.md` and
`results_iteration3/ITERATION3_REPORT.md`). Per `RUN_FOLLOWUP_ADDENDUM.md`,
the remaining four starts were run on Buttercup only at frozen `7ea9689` with
seed `20261221`: N K_claim/N K_handoff full; M K_claim failed budget_exceeded;
M K_handoff invalid probe (turn cap exceeded before kill). No Monolith live
reproduction, no seed-variance claim, no Mansio superiority claim. See
`results_iteration3_followup/FOLLOWUP_REPORT.md`. This is a small follow-up to
close R1 methodological gaps; it does not replace or modify merged
iteration-1/iteration-2 results and does not authorize another expensive full
A/B/C rerun.

## Motivation and remaining R1 methodological defects

Merged iteration-1/iteration-2 R1 probes had uneven and partly invalid
methodology:

1. Native claim observation used substring heuristics (`R1_recovery_probe` +
   `in_progress`) and a 60 s fallback kill; C_recovery fired the kill without
   observing a claim (`claimed_before_kill=false`).
2. Native A/C resumed the same session id, while B killed worker-1 at claim
   before its model call and used a new worker-2 process/session (session and
   kill-phase asymmetry).
3. No arm exercised **native cross-session messaging** (`ListAgents` /
   `SendMessage` between independent Claude sessions); earlier arms only used
   in-process teammates or one-session resume.
4. A_recovery was confounded by a network/API retry timeout on the live GitHub
   fetch task; R1 depended on network availability.
5. Cost/tokens for the SIGKILL-interrupted phase remained unknown, and probe
   validity/probe limitations were not first-class outcome fields.

## Research question

Under the same small local deterministic handoff task, one model/requested
alias, matched two-session topology, budgets, kill signal and restart policy,
does a native cross-session message/claim survive a sender SIGKILL and allow
recovery, compared with a Mansio durable mailbox/lease/fence/ACK handoff?
No superiority claim is presumed; capability failures and negative results are
retained.

## Arms (small, 2 arms)

- **N — native_cross_session:** two independent Claude Code sessions
  (`sender`, `receiver`) on the same host/work tree, coordinating only through
  native cross-session messaging: `ListAgents` to discover the peer and
  `SendMessage` to send the handoff; native session-local Task tools may be
  used for the sender's own task state. No Mansio mailbox/CLI.
- **M — mansio_mailbox:** two independent Claude Code sessions (`sender`,
  `receiver`) coordinating only through Mansio v1 SQLite WAL Mailbox +
  LocalCas via the CLI wrapper: durable task claim/lease/fence/renew/ACK,
  dependency/status, durable handoff message/artifact. No native cross-session
  SendMessage/ListAgents.

Structural tool difference is disclosed, not hidden: N exposes native
`ListAgents`/`SendMessage`/Task tools; M exposes Bash + Mansio CLI. Both have
Bash. The comparison measures recovery correctness/durability and records tool
capability differences; it is not a raw latency or general performance claim.

## Fixed local task (no external network)

Harness creates in each run dir an `input.json` with fixed fields
(`task_id=R1C_handoff_probe`, `nonce`, `payload`) and a hidden oracle expected
digest. Task (identical text for both arms/roles):

1. Sender discovers its peer (N: `ListAgents`; M: `status`/agent id), creates or
   claims the single handoff task in its channel (N: native claim/task state;
   M: `next --agent sender --task R1C_handoff_probe`), computes
   `sha256(payload + nonce)` locally with Bash, and sends a handoff message
   containing the digest, nonce, task id, and sender identity to `receiver`
   (N: native `SendMessage` to receiver; M: durable mailbox message or
   artifact/result publication through the CLI).
2. Receiver must receive the handoff, verify the digest from `input.json`, write
   `<run_dir>/recovered.json` with keys `task_id`, `digest`, `nonce`,
   `received_via`, `sender`, `recovered` (`true`), and complete/ACK the task in
   its channel (N: native message/claim state; M: mailbox ACK via publish).
3. After SIGKILL of the sender process group, the harness restarts the sender
   with the **same session id using `--resume`** after a predeclared wait
   (N: 2 s; M: lease expiry 10 s + 2 s) and asks it to recover: inspect channel
   state/messages, re-send or confirm durable handoff if missing, and let the
   receiver finish. Receiver is not killed.
4. Success oracle (deterministic, no LLM judge): `recovered.json` exists with
   matching digest/nonce/task_id/sender and `recovered=true`; handoff message
   evidence exists in the arm's channel **at or after** crash/recovery; task is
   ACKed/complete in the channel; no stale-fence/duplicate final write.

## Kill points (2 predeclared phases)

- **K_claim:** SIGKILL sender after structured claim observation in its channel
  and before a handoff message is delivered to receiver. Harness observes
  structured claim only: N requires native transcript TaskCreate/TaskUpdate
  tool_use with the exact canonical task id `R1C_handoff_probe` and an active
  claim status/owner (ListAgents/SendMessage are for handoff messaging, not
  claim observation); M requires mailbox/hybrid claim event with exact task id
  and owner. Broad words such as `r1` or `recovery` do not match. If no claim
  is observed within 60 s, **no fallback kill**;
  the trial is marked `probe_valid=false`/`environment_or_capability_failure`
  and preserved. At most one predeclared replacement run per cell is allowed
  only for `no_claim_observed`; both raw runs are kept and counted.
- **K_handoff:** SIGKILL sender after claim and after the handoff message is
  observable in the channel (N: receiver-side receipt or SendMessage tool_use
  recorded; M: durable mailbox message/envelope row observed) but before
  `recovered.json` is finalized. Same no-claim/invalid handling.

## Matched constraints

- Requested model `sonnet`; authoritative transcript `message.model` equality
  across interactive/print/persistent preflight, `--safe-mode
  --strict-mcp-config`, no CLAUDE.md/skills/MCP, same host/work tree and same
  task text.
- Two model contexts per trial (sender + receiver) sharing total caps: wall
  <= 300 s after restart/kill observation window, <= 20 API turns, <= 150,000
  tokens, <= $2.00 gateway-reported cost, <= 4 CLI invocations; no extra
  teammates/agents. SIGKILL-interrupted cost/tokens recorded `unknown`, not
  zero; resumed-phase reported cost is partial.
- Same restart policy: `--resume` with same session id; same SIGKILL process
  group signal; both sessions start from a clean run dir with harness-provided
  input only; no network fetch in task.
- Order/replicates: 2 arms x 2 kill phases x 2 seeds (4 fixed seeds) = 8
  bounded trials maximum; run sequentially to avoid gateway interference.
  Predeclare any aborted trial and raw preservation.

## Outcomes and classification

Primary: oracle-correct recovery (full/partial/failed); handoff message
survives/retrieved/duplicated/lost; claim/lease/ACK recovery; probe_valid and
failure category (harness/schema vs capability vs model/protocol vs
environment). Secondary: stale fence/duplicate write count, wall, API turns,
tokens, reported/unknown cost, raw transcript/artifact provenance with mode-0700
archive and sanitized manifests.

Trial classification:
- **full**: oracle passes, probe_valid=true, handoff evidence present after
  crash/recovery, task ACKed/complete, no duplicate/stale corruption.
- **partial**: oracle passes or task completes but with missing recovery
  evidence/duplicate/stale note or unsupported residual capability limitation.
- **failed**: oracle fails, no completion/ACK, or invalid probe (reported
  separately from capability failure; invalid probe is not counted as success).

## Procedure / gates

1. Freeze this protocol, config, harness/tests in an isolated branch.
2. Independent exact-head review PASS required before any live run.
3. Preflight model equality/permissions/clean tree; small bounded runs only
   after PASS; preserve raw (0700) and sanitized committed results separately
   from old `results/` and `results_iteration2/`.
4. No full A/B/C rerun; no merge of live follow-up results until audited.
5. Original results and raw archives remain immutable; no secrets/home paths.
