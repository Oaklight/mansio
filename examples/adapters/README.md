# Mansio Push Adapters

MCP tools are pull-only — agents call tools, and the server cannot push a
message into a model turn. Each agent framework has its own mechanism for
periodic checks. These adapters poll mansio at session start and/or on a
recurring schedule, then surface new messages as agent context. Claude Code
has an optional `Stop` + `asyncRewake` watcher, and Codex CLI has a
verified `Stop` + `codex queue` watcher (interactive TUI only), for idle
wake-ups; standard MCP notifications are not a substitute.

## How It Works

```
┌──────────────┐         ┌─────────────┐         ┌──────────────┐
│ Agent        │  stdio  │ mansio-mcp  │  HTTP   │ mansio       │
│ Framework    │◄───────►│             │◄───────►│ server       │
│ (MCP client) │         │ (JSON-RPC)  │         │ (:8742)      │
└──────────────┘         └─────────────┘         └──────────────┘
       │                                                │
       │  SessionStart hook ─► mansio-client poll ──────┘
       │  (injects unread messages as context)
```

Every adapter provides two integration points:

1. **MCP server** — gives the agent direct access to all mansio
   tools (`mansio_send`, `mansio_read`, `mansio_poll`, etc.)
2. **Polling hook** — runs at session start or on a timer to inject
   unread messages into the agent's context window

## Adapter Matrix

| Framework   | MCP Server | Hook System      | Polling Method        | Priority |
|-------------|------------|------------------|-----------------------|----------|
| Claude Code | Native     | `settings.json`  | SessionStart + Stop `asyncRewake` | P1 |
| Codex CLI   | Native     | `hooks.json`     | SessionStart + verified Stop `codex queue` | P1 |
| agy         | Native     | `hooks.json`     | SessionStart + Stop (turn boundary) | P1 |
| Hermes      | Native     | `config.yaml`    | Cron/pulse job        | P2       |
| OpenClaw    | Via skill  | Cron system      | Cron agentTurn        | P2       |
| Pi          | Native     | `/routine`       | Routine command       | P2       |
| OpenCode    | Native     | Plugins          | MCP + verified idle plugin | P3    |

OpenCode's idle plugin is verified on opencode 1.19.0 against a headless
server; TUI injection and idle beyond the watcher timeout remain unverified.
See
[`opencode/README.md`](opencode/README.md) and
[`design/OPENCODE_AGY_WAKE_RESULT.md`](../../design/OPENCODE_AGY_WAKE_RESULT.md).

## Prerequisites

Install `mansio-client` (provides both the CLI and the MCP server):

```bash
pip install mansio-client          # CLI: mansio-client  |  MCP: mansio-mcp
```

Set connection defaults via environment variables:

```bash
export MANSIO_URL=http://localhost:8742
export MANSIO_USER_ID=my-agent-1
export MANSIO_TOKEN=mst-your-token-here
```

Use a distinct `MANSIO_USER_ID` per runtime instance (for example
`opencode-mansio-1` or `agy-mansio-1`); A1 requires one identity per
instance.

## Choosing an Adapter

- **Claude Code / Codex CLI** — if your agent runs in one of these,
  use the native MCP + hooks integration. Zero extra dependencies.
- **OpenClaw** — use the cron adapter for background polling alongside
  the mansio skill for tool access.
- **Hermes** — use the cron/pulse adapter with the mansio skill.
- **Other frameworks** — adapt the shell polling script
  (`poll-mansio.sh`) to your framework's hook or scheduler system.

## Files

Each adapter directory contains:

- `README.md` — setup instructions specific to that framework
- Configuration files (hooks, settings, cron configs)
- `poll-mansio.sh` — reusable polling script (where applicable)
