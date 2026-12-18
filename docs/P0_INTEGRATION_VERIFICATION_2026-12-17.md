# P0 multi-agent integration verification — 2026-12-17

Scope: live idle-wake verification for installed Claude Code, Codex CLI and
OpenCode; LocalMCP compatibility; tmux + interactive persistent session
evaluation; scoped fixes on branch `agent/p0-integration-verify`.

Method: one throwaway no-auth Mansio server (`127.0.0.1:18842`, SQLite at
`/tmp/p0-verify/mansio/mansio.db`), one shared stream
`project:p0-verify/coordination`, a peer identity `p0-peer`, and isolated
per-runtime homes/configs. Every wake test sent a fresh message containing a
unique token from `p0-peer` and counted success only when the same live
session process performed a new model turn that produced or handled that
token.

## Verdict matrix

| Runtime | Version | Session | Wake transport | Liveness | Real round trip | Outcome |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Code | 2.1.299 (interactive `claude`) | tmux `claude` (pid 3087252, isolated `tmux -L p0verify`) | managed Stop `asyncRewake` → `mansio-agent watch` | same process alive throughout | token `CLW-1797546461` in new turn, then idle prompt | **passed** — sustained session wake |
| Claude Code (driver) | 2.1.299 | same session | `mansio-agent wake --runtime claude` → intent file consumed by the running Stop watcher | same process alive | new turn (`Stop hook feedback`) after intent arm | **passed after fix** — see Defect 2 |
| Codex CLI | 0.162.1 (interactive TUI) | tmux `codex` (pid 3095764, isolated `CODEX_HOME`) | async Stop hook → `mansio-agent codex-stop-hook` → `codex queue --thread <id>` | same TUI process alive before and after wake | token `CDX-1797546706` read from channel and answered in a new turn | **passed** — sustained session wake logic; wake turn is a queued turn in the live thread |
| Codex CLI (driver) | 0.162.1 | same TUI thread | `mansio-agent wake --runtime codex` → `codex queue --thread ...` | same TUI process | TUI displayed the injected prompt and replied | **passed** — enqueue ack only; host echo is the ACK |
| OpenCode | 1.19.0 (`opencode serve --port 4098`) | headless serve session `ses_d79d71af6ffeK3Ndnvj8995N6S` (pid 3114186) | managed plugin on `session.idle` → `mansio-agent watch` → `client.session.prompt` | serve process alive; session answer carried the token | token `OCW-1797547184` in session messages | **passed** — sustained serve session wake; TUI idle wake not exercised |
| tmux bridge | same Claude session on default-socket isolated server (`TMUX_TMPDIR`, pid 3167385) | interactive tmux pane | `mansio-agent tmux-bridge` types the fixed line after idle check | pane process alive | Claude opened the message and sent `BRIDGE-TOKEN-999` to the channel | **passed after fix** — see Defect 4 |
| LocalMCP dispatch → Claude | 0.2.11 / 2.1.299 | `claude -p "<prompt>" --output-format stream-json` | one-shot print process | child spawns per dispatch and exits; task status stayed `working` after result text was produced | reply `LOCALMCP-PROBE-1` returned | **dispatch-started-and-exited**, not a sustained session wake |
| LocalMCP dispatch → Codex | 0.2.11 / 0.162.1 | app-server task `01a2863e-...` | `codex_app_server` turn | app-server pool alive; task completed | reply `LOCALMCP-CODEX-1` | **passed** for dispatch; not an idle-session wake bound to a Mansio channel |

## Failure evidence and defects found

1. **Duplicate wake-probe evidence rows.** `mansio-agent wake-probe` appended
   the same evidence record twice (once inside `run_probe`, once in the CLI
   handler). Fixed: `wake_probe.evidence_path()` is the single path resolver and
   the CLI no longer appends a second row. Regression test:
   `test_wake_probe_cli.py::test_dry_probe_writes_exactly_one_evidence_row`.
2. **Claude driver fell back to `nextTurn` on a stock host, and intent was not
   consumed while a watcher was already waiting.**
   - Without `XDG_STATE_HOME`, `ClaudeDriver` had no state directory, so
     `mansio-agent wake --runtime claude` routed to `next_turn_only` even with
     a live installed Stop hook. Fixed with the same fallback chain as the
     watcher: `MANSIO_WAKE_STATE_DIR`, `XDG_STATE_HOME/mansio/wake`, then
     `HOME/.local/state/mansio/wake`.
   - The watcher copied lock files were never probed for a live hold; any
     `.lock` file (including stale ones from other sessions) counted as a
     watcher signal. Fixed: every lock directory, including an explicitly
     configured `MANSIO_WATCH_LOCK_DIR`, requires a successful non-blocking
     `flock` hold; only `BlockingIOError` counts as held and other `OSError`
     results are treated as not live. An injected `watcher_signal` remains the
     test/operator escape hatch.
   - The running watcher consumed an intent only at startup, so an intent
     armed while an idle session's watcher was already waiting was left on disk
     and the session stayed asleep. Fixed: `wait_for_messages` polls the intent
     per cycle and raises `WakeIntentArmed`, which `run()` renders as the
     normal exit-2 wake. Regression tests in `test_wake_claude.py` and
     `test_wake_intent_consumption.py`.
3. **`opencode --no-mcp` did not install the wake plugin and wrote an ignored
   `hooks` block.** With `--no-mcp`, opencode install wrote a Claude-style
   `hooks` object into `opencode.json` and skipped the managed plugin file.
   Fixed: the no-MCP path for `opencode-json` writes the plugin file and
   plugin tuple without registering the MCP server, and never writes a
   `hooks` key. Regression test:
   `test_agent_install.py::test_install_opencode_no_mcp_keeps_wake_plugin_without_mcp_registration`.
4. **tmux bridge idle detection failed on a real Claude TUI pane.** The
   full-screen TUI draws horizontal rules above and below the input box, so
   the "line directly above the status bar" heuristic saw a rule instead of
   `❯` and reported `prompt not found` even at an empty prompt. Fixed:
   decorative rule lines are filtered out before the tail is classified.
   Verified live against a real Claude pane and covered by
   `test_agent_tmux_bridge.py::test_busy_pattern_tolerates_a_horizontal_rule_between_prompt_and_status`.
5. **OpenCode first-arm backlog.** The plugin defaults `armAtHead` to false,
   so a watcher armed after a session goes idle first replays the existing
   channel backlog. The probe session consumed an earlier peer message that
   had arrived before it went idle. Not changed here; the installer default is
   a product decision and existing model tests pin the tuple options.

## LocalMCP compatibility notes

- LocalMCP 0.2.11 runs as an HTTP MCP server on `127.0.0.1:8787` and exposes
  `agent_list`, `agent_dispatch`, `agent_result`, `agent_notify`.
- Engine inventory observed: `antigravity`, `codex`, `claude`, `opencode`,
  `pi`, `cursor`, `cline`, `qwen-code`, `github-copilot-cli`, `goose`,
  `hermes` available; `gemini` installed but CLI not ready.
- Its Claude dispatch path is `claude -p` (spawns a one-shot process per
  task and exits); its Codex dispatch path uses a persistent app-server pool.
  Neither path binds a Mansio channel to an idle interactive session: LocalMCP
  is a separate control plane with its own task store and notifications.
- Mansio and LocalMCP are complementary: LocalMCP dispatches work to engines;
  Mansio delivers bus messages and wakes sessions. No code change is needed
  for compatibility because Mansio does not embed LocalMCP and MCP servers
  are independent stdio/HTTP processes. Using LocalMCP `agent_notify` as a
  transport would require a bridge from LocalMCP notifications to a Mansio
  stream; that is an option, not required for the current transports.

## Recommendation: tmux + interactive persistent sessions vs native wake

- Prefer the native per-runtime wake path when the runtime has one and the
  session is interactive: Claude Code `Stop` + `asyncRewake`; Codex async
  `Stop` + `codex queue`; OpenCode `session.idle` plugin; agy `Stop` handler.
  They are event-driven, carry the message through the bus cursor, and need no
  terminal scraping.
- tmux + interactive persistent sessions are the robust fallback when: the
  runtime has no native wake; the native hook cannot load (untrusted hooks,
  plugin disabled); or the agent is a generic shell/TUI. The bridge is simple
  and non-consuming, but relies on prompt-pattern idle detection, has a poll
  interval, and can lose a wake if the prompt pattern does not match the live
  TUI. Use `mansio-agent doctor tmux` while idle to validate the pattern.
- Prefer a persistent interactive session (tmux or the runtime's own server)
  over one-shot `-p` dispatch when the requirement is sustained wake of the
  same conversation; one-shot dispatch starts a fresh process and exits.
