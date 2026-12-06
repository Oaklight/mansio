# Idle Wake Result: opencode and agy

**Status:** Verified implementation; remaining limits are listed below.
**Date:** 2026-12-06
**Owner:** test-writer-mansio
**Scope:** Implement and verify native wake paths for opencode and agy, and
record the real-session probes that back the `verified` capability status.
**Versions:** opencode `1.19.0`, agy `1.5.25`, Node `22.22.3`, mansio base
`292b5fa`.

## Summary

Both runtimes now have installer-managed wake paths that start a real model
turn from a peer-authored Mansio message:

- **opencode:** a managed plugin observes `session.idle`, runs
  `mansio-agent watch` for that opencode session, and on watcher exit `2`
  calls `client.session.prompt` with the escaped wake block.
- **agy:** a managed `Stop` handler runs `mansio-agent agy-stop-hook`, which
  waits only for the first clean turn end (`executionNum == 0`) and returns
  `{"decision":"continue","reason":...}` only when the watcher exits `2`.

The opencode path is an idle wake for a headless `opencode serve` session. The
agy path is a turn-boundary wake: agy runs `Stop` when a turn ends, so a session
that is already idle has no event to trigger. True long-idle agy wake still
needs an ACP client or an external supervisor.

## Evidence matrix

| Path | Verdict | Evidence |
| --- | --- | --- |
| opencode plugin `session.idle` -> `client.session.prompt` | **Verified** | 2026-12-05: idle session replied `READY-8f4242`, then `WAKE-OK`. |
| opencode idle -> `mansio-agent watch` -> prompt (full chain) | **Verified** | 2026-12-05 and 2026-12-06: peer message consumed, watcher exited `2`, model produced a new turn containing the exact message. |
| opencode ACP `session/prompt` on an idle session | **Verified** | `READY-bb9595` then `WAKE-bb9595`, both `stopReason: end_turn`. |
| opencode ACP `session/new` with a client-supplied stdio MCP server | **Rejected** | `-32602 Invalid params`: `type` expected `"http"` or `"sse"`. |
| agy `Stop` hook fixed continuation reason | **Verified** | 2026-12-05: response contained `READY-KEYS2` and `WAKE-HOOK`; hook fired at `executionNum` 0 and 1. |
| agy Stop hook -> `mansio-agent agy-stop-hook` -> watcher -> continue | **Verified** | 2026-12-06: project and user hook paths both consumed a peer message and produced a second model turn containing it. |
| agy ACP `session/prompt` on an idle session | **Verified** | `READY-4a64c8` then `WAKE-4a64c8`, `stopReason: end_turn`. |
| agy ACP `session/new` with a stdio MCP server | **Accepted but ignored** | `session/new` returned no error; asking for `mansio_channels` returned `NO`; no Mansio child was spawned. |
| agy project `.agents/hooks.json` | **Verified** | `Stop` handler ran from the project hook file. |
| agy global `~/.gemini/config/hooks.json` | **Verified** | 2026-12-06: a fixed handler ran from the user hook file. The probe file was removed afterwards. |

## Initial probes (2026-12-05)

### opencode

The initial probe used a headless server:

```bash
opencode serve --port 4097 --hostname 127.0.0.1
```

1. **Injection only.** A plugin subscribed to `event`; on `session.idle` it
   called:

   ```js
   client.session.prompt({
     path: { id: sessionID },
     body: { parts: [{ type: "text", text: "Reply with exactly WAKE-OK and no tools." }] },
   })
   ```

   A session was created over the HTTP API and prompted with
   `Reply with exactly READY-8f4242`. After that turn the plugin injected the
   second prompt and the session produced `WAKE-OK`. This is a real assistant
   turn, not an event echo.

2. **Full chain.** The plugin spawned:

   ```bash
   mansio-agent watch --format plain --channels <channel> --timeout 90 \
     --interval 1 --session-id <opencode sessionID>
   ```

   On exit `2` it called `client.session.prompt` with the watcher's stderr. A
   throwaway no-auth Mansio server (`127.0.0.1:8799`, temporary SQLite file)
   let a second identity (`wake-peer`) send a message. The watcher exited `2`
   with a wake block containing `PEER-WAKE-f32347`; the model acknowledged that
   exact message.

   A self-sent message cannot wake its own watcher: `mansio-agent watch` pulls
   with `include_own=False`. Use a second identity or a real peer.

3. **ACP.** `opencode acp` advertises `mcpCapabilities: {http: true,
   sse: true}`. With `mcpServers: []`, two sequential `session/prompt`
   requests produced `READY-bb9595` then `WAKE-bb9595`, both with
   `stopReason: end_turn`. `session/new` with a stdio entry whose fields are
   `name`/`command`/`args`/`env` returns `-32602` with errors for `type`,
   `url`, and `env`. Use the normal config (`mcp.<name>`) for stdio.

### agy

1. **Stop hook.** With a project hook at `.agents/hooks.json`, a `Stop`
   command returned `{"decision":"continue","reason":"WAKE-PROBE-HOOK: ..."}`
   once. `agy -p ... --output-format stream-json` returned
   `"response":"READY-KEYS2\nWAKE-HOOK\n"` with `num_turns:1`. The hook fired
   twice: `executionNum: 0`, then `executionNum: 1`. Both had
   `continuationActive: false`, `fullyIdle: true`, and the same
   `conversationId`.

   `executionNum == 0` is the reliable one-continuation guard.
   `continuationActive` was false on both invocations and must not be used.

2. **Hook payload.** The `Stop` stdin object contains
   `artifactDirectoryPath`, `continuationActive`, `conversationId`, `cwd`,
   `error`, `executionNum`, `fullyIdle`, `hookEventName`, `lastUserInput`,
   `modelName`, `rootConversationId`, `terminationReason`, `transcriptPath`,
   and `workspacePaths`. There is no `session_id`; the installer maps
   `conversationId` to the Mansio session id.

3. **ACP.** `agy acp --stdio` accepts `session/new` with a stdio MCP entry,
   but does not load it: a tool probe returned `NO`, and the ACP log showed no
   Mansio spawn. ACP can inject a turn with `session/prompt`, but cannot be
   relied on for per-session MCP delivery.

## T75 fresh end-to-end probes (2026-12-06)

### opencode

Probe root: `/tmp/t75-oc-fresh-d8IvtF`.

- Real model session: `ses_db5049ae5ffeH8hjza7POzH2q0`.
- First turn replied `READY-EA6535`.
- Peer identity `wake-peer` published `PEER-WAKE-EA6535`.
- The managed plugin saw `session.idle` and spawned `mansio-agent watch`.
- The watcher exited `2` with a 295-byte wake block containing that message.
- The plugin called `client.session.prompt`; the session started a new turn.
  The transcript contained both `PEER-WAKE-EA6535` and `ACK-EA6535`.
- Logs: `/tmp/t75-oc-fresh-d8IvtF/plugin.log`; client:
  `/tmp/t75-oc-fresh-d8IvtF/client.mjs`.

Configuration shapes were verified on the real host:

- `mcp` is a map; a local server uses `type: "local"`, `command` as an array,
  and `environment` as a map.
- Project config is `opencode.json`; the plugin entry accepts a tuple
  `[absolute_path, options]`.
- `opencode mcp add` writes the user config
  `~/.config/opencode/opencode.json`.
- `opencode debug config` hangs and was not used.

### agy

Probe root: `/tmp/t75-agy-fresh-NOl9lq`.

- Conversation: `a99ed44e-fd0d-4eea-8bfd-40051c21bee0`.
- Project `.agents/hooks.json` `Stop` handler passed the hook payload to
  `mansio-agent agy-stop-hook`.
- The watcher exited `2`; the handler emitted
  `{"decision":"continue","reason":...}`.
- The final response contained `READY-AGY6535` and `AGY-ACK-6535`; the second
  turn had consumed the peer message.
- Payloads had `executionNum` 0 then 1, `fullyIdle: true`,
  `terminationReason: "NO_TOOL_CALL"`, and `continuationActive: false` on both.
- The user/global hook path `~/.gemini/config/hooks.json` was independently
  verified with a fixed handler and then removed.
- Global MCP config is `~/.gemini/config/mcp_config.json` (`mcpServers` map).
- Project hooks are `.agents/hooks.json`.
- `agy --help` has no uninstall subcommand.
- agy hooks are synchronous and default to 30 s; the installer uses a 20 s
  watcher inside a 30 s host timeout.

## Installer behavior

`mansio-agent install opencode` writes:

- `mcp.mansio` with `type: "local"`, `command: ["mansio-mcp"]`, and an
  `environment` map containing `MANSIO_URL`, `MANSIO_USER_ID`, and optionally
  `MANSIO_TOKEN`;
- the managed plugin at `.opencode/mansio-wake.js` (project) or
  `~/.config/opencode/mansio-wake.js` (user);
- a `plugin` tuple with the absolute plugin path and watcher options
  (`timeout`, optional `channels`, optional `armAtHead`).

`mansio-agent install agy` writes:

- `mcpServers.mansio` in `~/.gemini/config/mcp_config.json` (always user-level);
- a `Stop` handler named `mansio-wake` in `.agents/hooks.json` (project) or
  `~/.gemini/config/hooks.json` (user), running
  `mansio-agent agy-stop-hook` with the watcher timeout and optional channels.

Both installers are idempotent, preserve unrelated entries, and remove only
their managed entry on uninstall. Neither writes a token into a hook command
or plugin argument. The token comes from the inherited environment or the
installed config, which `mansio-agent watch` resolves.

## Wake-contract check

| Requirement | opencode plugin + watcher | agy `Stop` hook |
| --- | --- | --- |
| Session-scoped | Yes. The opencode `sessionID` is the watcher session and the prompt target. | Yes for the hook's own poll, via `conversationId`. Later model-issued reads need explicit `session_id`. |
| One wake per message | One wake per consumed batch. The cursor advances on the first pull; one exit-2 produces one prompt. The plugin keeps one watcher per session. | One continuation for `executionNum == 0`; the watcher consumes the batch once. |
| Backlog policy | A message arriving during a busy turn is read by the watcher armed at the next `session.idle`. | `Stop` runs at the turn boundary; the watcher can consume a message that arrived during the turn. |
| No secrets in `argv` | Yes. No token is passed to the plugin or watcher command line. | Yes. The hook command contains no token; the watcher resolves it from env/config. |
| Declared status | `verified` for headless idle wake. | `verified` for turn-boundary wake. |

## Remaining limits

- opencode: TUI-owned sessions and concurrent injection into a live TUI are
  unverified; the verified path used `opencode serve`.
- opencode: a session that remains idle past the watcher timeout with no later
  `session.idle` is not covered. Install a long timeout (default 3600 s) or add
  a re-arm loop that does not inject while the injected turn is running.
- opencode: http/sse MCP through ACP is unverified; only the stdio rejection
  was tested.
- agy: true idle wake is not provided by `Stop`. A session already idle has no
  `Stop` event; an ACP client or external supervisor is required.
- agy: per-session MCP `env` through ACP is not available; the stdio entry is
  accepted but not loaded.
- agy: project-hook trust UI behavior was not exercised; the project hook ran
  in the probe environment.

## Evidence hygiene

Initial probe files were kept under `/tmp/wake-opencode`; T75 probes used
`/tmp/t75-oc-fresh-d8IvtF` and `/tmp/t75-agy-fresh-NOl9lq`. No token was
printed. Session and conversation identifiers are probe values, not
credentials. The shared Mansio server was not used for the fresh end-to-end
probes; a throwaway server and temporary SQLite file were used.
