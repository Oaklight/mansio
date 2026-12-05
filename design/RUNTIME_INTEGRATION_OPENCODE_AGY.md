# Runtime Integration: opencode and agy

**Status:** Draft (design-only)
**Date:** 2026-12-05
**Owner:** tester4
**Reviewer:** tester1
**Scope:** Integration plan for `opencode` and `agy` (Antigravity CLI) against
the agent entry contract in `docs/AGENT_ENTRY.md`. No production code, no
channel or protocol changes.

---

## 0. Summary

Both runtimes can satisfy A1–A7 with the existing `mansio-mcp` server. No
server-side change is required. The runtimes differ in two places that matter:

- **Lifecycle hooks.** `agy` has Claude-like `hooks.json` events, including
  `SessionStart` and `Stop`, and hands every hook a `conversationId`. opencode
  has plugins instead of lifecycle hooks; plugins receive a `sessionID` but
  there is no session-start event and no supported way to inject a new user
  turn while the agent is idle.
- **Idle wake-up.** Neither runtime can be interrupted by Mansio. `agy` can
  keep a turn alive from a `Stop` hook (`decision: "continue"`), which gives
  turn-boundary wake-up. True idle wake-up for either runtime requires an ACP
  proxy that owns the session.

Recommendation: **MCP stdio + native `agy` hooks** for `agy`, and **ACP proxy
+ MCP stdio** for `opencode`. opencode's MCP-only path (custom command or
`opencode run -s`) is a usable Phase 1 fallback, not the target.

The current opencode examples in this repository violate A1: they put
`MANSIO_TOKEN` on the `mansio-mcp` command line. The supported fix is the MCP
`environment` map, which is already accepted by `opencode mcp add --env`.

All observations below were collected read-only on this workstation. No live
model turn was run, so runtime-injection behaviour is marked unverified where
it applies.

---

## 1. Method and evidence

Probes were configuration and CLI reads only; nothing was installed, added, or
removed. The one write made by a probe — an opencode MCP entry — was reverted
and the file re-validated as JSON.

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

The legacy files in this repository must not be copied forward:

- `examples/adapters/opencode/opencode.json` passes `--token {env:MANSIO_TOKEN}`
  in `args`.
- `examples/instructions/opencode.md` passes the token to `--token` in
  `args`.

Both put the secret on the child process command line, visible to `ps`, and
contradict A1's "do not put a token on a command line". They remain valid
history only.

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
- `session.idle` is observable, but the public plugin API shown here has no
  documented method for injecting a new user turn while idle. A plugin can
  react; it cannot obviously wake the model.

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

`mcpCapabilities.http`/`sse` describe the client-supplied MCP transports that
opencode accepts in `session/new`; stdio MCP servers are part of ACP itself.
This is the opening for a Mansio ACP proxy: create the session with a `mansio`
stdio server whose `env` carries the token and a per-session user id, then
inject a prompt when a Mansio message arrives.

`opencode serve` starts a headless HTTP server; `opencode run --attach <url>`
and `opencode attach <url>` connect to it. This can be used by an external
poller, but concurrent injection into an active TUI session is unverified.

### 3.6 Install and uninstall path

Install is npm-global. The Mansio installer should only edit
`~/.config/opencode/opencode.json` (adding `mcp.mansio` and optionally a
`mansio-check` command) and leave package installation to the user. Uninstall
is `opencode uninstall --keep-config --keep-data`, which removes the binary but
keeps the Mansio block; the installer's own uninstall should remove that block
surgically and never delete the whole config.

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

- Project: `.agents/hooks.json` in the workspace (documented).
- Plugin: `hooks.json` at the plugin root (documented).
- Global: `hooks.md` documents no global hooks path. `~/.gemini/config/` is the
  global customization root for `mcp_config.json`, but no `hooks.json` existed
  there at probe time. Treat `~/.gemini/config/hooks.json` as **unverified**
  until it is tested (see §10).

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
  exist. `continuationActive` is `true` for hook-requested work, so the hook
  must check it; otherwise it can loop.
- **`PreInvocation`** can inject a `userMessage`, which is a second place to
  deliver pending messages before the model runs.

Hook trust: project `.agents/hooks.json` and plugin `hooks.json` execute shell
commands. There is no separate hook-review gate like Codex's `/hooks`, so a
cloned repository's hook file is executable code. The installer should not
auto-write a project hook; it should require explicit approval, and may write a
user-level hook only after the global hook path is verified.

### 4.4 Conversation identity

- `--conversation <id>` resumes a conversation; `--continue` resumes the most
  recent one.
- Conversation state lives in `~/.gemini/antigravity-cli/conversations/<uuid>.db`.
- Hook stdin carries `conversationId` on every event.
- `--output-format json|stream-json` exists for print mode; the exact field
  that carries the session id in stream-json was not exercised (no live turn).

### 4.5 ACP

`agy acp --stdio` returned an ACP v1 `initialize` result with
`loadSession: true`, prompt capabilities `{image, embeddedContext}`, session
`resume/close/load/list/fork/additionalDirectories`, `_meta.antigravity`
`{tier: true, systemPrompt: {append: true}, autoReview: true}`, and
`agentInfo.name = "Antigravity ACP Server"`. `--process-per-session` runs each
session in an isolated worker.

Unlike opencode, the agy initialize result did **not** advertise
`mcpCapabilities`. Whether agy accepts a client-supplied stdio MCP server in
`session/new` is unverified; test before relying on it for per-session env.

### 4.6 Install and uninstall path

There is no uninstall subcommand. A complete removal means:

1. delete `~/.local/bin/agy` (shim) and `~/.local/bin/agy.real`;
2. remove any PATH/alias lines added by `agy install`;
3. remove Mansio entries from `~/.gemini/config/mcp_config.json` and
   `config.json`, plus a global `hooks.json` only if one was actually created
   there (the global hook path is unverified), or the whole `~/.gemini` tree if
   the user agrees;
4. remove `~/.gemini/antigravity-cli/` and `~/.config/agy/`.

The Mansio installer must only touch step 3's Mansio keys and must not delete
conversation history.

---

## 5. Contract mapping (A1–A7)

| Contract | opencode | agy | Gap / action |
| --- | --- | --- | --- |
| **A1 identity** | `MANSIO_*` in MCP `environment`; distinct id per instance (`opencode-mansio-1`). Session id is `sessionID`, not in MCP env. | `MANSIO_*` in `mcpServers.*.env`; `agy-mansio-1`. `conversationId` arrives in every hook. | Add explicit `session_id` argument to tools for both; inject the id into context (plugin part for opencode, SessionStart systemMessage for agy). |
| **A2 surface** | MCP stdio; **expected** to expose all 14 stable tools once `mansio` connects; `opencode mcp list` should report the server. Not observed for `mansio` (no live session). | MCP stdio; expected to expose the same 14 tools; `agy mcp list` should report the server. Not observed for `mansio`. | None expected; both should pass the stable tool list through unchanged. |
| **A3 addressing** | `mansio_dm_send`/`dm_read` as-is; channels are MCP-side. | Same. | None. Use one project channel; no `inbox`. |
| **A4 delivery** | Cursor per session requires passing `session_id`; without it the user-level cursor is shared by all sessions. Queue tools unchanged. | Only the hook's own poll is session-scoped (it can pass `conversationId`); later model-issued `mansio_poll`/`mansio_read` calls still need the explicit `session_id` argument. Queue tools unchanged. | Inject the id into model context; a hook cannot scope later tool calls. |
| **A5 wake-up** | No SessionStart hook. Custom command, `opencode run -s`, or ACP injection. `session.idle` is observable but not injectable via the public plugin API. | `SessionStart` injects messages; `Stop` can force one more turn; `PreInvocation` can inject a user message. Bounded `mansio_wait` works in both. | opencode: ACP proxy for idle wake-up. agy: hook path gives turn-boundary wake-up; ACP only for idle. |
| **A6 configuration** | `environment` map; token via `{env:MANSIO_TOKEN}` or parent env. No token in `args`. | `env` map; token via shell/secret store. No token in `args`. | Fix legacy examples. Verify `{env:}` substitution in opencode `environment`. |
| **A7 conformance** | Two instances, two ids, two tokens, one channel + one DM each way. | Same. | Shared harness; the existing `test_agent_entry_conformance.py` is the reference. |

---

## 6. Integration options

| Option | Effort | Wake-up latency | Session scoping | Main failure modes |
| --- | --- | --- | --- | --- |
| **MCP stdio + instructions / custom command** | S | None (manual poll only) | User-level unless `session_id` is passed | Agent forgets to poll; no mid-turn delivery; shared cursor across sessions |
| **MCP stdio + native hook/plugin** | M | 0 at turn boundary | Hook's own poll only; later model-issued reads still need `session_id` | opencode has no start hook; agy hooks are executable project code; synchronous hook can add up to 30 s |
| **ACP proxy** | L | ~1 message round trip (target, unmeasured); can wake an idle session | Best: proxy owns session id and per-session MCP env | New process to supervise; ACP session lifecycle; duplicate delivery if the proxy and hook both poll |
| **Wrapper / external poll** | S | Poll interval (seconds to minutes) | Weak, unless the wrapper pins `--session` | Duplicate turns from cron; races with an active TUI; token handling in the wrapper |

### 6.1 Recommendation for opencode

**Target: ACP proxy (`mansio-acp`) with MCP stdio; Phase 1: MCP stdio + custom
command.**

opencode has no native session-start hook, and its plugin API can observe
`session.idle` but does not document turn injection. An ACP proxy is the only
path that wakes an idle session while keeping a single owner of that session.
The tradeoff is that the user drives opencode through `mansio-acp` (or another
ACP host) instead of a plain TUI: attaching a TUI directly to opencode bypasses
wake-up and the proxy's per-session environment. It also solves the token
problem cleanly: the proxy creates the session with a stdio `mansio` server and
per-session `env`, so no token is written into
`~/.config/opencode/opencode.json` and no credential appears in `argv`. That
mechanism is unverified for opencode (§10.4).

Until the proxy exists, register `mansio-mcp` with the `environment` map and
ship a `/mansio-check` command plus AGENTS.md polling instructions. That is
honest at-most-once, manual polling, not wake-up.

### 6.2 Recommendation for agy

**Target: MCP stdio + `hooks.json` (`SessionStart` and `Stop`).**

This is the lowest-effort path to near-Claude parity. The hook payload already
carries `conversationId`, so the hook's own poll can be session-scoped without
a plugin. A hook runs once, outside the MCP child, so later model-issued
`mansio_poll`/`mansio_read` calls still need the explicit `session_id`
argument. `SessionStart` injects pending messages; `Stop` forces one more turn
when messages arrived during the turn. Add ACP later only if true idle wake-up
is required.

Do not write `.agents/hooks.json` into a repository automatically: project
hooks execute shell commands and there is no review gate. Require an explicit
`--project-hooks` flag for a repository hook; install a user-level hook only
after the global hook path is verified (§10).

---

## 7. Gaps versus Claude Code and Codex

| Dimension | Claude Code | Codex | opencode | agy |
| --- | --- | --- | --- | --- |
| Env trimming | MCP child inherits the session env | MCP child env is trimmed; session id is lost | MCP child gets static config env; parent env inherited (unverified) | MCP child gets `mcp_config.json` `env`; parent env inherited (unverified) |
| Session id availability | `CLAUDE_CODE_SESSION_ID` in env and MCP child | `CODEX_SESSION_ID`/`CODEX_THREAD_ID` in host, not in MCP child; hook prints it | `sessionID` in plugin hooks only; no env var | `conversationId` in every hook payload; `--conversation` to resume |
| Hook trust | Hooks reviewed in `.claude/settings.json` | `/hooks` review required | Plugins are npm code with full access; no review gate | Project/plugin `hooks.json` is executable; no review gate |
| MCP child env | Config `env` plus inherited | Config `env`; trimmed otherwise | `environment` map + inherited | `env` map + inherited |
| Idle wake-up | No runtime interruption; SessionStart only | No runtime interruption; hook at start | No injection API observed | `Stop` can force continuation; no true idle wake |

One asymmetry is worth calling out: the current Mansio installer gives Claude
Code and Codex only a `SessionStart` hook. agy's `Stop` hook is strictly more
capable than that, so "gap versus Claude/Codex" is not a reason to avoid it.

---

## 8. Phased implementation plan

### P0 — Contract and templates (docs only)

- Publish this document.
- Add copy-paste templates for opencode `environment` and agy `hooks.json`.

Exit: reviewer accepts the A1–A7 mapping and the two recommendations.

### P1 — agy native path

- `mansio-agent install --runtime agy` writes `mcpServers.mansio` to
  `~/.gemini/config/mcp_config.json`; never writes a token to disk unless
  `--write-token` is passed. A user-level hook is written only to a verified
  global hook path (see §10); otherwise the installer prints the hook block for
  manual placement.
- Add `mansio-agent poll --format agy` (emits `{"injectSteps":[…]}` for
  `SessionStart`) and `--format agy-stop` (emits the `Stop` decision). Neither
  formatter exists today: `cli.py` accepts only `claude`, `codex`, and plain
  output.
- Both agy formatters read `conversationId` from the hook JSON on stdin; that is
  A1's `session_id` for this runtime, not a field named `session_id`.
- `--format agy-stop` must consult `continuationActive` and inject at most one
  forced turn per stop.
- `mansio-agent uninstall --runtime agy` removes only Mansio keys.

Exit: two identities exchange in both directions; restart/resume keeps the
cursor; a stop hook with no messages returns no continuation.

### P2 — opencode MCP + session injection

- Installer writes `mcp.mansio` with `environment` and no token in `args`.
- Ship a small plugin that appends `[mansio] session: <sessionID>` to
  `chat.message` parts and triggers a poll on `session.idle` (notification
  only, not turn injection).
- Ship `/mansio-check` for manual wake-up.
- Mark the legacy opencode token-in-`args` examples
  (`examples/adapters/opencode/`, `examples/instructions/opencode.md`) as
  deprecated and point them at the `environment` form. This is outside the
  design-doc PR.

Exit: session-scoped cursor works when the model passes `session_id`; a decoy
token proves `environment` substitution; plugin failure does not block opencode
startup.

### P3 — ACP proxy (`mansio-acp`)

- Proxy acts as ACP server to the host and ACP client to the runtime.
- On `session/new`, inject a `mansio` stdio MCP server with per-session
  `MANSIO_USER_ID` and token from the secret store. Acceptance of a
  client-supplied stdio server is unverified for both runtimes (see §10.4 and
  §10.7).
- On a Mansio message, send `session/prompt` to the child; deduplicate against
  hook/cursor state.
- Support `session/resume` and `session/load` so a restarted proxy does not
  lose the cursor.

Exit: opencode and agy both accept the injected MCP server; an idle session
receives a message within one round trip; killing the proxy leaves the runtime
usable.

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
   (agy via `Stop` or ACP; opencode via ACP).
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
3. **opencode idle injection** — can the plugin SDK inject a user turn from
   `session.idle`, or is ACP the only route? The public types do not show it.
4. **opencode stdio MCP via ACP** — does `session/new` accept a client-supplied
   stdio `mansio` server with per-session `env`? The initialize result
   advertised only `http`/`sse` `mcpCapabilities`; stdio is ACP baseline but was
   not observed. The opencode recommendation and P3 exit depend on this.
5. **agy global hooks path** — `hooks.md` documents `.agents/hooks.json` and
   plugin-root `hooks.json`, not `~/.gemini/config/hooks.json`. No global hook
   file existed at probe time. Verify before the installer writes a user-level
   hook; otherwise it must print the block for manual placement.
6. **agy project hook trust** — how does agy decide that `.agents/hooks.json`
   is trusted? No trust file was present; the UI may own it. Verify with a
   fresh workspace.
7. **agy ACP MCP injection** — does `session/new` accept a stdio `mansio`
   server with per-session `env`? The initialize result did not advertise
   `mcpCapabilities`.
8. **agy stream-json session field** — which field carries the conversation id
   in `--output-format stream-json`? Needed for the wrapper fallback.
9. **Version drift** — `agy` auto-updated from 1.5.15 to 1.5.25 during the
   investigation; pin a version in the installer's supported range.
10. **Concurrent TUI + `opencode run -s`** — is it safe to inject a turn into a
    session that a TUI already owns? Assume no until tested.
11. **Wake-up latency** — the "~1 message round trip" figure in §6 is a design
    target, not a measurement. Measure it once P3 runs.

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

### agy `hooks.json` (illustrative; location unverified)

```json
{
  "mansio-session-start": {
    "SessionStart": [
      {
        "type": "command",
        "command": "mansio-agent poll --format agy",
        "timeout": 15
      }
    ]
  },
  "mansio-stop": {
    "Stop": [
      {
        "type": "command",
        "command": "mansio-agent poll --format agy-stop",
        "timeout": 15
      }
    ]
  }
}
```

The `mansio-agent poll --format agy` and `--format agy-stop` formatters are
design targets, not implemented. `cli.py` currently accepts only `claude`,
`codex`, and plain output.

The `agy-stop` formatter must emit
`{"decision":"continue","reason":"<injected system message>"}` only when the
payload's `continuationActive` is false and unread messages exist, and
`{"decision":"stop"}` otherwise.

### Install / uninstall summary

| Runtime | Install | Uninstall |
| --- | --- | --- |
| opencode | npm global; installer edits `~/.config/opencode/opencode.json` only | remove `mcp.mansio` and the optional command; do not delete the config |
| agy | `agy install` for PATH; installer edits `~/.gemini/config/mcp_config.json` only; a hook is written only to a verified path, otherwise printed as a block | remove Mansio keys; delete shim/binary only on explicit request; never delete conversations |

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
  explicit `session_id` argument is therefore required for A4 session scoping
  until the ACP proxy owns the child environment.
