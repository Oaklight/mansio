# Codex Native Idle Wake

Status: **experimental** spike, probed against `codex-cli 0.162.1` on
2026-12-05. This note corrects the earlier assumption that Codex has no
per-turn `Stop` event. It records the host behavior, the real idle-wake probes,
and the minimal prototype in
[`examples/adapters/codex-cli/`](../examples/adapters/codex-cli/).

The runtime-neutral matrix in `docs/AGENT_ENTRY.md` A5/A7 now declares Codex
`experimental` (merged in #462). This note supplies the evidence behind that
status and the opt-in installer path:
`mansio-agent install --runtime codex --experimental-stop-hook` writes the
managed `Stop` entry. A default Codex install still writes only the
`SessionStart` poll hook. Several limits below are not probed.

## Verdict

**Experimental.** Codex CLI 0.162.1 can be woken from an idle interactive
session without tmux and without a PTY supervisor:

1. an `async` `Stop` hook runs `mansio-agent watch` after each turn;
2. when the watcher consumes a Mansio message, the hook calls
   `codex queue --thread <session_id> --message "<fixed wake prompt>"`;
3. `codex queue` starts a new turn in the same live session.

Two successful async-`Stop` -> `codex queue` cycles were observed in one TUI
session (probe 4). The path is opt-in wired into the installer; without
`--experimental-stop-hook`, a Codex peer still uses only the SessionStart poll
hook.

Two details matter:

- Codex's handler field is `async`, not Claude Code's `asyncRewake`. Codex does
  not have `asyncRewake` (schema-derived; not a runtime probe).
- An async hook that exits 2 does **not** start a turn. Codex documents that
  finishing a background hook does not start a new turn; the turn must be
  started by `codex queue` (or by a synchronous `Stop` hook that keeps the turn
  open). Probe 2 confirms the exit-2 half.

`codex queue` is a first-party, non-interactive injection command that targets
the live thread. A PTY-owning supervisor is not needed.

**Scope.** Codex `Stop` fires in the interactive TUI. `codex exec` did not emit
`Stop` in probe 1. Do not use this path as a `codex exec` wake.

## What Codex 0.162.1 provides

Unless marked observed, this section is schema- or documentation-derived.

`codex --version` reports `codex-cli 0.162.1`.

The generated app-server schema and the official hooks page list these events:

```
PreToolUse  PermissionRequest  PostToolUse  PreCompact  PostCompact
UserPromptSubmit  SubagentStart  SubagentStop  Stop  SessionStart
SessionEnd  Interrupt
```

The command-handler schema has `async: bool`, `timeoutSec`, and `command`.
There is no `asyncRewake` field. The documented default hook timeout is 600 s.

`Stop` receives the same identity fields as other hooks (payload observed in
probe 1):

```json
{
  "session_id": "01a2465c-e055-73b1-b8c9-79f8960fd981",
  "turn_id": "01a2465c-e0c2-72b2-998d-3e98940b06f4",
  "transcript_path": "...",
  "cwd": "/home/pding/projects/mansio",
  "hook_event_name": "Stop",
  "model": "deepseek-v4.1-flash",
  "permission_mode": "bypassPermissions",
  "stop_hook_active": false,
  "last_assistant_message": "TUI-OK2"
}
```

`session_id` is the Codex thread id. `codex queue --thread` accepts that same
id.

## Evidence provenance

- **Observed on 0.162.1** (probes 1-5): the event sequence in a TUI, the
  absence of `Stop` in `codex exec`, the `Stop` payload shape, async exit 2
  not starting a turn, `codex queue` starting a turn, two Stop->queue cycles,
  and `codex exec resume` as a headless-only continuation.
- **Schema/doc-derived, not re-probed**: the complete event list, the `async`
  field, the 600 s default timeout, the `/hooks` trust review, Codex's
  "finishing a background hook does not start a turn" wording,
  "cancels unfinished background hooks at session end", and the
  `SubagentStart`/`SubagentStop` semantics.
- **Inferred from the shared Mansio watcher contract, not probed under Codex**:
  the one-watcher lock, one cursor advance per wake, failure visibility, and
  payload reachability through `mansio_read`. These rows are marked
  `[inferred]` below.

## Evidence

The probes used a private `CODEX_HOME` (`/tmp/codex-home-probe-t3`) so the
user's real hooks were not modified. Tokens and message content are omitted.

### 1. Hook events actually fire

Command (prompt text from the probe log):

```bash
CODEX_HOME=/tmp/codex-home-probe-t3 codex exec \
  --dangerously-bypass-hook-trust \
  "Reply with exactly PROBE-OK3 and do not use tools."
```

Exec session `01a2465b-097a-7b11-aaa7-3b1de910a885` logged:

```
13:18:22  SessionStart        source=startup
13:18:22  UserPromptSubmit    turn_id=01a2465b-09c3-7ed0-b882-4e685d51b15d
13:18:26  SessionEnd          reason=other
```

`Stop` did not run in non-interactive `codex exec`. In an interactive TUI the
same configuration logged `SessionStart`, `UserPromptSubmit`, and then:

```
13:20:26  Stop  turn_id=01a2465c-e0c2-72b2-998d-3e98940b06f4  stop_hook_active=false
```

TUI session: `01a2465c-e055-73b1-b8c9-79f8960fd981`.

`SessionEnd` did not run at the end of a turn; in the non-interactive probe it
ran when the process ended. `SubagentStart`/`SubagentStop` are subagent events;
they are not a main-thread turn boundary (doc-derived; no subagent probe).

### 2. Async `Stop` exit 2 is not a wake

The probe hook was registered as:

```json
{"type": "command", "command": "/tmp/codex-hook-probe-t3/stop_wake.sh", "timeout": 40, "async": true}
```

The hook started at 13:20:26. It was triggered at 13:20:45 by creating
`/tmp/codex-hook-probe-t3/trigger`; it wrote a stderr message and exited 2.
No new `UserPromptSubmit`, no new turn id, and no new assistant message
appeared. The TUI stayed idle.

This matches the Codex hooks reference: background hook completion "doesn't
start a new turn"; output is delivered at the next turn. `asyncRewake`
semantics do not apply.

### 3. `codex queue` wakes an idle TUI

The same TUI was idle after the 13:20:26 turn. A separate process ran:

```bash
CODEX_HOME=/tmp/codex-home-probe-t3 codex queue \
  --thread 01a2465c-e055-73b1-b8c9-79f8960fd981 \
  --message "Reply with exactly QUEUE-WAKE and do not use tools."
```

At 13:21:41 the live TUI logged a new `UserPromptSubmit` with turn
`01a2465e-189c-7963-8943-feac439ce709`, and the model replied `QUEUE-WAKE`.
`Stop` ran again at 13:21:44. The session had been idle for about 75 seconds;
this is one sample, not a latency bound. No terminal input was sent.

### 4. Async `Stop` -> `codex queue` -> new turn, twice

The final probe used the prototype wrapper. The first turn ended at 13:23:07;
the async `Stop` hook started `mansio-agent watch`. The first trigger stood in
for a Mansio message, the hook called `codex queue` at 13:23:07 and exited 0,
and the same TUI started a new turn (`01a2465f-7d21-7bf2-b02e-7171b8de166b`),
replied `HOOK-QUEUE-OK`, and ran `Stop` again at 13:23:16.

A second trigger at 13:23:31 queued another message at 13:23:32; the TUI
started another turn, replied `HOOK-QUEUE-OK`, and ran `Stop` at 13:23:36.

TUI session: `01a2465f-565b-71d1-907d-cc435ba87e42`.
First turn: `01a2465f-56c7-7970-b145-c29e37e5438c`.
Queued message ids from `queue.log`:
`01a2465f-6a2c-7721-a966-e3040348248e` and
`01a2465f-c812-7330-b45c-6b217a3f4ba4`.

Thus there were two successful async-Stop -> queue cycles in this session, not
one.

This is the native idle-wake path. The wake prompt is fixed; no Mansio payload
is passed through argv.

### 5. `codex exec resume` is a headless fallback

```bash
codex exec resume 01a2465b-097a-7b11-aaa7-3b1de910a885 \
  "Reply with exactly RESUME-OK and do not use tools."
```

returned `RESUME-OK` and appended a turn to the stored session. It ran in a
separate non-interactive process; it did not start a turn in the live TUI. It
is usable by a watcher that only needs a headless worker, not by one that must
wake the existing interactive session.

### 6. Long-timeout probe

TUI session `01a24666-22cd-7702-b54c-9c3ccd17e3d6` ran with a `Stop` hook
`{"timeout": 86400, "async": true}`. The hook started at 13:30:32, and the
probe wrapper's own 60 s loop ended at 13:31:32. The 86400 s host timeout was
accepted, but the watcher was not run to expiry. Survival past the documented
600 s default was **not tested**; treat longer values as configured, not
proven.

## Installer and prototype

The opt-in installer form is:

```bash
mansio-agent install --runtime codex --experimental-stop-hook \
  --url "$MANSIO_URL" --id "$MANSIO_USER_ID"
```

It writes the MCP server, the unchanged `SessionStart` poll hook, and one
managed Codex `Stop` entry to `~/.codex/hooks.json` (or the project
`.codex/hooks.json` with `--scope project`):

```json
{
  "type": "command",
  "command": "mansio-agent codex-stop-hook",
  "timeout": 600,
  "async": true
}
```

The `mansio-agent codex-stop-hook` handler reads the Stop JSON from stdin,
takes `session_id` from it (a null or missing id is a no-op), and runs the
existing watcher for 590 s by default. It calls `codex queue` only when the
watcher exits 2. Neither the token nor message content enters the hook command
or the queued prompt. The installer reapply collapses duplicate managed Stop
entries and leaves foreign hooks alone; uninstall removes only this marker.
`MANSIO_WAKE_TIMEOUT` can override the watcher timeout below the host limit,
and `MANSIO_CHANNELS` limits the watched channels.

The original prototype remains available for manual inspection.
[`stop-queue-wake.sh`](../examples/adapters/codex-cli/stop-queue-wake.sh) reads
the `Stop` payload, resolves `session_id`, runs the existing watcher, and calls
`codex queue` only when the watcher exits 2:

```bash
mansio-agent watch --format codex --session-id "$session_id" \
  --timeout "${MANSIO_WAKE_TIMEOUT:-600}"
```

[`hooks-idle-wake.json`](../examples/adapters/codex-cli/hooks-idle-wake.json) is
a Stop-only fragment. Merge it into an existing `hooks.json`; do not replace
the `SessionStart` hook. The hook must set `"async": true` and a `timeout`
larger than the watcher timeout. The example uses 590 s / 600 s; a longer
window is possible but unverified past 600 s.

The default wake prompt tells the agent to use `mansio_read` on its subscribed
channels. It does not use `mansio_check_unread`, because the watcher advances
the cursor before the queued turn starts.

## Contract mapping

Rows marked `[inferred]` follow the shared watcher/Operations contract but were
not observed under Codex.

| Requirement | How this path meets it |
| --- | --- |
| Session scoped | `Stop.session_id` becomes `--session-id`; the watcher uses `_system:cursors:<user>:<session>`. |
| One wake | `[inferred]` The watcher holds the existing one-watcher lock and consumes one pull. A second concurrent `Stop` watcher exits immediately instead of double-delivering. |
| One cursor advance | `[inferred]` `mansio-agent watch` pulls once and exits 2; the next turn re-arms it. |
| Backlog | The watcher consumes from the persisted cursor. On first arm it can deliver unread messages since the cursor; `--arm-at-head` (merged in #462) would skip them, but the installer handler and example do not pass it. Until `SessionStart` or another poll advances the cursor, backlog replay is possible. The wake prompt therefore tells the agent to read history. |
| No secrets in argv | `codex queue --message` receives a fixed prompt, never the consumed payload. The payload is fetched by the agent through `mansio_read` history. Tested in the example suite. |
| Failure visible | `[inferred]` Watcher failures exit non-zero; a failed `codex queue` logs the thread id and exits 1. The handler and script paths are exercised by tests, not by a live Codex failure probe. |
| No stable MCP change | The 14 stable MCP tool names and required arguments are unchanged. |

## Limitations

- Codex `Stop` is **interactive-TUI only**. `codex exec` did not emit `Stop`
  (probe 1), so this is not a headless wake.
- The queued prompt is a normal user turn. It is visible in the transcript and
  does not carry the consumed message text. The watcher advances the cursor, so
  `mansio_check_unread` may show zero; the agent must use `mansio_read` on its
  subscribed channels.
- First arm can replay backlog until `SessionStart` or a poll moves the cursor.
  `--arm-at-head` is available on master since #462, but the installer handler
  and example do not pass it; add it if you want the first arm to skip history.
- `codex queue` must run with the same `CODEX_HOME` as the live session. A
  queue call from a different `CODEX_HOME` failed with
  `no rollout found for thread id`; the hook inherits the session's
  environment, so this is automatic for the hook path. `mansio-agent` writes
  the hook to `~/.codex/hooks.json`; a live session using a different
  `CODEX_HOME` must install or merge the hook there separately.
- The session must still be live for an immediate wake. A queue call to a
  closed session was not exercised here. `codex exec resume` is a headless
  continuation, not a live-TUI wake. **[unverified]**
- The watcher is at-most-once. If Codex cancels the background hook after the
  pull but before the queue call, those messages are consumed but not shown.
  Use the queue API for work that needs at-least-once delivery.
- Codex cancels unfinished background hooks when the session ends
  (doc-derived; not probed).
- The default hook timeout is 600 s (schema/doc-derived). Longer timeout values
  were accepted, but survival past 600 s was not tested. The example uses
  590 s / 600 s; the Claude runbook's 86390 s / 86400 s setting is not proven
  on Codex.
- New hooks require Codex's `/hooks` trust review.
  `--dangerously-bypass-hook-trust` exists for automation but should not be
  used for normal operation.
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
then from another shell run:

```bash
CODEX_HOME=/tmp/codex-home-probe-t3 codex queue \
  --thread <session_id> --message "Reply with exactly WAKE-OK and do not use tools."
```

Use the same `CODEX_HOME` as the live session. The expected result is a new
`UserPromptSubmit` and a new assistant turn in the original TUI.

## Sources

- Codex hooks reference: <https://learn.chatgpt.com/docs/hooks>
- Codex CLI 0.162.1, local probe on 2026-12-05
- App-server schema generated by `codex app-server generate-json-schema`
- Runtime matrix and `--arm-at-head`: merged #462 (`feat/agent-idle-wake`)
