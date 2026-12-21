# Predeclared protocol: Claude-native vs Mansio vs hybrid coordination

**Status:** predeclared before any live three-arm run. Commit this file (and
`workload.py`/`arms.py` configuration) before executing arms A/B/C. Send the
protocol commit to the independent auditor session for audit before launch.

**Date:** 2026-12-21 (UTC)  
**Installed Claude Code:** `2.1.352 (Claude Code)` (checked via `claude --version`).
**Host:** single host `pding-x1`; no Lambda10 load, no multi-host claim.
**Non-goal:** do **not** assume Mansio superiority. The study explicitly tests
whether native Claude Code message/task coordination is sufficient, better in
some dimension, or exposes risks/gaps.

## 1. Native semantics inspected before protocol

Sources inspected (no invented features):

- Official Claude Code docs `https://code.claude.com/docs/en/agent-teams`
  (accessed 2026-12-21) and `.../cross-session-messaging`.
- Installed package `@anthropic-ai/claude-code` 2.1.352:
  `sdk-tools.d.ts` defines `AgentInput` (`name` makes a spawned agent
  addressable via `SendMessage`), `TaskCreateInput`, `TaskGetInput`,
  `TaskUpdateInput` (`status` pending/in_progress/completed/deleted,
  `addBlocks`/`addBlockedBy`, `owner`), `TaskListInput`, and outputs with
  dependency/owner fields.
- Local changelog (`~/.claude/cache/changelog.md`) records Agent Teams,
  teammate inboxes, `teammateMode`, task-list persistence, and bugs/fixes.
- Small observed terminal probes (separate from live literature arms; recorded
  as native semantics evidence): interactive `claude` in tmux with
  `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`, `--teammate-mode in-process`,
  `--tools 'Bash,Agent,TaskCreate,TaskGet,TaskList,TaskUpdate,SendMessage'`
  spawned named teammates `alpha`/`beta`; `TaskCreate`/`TaskList`/`TaskUpdate`
  and `SendMessage` worked; team state appeared at
  `~/.claude/teams/session-<first8>/config.json` and inbox JSON files, task
  state at `~/.claude/tasks/session-<first8>/`, and per-agent transcripts at
  `~/.claude/projects/<cwd-slug>/<session-id>.jsonl` plus
  `<session-id>/subagents/agent-*.jsonl`. In contrast, `claude -p` with the
  same env flag did not spawn teammates (official docs: non-interactive `-p`
  does not spawn teammates; named subagents run as ordinary subagents), and a
  `claude --bg` probe also launched ordinary subagents rather than team
  teammates; `SendMessage` to a non-existent teammate name returned
  `No agent named 'beta' is reachable`. Therefore Arm A/C use a real
  interactive TUI session hosted in tmux **only as PTY/display harness** to
  invoke native CLI Agent Teams/Task/SendMessage APIs; this is explicitly
  distinguished from generic tmux paste prompts without native APIs.
- Documented native limitations to verify/measure: Agent Teams experimental
  and disabled by default (`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`);
  interactive session required; one team per session, lead fixed, no nested
  teams; teammates in-process share lead process lifetime; exiting/resuming
  leaves in-process teammates stopped; task status can lag; no per-teammate
  permission mode at spawn; no interactive `--max-budget-usd` enforcement;
  messages are local JSON mailbox files, no lease/fence/CAS/ACK contract;
  `SendMessage` delivery is not permission approval; teammate transcripts and
  team/task files are local under `~/.claude/` and team config may be removed
  on normal exit.

## 2. Matched experiment arms

All arms receive the same predeclared objective and the same fixed workload
tasks (7 literature/repository deep dives + synthesis) with project tags P1
`infrastructure-coordination` and P2 `agent-coordination` (overlap via
cross-project topics and synthesis). The workload task definitions and prompts
are committed in `workload.py` before runs; decomposition is fixed across arms
(human/scripted workload specification, disclosed) so differences measure
coordination, not decomposition variance.

**Matched controls:** same objective/task prompts, same requested model
`--model sonnet` (record actual gateway-reported/transcript model per arm),
same `--safe-mode --strict-mcp-config` (no CLAUDE.md/skills/MCP servers),
same research tool `Bash` (curl/git allowed; no web/search tools), same
isolated empty working directory template, same access date 2026-12-21, same
3 research worker slots/concurrency cap, same prompt-level output/schema
requirements, same declared caps: wall <= 900 s per main arm, <= 12 model
calls, <= 600,000 total tokens, <= `$6.00` gateway-reported cost; if a cap is
hit, record budget exceeded and stop cleanly (do not fabricate completion).
Native interactive lacks CLI budget enforcement; caps are enforced/counting by
harness and transcript analysis, recorded as a native limitation.

- **Arm A — Claude-native message/team coordination.**
  Interactive Claude Code TUI in tmux with native Agent Teams enabled
  (`CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`, `--teammate-mode in-process`),
  `--tools 'Bash,Agent,TaskCreate,TaskGet,TaskList,TaskUpdate,SendMessage'`,
  `--permission-mode dontAsk` with Bash allow settings. Lead (`team-lead`)
  receives the single initial prompt, creates the fixed tasks in the native
  shared task list with dependencies/owners, spawns exactly 3 named teammates
  (`alpha`, `beta`, `gamma`) via the Agent tool `name` field, assigns/delegates
  work with native `SendMessage`/Task tools, receives idle/final notifications,
  and produces the final synthesis/report. Native CLI APIs are the
  coordination substrate; no Mansio mailbox/leases/artifacts used.
- **Arm B — Mansio mailbox/leases/artifacts.**
  Three separate OS worker processes using real Mansio v1 SQLite WAL
  `Mailbox`, typed `Envelope`, `claim_specific` leases, `renew`, fenced
  `ack_with_messages`, dependency gating, and `LocalCas` artifacts (reusing
  the merged `research/background` worker/runner infrastructure adapted to the
  fixed task workload). Each worker call is `claude -p` with `--tools Bash
  --safe-mode --strict-mcp-config --model sonnet`, same prompts/schema and
  same per-call caps (`--max-turns 18 --max-budget-usd 1.2`). No native Agent
  Teams/SendMessage; coordination only through Mansio.
- **Arm C — Hybrid: Claude native intra-team messages + Mansio durable
  cross-team/project state.**
  One interactive native team (same tmux/native flags as A, lead + 3 named
  teammates) uses native `SendMessage`/Task tools for intra-team discussion,
  assignment and coordination; durable cross-project task ownership/leases/
  ACK/evidence artifacts for P1/P2 are stored in the real Mansio
  `Mailbox`+`LocalCas` via a small Bash-callable hybrid CLI
  (`hybrid_cli.py`). Teammates claim ready Mansio tasks (leases/fencing),
  publish evidence artifacts and ACK through the CLI; native messages handle
  intra-team discussion/reassignment; synthesis is dependency-gated in Mansio
  and writes the final report. Same model/tools/context/budget/caps as A/B
  (research Bash; native coordination tools in team session).

## 3. Workload and output schema

Same open-ended GitHub literature/repository review objective as the background
pilot: durable workflow systems (Temporal/Cadence), message brokers (NATS
JetStream/RabbitMQ), distributed actors (Ray/Akka), multi-agent frameworks
(AutoGen/LangGraph), minimalist swarms (CrewAI/OpenAI Swarm + GitHub search),
agent protocols (MCP/A2A), plus cross-cutting durability primitives and a
cross-project synthesis. Fixed tasks `T1`..`T8` with project tags and
`T8` depending on `T1`..`T7` are defined in `workload.py`:

- P1 `infrastructure-coordination`: T1 durable workflows, T2 message brokers,
  T3 distributed actors, T4 durability primitives.
- P2 `agent-coordination`: T5 multi-agent frameworks, T6 minimalist swarms,
  T7 agent protocols.
- Cross-project: T8 synthesis (depends T1..T7).

Each literature task asks workers to fetch/verify primary GitHub/docs sources,
pin commit/tag and code paths, compare execution model, durable state,
claim/lease/ack, membership, delegation, dependency graph, crash recovery,
multi-host topology, agent communication, and gaps; return structured JSON
(`summary`, `findings`, `repositories`, `notes_markdown`, `messages`) and send
evidence to the lead/coordinator. Worker evidence must be preserved verbatim
in raw transcripts/artifacts; harness extraction of final messages into files
is labeled post-processing, not worker writing.

## 4. Measurements and predeclared outcomes

For each arm, record:

1. **Success:** all 8 fixed tasks completed/delegated (7 evidence + synthesis
   report with citations, comparison matrix, design lessons, gaps), artifact
   and evidence presence, independent URL/commit audit (HTTP 200 and pinned
   commit/path checks), report completeness. Report task completion, missing
   tasks, validation failures, and whether a bounded usable report was
   produced.
2. **Intervention:** count of harness/human messages/nudges after initial
   launch, permission denials/prompts, manual task/ownership corrections,
   timeout/abort interventions, lead doing task work itself vs delegation.
3. **Recoverability across process/session restart:** separate bounded
   recovery probe per arm with one short repository-verification task:
   arm A kill/restart interactive session with `--resume` and count
   intervention; arm B kill worker after claim with short lease, wait expiry,
   start fresh worker; arm C kill native session mid-claimed Mansio task,
   restart session and let Mansio reclaim; measure completion, task state
   survival, duplicate/model calls, evidence loss, manual/native recovery
   steps, and time-to-recovery. Record observed native limitation behavior
   (e.g., in-process teammates stopped on resume) rather than assuming it.
4. **Multi-project overlap:** whether all P1/P2 tasks complete, which workers
   touch both projects, number of project switches, concurrent P1/P2 activity,
   project labels in task/evidence/report provenance.
5. **Task reassignment:** record any owner changes/reassignments in main run and
   in the recovery probe (native TaskUpdate owner vs Mansio lease expiry/reclaim
   vs hybrid message+CLI reassign); whether reassignment required human
   intervention and whether duplicate/conflicting work occurred
   (fences/attempts/duplicate artifact digests).
6. **Causality/evidence provenance:** raw transcripts, task IDs, agent IDs,
   message IDs, timestamps/sequence, parent/dependency links, evidence JSON
   files/artifact hashes, final report citations; reconstructability by an
   independent auditor from raw files only.
7. **Latency/tokens/cost:** wall time, per-task/arm latency, model calls and
   turns, input/output/cache tokens, gateway-reported cost (or transcript
   `totalCostUSD` with `hasUnknownModelCost` flag; native cost limitation
   recorded), token/cost per completed task.

**Predeclared comparison stance:** n=1 main run per arm (plus one bounded
recovery probe per arm), bounded workload; report descriptive exact numbers and
observed failure modes, not statistical significance. Predeclare possible
native advantages (no external dependency, integrated task list/idle
notifications/direct messages, simpler launch) and possible Mansio advantages
(durable leases/fences/ACK, dependency-gated claims, CAS artifacts, process
restart recovery, explicit provenance, cross-project state) and possible
hybrid tradeoffs (native UX + durable state, double-coordination overhead).
No arm is presumed superior; negative or mixed results are reported.

## 5. Raw data, audit, and safety

- Raw transcripts: native JSONL lead/teammate transcripts, team config/inbox/
  task files, tmux pane capture; Mansio `events.jsonl`, `raw_calls/`,
  `artifacts/`, run summary; hybrid logs. Store under
  `research/claude_native_compare/results/<arm>/` with `SHA256SUMS`.
- Independent audit: auditor session (`research/claude-native-team-arms`)
  audits protocol before live runs and raw transcripts/results after; no
  secrets/API keys recorded; `scripts/scan_secrets.py --deny-env
  ROSETTA_API_KEY` and `scripts/verify_research_artifacts.py`.
- Safety: no Lambda10 load, no unapproved network load, no modification of
  other agents' worktrees/#626, temp roots isolated; tmux/Claude sessions and
  child processes cleaned after each arm; transcript copy before cleanup.
