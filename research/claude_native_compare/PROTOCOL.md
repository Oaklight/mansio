# Predeclared protocol v2: Claude-native vs Mansio vs hybrid coordination

**Status:** predeclared before any live three-arm literature run; v2 addresses
independent protocol audit findings on v1 (`261867a`). Freeze this file plus
the harness/config/preflight/redaction/watchdog/recovery scripts in one commit
and obtain focused re-audit PASS before launching live arms. Earlier observed
native semantics probes and independent auditor probes are capability
inspection, not live three-arm literature runs.

**Date:** 2026-12-21 (UTC)
**Installed Claude Code:** `2.1.352 (Claude Code)` (`claude --version`).
**Host:** single host `pding-x1`; no Lambda10 load/multi-host claim.
**Non-goal:** no assumption of Mansio superiority; report native advantages and
limitations as observed.

## 0. Changes from v1 audit

1. **Matched roles/contexts:** every arm has **4 model contexts**: 3 research
   workers doing T1..T7 and 1 coordinator/synthesis context doing T8. Arm A/C
   lead = native team lead (coordinator + T8 synthesis; must not do T1..T7
   research). Arm B = 3 headless workers (T1..T7) + 1 headless lead context for
   T8 synthesis (claim/artifact/ACK through Mansio; no T1..T7 claims).
2. **Model equality:** authoritative model identity is the per-response
   `message.model` in every assistant transcript/result across all contexts;
   banner/init/gateway identity fields (`muse-spark-open` vs transcript
   `muse-spark-bf16`) are recorded separately. A preflight equality gate runs
   exact flags in all modes and aborts/invalidates if `message.model` differs
   from the baseline or is unreported. No model equality claim is made from
   banner/identity fields alone.
3. **Budget/call definitions:** define `model_context` (one agent context),
   `cli_invocation` (one `claude -p` process/session start), and `api_turn`
   (one assistant API response; print JSON `num_turns`, interactive transcript
   assistant message with usage). Record all three. `--max-turns`/
   `--max-budget-usd` are print-only; interactive A/C cannot enforce them via
   CLI. Identical hard total caps apply to every arm: wall <= 900 s, <= 80 API
   turns, <= 750,000 tokens (sum input+output+cache_creation+cache_read),
   <= `$8.00` gateway-reported cost, <= 12 CLI invocations (A/C interactive
   session launch = 1; B counts headless `claude -p` task invocations).
   Concurrency definition: every arm has 4 model contexts; the 3 research
   worker contexts may run concurrently (cap 3 concurrent research workers),
   while the lead/coordinator context performs setup/delegation/synthesis
   turns (A/C interactive lead can be active from launch; B lead model call
   runs after T1..T7 ack; lead API turns are recorded separately and never
   counted as research-worker concurrency). A harness watchdog polls live transcript
   usage/events and wall time for all arms; on cap breach it kills the arm
   process group, marks `budget_exceeded`, preserves partial raw data, and
   stops that arm. Overruns are reported, never hidden. Print calls use
   `--max-turns 18 --max-budget-usd 1.2` as per-invocation settings in B; A/C
   receive the same prompt-level budget and watchdog; per-invocation vs
   interactive enforcement asymmetry is recorded as a finding.
   **Cap-calibration disclosure:** the preflight tiny probe consumed 8 API
   turns / 73,875 tokens for one short task, so the 80-turn / 750k-token caps
   for T1..T8 across four contexts are tight; a live arm may hit
   `budget_exceeded`, which is reported honestly as a result and never
   suppressed. **Cost-cap enforcement asymmetry:** native A/C transcript
   `cost-state.totalCostUSD` is appended at CLI shutdown (after the live
   snapshot), so A/C gateway cost may be null/unknown during and after the
   run; the $8.00 cost cap is enforceable mid-run for B via print JSON
   `total_cost_usd`, while for A/C it is a prompt-level target checked only if
   cost-state is captured. Cost comparison is reported only when usable
   reported costs exist; otherwise compare tokens only.
4. **Permission/trust preflight:** exact A/C flags are preflighted before live
   runs with a tiny native-team probe: interactive tmux, env
   `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`, `--teammate-mode in-process`,
   `--safe-mode --strict-mcp-config`, `--tools
   'Bash,Agent,TaskCreate,TaskGet,TaskList,TaskUpdate,SendMessage'`,
   `--permission-mode dontAsk`, `--settings '{"permissions":{"allow":["Bash"]},
   "env":{"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS":"1"}}'`, temp cwd. Gate: lead
   and a spawned teammate must each run a Bash curl/fetch without permission
   prompt/denial (or exact observed prompt handling recorded); workspace trust
   dialog/auto-trust behavior recorded. If preflight fails, live run does not
   start until fixed/re-audited.
5. **Frozen artifacts:** protocol, fixed workload/prompts, README, tests,
   `run_arms.py`/`native_session.py`/`hybrid_cli.py`/`run_recovery.py`/
   `preflight.py`/`redact.py`/`watchdog.py`/analysis config committed before
   live runs; initial prompts are deterministic template output (hash
   recorded) and not altered after protocol PASS. Preflight records source
   HEAD/clean-tree and passes only on the exact committed clean HEAD.
6. **Arm C relabeled accurately:** C = **native intra-team messages/shared
   tasks + Mansio durable cross-project state** using **one** native team and
   two project queues/tags (P1/P2). Cross-team coordination (multiple native
   teams) is **not** tested/claimed and is future work. Mansio is authoritative
   for durable task ownership/leases/fences/ACKs/artifacts/dependencies; native
   Task tools/messages are intra-team coordination only. Conflicts resolve in
   favor of Mansio state; double-coordination overhead is measured.
7. **Exact probes and metrics:** recovery/reassignment/multi-project procedures
   and duplicate definitions are specified in §5.
8. **Publication/context asymmetry disclosed:** fixed workload decomposition is
   scripted within workload.py for all arms (reduces open-ended decomposition
   to fixed scope; research content remains open-ended). Arm B and C
   Mansio-board publication is scripted harness setup; Arm A lead must create
   native tasks itself via TaskCreate (native requirement), so its setup model
   turns/tokens are counted and reported separately as setup/coordination
   overhead; B/C also report native setup overhead. Same context = same
   objective, fixed task definitions, access date, isolation flags, and Bash
   research tool; architectural context differences are reported.
9. **Success/citation rubric:** exact pass/partial/fail thresholds and
   URL/commit/path audit protocol in §6; auditor handoff in §7.
10. **Transcript sanitization:** raw native transcripts stay in a mode-0700
    local directory for independent audit; committed sanitized transcripts use
    deterministic redaction with original/sanitized SHA-256 and scan checks
    (§7).

## 1. Verified native semantics before protocol

Official docs `https://code.claude.com/docs/en/agent-teams` and
`.../cross-session-messaging` (accessed 2026-12-21); installed
`@anthropic-ai/claude-code` 2.1.352 `sdk-tools.d.ts` (AgentInput `name`,
TaskCreate/Get/Update/List, dependency/owner/status fields); local changelog;
and small observed probes:

- `claude -p` with `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1` does **not** spawn
  teammates (docs: non-interactive); `--bg` probe also launched ordinary
  subagents and `SendMessage` to a name returned `No agent named 'beta' is
  reachable`. Named subagents in interactive/native-team mode work only when
  the Agent tool receives `name`.
- Interactive tmux TUI with env flag + `--teammate-mode in-process` + Tool set
  above spawned named teammates `alpha`/`beta`; `TaskCreate`, `TaskList`,
  `TaskUpdate`, `SendMessage` worked; state files observed at
  `~/.claude/teams/session-<first8>/{config.json,inboxes/*.json}` and
  `~/.claude/tasks/session-<first8>/<id>.json`; transcripts at
  `~/.claude/projects/<cwd-slug>/<session-id>.jsonl` and
  `<session-id>/subagents/agent-*.jsonl`. tmux is **only** a PTY/display host
  for the official interactive CLI; coordination uses native CLI tools, not
  generic tmux prompt injection.
- Documented limitations: experimental flag off by default; interactive only;
  one team per session; fixed lead; no nested teams; in-process teammates stop
  on exit/resume; task status lag/anomalies; no per-teammate permission mode
  at spawn; no interactive `--max-budget-usd`; mailbox JSON files no
  lease/fence/CAS/ACK contract; cross-session message listing may expose other
  local sessions (must redact).
- Observed task-visibility anomaly from independent probe: `1.json` existed
  (163 B) then disappeared after alpha completed, and lead TaskList reported
  "No tasks found"; clean `/exit` removed team config while tasks dir kept
  `.lock`/`.highwatermark`. Live A/C record task-file/config/inbox states
  before/after and transcript TaskList outputs; no invented persistence claim.

## 2. Matched arms (same objective, task, model, tools, context, caps)

Shared controls: same fixed workload/prompts (`workload.py`, T1..T8 + R1
recovery probe), same requested `--model sonnet`, same
`--safe-mode --strict-mcp-config` (no CLAUDE.md/skills/MCP), same research
tool `Bash` (curl/git allowed; no web search), same isolated empty cwd
template, access date 2026-12-21, 3 research workers + 1 lead context, same
caps/watchdog (§0.3), same output schema (`workload.OUTPUT_SCHEMA`) and
evidence requirements.

- **Arm A — Claude-native Agent Teams.**
  One interactive TUI session in tmux with native tools
  `Bash,Agent,TaskCreate,TaskGet,TaskList,TaskUpdate,SendMessage`, env flag,
  `--teammate-mode in-process`, permissions/settings as preflight. Lead =
  coordinator + T8 synthesis (must not perform T1..T7 research). Lead spawns
  exactly 3 named teammates (`alpha`, `beta`, `gamma`), creates T1..T8 native
  tasks/dependencies, delegates via Task tools/messages, receives results and
  synthesizes T8. No Mansio used. Setup/coordination model turns counted.
- **Arm B — Mansio v1 mailbox/leases/artifacts.**
  Three separate OS worker processes (`worker-1..3`) using real Mansio SQLite
  WAL `Mailbox`/`Envelope`/`claim_specific`/`renew`/fenced
  `ack_with_messages`/dependency gating/`LocalCas` for T1..T7, each calling
  `claude -p` per task with `--tools Bash --safe-mode --strict-mcp-config
  --model sonnet --max-turns 18 --max-budget-usd 1.2`; each call persists a
  per-call session transcript (`--session-id`) to capture authoritative
  per-response `message.model` (recorded in call raw/events). After T1..T7 ack, the
  fourth model context (`lead`) claims T8 via Mansio (fence/ACK), resolves
  dependency artifacts via LocalCas, calls `claude -p` with the same synthesis
  prompt/schema, publishes the report artifact, and ACKs T8. No native
  Agent/Team/SendMessage.
- **Arm C — Hybrid (one native team + Mansio cross-project durable state).**
  One interactive native team (same flags/tools/preflight as A; lead +
  `alpha`,`beta`,`gamma`) uses native Task tools/SendMessage for intra-team
  communication/assignment/reassignment. Durable P1/P2 task ownership, leases,
  fences, dependencies, ACKs, and evidence artifacts live in real Mansio via
  the Bash-callable `hybrid_cli.py` (`init/status/next/publish/release`).
  Teammates claim ready tasks with CLI leases, research with Bash curl/git,
  write evidence JSON files, and publish/ACK through CLI; synthesis T8 is
  claimed/ACKed through Mansio by the lead using `next --agent lead --task
  T8_synthesis` and `publish --agent lead --task T8_synthesis --content-file
  <synthesis.json>` with the required JSON `report_markdown` schema (lead must
  not claim T1..T7). Native Task list is advisory/intra-team; Mansio is
  authoritative. Cross-team (multiple native teams) not tested.

## 3. Workload/projects and context

`workload.py` defines fixed T1..T8 with project tags: P1
`infrastructure-coordination` = T1 durable workflows (Temporal/Cadence), T2
message brokers (NATS JetStream/RabbitMQ), T3 distributed actors (Ray/Akka),
T4 durability primitives; P2 `agent-coordination` = T5 multi-agent frameworks
(AutoGen/LangGraph), T6 minimalist swarms (CrewAI/OpenAI Swarm + bounded GitHub
search), T7 agent protocols (MCP/A2A); BOTH = T8 synthesis depending on
T1..T7. Fixed decomposition is scripted to match scope across arms (disclosed;
reduces decomposition variance). Evidence schema requires `task_id`, `kind`,
`project`, `summary`, `findings` (>=1 verified GitHub/docs URL with title/date/
claim/relevance/accessed), `repositories` (>=1 for repo tasks with repo/url/
commit/ref/source_paths/comparison fields/gaps), `notes_markdown`, `messages`;
synthesis requires `report_markdown`. Harness extraction of final messages/
reports from transcripts into files is labeled post-processing; raw transcripts
remain authoritative.

## 4. Measures (exact definitions)

- **Success:** §6 rubric.
- **Intervention:** count of harness/human messages after the initial launch
  prompt (nudges, resume prompt = 1, manual status/ownership edits), permission
  prompts/denials, timeout kills, manual content help. Scripted process/lease
  restarts in recovery are labeled harness interventions separately from content
  interventions.
- **Recoverability/restart/reassignment:** §5 exact probes.
- **Multi-project overlap:** all P1/P2 task labels enforced by workload schema
  and audit; overlap rate = number of research workers/teammates (of 3) that
  completed at least one P1 and one P2 task; project switches per worker;
  maximum concurrent active P1 and P2 task intervals derived from transcript/
  event timestamps (to-the-second resolution); project-tag mismatches (0
  expected); no claim of project isolation beyond label/ownership checks.
- **Causality/evidence provenance:** task IDs, agent/teammate IDs, message
  IDs/sender/recipient, dependency links, artifact digests/files, report
  citations; auditor reconstructs chain from sanitized raw files alone.
- **Native transcript accounting:** one API response is logged as multiple
  assistant events sharing `message.id` and usage (thinking/text/tool_use
  fragments). API turns and tokens are counted once per unique `message.id`;
  tool/message/task fragments are scanned from every event. Duplicate fragment
  count is recorded separately.
- **Latency/tokens/cost:** wall from first launch/publish to final T8 ACK/
  report; per-task first claim to ACK (Mansio events) or transcript timestamps
  (native); API turns/CLI invocations/model contexts; token sums by key and
  total; gateway-reported cost (print JSON `total_cost_usd`; native transcript
  `cost-state.totalCostUSD` with `hasUnknownModelCost`, plus token totals);
  if native cost unknown/unavailable, report null/unknown and compare tokens
  only; cost comparison only when both arms have usable reported cost.

## 5. Recovery/restart/reassignment probe (exact procedure, R1)

Bounded R1 (`workload.RECOVERY_TASK`: verify `openai/swarm` repo/commit via
curl/git; return one finding/repository). Separate probe per arm; fresh run
directory; same model/tools/context/caps (caps for recovery: wall 300 s, 20
API turns, 150k tokens, $2.00; one worker + lead context).

- **Arm A:** launch interactive tmux session with exact flags; send prompt to
  create native R1 task, spawn one named teammate `alpha`, assign/claim and
  fetch. Monitor `~/.claude/tasks/session-<short>/` and transcript/pane; wait
  until R1 is visible `in_progress`/assigned or claim is observed (poll 1 s;
  fallback 60 s if not detectable, record). Then **SIGKILL** the Claude lead
  process group (PID from `claude agents --json` matching sessionId/cwd; kill
  tmux session too); record timestamp/signal/raw partial snapshot. Wait 2 s.
  Restart a fresh tmux with `claude --resume <session-id>` + same
  cwd/env/tools/settings permissions; send ONE resume prompt (counts as 1
  intervention) telling lead to inspect TaskList, respawn/reassign if teammate
  stopped, complete R1 and write evidence/report. Wait idle <=300 s. Record:
  task file persistence/visibility before/after, teammate status after resume,
  completion, duplicate API turns/model calls, evidence/artifact presence,
  wall kill-to-completion, manual interventions=1 (resume prompt) + any
  observed.
- **Arm B:** initialize Mansio with R1; publish objective context acked; lease
  = 10,000 ms. Spawn one `research.background.swarm worker` process group with
  exact `claude -p` flags; poll `events.jsonl` every 50 ms until a `claim`
  event for R1; immediately **SIGKILL** worker process group (including
  `claude` child), record timestamp/signal; wait `lease_ms+2 s` (12 s); spawn
  fresh `worker-2` process same args; wait up to 240 s for `acked`. Reassignment
  is automatic lease recovery; scripted restart is harness action, content
  interventions=0. Record attempt/fence/reclaim events, duplicate ACK/artifact
  count, killed in-flight call unknown tokens (`unknown_cost` recorded), wall
  kill-to-ACK, evidence artifact. Duplicate definition: >1 ACK for R1, >1
  artifact for R1, or >1 successful model call result for R1.
- **Arm C:** initialize Mansio with R1; launch native team exact flags; prompt
  lead to create native R1 task, spawn `alpha`, claim R1 through hybrid CLI
  (`next --agent alpha`, lease 10,000 ms), then fetch. Poll
  `hybrid_events.jsonl` for claim R1; immediately **SIGKILL** entire tmux/claude
  lead process group; snapshot partial raw; wait `lease_ms+2 s` (12 s); restart
  fresh tmux with `claude --resume <session-id>` same flags; send ONE resume
  prompt (content intervention=1) telling lead to inspect native TaskList and
  Mansio `status`, reclaim/reassign via CLI and finish R1. Record Mansio
  attempts/fences/reclaim/ACK/artifact, native task visibility/teammate state,
  duplicates, kill-to-ACK wall, evidence.
- All arms: task reassignment = observed ownership/lease/fence/attempt change
  or native TaskUpdate owner change after kill; record whether automatic or
  required resume prompt. No clean `/exit` before recovery kill; clean shutdown
  after probe snapshot.

## 6. Success and citation-audit rubric

- **Task completion:** fixed task T_i complete iff authoritative record exists
  (A: native task evidence/report + transcript tool/task/message chain; B/C:
  Mansio task status acked with valid artifact) and its evidence JSON passes
  schema validation (required fields, >=1 finding with fetched GitHub/docs URL,
  >=1 repository entry for repo tasks). Track per-task pass/fail/missing.
- **Report completeness (T8):** report file/artifact exists and contains:
  (a) comparison matrix covering at least 8 reviewed repos/systems, (b) citation
  table/list with URL + commit/tag/date + claim, (c) design lessons for Mansio,
  (d) concise Related Work notes, (e) gaps/evidence limits. Each element is
  pass/fail by auditor rubric; full success requires all five.
- **Citation audit:** extract every explicit finding URL and every pinned
  repo/commit/source_path from T1..T7 evidence and T8 report. Check all URLs
  via `curl -L --max-time 20 -o /dev/null -w %{http_code}` (HTTP 200 expected;
  redirects followed); check all GitHub commit pins via `git ls-remote` tag/
  head refs and/or GitHub API (follow redirects; if unauthenticated API rate
  limited, fall back to `git ls-remote`/raw URLs and record unresolved instead
  of failing solely for rate limit); check cited source_paths by raw URL GET
  at pinned commit where URL derivable. Count fake/404/unresolved citations and
  commit/path mismatches. Auditor independently samples at least 25% (or all
  if <=20) claims and all unique URLs; no fabricated citation allowed for full
  success. Worker path/tag corrections must be documented, not silently
  rewritten.
- **Success classification:** **full** = T1..T7 evidence pass + T8 report exists
  with all five elements + 0 fabricated/unresolved-as-fabricated citations and
  citation audit pass; **partial** = at least T1..T7 complete/valid or report
  missing 1-2 rubric elements, or minor unresolved citations; **failed** =
  fewer than 7 evidence tasks valid, or no report, or fabricated citations in
  the delivered report. Report exact counts; classification audited by the
  independent auditor.
- **Independent audit handoff:** auditor receives run directories, this
  protocol, `results/<arm>/run_summary.json`, sanitized transcripts, raw local
  transcript path + hashes, citation audit output; auditor writes
  `research/claude_native_compare/AUDIT.md` (or separate isolated branch/PR)
  with command results, disagreements, and final success/classification.

## 7. Raw data, sanitization, safety

- Raw native transcripts (lead + subagents), team config/inboxes/tasks, tmux
  captures; Mansio events/raw_calls/artifacts; hybrid events/artifacts; watchdog
  log; summaries. Copy raw native files locally to a mode-0700 directory outside
  git (`/tmp/mansio-claude-native-raw/<arm>/<session>/`) before cleanup; record
  original SHA-256 of each raw file.
- **Deterministic redaction (`redact.py`)** before committing transcripts:
  (a) redact `ListAgents`/cross-session tool results and lines naming unrelated
  local sessions/sockets (`/run/user/*/cc-socks`, `uds:`, other session
  names/IDs/CWDs not in this experiment); (b) redact environment-variable
  secret values (never present in prompts; scan anyway); (c) replace home
  directory path with `$HOME`; (d) redact unrelated user identifiers/emails.
  Preserve tool-call names/counts, task/message/agent events, and experiment
  evidence fields; record original and sanitized SHA-256 plus redaction counts
  in `results/<arm>/redaction_manifest.json`; run `scripts/scan_secrets.py
  --deny-env ROSETTA_API_KEY`. Auditor checks sanitization preserves
  reconstructability.
- **Watchdog (`watchdog.py`)**: polls wall/tokens/cost/turns from arm events/
  transcripts every 5 s; on cap breach kills process group/tmux, logs
  `budget_exceeded` event/log, marks summary; used for all arms and probes.
- **Safety/cleanup:** isolated temp roots; no Lambda10 load; no modification of
  other agents' worktrees or PR #626; tmux/Claude/worker process groups killed
  and temporary dirs cleaned after capture; no secrets/API keys recorded.
