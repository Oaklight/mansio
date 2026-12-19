# Agent communication layer — engineering contract

Source: `docs_arch/index.html` section 11. Base: `master` 691f62a. Branch: `feat/agent-comm-layer`.

The 14-tool stable contract in `docs/AGENT_ENTRY.md` (A2) does not change: tool names and
required parameters stay as they are. This work adds surfaces and routing around it.

## Per-CLI runtime manifest (`mansio_client.agent.config`)

One frozen dataclass per runtime, resolved from the runtime module. Fields:

| field | meaning |
| --- | --- |
| `name` | runtime id (`claude`, `codex`, `opencode`, `agy`, …) |
| `tool_surface` | `mcp` / `cli` / `file` / `native` |
| `mcp` | whether the installer registers `mansio-mcp`; `False` skips registration |
| `hooks_file` | config path written by the installer, or `None` |
| `session_src` | `hook_payload` / `env` / `local_config` |
| `tier_support` | frozenset of natively supported tiers: `steer`, `aside`, `nextTurn` |
| `wake` | `native_turn` / `hook_rearm` / `daemon` / `scheduled` / `tmux` / `next_turn_only` |
| `min_cli_version` | optional version floor for a hook/event (e.g. Codex PostToolUse 0.149.1) |
| `degradation` | explicit next step when a tier or wake is unavailable |

Installer and routers read the manifest; runtime-specific behaviour stays in small drivers,
not in `if runtime == ...` chains.

## Tool surfaces

- `mcp`: existing `mansio-mcp`, unchanged.
- `cli`: `mansio-client <command> --format json` covers the stable tool semantics. Exit codes:
  `0` ok, `2` bad arguments, `3` auth/connection, `4` operation error. JSON: `{"ok": bool,
  "data": ..., "error": {"kind": ..., "message": ...}}`. Skill carries command discovery.
- `file`: workspace `.mansio/inbox.jsonl` and `.mansio/outbox.jsonl`; append under an
  exclusive lock, dedupe by message id, local daemon bridges both directions to the bus.
- `native`: `NativeDriver.deliver(message, tier, trigger_turn, session_id) -> Receipt`;
  ship a fake driver for tests. The real private CLI集成 is out of this PR's scope.

## Tiering

Internal enum `Tier.STEER / ASIDE / NEXT_TURN` plus a `trigger_turn` boolean. Host mapping:

- OMP/pi: `sendMessage(..., deliverAs=..., triggerTurn=...)`; `aside` is OMP-only,
  official pi uses `followUp`.
- Codex app-server: `turn/steer` (active turn), `thread/inject_items` (loaded thread),
  `turn/start` (dedicated saved thread).
- Claude Code: `Stop.block` / `asyncRewake` exit 2 / `additionalContext`; label this
  `wake-with-context`, **not** `steer`.
- No native primitive: tag annotation and `next_turn_only`.

Never claim `steer` without a native mid-turn primitive.

## Tag format

`[mansio:v1 tier=<tier> id=<message_id> ch=<channel> from=<sender> session=<session>]`

Generated locally; a `[mansio:` sequence in the message body is escaped by the existing
`_safe_text` path and never parsed as a tag. `id` is the dedupe key. Mark-read happens on the
side that successfully delivered the text, not from a tag or a model claim. Injection size:
`steer` full body, `aside` preview, `nextTurn` id pointer only.

## Wake routing

Priority: `native_turn` → `hook_rearm` → `daemon` → `scheduled`/poll → `tmux` → `next_turn_only`.

tmux bridge stays non-consuming and keeps its draft check. An enqueue ACK is not a processed
ACK: only `turn/completed` or an explicit echo counts as processed. Failed delivery stays
pending; never auto-retry side effects.

## File ownership — keep to your slice

- Agent A: `agent/config.py`, `agent/runtimes.py`, `agent/cli.py`, `client/cli.py`,
  new `agent/tool_surface.py`, `agent/file_surface.py`, tests for install/config/cli/surfaces.
- Agent B: `agent/poll.py`, `agent/watch.py`, `agent/wake.py`, `agent/tmux_bridge.py`,
  new `agent/tier.py`, `agent/tag.py`, tests for poll/watch/tmux/tier/tag.
- Agent C: docs only — `docs/AGENT_ENTRY.md`, `docs/AGENT_CLI.md`,
  new `docs/AGENT_COMM_MATRIX.md`, `design/COORDINATOR_WAKEUP.md`. No code changes.

Do not commit, do not push. Python >= 3.10, Google-style docstrings on public APIs,
comments in English. Never edit `_vendor/` or generated `admin/assets/contracts.js`.
