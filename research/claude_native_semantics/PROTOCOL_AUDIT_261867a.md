# Independent protocol audit — commit 261867a (pre-live)

**Audit target:** `research/claude-native-three-arm` branch/worktree
`/home/pding/projects/mansio-v1-claude-native-three-arm`, commit
`261867a666fbe7fe5455a11a7bd504982229a1a6`, files
`research/claude_native_compare/PROTOCOL.md` and `workload.py`.
**Audit status:** **not yet PASS — fixes/clarifications required before live
runs.** No live three-arm literature runs had started at audit time; the audit
uses independent native-semantics evidence in this repository
(`research/claude_native_semantics/`).

## Strengths

- Protocol is committed before live runs and clearly separates A/B/C.
- Workload is fixed and committed, uses the open-ended literature objective,
  project tags P1/P2, and dependency-gated T8 synthesis.
- Native-vs-tmux distinction is correctly stated: tmux is only a PTY/display
  driver for genuine interactive Agent Teams APIs.
- Native limitations, raw-evidence plan, secret scanning, and no-Mansio-
  superiority stance are explicit.

## Blocking issues (resolve before launch)

1. **Matched concurrency/context is not actually matched.** Arm A/C have a
   lead plus 3 teammates (4 model contexts; the A lead also creates tasks and
   produces final synthesis/report), while Arm B has 3 worker processes and
   no model lead; T8 is claimed by a worker. This violates the user's "same
   ... context, budget, concurrency" requirement and can bias cost/success.
   Decide and predeclare one exact design: e.g. 4 model contexts in every arm
   (A/C lead+3 teammates; B 4 Mansio workers or 3 workers + a matched model
   coordinator), or make the lead purely a bounded coordinator and match it in
   B; state who executes T8 and whether lead work is treatment/overhead.
2. **Actual model equality must be defined and checked, not assumed.**
   Protocol records requested `--model sonnet` and says record reported model;
   user requires same model. In our independent probes, both interactive and
   `-p` response messages report `message.model = muse-spark-bf16`, while
   init/result/banner/identity metadata report `muse-spark-open`. Thus the
   peer-observed interactive-vs-print difference may be a field mismatch, not
   a backend model mismatch. Predeclare comparison fields
   (`message.model` in every assistant response plus init/gateway), require
   actual equality (or a tiny preflight probe proving it), and define the
   invalidating action if they differ. Do not claim same model from the
   requested alias alone.
3. **"Model calls" and budget enforcement are ambiguous.** Clarify whether
   `<=12 model calls` means CLI invocations (`claude -p` runs/turns) or API
   assistant turns; count both. `--max-budget-usd`/`--max-turns` are print-mode
   only and Arm B sets per-call caps while Arm A/C are interactive; predeclare
   identical total caps, live watchdog/stop mechanism (including Arm B's 3
   concurrent processes), transcript usage extraction, unknown-model-cost
   handling, and overrun behavior (abort/mark invalid, not post-hoc only).
   Check the 12-call cap is feasible for 8 fixed tasks + setup + teammates.
4. **Exact Arm A/C permission configuration is untested.** Protocol specifies
   `--permission-mode dontAsk` with Bash allow settings. Docs warn about
   permission-mode behavior for teammates; our observed working trace used
   `--permission-mode bypassPermissions` plus explicit `--tools` (alpha's Bash
   succeeded without a prompt). Run a tiny preflight using the exact Arm A/C
   settings proving teammate Bash is auto-approved, or change to an observed
   working configuration (`bypassPermissions`, `--allowedTools Bash`, or
   `permissions.allow` in `--settings`); record the exact setting. Also confirm
   workspace trust for the interactive temp cwd (interactive TUI shows a trust
   dialog in an untrusted directory; our probe used trusted
   `/home/pding/projects`).
5. **Pre-run harness/config files are not committed yet.** Protocol mentions
   `arms.py` configuration, exact initial prompts, `hybrid_cli.py`, recovery
   scripts, transcript redaction, and budget watchdog, but only `PROTOCOL.md`
   and `workload.py` exist at 261867a. Commit the complete frozen harness,
   exact initial prompts, hybrid CLI, recovery probe commands, and redaction
   rules before live runs (or record a second protocol/config freeze commit
   and request audit of that diff).
6. **Arm C "cross-team" claim is broader than the design.** The design has
   one native team (lead+3) plus Mansio state for P1/P2 tags. It tests native
   intra-team + Mansio cross-project durable state, not cross-team state
   (native teams are one-per-session; no nested teams). Either label the arm
   accurately (cross-project, one team) or predeclare a second native
   team/session and its matched concurrency/context cost. Also define the
   single source of truth between native Task list and Mansio tasks and how
   double-coordination overhead/duplicate work is counted.
7. **Reassignment, restart, and overlap need exact predeclared probes, not
   only observation.** Add explicit steps/timing/measurement definitions:
   - task reassignment: trigger, old/new owner, native `TaskUpdate` owner vs
     Mansio lease expiry/reclaim vs hybrid message+CLI reassign, stale/late
     owner behavior, duplicate-work criterion;
   - restart: exact kill method for A/C (SIGKILL vs graceful `/exit`; clean
     exit removes team config, crash may leave it; `--resume` semantics),
     exact Arm B lease/wait/fresh-worker sequence, same R1 task/prompt,
     checkpoints, timeout, duplicate model calls/artifacts, recovery time;
   - multi-project overlap: exact concurrent P1/P2 workload/window/metrics,
     how project tags are enforced in each arm, and whether project isolation
     or only labeling is tested.
8. **Task publication/context asymmetry is undisclosed.** Arm A lead creates
   native tasks via model calls; Arm B harness likely publishes the fixed
   tasks scriptically; native sessions also get team system prompts/roster/
   task-list context while B workers get harness prompts. Predeclare the
   exact initial prompt/text and task-publication procedure for every arm,
   define what "same context" means (same cwd template/safe-mode/prompt/
   schema/common Bash tools; arm-specific coordination tools are treatment),
   and report setup/context-token overhead separately. Fixed task
   decomposition reduces open-endedness; state this as a bounded design
   choice/limitation (or allow bounded follow-up tasks consistently).
9. **Success rubric and citation audit are underspecified.** Predeclare exact
   success criteria: tasks completed/validated, artifact presence, number/
   sample of URLs/commits/code paths checked, HTTP/commit verification rules,
   how rate limits/unfetchable sources count, synthesis matrix/lessons/gaps
   rubric, validation failures, and when a report is "bounded usable" vs
   incomplete. Identify independent auditor access/handoff and audit output
   path.
10. **Raw transcript privacy/sanitization must be predeclared.** Native
    `ListAgents` output in our interactive probe listed unrelated user
    sessions (project/session names). Before storing raw transcripts, redact
    unrelated peer-session rows and any personal paths/secrets while keeping
    team/worker evidence intact; record redaction rules and sanitized hashes,
    and scan with `scripts/scan_secrets.py --deny-env ROSETTA_API_KEY`.

## Native-semantics notes to incorporate

- Independent probe confirms: interactive Agent Teams via PTY spawned
  in-process `alpha`/`beta`; `TaskCreate`/`TaskList`/`TaskUpdate`,
  `SendMessage` alpha<->beta, and Bash all worked; team config/inbox/task
  files were under `~/.claude/teams|tasks/session-<sid8>/`; team config was
  removed on clean `/exit`; tasks dir retained only `.lock/.highwatermark`.
- **Observed task-visibility anomaly:** during the probe, `task 1.json`
  (163 bytes) existed; after alpha marked #1 completed, the lead's `TaskList`
  returned `No tasks found` and the task JSON disappeared. Docs mention
  status lag; add this observed behavior to A/C task-state/recovery metrics
  and ensure task snapshots/transcripts are captured before completion.
- Independent `-p` probe with teams env and `Agent`/Task tools confirmed
  ordinary background `general-purpose` subagents
  (`requestNonInteractive: true`, `requestShape: background`, no team dir),
  not teammates. Headless init tools included `ListAgents`/`SendMessage` even
  though teammate spawning is unavailable; `TaskCreate/Get/List/Update`
  required `--tools` opt-in for our model.
- `claude --bg --help` in a script started an idle background session rather
  than printing help (session 82ffc489; stopped/removed). Do not use it as a
  dry-run.
- Cross-session messaging is plain text with size/burst/queue caps and no
  shared team task list; docs and probe agree. Native structured team messages
  are team-only.

## Verdict

Protocol direction is sound, but **do not launch live arms until blocking
items 1–10 are resolved** (especially matched concurrency/context, actual
model equality check, budget/call definitions and enforcement, exact
permission/trust preflight, committed harness/config, Arm C scope, and exact
reassignment/restart/overlap probes). After the fixed protocol/config commit,
send the new commit for a focused re-audit before execution.
