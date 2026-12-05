# Codex Native Idle Wake

Status: spike, verified against `codex-cli 0.162.1` on 2026-12-05. This note
corrects the earlier assumption that Codex has no per-turn `Stop` event. It
records the host behavior, a real idle-wake test, and the minimal prototype in
[`examples/adapters/codex-cli/`](../examples/adapters/codex-cli/).

## Verdict

**Native.** Codex CLI 0.162.1 can be woken from an idle interactive session
without tmux and without a PTY supervisor:

1. an `async` `Stop` hook runs `mansio-agent watch` after each turn;
2. when the watcher consumes a Mansio message, the hook calls
   `codex queue --thread <session_id> --message "<fixed wake prompt>"`;
3. `codex queue` starts a new turn in the same live session.

Two details matter:

- Codex's handler field is `async`, not Claude Code's `asyncRewake`. Codex does
  not have `asyncRewake`.
- An async hook that exits 2 does **not** start a turn. Codex documents that
  finishing a background hook does not start a new turn; the turn must be
  started by `codex queue` (or by a synchronous `Stop` hook that keeps the turn
  open).

`mansio-agent run codex` does not exist in the current CLI. A PTY-owning
supervisor is not needed: `codex queue` is a first-party, non-interactive
injection command that targets the live thread.

## What Codex 0.162.1 provides

`codex --version` reports `codex-cli 0.162.1`.

The generated app-server schema and the official hooks page list these events:

```
PreToolUse  PermissionRequest  PostToolUse  PreCompact  PostCompact
UserPromptSubmit  SubagentStart  SubagentStop  Stop  SessionStart
SessionEnd  Interrupt
```

The command-handler schema has `async: bool`, `timeoutSec`, and `command`.
There is no `asyncRewake` field.

`Stop` receives the same identity fields as other hooks:

```json
{
  "session_id": "01a2465c-e055-73b1-b8c9-79f8960fd981",
  "turn_id": "01a2465c-e0c2-72b2-998d-3e98940b06f4",
  "transcript_path": "...",
  "cwd": "/workspace",
  "hook_event_name": "Stop",
  "model": "deepseek-v4.1-flash",
  "permission_mode": "bypassPermissions",
  "stop_hook_active": false,
  "last_assistant_message": "TUI-OK2"
}
```

`session_id` is the Codex thread id. `codex queue --thread` accepts that same
id.

## Evidence

The probes used a private `CODEX_HOME` so the user's real hooks were not
modified. Tokens and message content are omitted.

### 1. Hook events actually fire

A `codex exec` session with `SessionStart`, `UserPromptSubmit`, `Stop`,
`SessionEnd`, `SubagentStart`, and `SubagentStop` probes logged:

```
13:18:22  SessionStart        source=startup
13:18:22  UserPromptSubmit    turn_id=01a2465b-09c3-...
13:18:26  SessionEnd          reason=other
```

`Stop` did not run in non-interactive `codex exec`. In an interactive TUI the
same configuration logged `SessionStart`, `UserPromptSubmit`, and then:

```
13:20:26  Stop  turn_id=01a2465c-e0c2-...  stop_hook_active=false
```

`SessionEnd` did not run at the end of a turn; in the non-interactive probe it
ran when the process ended. `SubagentStart`/`SubagentStop` are subagent events;
they are not a main-thread turn boundary (docs; the probe did not run a
subagent).

### 2. Async `Stop` exit 2 is not a wake

The async `Stop` hook was started at 13:20:26. It was told to exit 2 at
13:20:45 with a stderr message. No new `UserPromptSubmit`, no new turn id, and
no new assistant message appeared. The TUI stayed idle.

This matches the Codex hooks reference: background hook completion "doesn't
start a new turn"; output is delivered at the next turn. `asyncRewake`
semantics do not apply.

### 3. `codex queue` wakes an idle TUI

The same TUI was idle after the 13:20:26 turn. A separate process ran:

```bash
codex queue --thread 01a2465c-e055-73b1-b8c9-79f8960fd981 \
  --message "Reply with exactly QUEUE-WAKE and do not use tools."
```

At 13:21:41 the live TUI logged a new `UserPromptSubmit` with a new turn id,
and the model replied `QUEUE-WAKE`. `Stop` ran again at 13:21:44. The session
had been idle for about 75 seconds; no terminal input was sent.

### 4. Async `Stop` -> `codex queue` -> new turn

The final probe used the prototype wrapper. The first turn ended at 13:23:07;
the async `Stop` hook started `mansio-agent watch` and waited. At 13:23:31 an
external trigger stood in for a Mansio message. The hook called `codex queue`
at 13:23:32 and exited 0. The same TUI started a new turn, replied
`HOOK-QUEUE-OK`, and ran `Stop` again at 13:23:36.

This is the native idle-wake path. The wake prompt is fixed; no Mansio payload
is passed through argv.

### 5. `codex exec resume` is a headless fallback

```bash
codex exec resume <session-id> "Reply with exactly RESUME-OK and do not use tools."
```

returned `RESUME-OK` and appended a turn to the stored session. It ran in a
separate non-interactive process; it did not start a turn in the live TUI. It
is usable by a watcher that only needs a headless worker, not by one that must
wake the existing interactive session.

## Prototype

[`stop-queue-wake.sh`](../examples/adapters/codex-cli/stop-queue-wake.sh) reads
the `Stop` payload, resolves `session_id`, runs the existing watcher, and calls
`codex queue` only when the watcher exits 2:

```bash
mansio-agent watch --format codex --session-id "$session_id" \
  --timeout "${MANSIO_WAKE_TIMEOUT:-600}"
```

[`hooks-idle-wake.json`](../examples/adapters/codex-cli/hooks-idle-wake.json)
shows the hook entry. The hook must set `"async": true` and a `timeout` larger
than the watcher timeout.

## Contract mapping

| Requirement | How this path meets it |
| --- | --- |
| Session scoped | `Stop.session_id` becomes `--session-id`; the watcher uses `_system:cursors:<user>:<session>`. |
| One wake | The watcher holds the existing one-watcher lock and consumes one pull. A second concurrent `Stop` watcher exits immediately instead of double-delivering. |
| One cursor advance | `mansio-agent watch` pulls once and exits 2; the next turn re-arms it. |
| No backlog replay | The watcher consumes from the persisted cursor and the queued prompt is fixed; it does not re-send history. |
| No secrets in argv | `codex queue --message` receives a fixed prompt, never the consumed payload. The payload is fetched by the agent through `mansio_read`/`mansio_check_unread`. |
| Failure visible | Watcher failures exit non-zero; a failed `codex queue` logs the thread id and exits 1. |
| No stable MCP change | The 14 stable MCP tool names and required arguments are unchanged. |

## Limitations

- The queued prompt is a normal user turn. It is visible in the transcript and
  does not carry the consumed message text; the agent must call a read tool.
- `codex queue` must run with the same `CODEX_HOME` as the live session. A
  queue call from a different `CODEX_HOME` failed with
  `no rollout found for thread id`; the hook inherits the session's environment,
  so this is automatic for the hook path.
- The session must still be live for an immediate wake. A queue call to a
  closed session was accepted and should be processed on the next
  `codex resume`; that replay path was not exercised here **[unverified]**.
- The watcher is at-most-once. If Codex cancels the background hook after the
  pull but before the queue call, those messages are consumed but not shown.
  Use the queue API for work that needs at-least-once delivery.
- Codex cancels unfinished background hooks when the session ends.
- The default hook timeout is 600 s. Raise both the hook `timeout` and
  `MANSIO_WAKE_TIMEOUT` to keep a watcher armed for a longer idle window. The
  example uses 86400 s / 86390 s, matching the current Claude runbook. The
  24 h hook timeout was accepted and its Stop hook started; the 86390 s
  watcher was not run to expiry.
- New hooks require Codex's `/hooks` trust review. `--dangerously-bypass-hook-trust`
  exists for automation but should not be used for normal operation.
- This is a 0.162.1 result. Older Codex versions may not have `Stop` or
  `codex queue`; verify with `codex --version` and `codex queue --help`.

## Reproduction

No Mansio token is needed to reproduce the host behavior:

```bash
codex --version
codex queue --help
codex app-server generate-json-schema --out /tmp/codex-schema
rg '"Stop"|"UserPromptSubmit"|"async"' /tmp/codex-schema/codex_app_server_protocol.schemas.json
```

For a real wake test, start an interactive session, wait for a turn to end,
then from another shell run `codex queue --thread <session_id> --message ...`
with the same `CODEX_HOME`. The expected result is a new `UserPromptSubmit`
and a new assistant turn in the original TUI.

## Sources

- Codex hooks reference: <https://learn.chatgpt.com/docs/hooks>
- Codex CLI 0.162.1, local probe on 2026-12-05
- App-server schema generated by `codex app-server generate-json-schema`
