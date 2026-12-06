# Runtime Integration: opencode and agy

**Status:** Implemented; wake paths verified, ACP proxy remains design-only.
**Date:** 2026-12-06
**Owner:** tester4 / test-writer-mansio
**Reviewer:** tester1
**Scope:** Integration plan for `opencode` and `agy` (Antigravity CLI) against
the agent entry contract in `docs/AGENT_ENTRY.md`. The installer and client
wake paths are implemented; ACP remains design-only.
**Wake revision:** Live wake probes on 2026-12-05 and 2026-12-06 verified both
native paths. See
[`OPENCODE_AGY_WAKE_RESULT.md`](OPENCODE_AGY_WAKE_RESULT.md) for evidence and
the implemented phase-1 design.

---

## 0. Summary

Both runtimes can satisfy A1–A7 with the existing `mansio-mcp` server. No
server-side change is required. The runtimes differ in two places that matter:

- **Lifecycle hooks.** `agy` has Claude-like `hooks.json` events, including
  `SessionStart` and `Stop`, and hands every hook a `conversationId`. opencode
  has plugins instead of lifecycle hooks; plugins receive a `sessionID` but
  there is no session-start event. A plugin *can* inject a turn on
  `session.idle` through the SDK's `session.prompt`; this was verified on a
  live idle session (see the wake result note).
- **Idle wake-up.** opencode can be woken from `session.idle` by a plugin that
  runs `mansio-agent watch` and then calls `session.prompt`. `agy` can keep a
  turn alive from a `Stop` hook (`decision: "continue"`), which gives
  turn-boundary wake-up; a true idle wake needs an ACP client. An ACP proxy is
  an option for per-session MCP environment, not a requirement for wake-up.

Recommendation: **MCP stdio + `Stop` hooks** for `agy`, and **MCP stdio + an
idle `session.idle` plugin** for `opencode`. An ACP proxy remains a later
option for per-session MCP environment, but opencode rejects client-supplied
stdio MCP through ACP today.

The opencode examples now use the A1-safe form: `mcp.mansio` with a
`command` array and an `environment` map. The installer writes that entry and
the managed `session.idle` plugin; the token is never placed in `args`.

All observations below were collected read-only on this workstation. Live
injection and installer probes were run separately; see the wake result note.
Claims that were not exercised on a real session are still marked unverified.

---

## 1. Method and evidence

The initial probes were configuration and CLI reads only; one opencode MCP
entry written by a probe was reverted and the file re-validated as JSON. The
2026-12-06 wake probes ran real sessions and exercised the installer in
throwaway directories.

| Probe | Observed |
| --- | --- |
| `opencode --version` | `1.19.0` |
| `opencode --help` | `acp`, `mcp`, `serve`, `plugin`, `session`, `export`, `uninstall` subcommands |
| `opencode mcp add --help` | `--env KEY=VALUE` exists for local servers, `--url`/`--header` for remote |
| `opencode mcp add … --env … -- mansio-mcp` | wrote `"environment": { … }` under `mcp.<name>` |
| `opencode acp` + ACP `initialize` | `protocolVersion: 1`, `loadSession`, `mcpCapabilities: {http, sse}`, `promptCapabilities: {embeddedContext, image}`, session `close/fork/list/resume` |
| `agy --version` | `1.5.25` (first probe in the same session reported `1.5.15`; the CLI auto-updated) |
| `agy --help` | `acp`, `mcp`, `plugin`, `install`, `update`, agents, models; no uninstall subcommand |
| `agy mcp add --help` | `--env KEY=value`, `--type stdio|http`, `--header` |
| `agy acp --stdio` + ACP `initialize` | `protocolVersion: 1`, `loadSession`, session `resume/close/load/list/fork/additionalDirectories`, `_meta.antigravity.systemPrompt.append` |
| `agy` bundled docs | `hooks.md`, `mcp_servers.md`, `plugins.md`, `rules.md` under `~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/` |

Paths and versions cited are those of this workstation. Nothing under
`~/.secrets`, `~/.config/agy/profile.env`, `~/.config/opencode/auth.json`, or
the provider block of the opencode config was printed.

---

## 2. A1–A7 in one paragraph

A1 fixes identity (env-only `MANSIO_URL`, `MANSIO_USER_ID`, `MANSIO_TOKEN`, a
separate 1–64 character session id). A2 fixes the MCP tool surface and the 14
stable tools. A3 fixes addressing (DMs, directed DMs, one channel per project).
A4 fixes delivery (cursor per user+session, at-most-once channels,
at-least-once queue). A5 fixes wake-up (poll at turn boundaries, bounded
`mansio_wait`, no runtime interruption). A6 fixes configuration (no token on a
command line, no committed token). A7 fixes conformance (two identities
exchange in both directions).

The runtime profiles below are written against those seven obligations.

---

## 3. opencode

### 3.1 Install, config, and data locations

| Item | Path |
| --- | --- |
| Binary | `~/.local/share/fnm/node-versions/<node>/installation/lib/node_modules/opencode-ai/bin/opencode.exe` (npm global) |
| Global config | `~/.config/opencode/opencode.json` (schema `https://opencode.ai/config.json`) |
| Config overlays | `opencode.<profile>.json` files in the same directory; `OPENCODE_CONFIG` selects one |
| Data | `~/.local/share/opencode/` (`auth.json` mode 0600, `opencode.db`, logs) |
| Plugins | `~/.config/opencode/node_modules/`, registered in the config `plugin` array |
| Uninstall | `opencode uninstall [--keep-config] [--keep-data] [--dry-run]` |

Project config may be placed in a repository `opencode.json`; project values
override global values for conflicting keys. `OPENCODE_CONFIG_DIR` and
`OPENCODE_CONFIG_CONTENT` also exist.

### 3.2 MCP registration and secret handling

MCP servers live under the top-level `mcp` map. A local server uses `type:
"local"`, a `command` array, and an optional `environment` object. A remote
server uses `type: "remote"`, `url`, and `headers`.

Verified shape, produced by `opencode mcp add`:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "mansio": {
      "type": "local",
      "command": ["mansio-mcp"],
      "environment": {
        "MANSIO_URL": "{env:MANSIO_URL}",
        "MANSIO_USER_ID": "opencode-mansio-1",
        "MANSIO_TOKEN": "{env:MANSIO_TOKEN}"
      }
    }
  }
}
```

`{env:VAR}` substitution is already used by this install for remote
`Authorization` headers, so the syntax is real. Whether substitution also
applies inside `environment` values is **unverified**; if it does not, the
literal token would be written into the config, which A1/A6 forbid. Verify with
a decoy variable before shipping templates.

The repository examples are now migrated: they use `environment` and do not
put a token in `args`. The installer writes the same shape; the token stays in
the parent environment unless `--write-token` is requested.

### 3.3 Plugins and hook capabilities

opencode has no lifecycle-hook file. Its extension surface is a plugin module
loaded into the opencode process. The installed type declarations
(`@opencode-ai/plugin/dist/index.d.ts`, version `^1.19.0`) expose these hooks:

| Hook | What it carries |
| --- | --- |
| `chat.message` | `sessionID`, agent, model, message; mutable `parts` |
| `event` | runtime events; the binary contains `session.created`, `session.updated`, `session.idle`, `session.deleted` |
| `shell.env` | injects env vars into shell-tool invocations |
| `tool.execute.before` / `after` | tool name, `sessionID`, `callID`, arguments/output |
| `permission.ask` | allow/deny/ask override |
| `config`, `auth`, `provider` | config and provider hooks |
| `tool` | register additional tools |

Key consequences:

- `sessionID` is available **inside the plugin process**, not as an environment
  variable for the MCP child. A search of the binary found no
  `OPENCODE_SESSION*` or `OPENCODE_THREAD*` variable.
- There is no `SessionStart` hook. A session-start poll has to be triggered by
  instructions, a custom command (`/mansio-check`), or an ACP host.
- `chat.message` can mutate the user message's `parts`. That is the plausible
  place to append `[mansio] session: <sessionID>` so the model can pass the
  optional `session_id` to MCP tools. Runtime acceptance of an injected part is
  **unverified**.
- `session.idle` is observable, and the SDK client exposes
  `client.session.prompt(...)`. A plugin can use it to start a new turn in an
  idle session; verified on opencode 1.19.0 (see the wake result note). The
  plugin must guard against waking on the idle event produced by its own
  injected turn.

Plugin distribution is npm code with full process access. `opencode plugin
<module> -g` installs into `~/.config/opencode/node_modules` and updates the
config `plugin` array. This is a supply-chain trust boundary: pin versions and
review code before enabling.

### 3.4 Session identity

- CLI: `-s/--session <id>` and `--continue`; `opencode session list`.
- Plugin: `sessionID` in `chat.message`, `shell.env`, `tool.execute.*`, and
  event payloads.
- MCP child: static environment only. The child cannot learn the session id
  from opencode, so session-scoped receiving must use the explicit
  `session_id` tool argument (the Codex pattern).
- `opencode export [sessionID]` and `opencode import` exist, which is useful
  for conformance fixtures.

### 3.5 ACP and headless server

`opencode acp` speaks ACP v1 over stdio. A hand-written `initialize` request
returned:

```json
{"protocolVersion":1,
 "agentCapabilities":{"loadSession":true,
   "mcpCapabilities":{"http":true,"sse":true},
   "promptCapabilities":{"embeddedContext":true,"image":true},
   "sessionCapabilities":{"close":{},"fork":{},"list":{},"resume":{}}},
 "agentInfo":{"name":"OpenCode","version":"1.19.0"}}
```

`mcpCapabilities.http`/`sse` are the only client-supplied MCP transports that
opencode accepts in `session/new`. A stdio entry is rejected with `-32602`
(`type` must be `"http"` or `"sse"`); verified on opencode 1.19.0. ACP can
also wake an idle session: with `mcpServers: []`, two sequential
`session/prompt` requests produced `READY-bb9595` then `WAKE-bb9595`, both
`end_turn`. It cannot carry a per-session stdio `mansio` server today. The
stdio MCP path is the normal config (`mcp.<name>`), which is user-level, not
per-session.

`opencode serve` starts a headless HTTP server; `opencode run --attach <url>`
and `opencode attach <url>` connect to it. This can be used by an external
poller, but concurrent injection into an active TUI session is unverified.

### 3.6 Install and uninstall path

Install is npm-global. The Mansio installer edits project `opencode.json` or
`~/.config/opencode/opencode.json` (adding `mcp.mansio` and the managed plugin
tuple), writes the managed plugin file, and leaves package installation to the
user. Uninstall removes the `mcp.mansio` entry, the managed plugin tuple, and
the managed plugin file while preserving foreign entries. `opencode uninstall
--keep-config --keep-data` removes the binary but keeps the config; run the
Mansio uninstall first if the entries should not remain.

---

## 4. agy (Antigravity CLI)

### 4.1 CLI, shim, and install

On this workstation `agy` is a shell shim at `~/.local/bin/agy` that sources
`~/.config/agy/profile.env` in a subshell, exports only the active profile's
variables, and execs `~/.local/bin/agy.real`. The shim explicitly states that
agy reads credentials from the process environment only, and that other tokens
in `~/.secrets` must not reach agy or its children.

- `agy install` configures PATH and shell aliases. There is no `agy uninstall`
  subcommand; removal is manual.
- `agy update` updates the CLI. The version moved from `1.5.15` to `1.5.25`
  during this investigation.
- `agy plugin` manages plugins (skills, rules, hooks, MCP configs bundled
  together); `agy plugin import` can import Gemini or Claude extensions.

### 4.2 Config and MCP

| Item | Path |
| --- | --- |
| Global MCP config | `~/.gemini/config/mcp_config.json` |
| Plugin MCP config | `<plugin>/mcp_config.json` |
| CLI settings | `~/.gemini/antigravity-cli/settings.json` |
| Conversations | `~/.gemini/antigravity-cli/conversations/<uuid>.db` |
| Cached MCP tool schemas | `~/.gemini/antigravity-cli/mcp/<server>/<tool>.json` |
| Profile env | `~/.config/agy/profile.env` (key names only observed) |

`mcp_config.json` uses a `mcpServers` map. Stdio entries take `command`,
`args`, and `env`; HTTP entries take `url`. Verified shape from the bundled
`mcp_servers.md` and from the live file:

```json
{
  "mcpServers": {
    "mansio": {
      "command": "mansio-mcp",
      "args": [],
      "env": {
        "MANSIO_URL": "http://127.0.0.1:8742",
        "MANSIO_USER_ID": "agy-mansio-1"
      }
    }
  }
}
```

`agy mcp add --env KEY=value` is the supported writer. The token belongs in
`env`, supplied by the shell or a secret store, never in `args`.

Model/provider configuration is not in `settings.json` on this install; it is
supplied by `~/.config/agy/profile.env` (a gateway URL, key, wire protocol, and
model list). Those values are credentials-adjacent and must not be copied into
the repository or a task message.

### 4.3 Lifecycle hooks

agy has a real hooks surface, documented in the bundled
`agy-customizations/docs/hooks.md`:

- Project: `.agents/hooks.json` in the workspace (documented and verified).
- Plugin: `hooks.json` at the plugin root (documented).
- Global: `~/.gemini/config/hooks.json`. It did not exist at the first probe,
  but the 2026-12-06 T75 probe created it with a fixed `Stop` handler, observed
  the handler run, and removed the file. The installer uses this path for
  `--scope user`.

Supported events: `SessionStart`, `PreToolUse`, `PostToolUse`,
`PreInvocation`, `PostInvocation`, `Stop`. Only `type: "command"` handlers
exist; they are synchronous, default timeout 30 s, and run via `sh -c`.

Every payload includes camelCase common fields:

```json
{
  "conversationId": "ec33ebf9-…",
  "workspacePaths": ["/path/to/workspace"],
  "transcriptPath": "…/.gemini/antigravity-cli/transcript.jsonl",
  "hookEventName": "SessionStart",
  "cwd": "/path/to/workspace"
}
```

That `conversationId` is the A1 session id: a UUID fits the 1–64 character
`[A-Za-z0-9._-]` rule exactly.

The two events that matter for Mansio:

- **`SessionStart`** can return `injectSteps` containing a `systemMessage`.
  This is the direct analogue of the Claude Code SessionStart hook: run
  `mansio-agent poll --format agy` (a formatter that does not exist yet; see
  P1), print the pending messages plus `[mansio] session: <conversationId>`,
  and return them as injected steps.
- **`Stop`** can return `{"decision":"continue","reason":"…"}` to re-enter the
  loop. A Mansio hook can poll on stop and force one more turn when messages
  exist. The vendor `hooks.md` says `continuationActive` is true for
  hook-requested work (when `executionNum > 0`), but the 1.5.25 probe observed
  `false` on both the first `Stop` (`executionNum: 0`) and the continuation
  (`executionNum: 1`). Treat the field as unreliable and use
  `executionNum == 0` for the one-continuation guard; see the wake result note.
- **`PreInvocation`** can inject a `userMessage`, which is a second place to
  deliver pending messages before the model runs.

Hook trust: project `.agents/hooks.json` and plugin `hooks.json` execute shell
commands. There is no separate hook-review gate like Codex's `/hooks`, so a
cloned repository's hook file is executable code. The installer defaults to
`--scope project`; it writes only the managed `mansio-wake` handler and
preserves foreign entries, but review `.agents/hooks.json` before running agy.
`--scope user` writes to the verified global path instead.

### 4.4 Conversation identity

- `--conversation <id>` resumes a conversation; `--continue` resumes the most
  recent one.
- Conversation state lives in `~/.gemini/antigravity-cli/conversations/<uuid>.db`.
- Hook stdin carries `conversationId` on every event.
- `--output-format json|stream-json` exists for print mode. The `result`
  event carries `conversation_id` (observed:
  `6e4ec5fe-f199-43b0-bc05-b4901eef14a9`); verified with a live `-p` turn.

### 4.5 ACP

`agy acp --stdio` returned an ACP v1 `initialize` result with
`loadSession: true`, prompt capabilities `{image, embeddedContext}`, session
`resume/close/load/list/fork/additionalDirectories`, `_meta.antigravity`
`{tier: true, systemPrompt: {append: true}, autoReview: true}`, and
`agentInfo.name = "Antigravity ACP Server"`. `--process-per-session` runs each
session in an isolated worker.

Unlike opencode, the agy initialize result did **not** advertise
`mcpCapabilities`. `session/new` accepts a client-supplied stdio MCP entry
without an error, but the server is not loaded: a tool-availability probe
replied `NO` for `mansio_channels` and no mansio child was spawned. Do not
rely on ACP for per-session MCP `env`; `session/prompt` itself does wake an
idle session.

### 4.6 Install and uninstall path

There is no uninstall subcommand. A complete removal means:

1. delete `~/.local/bin/agy` (shim) and `~/.local/bin/agy.real`;
2. remove any PATH/alias lines added by `agy install`;
3. remove Mansio entries from `~/.gemini/config/mcp_config.json` and
   `config.json`, plus the managed `Stop` handler from
   `~/.gemini/config/hooks.json` if user scope was installed, or the whole
   `~/.gemini` tree if the user agrees;
4. remove `~/.gemini/antigravity-cli/` and `~/.config/agy/`.

The Mansio installer must only touch step 3's Mansio keys and must not delete
conversation history.

---

## 5. Contract mapping (A1–A7)

| Contract | opencode | agy | Gap / action |
| --- | --- | --- | --- |
| **A1 identity** | `MANSIO_*` in MCP `environment`; distinct id per instance (`opencode-mansio-1`). Session id is `sessionID`, not in MCP env. | `MANSIO_*` in `mcpServers.*.env`; `agy-mansio-1`. `conversationId` arrives in every hook. | Add explicit `session_id` argument to tools for both; inject the id into context (plugin part for opencode, SessionStart systemMessage for agy). |
| **A2 surface** | MCP stdio; **expected** to expose all 14 stable tools once `mansio` connects; `opencode mcp list` should report the server. Not observed for `mansio` (no mansio MCP session). | MCP stdio; expected to expose the same 14 tools; `agy mcp list` should report the server. Not observed for `mansio`. | None expected; both should pass the stable tool list through unchanged. |
| **A3 addressing** | `mansio_dm_send`/`dm_read` as-is; channels are MCP-side. | Same. | None. Use one project channel; no `inbox`. |
| **A4 delivery** | Cursor per session requires passing `session_id`; without it the user-level cursor is shared by all sessions. Queue tools unchanged. | Only the hook's own poll is session-scoped (it can pass `conversationId`); later model-issued `mansio_poll`/`mansio_read` calls still need the explicit `session_id` argument. Queue tools unchanged. | Inject the id into model context; a hook cannot scope later tool calls. |
| **A5 wake-up** | No SessionStart hook. A plugin can wake an idle session via `session.idle` + `client.session.prompt`; verified with `mansio-agent watch`. Custom command and `opencode run -s` remain fallbacks. | `SessionStart` injects messages; `Stop` can force one more turn; `PreInvocation` can inject a user message. Bounded `mansio_wait` works in both. | opencode: ship the idle plugin + watcher. agy: `Stop` gives turn-boundary wake-up; true idle wake needs an ACP client. ACP is not required for opencode wake. |
| **A6 configuration** | `environment` map; token via `{env:MANSIO_TOKEN}` or parent env. No token in `args`. | `env` map; token via shell/secret store. No token in `args`. | Legacy examples migrated to `environment`; `{env:}` substitution inside `environment` remains unverified. |
| **A7 conformance** | Two instances, two ids, two tokens, one channel + one DM each way. | Same. | Shared harness; the existing `test_agent_entry_conformance.py` is the reference. |

---

## 6. Integration options

| Option | Effort | Wake-up latency | Session scoping | Main failure modes |
| --- | --- | --- | --- | --- |
| **MCP stdio + instructions / custom command** | S | None (manual poll only) | User-level unless `session_id` is passed | Agent forgets to poll; no mid-turn delivery; shared cursor across sessions |
| **MCP stdio + native hook/plugin** | M | 0 at turn boundary; opencode can also wake from idle | Hook's own poll only; later model-issued reads still need `session_id` | opencode plugin code has full process access; agy hooks are executable project code; a synchronous hook blocks the loop for the hook timeout (default 30 s) |
| **ACP proxy** | L | ~1 message round trip (target, unmeasured); can wake an idle session | Proxy owns the session; per-session MCP `env` only where stdio MCP is accepted | opencode rejects client-supplied stdio MCP in `session/new`; new process to supervise; duplicate delivery if proxy and hook both poll |
| **Wrapper / external poll** | S | Poll interval (seconds to minutes) | Weak, unless the wrapper pins `--session` | Duplicate turns from cron; races with an active TUI; token handling in the wrapper |

### 6.1 Recommendation for opencode

**Phase 1: MCP stdio + the idle `session.idle` plugin. ACP proxy is a later
option.**

A plugin on `session.idle` can spawn `mansio-agent watch` and, on exit code
2, call `client.session.prompt` to start a new turn in the same session.
This was verified end to end on opencode 1.19.0; see the wake result note.
The plugin is the lowest-effort path that wakes an idle session while keeping
a single owner of that session.

The tradeoff is that the wake path lives in plugin code with full process
access, and the plugin must not wake itself on the idle event produced by its
own injected turn. A finite watcher timeout also means a long-idle session
needs an explicit re-arm loop.

An ACP proxy is still the clean way to carry per-session MCP `env`, but
opencode rejects a client-supplied stdio MCP server in `session/new`, so it
cannot deliver `mansio-mcp` that way today. Keep the proxy as a later design
option; do not make it the phase-1 dependency.

The plugin is packaged and written by `mansio-agent install opencode`.
`mansio-agent watch` is optional, so manual polling still works for an
environment where the plugin cannot be loaded.

### 6.2 Recommendation for agy

**Target: MCP stdio + `hooks.json` (`SessionStart` and `Stop`).**

This is the lowest-effort path to near-Claude parity. The hook payload already
carries `conversationId`, so the hook's own poll can be session-scoped without
a plugin. A hook runs once, outside the MCP child, so later model-issued
`mansio_poll`/`mansio_read` calls still need the explicit `session_id`
argument. `SessionStart` injects pending messages; `Stop` forces one more turn
when messages arrived during the turn. `mansio-agent agy-stop-hook` implements
the `Stop` wrapper: it returns the watcher block as the continuation `reason`
only when the payload's `executionNum` is `0`, and emits `{}` otherwise. That
prevents an endless continuation loop.

agy hooks are synchronous, default to a 30 s timeout, and block the agent
loop while they run. Do not use the 600-3600 s idle watcher from a `Stop`
hook: that would freeze the session or be killed at the hook timeout. The
installer uses a 20 s watcher inside a 30 s hook timeout for turn-boundary
backlog. Use an ACP client or an external supervisor for true idle wake. Add
ACP later only if true idle wake-up is required.

The installer writes project hooks only when `--scope project` is selected
(the default), and writes the user hook with `--scope user`. Project hooks
execute shell commands and there is no review gate, so review
`.agents/hooks.json` before running the agent. The global hook path is verified
(§10).

---

## 7. Gaps versus Claude Code and Codex

| Dimension | Claude Code | Codex | opencode | agy |
| --- | --- | --- | --- | --- |
| Env trimming | MCP child inherits the session env | MCP child env is trimmed; session id is lost | MCP child gets static config env; plugin receives the parent env and passes it to the watcher | MCP child gets `mcp_config.json` `env`; hook receives the parent env |
| Session id availability | `CLAUDE_CODE_SESSION_ID` in env and MCP child | `CODEX_SESSION_ID`/`CODEX_THREAD_ID` in host, not in MCP child; hook prints it | `sessionID` in plugin hooks only; no env var | `conversationId` in every hook payload; `--conversation` to resume |
| Hook trust | Hooks reviewed in `.claude/settings.json` | `/hooks` review required | Plugins are npm code with full access; no review gate | Project/plugin `hooks.json` is executable; no review gate |
| MCP child env | Config `env` plus inherited | Config `env`; trimmed otherwise | `environment` map + inherited | `env` map + inherited |
| Idle wake-up | No runtime interruption; SessionStart only | No runtime interruption; hook at start | Plugin `session.idle` + `client.session.prompt`; verified | `Stop` can force continuation; no true idle wake |

One asymmetry is worth calling out: the current Mansio installer gives Claude
Code and Codex only a `SessionStart` hook. agy's `Stop` hook is strictly more
capable than that, so "gap versus Claude/Codex" is not a reason to avoid it.

---

## 8. Phased implementation plan

### P0 — Contract and templates (docs only)

- Publish this document.
- Add copy-paste templates for opencode `environment` and agy `hooks.json`.

Exit: reviewer accepts the A1–A7 mapping and the two recommendations.

### P1 — agy native path (implemented)

`mansio-agent install agy` is implemented as a positional runtime choice.

- It writes `mcpServers.mansio` to `~/.gemini/config/mcp_config.json`; it never
  writes a token to disk unless `--write-token` is passed. The `Stop` hook is
  written to `.agents/hooks.json` for `--scope project` (the default) or to the
  verified global path `~/.gemini/config/hooks.json` for `--scope user`.
- The managed handler runs `mansio-agent agy-stop-hook`, which reads
  `conversationId` from the hook JSON on stdin as A1's `session_id`. It is a
  dedicated subcommand rather than a `poll --format` formatter; no separate agy
  `SessionStart` formatter ships.
- The handler injects at most one forced turn per stop. It uses the payload's
  `executionNum` (`0` for the first `Stop`, `1` after a continuation) and
  ignores `continuationActive`, which was `false` on both observed invocations.
- `mansio-agent uninstall agy` removes only Mansio keys and the managed hook.

Exit: peer-to-model wake through the `Stop` hook is verified. Bidirectional
identity exchange remains the shared conformance criterion; the handler
returned no continuation when the watcher had no message.

### P2 — opencode MCP + session injection (implemented)

- The installer writes `mcp.mansio` with an `environment` map and no token in
  `args`.
- It ships a managed plugin that, on `session.idle`, runs `mansio-agent watch`
  for the plugin's `sessionID` and injects the wake block through
  `client.session.prompt` only on watcher exit 2 (verified; see the wake result
  note).
- The legacy opencode token-in-`args` examples
  (`examples/adapters/opencode/`, `examples/instructions/opencode.md`) are
  migrated to the `environment` form.
- `/mansio-check` remains an optional manual helper, not part of the managed
  install.

Exit: peer-to-model wake is verified. Session-scoped cursor use by later model
tool calls still requires the model to pass `session_id`; a decoy-token check
and a plugin-failure startup check remain follow-ups rather than probe results.

### P3 — ACP proxy (`mansio-acp`)

- Proxy acts as ACP server to the host and ACP client to the runtime.
- On `session/new`, inject a `mansio` stdio MCP server with per-session
  `MANSIO_USER_ID` and token from the secret store. This is not available
  today: opencode rejects a client-supplied stdio server (`-32602`), and agy
  accepts the entry but does not load it (see §10.4 and §10.7).
- On a Mansio message, send `session/prompt` to the child; deduplicate against
  hook/cursor state.
- Support `session/resume` and `session/load` so a restarted proxy does not
  lose the cursor.

Exit: not met for per-session stdio MCP. If P3 continues, scope it to
`session/prompt` wake with a user-level MCP config; opencode and agy both
wake an idle session with `session/prompt` (verified), but neither loads the
injected stdio MCP server.

### P4 — Conformance and hardening

- Run the two-identity test below for both runtimes in CI-like isolation.
- Add negative tests for shared ids, token leakage, cross-session DM isolation,
  and hook loops.
- Document trust warnings for project hooks and third-party plugins.

---

## 9. Two-identity conformance test plan

Topology: one Mansio server; identities `opencode-mansio-1` and
`agy-mansio-1`; distinct tokens; distinct sessions; one project channel
`conformance`; DMs used for the directed case. Each runtime gets its own MCP
child process.

Sequence:

1. Start both runtimes with their installer-produced configuration.
2. A sends a channel message; B reads it with its own cursor.
3. B sends a DM; A reads it from the matching session.
4. A sends a directed DM to B's session; B's other session must not see it.
5. B publishes a queue task; A claims and acks it; a second claim gets nothing.
6. Restart A with the same session id; the cursor must resume, not reset.
7. Start A with a new session id; it must start at the empty cursor and not
   consume B's user-level messages.
8. Idle-wake test: with A idle, B sends a message; A must produce a turn
   (opencode via the `session.idle` plugin + watcher; agy via `Stop` or ACP).
9. Assert A1 id regex, A2 tool names/required args, A3 addressing, A4
   at-most-once vs at-least-once behaviour, A6 no token in `argv` or config.

Negative tests:

- Two instances share an id or token: the run must be rejected as
  non-conformant.
- Token appears in `ps` output or a committed config: fail.
- Hook returns `continue` forever: the continuation guard must stop it.
- Proxy and hook both deliver the same message: exactly one turn must result.
- MCP child starts without `MANSIO_TOKEN`: tools fail closed, no anonymous
  escalation.

Reference: `packages/mansio/tests/test_agent_entry_conformance.py` already
encodes the two-identity acceptance criterion for the server side.

---

## 10. Open questions and what must be verified on a real session

1. **opencode `{env:}` in `environment`** — does substitution apply to env
   values or only to `headers`? Verify with a decoy variable before shipping a
   template. If not, the installer must write the token to a mode-0600 source
   that opencode reads, or use ACP injection.
2. **opencode plugin part injection** — does appending a `text` part in
   `chat.message` survive into the model context? Verify with a real session.
3. **opencode idle injection** — resolved: the plugin SDK injects a user turn
   from `session.idle` via `client.session.prompt`; verified on 1.19.0. Open:
   a re-arm loop for a session that stays idle beyond the watcher timeout.
4. **opencode stdio MCP via ACP** — resolved: `session/new` rejects a stdio
   entry with `-32602`; only `http`/`sse` are accepted. A per-session stdio
   MCP `env` is not available through ACP.
5. **agy global hooks path** — resolved on 2026-12-06: a fixed `Stop` handler
   in `~/.gemini/config/hooks.json` ran successfully. The installer writes the
   user hook there for `--scope user`; project scope uses
   `.agents/hooks.json`.
6. **agy project hook trust** — how does agy decide that `.agents/hooks.json`
   is trusted? No trust file was present; the UI may own it. The probe hook ran
   in the test workspace, but the trust UI itself was not exercised.
7. **agy ACP MCP injection** — resolved: `session/new` accepts a stdio entry
   but does not load it; a tool probe returned `NO`. Do not rely on ACP for
   per-session `env`.
8. **agy stream-json session field** — resolved: the `result` object carries
   `conversation_id`, and every `Stop` hook payload carries `conversationId`
   plus `executionNum`. Use `executionNum == 0` as the one-continuation guard.
9. **Version drift** — `agy` auto-updated from 1.5.15 to 1.5.25 during the
   investigation; pin a version in the installer's supported range.
10. **Concurrent TUI + `opencode run -s`** — is it safe to inject a turn into a
    session that a TUI already owns? Assume no until tested.
11. **Wake-up latency** — the "~1 message round trip" figure in §6 is a design
    target. The plugin probe detected a message within the watcher's poll
    interval; the model turn dominated the end-to-end time.

---

## Appendix A — Config templates

### opencode MCP (safe form)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "mansio": {
      "type": "local",
      "command": ["mansio-mcp"],
      "environment": {
        "MANSIO_URL": "{env:MANSIO_URL}",
        "MANSIO_USER_ID": "opencode-mansio-1",
        "MANSIO_TOKEN": "{env:MANSIO_TOKEN}"
      }
    }
  }
}
```

> **Unverified:** `{env:}` substitution inside `environment` values has not
> been observed. Treat this template as a literal-token risk and do not ship it
> unchanged; see §10.1.

### agy MCP

```json
{
  "mcpServers": {
    "mansio": {
      "command": "mansio-mcp",
      "args": [],
      "env": {
        "MANSIO_URL": "http://127.0.0.1:8742",
        "MANSIO_USER_ID": "agy-mansio-1"
      }
    }
  }
}
```

### agy `hooks.json` (implemented)

```json
{
  "mansio-wake": {
    "Stop": [
      {
        "type": "command",
        "command": "mansio-agent agy-stop-hook --timeout 20 --channels coordination,tasks",
        "timeout": 30
      }
    ]
  }
}
```

`mansio-agent agy-stop-hook` reads the `Stop` payload from stdin, returns
`{}` unless the turn is the first clean end (`executionNum == 0`,
`terminationReason` empty or `NO_TOOL_CALL`, `fullyIdle` not false), runs
`mansio-agent watch --format plain`, and emits
`{"decision":"continue","reason":"<wake block>"}` only on watcher exit 2.
The default watcher timeout is 20 s inside agy's 30 s synchronous hook limit.
Do not use `continuationActive` as the guard: the 1.5.25 probe saw `false` on
both invocations, while the vendor `hooks.md` says it should be true for
`executionNum > 0`.

### Install / uninstall summary

| Runtime | Install | Uninstall |
| --- | --- | --- |
| opencode | installer edits project `opencode.json` or user `~/.config/opencode/opencode.json`, writes `.opencode/mansio-wake.js` / `~/.config/opencode/mansio-wake.js`, and registers the absolute plugin tuple | remove `mcp.mansio`, the managed plugin tuple, and the managed plugin file; preserve foreign entries |
| agy | `agy install` for PATH; MCP always `~/.gemini/config/mcp_config.json`; hook at project `.agents/hooks.json` or user `~/.gemini/config/hooks.json` | remove `mcpServers.mansio`, the managed `mansio-agent agy-stop-hook` handler, and nothing else |

---

## Appendix B — Raw observations that shaped the design

- `opencode mcp add … --env KEY=VALUE -- mansio-mcp` wrote
  `"environment": {"KEY": "VALUE"}` and `"type": "local"`,
  `"command": ["mansio-mcp"]`. The probe entry was removed afterwards and the
  config re-validated.
- The live opencode config already uses `{env:TOOLREGISTRY_TOKEN}`-style
  substitution for remote MCP headers, proving the syntax but not its scope.
- `opencode acp` and `agy acp --stdio` both answered a raw `initialize` on
  stdio with ACP `protocolVersion: 1`; both support session resume/list, so a
  proxy can survive restarts.
- `agy`'s hook documentation is shipped inside the CLI at
  `~/.gemini/antigravity-cli/builtin/skills/agy-customizations/docs/`, not on a
  website; `hooks.md` is the normative source for the event names and payloads
  used above.
- `agy` credentials are resolved by the `~/.local/bin/agy` shim from
  `~/.secrets` and `~/.config/agy/profile.env`; the shim already implements the
  "only the active profile reaches the child" rule that A1/A6 want.
- Neither runtime exposes its session id to the MCP child automatically. The
  explicit `session_id` argument is therefore required for A4 session scoping;
  neither ACP path currently delivers a per-session stdio MCP environment.
