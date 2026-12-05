# Idle Wake Result: opencode and agy

**Status:** Spike result. Verified on 2026-12-05; not a stable-support claim.
**Owner:** tester4
**Reviewer:** mansio-coordinator
**Scope:** Replace the unverified wake-up claims in
[`RUNTIME_INTEGRATION_OPENCODE_AGY.md`](RUNTIME_INTEGRATION_OPENCODE_AGY.md)
with live-session evidence. No production code, no protocol change.
**Versions:** opencode `1.19.0`, agy `1.5.25`, mansio `master` `aa52751`.

## Summary

A plugin can wake an idle opencode session, and an agy `Stop` hook can force a
second turn in the same conversation. The opencode path was verified end to
end through `mansio-agent watch`; the agy path was verified only with a fixed
continuation reason, not with a live Mansio watcher.

| Path | Verdict | Evidence |
| --- | --- | --- |
| opencode plugin `session.idle` -> `client.session.prompt` | **Verified** | Idle session replied `READY-8f4242`, then `WAKE-OK`; the injection-only probe plugin logged `inject ok ... parts=4`. |
| opencode idle -> `mansio-agent watch` -> prompt (full chain) | **Verified** | A second identity sent `PEER-WAKE-f32347`; watcher exited `2`; the committed watch plugin logged `wake prompt ok`; model handled that exact message. |
| opencode ACP `session/prompt` on an idle session | **Verified** | `READY-bb9595` then `WAKE-bb9595`, both `stopReason: end_turn`. |
| opencode ACP `session/new` with a client-supplied stdio MCP server | **Rejected** | `-32602 Invalid params`: `type` expected `"http"` or `"sse"`; `mcpCapabilities` is `{http, sse}`. |
| agy `Stop` hook `{"decision":"continue","reason":...}` | **Verified** | Response contained `READY-KEYS2` and `WAKE-HOOK`; the hook fired twice (`executionNum` 0 then 1). |
| agy ACP `session/prompt` on an idle session | **Verified** | `READY-4a64c8` then `WAKE-4a64c8`, `stopReason: end_turn`. |
| agy ACP `session/new` with a stdio MCP server | **Accepted but ignored** | `session/new` returned no error; asking for `mansio_channels` returned exactly `NO`; no mansio child process was spawned. |
| agy project `.agents/hooks.json` | **Verified** | The `Stop` hook ran from `/tmp/wake-opencode/.agents/hooks.json`. |
| agy global `~/.gemini/config/hooks.json` | **Unverified** | No such file exists here; only `~/.gemini/config/mcp_config.json` was present. |

## What was tested

### opencode

Probe plugins lived in `/tmp/wake-opencode`; the headless server was
`opencode serve --port 4097 --hostname 127.0.0.1`.

1. **Injection only.** A plugin subscribed to `event`, and on
   `session.idle` called:

   ```js
   client.session.prompt({
     path: { id: sessionID },
     body: { parts: [{ type: "text", text: "Reply with exactly WAKE-OK and no tools." }] },
   })
   ```

   A session was created over the HTTP API and prompted with
   `Reply with exactly READY-8f4242`. After the `READY-8f4242` turn, the
   plugin saw `session.idle`, injected the second prompt, and the session
   produced `WAKE-OK`. This is a real assistant turn, not an event echo.

2. **Full chain.** The tested plugin was changed to spawn
   `mansio-agent watch --format plain --channels <channel> --timeout 90
   --interval 1 --session-id <opencode sessionID>` on `session.idle`. On exit
   code `2` it called `client.session.prompt` with the watcher's stderr as the
   prompt text. A throwaway no-auth Mansio server (`127.0.0.1:8799`, temporary
   SQLite file) was used so a second identity (`wake-peer`) could send a
   message. The watcher exited `2` with a wake block containing
   `PEER-WAKE-f32347`; the model replied that it had read and acknowledged
   that exact message.

   The earlier inconclusive attempt on the shared server sent the probe
   message as the same identity as the watcher. `mansio-agent watch` pulls
   with `include_own=False`, so a self-sent message can never wake its own
   watcher. That is expected behaviour, not a delivery bug.
   The `inject ok ... parts=4` line in the injection-only test came from the
   separate probe plugin; the watch plugin used for this chain logs
   `wake prompt ok`.

3. **ACP.** `opencode acp` advertises `mcpCapabilities: {http: true,
   sse: true}`. With `mcpServers: []`, two sequential `session/prompt`
   requests produced `READY-bb9595` then `WAKE-bb9595`, both with
   `stopReason: end_turn`; the second request starts a new turn in the idle
   session. `session/new` with a stdio entry whose fields are
   `name`/`command`/`args`/`env` returns `-32602` with errors for `type`,
   `url`, and `env`. Use the normal config (`mcp.<name>`) for stdio; ACP
   cannot carry it.

### agy

1. **Stop hook.** With a project hook at
   `/tmp/wake-opencode/.agents/hooks.json`, a `Stop` command returned
   `{"decision":"continue","reason":"WAKE-PROBE-HOOK: ..."}` once. `agy -p
   ... --output-format stream-json` returned
   `"response":"READY-KEYS2\nWAKE-HOOK\n"` with `num_turns:1`; the response
   contains both turns. The hook fired twice: the first invocation had
   `executionNum: 0`, the second `executionNum: 1`. Both had
   `continuationActive: false`, `fullyIdle: true`, and the same
   `conversationId`.

   This gives a natural one-continuation guard: continue only when
   `executionNum == 0` (or use a marker file), otherwise return
   `{"decision":"stop"}`.

2. **Hook payload.** The `Stop` stdin object has these keys:
   `artifactDirectoryPath`, `continuationActive`, `conversationId`, `cwd`,
   `error`, `executionNum`, `fullyIdle`, `hookEventName`, `lastUserInput`,
   `modelName`, `rootConversationId`, `terminationReason`, `transcriptPath`,
   `workspacePaths`. There is no `session_id`; map `conversationId` to the
   Mansio session id, consistent with A1.

3. **ACP.** `agy acp --stdio` accepts `session/new` with a stdio MCP entry,
   but the server does not appear to load it: the tool test replied `NO` for
   `mansio_channels`, and `/tmp/agy-acp.log` showed no mansio spawn. ACP can
   still inject a turn (`session/prompt` after idle), but it cannot be relied
   on to deliver the Mansio MCP server per session.

## Wake-contract check

| Requirement | opencode plugin + watcher | agy `Stop` hook |
| --- | --- | --- |
| Session-scoped | Yes. The opencode `sessionID` is passed as the watcher's explicit session and as the prompt target. | Yes for the hook's own poll, via `conversationId`. Later model-issued reads still need the explicit `session_id` argument. |
| One wake per message | One wake per consumed batch in the tested path. The watcher's cursor advances on the first unfiltered pull; one exit-2 produces one prompt. The plugin keeps one watcher per session (`armed` set). | Yes if the hook continues only when `executionNum == 0`; a wake block must also be consumed once. Not yet tested with a live watcher. |
| Backlog policy | A message arriving during a busy turn is read by the watcher armed at the next `session.idle`. It is delivered once, at the next idle boundary. | `Stop` runs at the turn boundary; a message that arrived during the turn can be delivered by the watcher before the hook returns `continue`. |
| No secrets in `argv` | Yes. The plugin passes no token on the command line; `mansio-agent` resolves `MANSIO_TOKEN` from the environment. Do not put a token in the plugin config or `--token`. | Same; the hook must inherit the token from the host environment or a secret store. |
| No stable claim | Correct. Both paths are prototypes with the limits below. | Correct. |

## Recommended phase-1 integration

### opencode

Use the plugin path, not an ACP proxy, for wake-up. ACP does not provide a
per-session MCP `env` path either: opencode rejects stdio MCP through ACP, so
that combination is not available today.

```
session.idle
  -> spawn mansio-agent watch --format plain --channels <channels>
       --timeout <N> --interval 1 --session-id <sessionID>
  -> watcher exit 2 (stderr = normalized wake block)
  -> client.session.prompt({ path: { id: sessionID },
                             body: { parts: [{ type: "text", text: stderr }] } })
  -> one new turn in the same idle session
```

Prototype: [`examples/adapters/opencode/wake-plugin.js`](../examples/adapters/opencode/wake-plugin.js).

Implementation notes:

- **Re-arm gap.** The prototype uses a finite watcher timeout and re-arms on
  the next `session.idle`. If the session stays idle past the timeout, a later
  message does not wake it until some other event produces an idle. Use a long
  timeout (for example 3600 s) or a re-arm loop; a loop must not inject while
  the injected turn is still running.
- **Self-wake loop.** `client.session.prompt` ends with another
  `session.idle`. A naive plugin would wake itself forever. The prototype
  keeps an `armed` set to avoid a second concurrent watcher and relies on the
  cursor to avoid re-delivering the same message. Prefer an explicit
  "one wake per external batch" guard over a short timer.
- **Self messages.** The watcher ignores messages sent by its own user
  (`include_own=False`). A single-agent self-test will never wake; use a
  second identity or a real peer.
- **Secrets.** Start opencode with `MANSIO_TOKEN` in its environment. Do not
  add it to the plugin file or to a command-line argument. The watcher
  inherits the environment it is given.

### agy

Use `SessionStart` for initial context and `Stop` for a short turn-boundary
backlog check:

```
Stop (executionNum == 0)
  -> mansio-agent watch --format plain --channels <channels>
       --timeout 10 --interval 1 --session-id <conversationId>
  -> exit 2 (stderr = normalized wake block)
  -> print {"decision":"continue","reason":"<wake block>"}
  -> one more model turn in the same conversation
```

agy hooks are synchronous and default to a 30 s timeout. A 600-3600 s idle
watcher here would block the agent loop for that whole time (or be killed at
the hook timeout), so do not reuse the opencode idle-wake timeout here. Use a
short bounded wait for turn-boundary backlog only. True long-idle wake needs
an ACP client or an external supervisor, not a `Stop` hook. The tested
evidence covers the fixed-reason continuation, not this watcher wrapper.
Treat the wrapper as the next experiment, not as proven.

`Stop` does not provide a true idle wake: it runs when a turn ends. If the
session is already idle, there is no `Stop` event to trigger the hook. ACP
`session/prompt` can wake an idle session, but only an ACP client can drive
it, and agy ignores the client-supplied stdio MCP server.

Because the global MCP config carries no per-session environment, use one
per-install user id for agy rather than trying to mint a per-session MCP
environment. Map the hook's `conversationId` to the Mansio session id for the
hook's own poll; later model-issued tool calls must pass `session_id`
explicitly.

## Unverified and open

- opencode: a watcher that stays armed while the session is busy, and
  concurrent injection into a TUI-owned session. The verified path used a
  headless `opencode serve` session.
- opencode: http/sse MCP through ACP. Only the stdio rejection was tested.
- opencode: long idle beyond the watcher timeout with no subsequent idle
  event; the prototype does not cover that case.
- agy: a `Stop` hook that runs `mansio-agent watch` and returns its block as
  the continuation reason. Only a fixed reason was tested.
- agy: the global hook path. Only project `.agents/hooks.json` is verified;
  `~/.gemini/config/hooks.json` did not exist here and is not claimed.
- agy: per-session MCP `env` through ACP. The stdio entry is accepted but the
  server is not loaded.
- agy: true idle wake. `Stop` is turn-boundary only; an ACP client would be
  required for a session that is already idle.
- `mansio-agent watch` has no `agy` format and no `agy-stop` helper. The
  prototype uses `--format plain`; a dedicated format would need a new
  implementation.
- The example plugin `wake-plugin.js` has no automated test; its evidence is
  the manual probe above.

## Evidence hygiene

Probe files were kept under `/tmp/wake-opencode`. The earlier, inconclusive
attempt created one probe channel on the shared server; the full-chain test
used a throwaway no-auth server with a temporary SQLite file under `/tmp`, so
the shared server's message data was not changed beyond that probe channel.
Tokens were not printed; the ACP probe redacts `MANSIO_TOKEN`. Session
identifiers above are from the throwaway probes and are not credentials.
