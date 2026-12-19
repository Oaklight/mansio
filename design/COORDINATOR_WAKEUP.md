# Coordinator Wakeup

Status: Claude Code, Codex, opencode, and agy have verified native wake
paths; the installer writes the managed path for each. Verified against Claude
Code 2.1.299, Codex CLI 0.162.1, opencode 1.19.0, and agy 1.5.25 (2026-12-05
and 2026-12-06). This document describes the gap, the host options, the
runtime-neutral contract, and the implementation in `mansio-agent watch`.

## Problem

Mansio is pull-based. A coordinator receives messages when it starts a
session or when it calls a read/poll tool. A `REQUIRES_RESPONSE` message can
therefore sit unread while the coordinator works or while the session is idle;
the cursor records the backlog, but nothing starts a model turn.

The prototype must meet three constraints:

- no change to the 14 stable MCP tool names or required arguments;
- no filtered `poll`/`wait` that advances a shared cursor past non-matching
  messages;
- one watcher per session cursor, so two overlapping `Stop` hooks cannot
  double-deliver. An in-turn `mansio_poll`/`mansio_wait` still shares that
  cursor; if it consumes a message at the same time as the watcher, both can
  show it. Duplicate delivery is possible and listed under *Failure modes and
  latency*.

## Runtime-neutral contract and matrix

The wake *effect* is the same for every runtime: a message starts one turn in
an idle session within a declared bound, with the message id, channel, sender,
and payload reachable. The mechanism differs and must be evidence-backed.

| Runtime | Status | Mechanism and evidence (2026-12-06) |
| --- | --- | --- |
| Claude Code | `verified` | Managed `Stop` + `asyncRewake` running `mansio-agent watch`; manually observed on tester1/tester2. Installer writes it unless `--no-wake` is passed. |
| Codex | `verified` | `Stop` hook with an `async` handler (not `asyncRewake`) running `mansio-agent codex-stop-hook` -> `mansio-agent watch` -> `codex queue --thread <session_id> --message <fixed prompt>`. Exit 2 alone does not start a turn. Live TUI conformance on `codex-cli 0.162.1` (2026-12-05): one hook-injected queued turn, no wake loop after 15 s idle, clean shutdown, and implicit MCP session from the SessionStart handoff. The managed handler is installed by default with `mansio-agent install --runtime codex`; `--no-wake` omits it, and `--experimental-stop-hook` is a retained alias. |
| opencode | `verified` | Managed plugin on `session.idle` -> `mansio-agent watch --session-id <opencode sessionID>` -> `client.session.prompt` on exit 2. Live probe on opencode `1.19.0` (2026-12-06) observed a peer message consumed by the watcher and a new model turn containing it. Headless `opencode serve`; TUI injection and idle beyond the watcher timeout remain unverified. |
| agy | `verified` | Managed `Stop` handler -> `mansio-agent agy-stop-hook` -> `mansio-agent watch` -> `{"decision":"continue","reason":...}`. The handler waits only when `executionNum == 0` and the turn ended cleanly. Live probe on agy `1.5.25` (2026-12-06) exercised project and user hook paths and produced a second turn with the peer message. Turn-boundary only; an already-idle session has no `Stop` event. |
| generic | `experimental` | `mansio-agent watch` plus a PTY/tmux supervisor; the host does no turn injection. |

A runtime is `verified` only after its wake path passes conformance:
install/uninstall idempotence, normalized payload, session-scoped delivery,
one wake per message, first-arm backlog skip, and a visible failure for a
host that is not `verified`. `mansio-agent doctor <runtime>` reports the
declared status.

## Host options

| Path | What it can do | Limit |
| --- | --- | --- |
| `SessionStart` hook | Injects `additionalContext` before the first prompt on startup, resume, clear, or compact. | Runs only at session boundaries; it cannot see a mid-session message. |
| `UserPromptSubmit` hook | Injects `additionalContext` alongside a prompt, or blocks the prompt. | A user or host event must submit a prompt; it does not create a turn on its own. |
| `Stop` hook, synchronous | Returns `decision: "block"` or `additionalContext` to keep the turn working. | Holds every turn open for the hook's duration. |
| `Stop` hook, `asyncRewake` | Runs after the turn in the background and wakes an idle session on exit code 2; stderr becomes the system reminder. | The host enforces the hook timeout; a stopped session cannot be woken. |
| `Stop` hook, Codex `async` | Runs after the turn in the background; the hook runs `mansio-agent watch` and then `codex queue --thread <session_id>` to start a new turn. | Exit 2 alone does not start a turn; Codex applies its hook timeout and `/hooks` trust review. |
| `Notification` hook | Runs when the host emits a notification such as `permission_prompt` or `idle_prompt`. | It reacts to host events, not Mansio traffic, and cannot inject a new Mansio message into a turn. |
| Standard MCP notification | A server can send `notifications/message` to an MCP client. | Claude Code channels use a separate, research-preview contract; a normal MCP notification does not start a model turn. Codex CLI 0.162.1 does not route inbound MCP notifications into an active interactive session. |
| External notifier | Sends a terminal/desktop/webhook alert. | Wakes a human, not the agent; the agent still waits for a prompt or hook. |

Claude Code's channel contract (`notifications/claude/channel` plus the
`claude/channel` capability) can push events into an idle session. It is a
research-preview feature, needs an allowlisted/development channel and
`--channels`, and is not available with every authentication/provider setup.
It is a good future path, not the phase-1 default.

## Recommendation

Use the existing `SessionStart` poll for initial context, and add a `Stop`
hook with `asyncRewake` that runs:

```bash
mansio-agent watch --format claude --channels coordination,tasks,reviews
```

`mansio-agent install claude-code` now writes that hook by default with a
86390 s watcher timeout, a 86400 s host timeout, and `--arm-at-head`. Pass
`--no-wake` to omit it, or `--wake-channels`/`--wake-timeout` to override.
The executable is configured in exec form so message content never passes
through a shell. A complete Claude Code settings fragment is shown in
[`examples/adapters/claude-code/settings.json`](../examples/adapters/claude-code/settings.json).

Lifecycle:

1. A turn ends and Claude Code starts the `Stop` hook in the background.
2. `mansio-agent watch` resolves the session from the hook JSON on stdin,
   takes a local one-watcher lock for `(user_id, session_id)`, and starts an
   unfiltered pull loop.
3. When a message arrives, the watcher prints a bounded, control-character-
   escaped context block to stderr and exits 2.
4. Claude Code shows that block as a system reminder and wakes the session.
5. If no message arrives before the timeout, the watcher exits 0. The next
   `Stop` event re-arms it.

The host-level timeout must be larger than the watcher's `--timeout`; the
example uses 600 seconds at the host and 590 seconds in the watcher. Set a
longer window when a coordinator may sit idle for longer. An unbounded window
is not portable because `asyncRewake` still enforces the hook timeout.

**Operating evidence (2026-12-05).** 590 s watchers expired after about ten
minutes and left idle peers asleep. The manual rollout for the four Claude
peers uses `--timeout 86390` with a hook `timeout` of 86400, scoped to
`--channels dm:claude:<peer>`. Re-arm triggers are the next `Stop` event and
a session restart with `--resume`; nothing re-arms a watcher while the session
is idle and the watcher has expired. A DM to `dm:claude:<peer>` woke two
restarted peers in the rollout check; the other two were not re-verified here
**[unverified]**.

**Scope caveat.** A watcher with `--channels dm:claude:<peer>` wakes only for
that channel. Other senders and channels do not wake the session, and a
message there waits for the next prompt or poll.

**Codex.** Codex CLI 0.162.1 does have a per-turn `Stop` hook, but its handler
field is `async` (not `asyncRewake`) and exit 2 alone does not start a turn.
The path is async `Stop` -> `mansio-agent codex-stop-hook` ->
`mansio-agent watch` -> `codex queue --thread <session_id> --message <fixed
prompt>`. Live TUI conformance on 2026-12-05 observed one hook-injected turn,
no wake loop after 15 s idle, and a clean shutdown; a separate manually queued
turn proved the implicit MCP session. The capability is `verified`. A default
`mansio-agent install codex` writes the managed `mansio-agent codex-stop-hook`
handler next to the SessionStart poll hook; `--no-wake` omits and removes it,
and `--experimental-stop-hook` is a retained alias. Known limits: the same `CODEX_HOME` is
required, a closed session's queued prompt was not exercised, Codex cancels
unfinished background hooks at session end, the T67 probe used
`--dangerously-bypass-hook-trust` so the `/hooks` trust gate itself is unprobed,
and new hooks need `/hooks` trust review. See
[`design/CODEX_NATIVE_WAKE.md`](CODEX_NATIVE_WAKE.md).

**opencode.** opencode 1.19.0 has no `SessionStart` hook, but a plugin receives
`session.idle` with the opencode `sessionID`. `mansio-agent install opencode`
writes a managed plugin to `.opencode/mansio-wake.js` (project) or
`~/.config/opencode/mansio-wake.js` (user), registers it through the `plugin`
tuple with the watcher options, and writes the local MCP entry under `mcp`.
On idle, the plugin starts `mansio-agent watch --format plain --session-id
<sessionID>`; on exit 2 it calls `client.session.prompt` with the escaped wake
block. The live probe on 2026-12-06 observed a peer message arrive, the watcher
exit 2, and a new model turn containing that message. The verified probe used
a headless `opencode serve` session. A TUI-owned session, and a session that
stays idle past the watcher timeout with no later idle event, are not covered.
`--no-wake` omits the plugin. See
[`design/OPENCODE_AGY_WAKE_RESULT.md`](OPENCODE_AGY_WAKE_RESULT.md).

**agy.** agy 1.5.25 runs `Stop` hooks synchronously and supplies
`conversationId`, `executionNum`, `fullyIdle`, and `terminationReason`.
`mansio-agent install agy` writes the user-level MCP config at
`~/.gemini/config/mcp_config.json` and a managed `Stop` handler in the selected
hook scope: project `.agents/hooks.json` or user
`~/.gemini/config/hooks.json`. The handler is
`mansio-agent agy-stop-hook`; it waits only for `executionNum == 0` on a clean
turn, runs a short watcher (20 s by default, below agy's 30 s hook limit), and
prints `{"decision":"continue","reason":...}` only on exit 2. The 2026-12-06
probe verified both hook paths: a peer message reached the watcher and the
conversation produced a second model turn containing it. This is a
turn-boundary wake; if the session is already idle there is no `Stop` event to
trigger it. True idle wake for agy still needs an ACP client or an external
supervisor.

## Cursor and delivery guarantees

- The watcher uses the same session-scoped cursor channel as `mansio_poll`
  and `mansio_wait`: `_system:cursors:<user>:<session>`.
- It polls every selected channel without tag filters. A message is consumed
  by exactly one unfiltered pull, so a filter cannot hide a message while the
  cursor moves past it.
- A local exclusive lock on `(user_id, session_id)` prevents overlapping
  watchers (two `Stop` hooks, or a manual watcher) from keeping stale
  in-memory cursor snapshots and re-delivering the same messages. A second
  watcher exits 3 with a visible message instead of polling. The lock does
  not cover in-turn `mansio_poll`/`mansio_wait` calls, which use the same
  cursor channel.
- `pull` is at-most-once. Exiting 2 is the handoff to the host; the host does
  not return an acknowledgement. If the host kills the process after the pull
  but before it displays stderr, those messages are consumed but not shown.
  Use a queue for work that requires at-least-once delivery.
- `--channels`/`MANSIO_CHANNELS` limits the watcher to named channels. Without
  it, the watcher discovers every non-`_system:` channel and refreshes the
  list periodically. System channels are never polled.
- `--arm-at-head` drains each selected channel to its newest message before the
  watch loop starts and emits nothing. It is one-shot per `(user, session)`:
  a marker in the private watcher state directory prevents later `Stop` events
  from skipping messages that arrive during a turn. The drained messages are
  consumed but remain readable through `mansio_read`; this is an explicit
  at-most-once skip, not a replay guard. The drain counts against `--timeout`;
  if it exhausts the budget, the watcher exits 0 without waiting further.

## Security

- The hook uses exec form (`command` plus `args`) and never interpolates a
  message into a shell command.
- The token comes from `MANSIO_TOKEN` or the installed config; it is never
  printed. Prefer the environment/secret store over `--token`, which is
  visible in a process list.
- Message text is escaped for terminal control characters and capped per
  message before it reaches stderr. It is data shown to the model, not shell
  input.
- The lock directory is private to the local account (`0700`) and the lock
  file is `0600`. The lock is local to the host; it is not a cross-host
  mutual-exclusion primitive.
- The payload can still contain secrets placed there by a sender. Treat the
  channel ACL and sender identity as the trust boundary; the watcher does
  not redact application data.

## Failure modes and latency

| Failure | Result | Mitigation |
| --- | --- | --- |
| No message before timeout | `watch` exits 0; the idle session remains asleep. | Set `timeout` near the expected idle window; the next `Stop` re-arms. |
| Host does not support `asyncRewake` | Claude Code exit 2 does not wake; Codex's `async` hook also ignores exit 2. | Use the verified `Stop` form for that host, or the `SessionStart`/`UserPromptSubmit` poll hooks. |
| `-p` session exits | Claude Code cancels background hooks. | Use an interactive or long-lived session, or the channel path when available. |
| Two hooks overlap | The second watcher cannot acquire the lock and exits 3 with a visible message. | One active watcher; no duplicate between watchers. |
| In-turn poll races the watcher | Both read the same cursor and can show one message twice. With `--arm-at-head`, a concurrent poll can consume a message the drain would otherwise wake on, and a message that arrives during the drain is skipped by the drain's cursor advance. | Accept for phase 1; use the queue when loss matters and the consumer is idempotent. |
| Channel is deleted or unreadable | Watcher warns once and continues with other channels. | Fix ACL/channel names; missing one channel does not stop the loop. |
| Message consumed but stderr not delivered | At-most-once loss. | Use a queue for durable work; the watcher cannot prove host display. |
| Host kills the process mid-poll | Cursor may already have advanced. | Same at-most-once boundary; keep `--interval` small only when needed. |

Observed latency is bounded by the pull interval (default 1 second) plus one
HTTP query and the host's wake/turn startup. In the prototype tests the
watcher consumes and emits within one interval; model startup latency is
host-dependent.

## tmux bridge (experimental, temporary)

For an agent running in a tmux pane with no native idle wake, the optional
`mansio-agent tmux-bridge` (see `docs/AGENT_CLI.md`) watches channels with
read-only queries and types a fixed line into the pane when it is idle. It is
a host adapter, not an MCP or hook path, and it is **not** claimed to match
native wake.

| Contract requirement | tmux bridge |
| --- | --- |
| Session-scoped | Map entry names `(user, session)`; directed DMs must match the session; shares the `watch` lock. |
| Idle wake, bounded latency | Poll interval (default 2 s) + prompt check; busy panes back off to 60 s. Not bounded while the agent is busy. |
| Content reachable | Only channel + message id are typed; the agent calls `mansio_read`. |
| Backlog policy | First arm records the head without waking (at-most-once skip). |
| One wake per message | Local seen state; per-pane rate limit; cursor is not consumed. |
| Failure visible | tmux errors and an unmatched prompt are reported; `doctor tmux` verifies the mapping. |
| Status | `experimental`; requires tmux and an operator-written map. Verified with a fake `tmux` executable and a real tmux pane in tests; not verified against a live Claude/Codex session. |

Failure modes: a prompt pattern that matches a non-empty line can overwrite a
draft; a pane that never matches is never woken (surfaced by `doctor tmux`);
a wake can be spurious when the agent already read the message in-turn, because
the bridge does not consult the agent's cursor.

## Sources

- Claude Code hooks reference: <https://code.claude.com/docs/en/hooks>
- Claude Code channels reference: <https://code.claude.com/docs/en/channels-reference>
- Codex native wake spike and live evidence (PR #461):
  <https://github.com/Oaklight/mansio/pull/461>
- Codex inbound MCP notification request: <https://github.com/openai/codex/issues/15299>

## Not implemented

- Per-filter cursors and tag-filtered wakeups.
- A native Claude channel plugin (`notifications/claude/channel`).
- The `/hooks` trust-review step for the verified Codex async `Stop` ->
  `codex queue` path is still unprobed: the T67 run used
  `--dangerously-bypass-hook-trust`.
- Inbound MCP notification delivery for Codex (native wake uses `codex queue`).
- Changes to the stable MCP tool surface or the admin UI.

## Wake routing and acknowledgement

When a message needs an idle session, try the paths in this order and stop at
the first one that works for that runtime and session:

1. native turn injection: a gated `sendMessage`, `turn/steer` or `turn/start`;
2. hook re-arm: `asyncRewake`, `codex queue`, or a plugin idle handler;
3. local daemon with a socket or queue bridge;
4. scheduled wake or in-agent polling;
5. tmux/PTY `send-keys` typing;
6. `next_turn_only`: a tagged id pointer read at the next prompt.

The tmux bridge stays non-consuming and keeps its draft check. It does not
advance the agent cursor, and it never types into a pane with a non-empty
input line.

An enqueue ACK is not a processed ACK. `turn/started` or an HTTP response only
proves that the host accepted the injection. Only `turn/completed` or an
explicit echo from the agent proves that the message was processed. A delivery
that fails after enqueue stays pending. Never auto-retry side effects on that
failure; a replay may run work twice. Use a queue with explicit ack when the
work needs at-least-once semantics.
