# Codex Native Idle Wake

Status: **verified** against `codex-cli 0.162.1` on 2026-12-05. This note
records the host behavior, the real idle-wake probes, the MCP session handoff,
and the minimal prototype in
[`examples/adapters/codex-cli/`](../examples/adapters/codex-cli/).

The runtime-neutral matrix in `docs/AGENT_ENTRY.md` A5/A7 declares Codex
`verified`. This note supplies the evidence and the opt-in installer path:
`mansio-agent install --runtime codex --experimental-stop-hook` writes the
managed `Stop` entry. The flag name is retained for compatibility; a default
Codex install still writes only the `SessionStart` poll hook. The
`--experimental-stop-hook` name does not mean the mechanism is unverified.

## Verdict

**Verified on Codex CLI 0.162.1.** Codex can be woken from an idle interactive
session without tmux and without a PTY supervisor:

1. an `async` `Stop` hook runs `mansio-agent codex-stop-hook` after each turn;
2. when the watcher consumes a Mansio message, the hook calls
   `codex queue --thread <session_id> --message "<fixed wake prompt>"`;
3. `codex queue` starts a new turn in the same live session.

The T67 live probe (2026-12-05) exercised this end to end in a throwaway
`CODEX_HOME` and a throwaway Mansio server: one `Stop` hook consumed a
message, one queued turn started, the next `Stop` re-armed, a 15 s idle window
produced no duplicate turn, and shutdown left no hook or MCP child process.
The same probe verified implicit MCP session resolution: a directed DM
addressed to the Codex session was readable through `mansio_read` with no
explicit `session_id`.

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

- **Observed on 0.162.1** (probes 1-8): the event sequence in a TUI, the
  absence of `Stop` in `codex exec`, the `Stop` payload shape, async exit 2
  not starting a turn, `codex queue` starting a turn, two Stop->queue cycles,
  `codex exec resume` as a headless-only continuation, the trimmed MCP child
  environment, the pid-keyed session handoff, and one live T67 Stop->queue
  wake with no wake loop.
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

### 7. MCP child environment: no session variables

A throwaway `CODEX_HOME` registered an MCP stdio child that dumped its
environment at startup. The parent Codex process was started with
`CODEX_SESSION_ID`, `CODEX_THREAD_ID`, `MANSIO_SESSION_ID`, and
`CLAUDE_CODE_SESSION_ID` all unset, so any value at the child would have
come from Codex itself.

```bash
env -u CODEX_SESSION_ID -u CODEX_THREAD_ID -u MANSIO_SESSION_ID \
    -u CLAUDE_CODE_SESSION_ID CODEX_HOME=/tmp/t67-probe/home \
    codex exec --dangerously-bypass-hook-trust --skip-git-repo-check \
    "Reply with exactly PROBE-OK and do not use tools."
```

The MCP child's complete environment name list was:

```
HOME LANG LC_ALL LOGNAME PATH PROBE_MARKER SHELL TERM USER
```

Every session variable was absent, including `CODEX_SESSION_ID`,
`CODEX_THREAD_ID`, `MANSIO_SESSION_ID`, `CLAUDE_CODE_SESSION_ID`, and even
`CODEX_HOME`. The MCP `initialize` request carried only `clientInfo` for
`codex-mcp-client`; it had no thread id in `_meta`. The child was a direct
child of the Codex process.

The `SessionStart` hook, by contrast, received:

```json
{
  "hook_event_name": "SessionStart",
  "session_id": "01a24880-419c-79a1-9ee7-1d16bf11ade2",
  "cwd": "/tmp/t67-probe/ws",
  "transcript_path": "/tmp/t67-probe/home/sessions/...jsonl",
  "source": "startup"
}
```

The hook process's parent pid was the Codex process. The hook environment
contained `CODEX_HOME` but no session variables. This is the basis for the
handoff: the host tells hooks the thread id, and only the process ancestry
connects the hook to the MCP child.

### 8. Session handoff design

`mansio_client/codex_session.py` implements the handoff.

- The `SessionStart` hook (`mansio-agent poll --format codex`) and the `Stop`
  hook write a record under
  `~/.local/state/mansio/codex-sessions/<workspace-digest>/<hook-parent-pid>.json`.
  The filename is the first pid left after the chain is trimmed to the Codex
  process; it is the hook's parent pid, not necessarily the Codex pid itself.
  `MANSIO_CODEX_STATE_DIR` overrides the root; it must be an absolute path and
  both sides must see the same value. The file is mode 0600 and is replaced
  atomically.
- The record holds `session_id`, the absolute `cwd`, `written_at`, and the
  hook's process chain: pid plus `/proc/<pid>/stat` field 22 (process start
  time) and comm. The chain stops at the nearest process whose `comm` contains
  `codex`, so an outer Codex session cannot match the record of a session
  nested inside it.
- Records are accepted only while fresh: both `written_at` and the file mtime
  must be within seven days, and `written_at` cannot be far in the future. The
  file must be a regular file owned by the current user with no group/other
  permission bits.
- The MCP child walks its own ancestor chain and takes the nearest recorded
  pid. The start time rejects pid reuse. Two sessions in one workspace have
  different Codex pids and cannot cross over. If equal-depth records map to
  different sessions, the newest `written_at` wins; an exact tie is ambiguous
  and returns `None`. The resolver never guesses.
- Resolution is lazy. Codex starts the MCP child before the SessionStart hook
  completes, so a startup-only lookup misses the file. The first delivery
  tool call (`mansio_read`, `mansio_poll`, `mansio_wait`,
  `mansio_check_unread`, `mansio_heartbeat`, `mansio_dm_read`) retries once
  the hook has written it; a positive result is cached for the process.
- An explicit `--session-id`/`MANSIO_SESSION_ID` or a runtime session
  variable wins over the handoff. Under Codex, an operator override must be
  written into the MCP server's `env` block: a shell export is trimmed from
  the MCP child.
- Records older than 7 days are pruned on the next write and ignored on read.
  On a platform without `/proc`, start times are unavailable, so matching is
  restricted to the current workspace digest and requires the record's `cwd`
  to equal the current workspace; Linux keeps the broader ancestor-chain
  search because the start time makes pid reuse exact.

Limits: the SessionStart hook is required for implicit scoping. If it is
missing or the MCP child's `HOME` differs from the hook's, the handoff misses
and the MCP uses the user-level session. A wrapper that keeps its own process
name instead of `codex` makes the chain trim fall back to the full ancestry;
matching remains fail-safe (it may return `None`) rather than crossing
sessions.

### 9. T67 live conformance (2026-12-05)

Environment, all throwaway:

- `HOME=/tmp/t67-live/home`,
  `CODEX_HOME=/tmp/t67-live/home/.codex`;
- workspace `/tmp/t67-live/ws`;
- `mansio serve --db /tmp/t67-live/mansio.db --http 127.0.0.1:60093
  --admin-port 50009 --no-ui` (no dev instance, no port 8742);
- `codex-cli 0.162.1` TUI in tmux, launched with
  `--dangerously-bypass-hook-trust`;
- hooks written by `mansio-agent install --runtime codex --scope user
  --experimental-stop-hook`; the MCP env was pinned to the worktree with
  `PYTHONPATH` because Codex trims the child environment.

The SessionStart hook wrote the handoff for Codex pid 2333080:

```json
{"session_id": "01a2488b-97fb-7550-bbb8-9717586b4300",
 "cwd": "/tmp/t67-live/ws",
 "pids": [{"pid": 2333080, "start": 23498372, "comm": "codex"}],
 "version": 1}
```

Turn sequence from the rollout:

```
01a2488b-bb69-7390-a23f-02a8fd6c570c  user
01a2488c-33aa-7e82-b291-e6609b10097f  queue   # Stop hook wake
01a2488c-a8d9-7541-9b4a-faf5d7711c05  queue   # manual directed-DM probe
```

1. The first turn ended; the managed `Stop` hook armed. The installed entry
   is `timeout: 600`; the handler's watcher default is 590 s.
2. A message was published to `#t67` (`01a2488c-15af-7000-0865-37b13bc0e852`).
   The hook consumed it, exited, and `codex queue` started turn 2 with
   `turn_trigger: queue`. The model read `#t67` through `mansio_read`. The
   next `Stop` re-armed.
3. A directed DM `01a2488c-8aeb-7000-0859-a8f6a34bcff7` was addressed to
   `dm:t67-probe-sender:codex-t67:01a2488b-97fb-7550-bbb8-9717586b4300`.
   A manual `codex queue` started turn 3. `mansio_read` returned
   `DIRECTED-T67-IMPLICIT-OK-v2` with no explicit `session_id`; the same read
   with a user-level session returns HTTP 403, so this proves the implicit
   resolution.
4. After turn 3 the `Stop` hook re-armed. A 15 s idle window produced no
   fourth turn: 3 starts, 3 completions, no wake loop.
5. The wake hook lived about 8 s; the re-armed hook was observed alive for
   more than 50 s, below the 590 s watcher and 600 s host limits.
6. `/quit` ended the TUI. No `codex`, `mansio-mcp`, or
   `mansio-agent codex-stop-hook` process remained.

The manual turn 3 is not part of the wake proof; it isolates the implicit
session proof. The wake proof is step 2, where only the `Stop` hook caused
the queued turn.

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
| Session scoped | `Stop.session_id` becomes `--session-id`; the watcher uses `_system:cursors:<user>:<session>`. The MCP child resolves the same session from the SessionStart handoff (T67 probe: directed-DM read with no explicit argument). |
| One wake | The watcher holds the existing one-watcher lock and consumes one pull; a second concurrent `Stop` watcher exits instead of double-delivering. T67 observed exactly one queued turn per message. |
| One cursor advance | `mansio-agent watch` pulls once and exits 2; the next turn re-arms it. T67's `user_cursors` row advanced to the consumed message id. |
| Backlog | The watcher consumes from the persisted cursor. On first arm it can deliver unread messages since the cursor; `--arm-at-head` (merged in #462) would skip them, but the installer handler and example do not pass it. Until `SessionStart` or another poll advances the cursor, backlog replay is possible. The wake prompt therefore tells the agent to read history. |
| No secrets in argv | `codex queue --message` receives a fixed prompt, never the consumed payload. The payload is fetched by the agent through `mansio_read` history. Tested in the example suite. |
| Failure visible | `[inferred]` Watcher failures exit non-zero; a failed `codex queue` logs the thread id and exits 1. The handler and script paths are exercised by tests, not by a live Codex failure probe. |
| No stable MCP change | The 14 stable MCP tool names and required arguments are unchanged. Implicit session resolution is internal and can still be overridden per call. |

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
- Implicit MCP session scoping under Codex requires the managed
  `SessionStart` poll hook. Without it, or if the MCP child's `HOME` differs
  from the hook's, the handoff misses and the MCP stays user-level; pass
  `session_id` explicitly or put `MANSIO_SESSION_ID` in the MCP `env` block.
- A shell export of `MANSIO_SESSION_ID` reaches the hook but not the MCP
  child, because Codex trims the child environment. Put it in the MCP server's
  `env` block when it must override the thread id.
- The handoff uses `/proc` for exact pid/start matching. Without `/proc` it
  restricts matching to the current workspace digest and requires `cwd`
  corroboration; an unusual wrapper whose process name does not contain
  `codex` keeps the full ancestry and matching stays fail-safe.
- The `--dangerously-bypass-hook-trust` flag was used for the T67 live probe,
  so Codex's `/hooks` trust-review step itself was not exercised. A normal
  install still needs that review before the hook runs.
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
