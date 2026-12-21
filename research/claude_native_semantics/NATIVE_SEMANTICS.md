# Claude Code native coordination semantics (installed v2.1.352)

Independent pre-protocol inspection for the three-arm study (A native Claude
Code coordination, B Mansio mailbox/leases/artifacts, C hybrid).  This directory
contains read-only evidence about what the installed Claude Code binary and
official documentation actually provide.  It makes no claim that Mansio is
superior and does not run the literature review arms.

## Installed artifact and evidence sources

- Host: `pding-x1`; observed 2026-12-21 UTC.
- `claude --version`: `2.1.352 (Claude Code)`.
- Package: `@anthropic-ai/claude-code` 2.1.352 at
  `$HOME/.local/share/fnm/node-versions/v22.22.3/installation/lib/node_modules/@anthropic-ai/claude-code`.
  File hashes and sizes are in `evidence.json` (`package`).
- `evidence.json`: machine-readable capture from `capture_evidence.py`:
  CLI version/help probes, experimental flag acceptance, package file hashes,
  `sdk-tools.d.ts` schema excerpts, and fetched official documentation hashes
  plus exact line citations.
- `trace_summary.json`: parsed observed traces and hashes (`summarize_traces.py`).
- `traces/`: raw/ sanitized probe outputs, transcripts, team config snapshots,
  pane captures. No model API keys are present; unrelated peer-session rows in
  one `ListAgents` result were redacted.

Official docs fetched at capture time (full-page SHA-256 is recorded in
`evidence.json`):

- <https://code.claude.com/docs/en/agent-teams.md>
- <https://code.claude.com/docs/en/tools-reference.md>
- <https://code.claude.com/docs/en/cross-session-messaging.md>
- <https://code.claude.com/docs/en/headless.md>
- <https://code.claude.com/docs/en/sub-agents.md>
- <https://code.claude.com/docs/en/agent-view.md>
- <https://code.claude.com/docs/en/cli-reference.md>

## Capability matrix

| Surface | Native mechanism | Availability / observed behavior | Key limits / caveats |
|---|---|---|---|
| Agent Teams | `Agent` tool with `name`; shared task list; `SendMessage`; team config/mailbox files | Experimental, disabled by default; enable with `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`. Interactive session required for teammate spawning (agent-teams.md L19, L68). Our interactive TUI probe spawned `alpha` and `beta` in-process teammates (team config `members` = team-lead/alpha/beta, `backendType: in-process`); `alpha`/`beta` used `TaskList`/`TaskUpdate`, `Bash`, and `SendMessage` to each other. | Non-interactive `-p` cannot spawn teammates (agent-teams.md L68). Team is one per session; no nested teams; lead fixed; resuming stops in-process teammates; task status can lag (agent-teams.md L545-551). In our probe, after `alpha` completed task #1, lead `TaskList` returned `No tasks found` and the task JSON observed during the run disappeared from `~/.claude/tasks/session-<sid8>/`. |
| Headless `claude -p` | `Agent`, `SendMessage`, `ListAgents`, optional `Task*` tools | `-p` runs non-interactively; `--max-turns` and `--max-budget-usd` apply only to print mode (cli-reference.md L117-118). In our `-p` probe with teams enabled and `--tools` including `Agent,SendMessage,ListAgents,TaskCreate,TaskGet,TaskList,TaskUpdate`, the lead called `Agent` twice and got two ordinary background `general-purpose` subagents (`requestNonInteractive: true`, `requestShape: background`, `agentType: general-purpose`, `modelNotNamed: true`), not teammates; no team config directory was created. | `Agent.name` is not a teammate spawn in `-p`; docs say a named subagent runs as an ordinary subagent even with teams enabled (agent-teams.md L68). Without `--tools` opt-in, our model's `-p` init tool list omitted `TaskCreate/TaskGet/TaskList/TaskUpdate` but included `ListAgents` and `SendMessage`. `Task` tools are model-dependent; opt in via `--tools`, `--allowedTools`, or `CLAUDE_CODE_ENABLE_TODO_TOOLS=1` (tools-reference.md L601-623). |
| Background sessions | `claude --bg`, `claude agents`, `--resume` | `--bg` starts an interactive background session managed by the supervisor; cannot combine with `-p`/`--print` (agent-view.md L499-505). Docs say background sessions provide Task tools on every model (tools-reference.md L612). | Our probe `claude --bg --help` in a script did **not** show help: it started an idle background session (`backgrounded · 82ffc489`), which we stopped and removed. Workspace trust is checked before dispatch. Do not use `--bg --help` as a dry-run. |
| Cross-session messaging | `ListAgents` + `SendMessage` over a per-session local UDS inbox socket (or Remote Control/cloud bridge) | Available in v2.1.224+ on macOS/Linux; on by default for eligible sessions (cross-session-messaging.md L19, L317). Our current session used it to message peer sessions and receive replies. A long-running `-p` session binds an inbox socket and can receive messages unless `--bare` (cross-session-messaging.md L233). | Plain text only; structured team protocol messages stay within a team (L346). Same-machine message cap ~1,000,000 characters; rapid bursts refused; receiver rate-limits/dedupes/queues at most 50 messages; loops throttled; sends can pause after long exchange (L346-351). `-p` needs `crossSessionInbound: "accept"` to take messages unattended (L235-240). No shared team task list across separate sessions. |
| Native Task tools | `TaskCreate`, `TaskGet`, `TaskUpdate`, `TaskList` | Available by default only on listed models; opt-in on other/custom models via `--tools` or `--allowedTools` naming the tool, or `CLAUDE_CODE_ENABLE_TODO_TOOLS=1`; background/cloud sessions provide them on every model (tools-reference.md L601-612). Subagents/in-process teammates have them only when the parent session has them (L618). | Task list is session/team-scoped under `~/.claude/tasks/<team-name>/`; not a cross-session/global store. Task status can lag and we observed completed-task visibility loss in the interactive probe. |
| In-process subagents | `Agent` without teammate spawn | Own context window; result returns to caller; background by default; named subagent can receive `SendMessage` (sub-agents.md L1009, L1172). | Different from Agent Teams: no shared task list, no in-process team mailbox; a named subagent in `-p` remains an ordinary subagent. |
| Generic tmux prompts | User/script sends text to tmux panes | Not a Claude Code coordination API. | Not used as native baseline. In our interactive probe tmux was only a PTY driver for the real interactive TUI; all coordination was through native `Agent(name=...)`, `SendMessage`, and `Task*` tools. |

## Observed trace details

### 1. Headless `-p` with Agent Teams env (probe 1)

Command trace metadata: `traces/headless_agent_teams_probe.meta.json`; raw stream
`traces/headless_agent_teams_probe.jsonl`.

- Env: `CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1`; `claude -p ... --model sonnet
  --output-format stream-json --verbose --max-turns 3 --max-budget-usd 0.25
  --permission-mode dontAsk --safe-mode --strict-mcp-config
  --no-session-persistence`.
- Init tools: `Task, Bash, CronCreate, CronDelete, CronList, EnterWorktree,
  ExitWorktree, ListAgents, Monitor, NotebookEdit, PushNotification, Read,
  ReportFindings, ScheduleWakeup, SendMessage, Skill, TaskStop, ToolSearch,
  Workflow`. `TaskCreate/TaskGet/TaskList/TaskUpdate` were absent without
  opt-in. `Agent` was deferred behind `ToolSearch`; the model hit `max-turns`
  while loading it (`error_max_turns`, 4 turns, reported cost `$0.17945`).

### 2. Headless `-p` with Agent and Task tools exposed (probe 2)

Command trace metadata: `traces/headless_agent_teams_probe2.meta.json`; raw
stream `traces/headless_agent_teams_probe2.jsonl`; subagent files under
`traces/headless_agent_teams_probe2_subagents/`.

- Same env; `--tools
  Agent,SendMessage,ListAgents,TaskCreate,TaskGet,TaskList,TaskUpdate`; session
  ID `2ccc9a6e-3307-4879-862d-3f6bb0f104b6`; reported model
  `muse-spark-open`; return code 0.
- Init tools: `['Task', 'ListAgents', 'SendMessage', 'TaskCreate', 'TaskGet',
  'TaskList', 'TaskUpdate']`.
- Lead called `Agent` twice with `{description, prompt}` and no `name` field.
  Tool results: `Async agent launched successfully` with agent IDs
  `a88728687d48c27d6`, `afde6d58de3ba50e4`.
- Subagent metadata: `agentType: general-purpose`, `isBuiltIn: true`,
  `requestShape: background`, `requestNonInteractive: true`,
  `modelNotNamed: true`; no `~/.claude/teams/session-2ccc9a6e` team directory
  was present. Both subagents replied `OK`; final lead result:
  `alpha: OK\nbeta: OK\nDONE`. Reported stream result events show costs
  `0.140645` and `0.18822` across multi-result stream.
- Limitation of this trace: the Agent calls omitted the `name` field despite
  the prompt, even though `--tools` listed `Agent`. The conclusion that `-p`
  does not spawn teammates therefore rests on the official docs statement
  (agent-teams.md L68) plus the observed ordinary subagent metadata and absent
  team directory; a headless `Agent(name=...)` call was not observed to be
  rejected/accepted in this trace.

### 3. Interactive TUI Agent Teams via PTY driver (probe 2)

The interactive session was launched with an isolated tmux socket only as a
terminal driver:

```text
env CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS=1 claude --teammate-mode in-process \
  --model sonnet --session-id <sid> --name native-team-probe2 \
  --permission-mode bypassPermissions --safe-mode --strict-mcp-config \
  --tools 'Bash,Read,Write,Edit,Agent,SendMessage,ListAgents,TaskCreate,TaskGet,TaskList,TaskUpdate,TaskStop'
```

- Native team config (`traces/interactive_team_probe2/team_live/config.json`):
  `name: session-4c1a3f30`, members `team-lead`, `alpha`, `beta`; alpha/beta
  have `backendType: in-process`, `model: sonnet`, `cwd: $HOME/projects`.
- Lead tool calls: `TaskCreate(trace-alpha)` -> `#1`; `TaskList` -> `#1
  [pending] trace-alpha`; `Agent(name='alpha')` -> `Spawned successfully`;
  `Agent(name='beta')` -> `Spawned successfully`; later `TaskList` -> `No tasks
  found`; `Bash(sleep 5; echo done)` -> `done`; final text `TEAM_DONE`.
- Alpha transcript (`traces/interactive_team_probe2/transcript/subagents/agent-aalpha-*.jsonl`):
  `TaskList` -> `#1 [pending] trace-alpha`; `TaskUpdate(taskId='1', owner='alpha',
  status='completed')` -> `Updated task #1 owner, status`; `Bash(printf
  TRACE_BASH)` -> `TRACE_BASH`; `SendMessage(to='beta', ...)` -> success
  (`msg_id 822bed8f-bb3a-4eb0-b1ff-ec67f015aba0`); final `ALPHA_OK`.
- Beta transcript: `TaskList` -> `#1 [pending] trace-alpha`;
  `SendMessage(to='alpha', ...)` -> success (`msg_id
  be83ff2b-6114-40c0-9a35-12c6daeaebb3`); final `BETA_OK`.
- File locations observed while running: team config/inboxes under
  `~/.claude/teams/session-4c1a3f30/` (config 1264 bytes, preserved in the
  trace directory; inbox JSON files were present and non-empty during the
  run, then became `[]` after delivery); tasks under
  `~/.claude/tasks/session-4c1a3f30/` (`.lock`, `1.json` was observed during
  execution, then the completed-task file disappeared; after completion only
  `.lock` and `.highwatermark` remained). The transient task/inbox sizes were
  observed in terminal output; only the team config and sanitized transcript
  were preserved as file snapshots. On clean `/exit`, team directory was
  removed; tasks directory remained with only `.lock`/`.highwatermark`.
- Permission observation: lead ran `--permission-mode bypassPermissions`; the
  in-process teammate `alpha` executed `Bash printf TRACE_BASH` and got
  `TRACE_BASH` without a permission prompt. Docs say in-process teammates run
  under the lead's live permission mode/allow rules and inherit `--tools` /
  allow / deny (agent-teams.md Permissions section). Split-pane teammates are
  separate processes and do not inherit `--allowedTools` alone; use
  `permissions.allow` in `--settings` there.

### 4. `claude --bg --help` probe

`traces/bg_help_probe.stdout.txt` contains:

```text
backgrounded · 82ffc489 (idle — send a prompt to start)
  claude agents             list sessions
  claude attach 82ffc489    open in this terminal
  claude logs 82ffc489      show recent output
  claude stop 82ffc489      stop this session
```

It did not print help and started a background session. We ran `claude stop
82ffc489` then `claude rm 82ffc489`; cleanup was confirmed. Stderr was empty.

## Model metadata note

Independent probes of both headless `-p` and interactive TUI transcripts show
assistant response messages carrying `message.model = "muse-spark-bf16"` while
the CLI init/result/banner/identity metadata reports `"muse-spark-open"` for
requested alias `--model sonnet`.  A reported-model comparison should define
which field is authoritative and compare all fields; do not infer a backend
model mismatch from the banner/gateway field alone.

## Implications for the three-arm protocol (not the protocol itself)

1. **Arm A must use genuine native mechanisms.** Interactive Agent Teams
   (`Agent(name=...)`, `SendMessage`, shared `Task*` list) is the only observed
   native teammate-spawn path. `-p` with teams enabled launches ordinary
   background subagents, not teammates. A protocol that runs `-p` and labels
   the result "Agent Teams" would be invalid.
2. **PTY/tmux driver is acceptable only as terminal transport.** The driver
   starts the real interactive CLI; coordination must remain native Agent Teams
   tools. Generic prompt injection into tmux panes is not a native API baseline.
3. **Native team automation needs transcript and file snapshots.** Capture the
   main session JSONL, teammate subagent transcripts, team config/inbox
   snapshots, and task files before completion/exit; completed task visibility
   changed in our probe (task file disappeared; lead TaskList said no tasks).
4. **Budget controls differ.** `--max-turns` and `--max-budget-usd` are print
   mode only; an interactive Arm A needs an explicit external watchdog/turn or
   transcript-based budget accounting, or a protocol that fixes a bounded
   prompt/turn count and reports actual transcript usage/cost. This is a real
   limitation to report, not something to paper over.
5. **Shared task list is not durable cross-team state.** Teams are one per
   session, session-scoped, no nested teams, fixed lead, no team config outside
   session; hybrid Arm C must place cross-team/project state in Mansio (or
   another external durable store), not claim native cross-team support.
6. **Cross-session `SendMessage` is plain text and session-scoped.** It can be
   used as a separate native message baseline or hybrid intra/inter-team
   channel only with its caps documented; it does not provide a shared task
   list or lease/fencing/ACK/artifact contracts.
7. **Bash permissions for teammates:** in-process teammates inherit the lead's
   live mode and tool rules. Observed working setup: lead
   `--permission-mode bypassPermissions` plus explicit `--tools`; safer
   alternatives are `--allowedTools Bash` / `permissions.allow` in `--settings`
   for the lead's in-process teammates, with the exact setting recorded per arm.
