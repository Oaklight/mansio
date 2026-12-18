# Agent integration audit — 2026-12-17

Scope: Mansio's `mansio-agent` / `mansio-client` integration for local agent
engines, plus `architecture.html` and the `docs_arch` worktree `index.html`
(section 11 and the runtime matrix). No existing worktree was modified.

## 1. Local engine inventory

Probed on this host with `--version`, `--help`, and isolated temporary
`HOME`/project directories. LocalMCP 0.2.11 is running as an MCP server on the
host; shell probes used the local MCP tool surface (same host).

| Engine | Binary | Version | Native surfaces observed |
| --- | --- | --- | --- |
| Claude Code | `claude` | 2.1.299 | MCP config in `.mcp.json` / `~/.claude.json`; hooks in settings; `-p`, `--session-id`, `--resume`, `--bg`/`attach`, `--input-format stream-json`; `Stop` `asyncRewake` |
| Codex CLI | `codex` | 0.162.1 | MCP `[mcp_servers.*]` TOML; `hooks.json` `SessionStart`/`Stop`; `codex queue --thread`; `codex exec`/`resume`; app-server stdio/unix/ws |
| OpenCode | `opencode` | 1.19.0 | MCP `mcp` map + plugins; `serve` HTTP API + OpenAPI `/doc`; `acp` stdio with `sessionCapabilities`; `run --session`; `session/status` |
| Antigravity CLI | `agy` | 1.6.0 | MCP `mcpServers`; `Stop` hooks under `hooks.json`; `acp` stdio; `--print`/`--input-format stream-json`; `--conversation/--continue`; shared local CLI server |
| Pi | `pi` | 1.2.0 | MCP `mcpServers` in `.pi/mcp.json` or `~/.pi/agent/mcp.json`; `--mode rpc` JSONL; `--session-id`, `--session`, `--resume`; `--extension`; `PI_SESSION_ID` in shell-tool env |
| Cursor Agent | `cursor-agent` | 2026.11.04-86047df | MCP `.cursor/mcp.json` / `~/.cursor/mcp.json` (approval required); `-p`/`--output-format`; `--resume`/`--continue`; `persist` sessions; no hooks; not logged in on this host |
| Gemini CLI | `gemini` | 0.67.0 | MCP `mcpServers` in `.gemini/settings.json` / `~/.gemini/settings.json`; `hooks` in settings (`SessionStart`, `AfterAgent`, `BeforeTool`, ...); `GEMINI_SESSION_ID` in hook env; `--acp`; `--session-id`, `--resume`; no `~/.gemini/oauth_creds.json` on this host |

Not installed: `antigravity` binary (the CLI is `agy`), `cursor` binary (the
CLI is `cursor-agent`).

## 2. Practical integration results

All installs used a temporary workspace and temporary `HOME`; no user config
was changed. `claude mcp list`, `codex mcp list`, and `pi mcp list` were used
for config discovery where possible. Commands below use
`mansio-agent` from the branch; `PYTHONPATH` pointed at this worktree.

| Engine | Test | Result | Status |
| --- | --- | --- | --- |
| Claude Code | `install claude-code` then `claude mcp list` (project, isolated HOME) | Before fix: `No MCP servers configured` — installer wrote `mcpServers` to `.claude/settings.json`, which Claude 2.1.299 does not read. After fix: writes `.mcp.json`; `claude mcp list` shows `mansio: mansio-mcp - ⏸ Pending approval`. User scope writes `~/.claude.json` top-level `mcpServers` and preserves state keys. | fixed; verified |
| Codex CLI | `install codex` then `codex mcp list` with `CODEX_HOME=proj/.codex` | Generated `[mcp_servers.mansio]` is listed; hooks file has `SessionStart` + `Stop` `async`. | passed |
| OpenCode | `opencode acp --pure` initialize; `opencode serve --pure --port 4791` `/global/health`, `/session`, `POST /session/nope/prompt_async` | ACP initialize returns protocolVersion 1, `loadSession: true`, mcpCapabilities http/sse, sessionCapabilities close/fork/list/resume. Serve returns `{"healthy":true,"version":"1.19.0"}`; invalid session `prompt_async` returns HTTP 500. Installer output parses with `opencode mcp list` (with a reachable server; an unreachable one shows `server unavailable`). | passed |
| Antigravity (`agy`) | `agy mcp list`, `agy conversations list` | Both work; `mansio` MCP entry enabled. Isolated-HOME `agy acp` probe failed because the `~/.local/bin/agy` shim resolves `~/.local/bin/agy.real` relative to the overridden `HOME`; existing 2026-12-07 ACP wake probe remains the evidence. | passed (inventory); ACP isolated probe blocked by shim |
| Pi | `mansio-agent install pi` + `pi mcp list`; `pi --mode rpc --no-mcp --no-extensions --no-skills --no-context-files --no-session --session-id audit-rpc-1` with `get_state` | Before fix: CLI rejected `pi`; doctor rejected `pi`. After fix: installer writes `.pi/mcp.json` (`mcpServers.mansio`); `pi mcp list` reports the project file is ignored until the project is trusted; `pi mcp add` shape matches. RPC `get_state` returns `success: true` with `sessionId: "audit-rpc-1"`. `doctor pi` reports verified capability and bridge check. | fixed; verified |
| Cursor Agent | `cursor-agent mcp list` with `.cursor/mcp.json`; `mcp list-tools mansio`; `cursor-agent persist list` | `mcp list` finds `mansio` and reports `not loaded (needs approval)`. `list-tools` fails without env/MCP args; `persist list` returns empty; `cursor-agent status` says `Not logged in` (live turn not tested). | config discovery passed; live turn 未验证 |
| Gemini CLI | `gemini mcp add --scope user mansio mansio-mcp`; `gemini --acp` initialize; `session/new` | User MCP config is `~/.gemini/settings.json` with `mcpServers`; project add requires a trusted workspace (`GEMINI_CLI_TRUST_WORKSPACE=true`). ACP initialize returns protocolVersion 1, loadSession, mcpCapabilities http/sse. `session/new` fails with `Gemini API key is missing or not configured` in isolated HOME. | ACP/config discovery passed; live turn 未验证 |

Observed command notes:

- `claude mcp add --scope project` writes `.mcp.json` with `type: stdio`;
  `--scope user` writes top-level `mcpServers` in `~/.claude.json`.
- `pi mcp add` writes `mcpServers` in `~/.pi/agent/mcp.json` or (with
  `--local`) `.pi/mcp.json`; project config is ignored without trust.
- `gemini mcp add` defaults to project scope; isolated HOME equals cwd causes it
  to ask for `--scope user`.
- OpenCode project config loads `opencode.json`; `opencode mcp list` can wait
  on a background dependency install in a fresh temp directory.

## 3. Persistent-session approach evaluation

| Approach | Engines with evidence | Liveness / delivery guarantee | Assessment |
| --- | --- | --- | --- |
| Direct CLI (`-p` / `run` / `--print` / `--mode rpc`) | all seven have a print/non-interactive mode; Codex `exec resume`; Pi `--mode rpc`; Claude `--input-format stream-json` | Process-scoped; an idle interactive session is not woken; print mode exits and cancels background hooks | Good for one-shot work and explicit session resume; not a wake transport |
| tmux + `--interactive` / TUI | Claude, Codex, agy, OpenCode, Pi, Gemini, Cursor TUIs; `TmuxDriver` sends keys only when pane is idle and draft is empty | Non-consuming, enqueue only; no processed ACK; pane can be busy, prompt patterns are heuristic, stale pane ids possible | Last-resort fallback for runtimes with no native path; keep `runtime` per entry |
| Native queue / server prompt | Codex `codex queue --thread`; OpenCode `POST /session/{id}/prompt_async`; Pi extension `pi.sendMessage(..., triggerTurn:true)` / RPC `prompt` | Enqueue only from the client; verified live echo probes record processed state; host must be running | Preferred where available; keep probe evidence and never call enqueue "processed" |
| ACP / SSE | agy `acp` (driver already uses `initialize` → `session/resume` → `session/prompt`); OpenCode `acp` + HTTP `/event`; Gemini `--acp` | ACP prompt response acknowledges enqueue; `session/update`/SSE or transcript echo proves processing | Strong engine-specific transport; use it where the CLI exposes ACP/HTTP instead of terminal typing |

Recommendation: pick the engine-specific native path first (hook re-arm,
native queue, extension bridge, or ACP/HTTP), verify liveness with a token
echo/`turn/completed` probe, and reserve tmux for runtimes with no native
transport. A single "type into a terminal" strategy hides busy/permission
states and cannot prove processing.

## 4. Fixes implemented on this branch

1. **Claude Code MCP registration path (critical).** `mansio-agent install
   claude-code` now writes MCP servers to `.mcp.json` (project) or
   `~/.claude.json` (user), matching what Claude Code 2.1.299 actually reads,
   while hooks stay in `.claude/settings.json` / `~/.claude/settings.json`.
   `read_env` reads the real MCP file (with a legacy settings fallback) and
   uninstall cleans both the new file and a legacy `settings.json` entry.
2. **Pi runtime wiring.** Added the `pi` installer runtime:
   `.pi/mcp.json` / `~/.pi/agent/mcp.json` (`mcpServers` map), manifest
   `tool_surface=mcp`, CLI/poll/doctor runtime acceptance, `PI_SESSION_ID` env
   resolution, and `wake.CAPABILITIES["pi"]` marked verified from the
   2026-12-07 live probe.
3. **Claude wake-intent liveness.** A running `mansio-agent watch` now consumes
   a wake intent written while it is waiting instead of only at startup. The
   Claude driver's default watcher signal checks the same default XDG lock
   directory as `watch.py` and requires an actually held `flock`, so a stale
   `.lock` file is not treated as a live watcher.
4. **tmux map runtime labels** accept `pi`, `gemini`, and `cursor` entries.

## 5. Remaining gaps (not fixed here)

- **Gemini CLI installer/wake**: settings schema supports `SessionStart` and
  `AfterAgent` (hook env includes `GEMINI_SESSION_ID`), and ACP works, but no
  installer runtime or `GEMINI_SESSION_ID` env resolution exists yet. Treat as
  next candidate after a live hook/ACP probe with credentials.
- **Cursor Agent installer/wake**: MCP config path and `persist`/print/resume
  flags exist; no hook mechanism or idle wake is known, and this host is not
  logged in. Needs explicit `cursor-agent mcp enable`/approval handling and a
  nextTurn-only manifest first.
- **Pi extension installation**: the packaged `pi-wake.js` extension is not
  copied/configured by `mansio-agent install pi`; the driver still requires the
  operator to load it with `--extension` (or a user extension directory) and
  export `MANSIO_PI_WAKE_SOCKET`. The RPC fallback was unit-tested, not live
  probed.
- **agy shim / HOME**: the user-local `agy` shim hardcodes
  `$HOME/.local/bin/agy.real`, so isolated-HOME probing needs the real HOME.
- **mcp.check** does not currently verify that the installed MCP entry is
  reachable or approved by the host; `claude mcp list` / `pi mcp list` are the
  authoritative checks today.

## 6. Reproducible smoke tests

```bash
# Claude Code config discovery (isolated HOME/project)
T=$(mktemp -d); mkdir -p "$T/proj" "$T/home"
(cd "$T/proj" && HOME="$T/home" mansio-agent install claude-code \
  --url http://127.0.0.1:9 --id claude-smoke-1)
(cd "$T/proj" && HOME="$T/home" claude mcp list)
# expect: mansio: mansio-mcp - ⏸ Pending approval

# Codex config discovery
T=$(mktemp -d); mkdir -p "$T/proj" "$T/home"
(cd "$T/proj" && HOME="$T/home" mansio-agent install codex \
  --url http://127.0.0.1:9 --id codex-smoke-1)
(cd "$T/proj" && HOME="$T/home" CODEX_HOME="$T/proj/.codex" codex mcp list)
# expect: mansio entry listed

# Pi installer + RPC handshake
T=$(mktemp -d); mkdir -p "$T/proj" "$T/home"
(cd "$T/proj" && HOME="$T/home" mansio-agent install pi \
  --url http://127.0.0.1:9 --id pi-smoke-1)
(cd "$T/proj" && HOME="$T/home" PI_OFFLINE=1 pi mcp list --json)
(cd "$T/proj" && HOME="$T/home" pi --mode rpc --no-mcp --no-extensions \
  --no-skills --no-context-files --no-session --session-id smoke-rpc-1 \
  <<< '{"id":"1","type":"get_state"}')

# OpenCode HTTP/ACP handshake
opencode serve --pure --port 4790 --hostname 127.0.0.1 &
curl -s http://127.0.0.1:4790/global/health
curl -s http://127.0.0.1:4790/session
# ACP: send initialize JSON-RPC on stdin to `opencode acp --pure`

# Gemini ACP initialize
# python: spawn `gemini --acp`, send initialize; expect protocolVersion 1

# Cursor config discovery
mkdir -p .cursor && printf '%s\n' \
  '{"mcpServers":{"mansio":{"command":"mansio-mcp","args":[]}}}' > .cursor/mcp.json
cursor-agent mcp list      # expect: mansio: not loaded (needs approval)
cursor-agent persist list  # expect: No Cursor-managed persistent sessions
```

## 7. Test and check results

Run from `/home/pding/projects/mansio-wt-agent-audit` on 2026-12-17:

| Command | Result | Status |
| --- | --- | --- |
| `PYTHONPATH=packages/{mansio-core,mansio,mansio-client}/src python -m pytest packages/mansio-client/tests/ -q` | `1132 passed, 1 skipped` (skip is `test_agent_toml.py` on Python 3.10) | 已验证 |
| Same for `packages/mansio-core/tests/ packages/mansio/tests/` | `3446 passed, 86 skipped` (NATS/IRC-dependent skips in unchanged backend/adapter tests) | 已验证 |
| `python scripts/check_import_boundaries.py` | `Import boundaries OK` | 已验证 |
| `ruff check packages/` and `ruff format --check` on changed files | clean | 已验证 |
| `PYTHONPATH=... ty check --exit-zero-on-warning` | `Found 340 diagnostics`, exit 0; remaining diagnostics are pre-existing warnings | 已验证 |

The conda `mansio` environment's editable installs point at the main worktree;
`PYTHONPATH` above makes tests import this worktree's sources.
