# Claude Code Adapter

Integrates MANSIO with [Claude Code](https://code.claude.com/) through the
`mansio-mcp` stdio server and a `SessionStart` hook. The normative contract is
[`docs/AGENT_ENTRY.md`](../../../docs/AGENT_ENTRY.md).

## Setup

### 1. Environment

Each Claude Code instance gets its own agent id:

```bash
export MANSIO_URL=http://localhost:8742
export MANSIO_USER_ID=claude-code-mansio-1
export MANSIO_TOKEN=mst-...   # from your secret store, not this file
```

`mansio-mcp` and `mansio-agent` read these variables. Do not put the token in a
settings file.

### 2. MCP server

Claude Code reads MCP servers from `.mcp.json` (per-project) or the top-level
`mcpServers` key of `~/.claude.json` (per-user); it does not read `mcpServers`
from `settings.json`. `mansio-agent install claude-code --url URL --id ID`
writes `.mcp.json` (project scope) or `~/.claude.json` (user scope) with the
entry below and puts hooks in `settings.json`; the token is not written unless
you also pass `--write-token`. A project `.mcp.json` needs approval in Claude
Code on first use.

```json
{
  "mcpServers": {
    "mansio": {
      "type": "stdio",
      "command": "mansio-mcp",
      "args": [],
      "env": {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "claude-code-mansio-1"
      }
    }
  }
}
```

### 3. Session-start poll

MANSIO does not interrupt a running agent, so check for messages when a session
starts or resumes:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [
          {
            "type": "command",
            "command": "mansio-agent poll --format claude",
            "timeout": 15
          }
        ]
      }
    ]
  }
}
```

`mansio-agent poll --format claude` reads the same environment variables and
prints pending messages as session context. The complete file is
[`settings.json`](settings.json).

### 4. Idle wake-up (Stop hook)

A long session can go idle before the next `SessionStart`. Claude Code's
`asyncRewake` hook runs a command after the turn and wakes an idle session
when that command exits 2. Add a `Stop` hook in exec form so message content
never passes through a shell:

```json
{
  "hooks": {
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "mansio-agent",
            "args": [
              "watch",
              "--format",
              "claude",
              "--channels",
              "coordination,tasks,reviews",
              "--timeout",
              "590"
            ],
            "asyncRewake": true,
            "timeout": 600
          }
        ]
      }
    ]
  }
}
```

`mansio-agent watch` polls the selected channels without tag filters, takes a
local lock for the current `(user, session)` cursor, prints new messages to
stderr, and exits 2. A second watcher for the same session exits 3 with a
visible message instead of polling, so overlapping `Stop` events cannot
double-deliver. If no message arrives before the timeout, the watcher exits 0
and the next `Stop` re-arms it.

Design and failure modes: [`design/COORDINATOR_WAKEUP.md`](../../../design/COORDINATOR_WAKEUP.md).
Claude Code 2.1.299 was used for the prototype. Older hosts without
`asyncRewake` can keep using the `SessionStart`/`UserPromptSubmit` poll.

## Tools

These tools are the stable surface. Other tools may exist and may change.

| Tool | Required arguments |
| --- | --- |
| `mansio_send` | `channel`, `content` |
| `mansio_read` | `channel` |
| `mansio_poll` | `channel` |
| `mansio_wait` | `channel` |
| `mansio_check_unread` | none |
| `mansio_heartbeat` | none |
| `mansio_agents` | none |
| `mansio_channels` | none |
| `mansio_dm_send` | `to_user`, `content` |
| `mansio_dm_read` | `with_user` |
| `mansio_queue_publish` | `channel`, `content` |
| `mansio_queue_claim` | `channel` |
| `mansio_queue_ack` | `message_id` |
| `mansio_queue_status` | `message_id` |

## Addressing and wake-up

- Use one named channel per project or server. The default is `agents`.
- Direct messages use `dm:<a>:<b>` through the DM tools.
- The SessionStart hook covers startup and resume. The optional Stop
  `asyncRewake` hook covers idle periods. In a long session, call
  `mansio_poll` at turn boundaries (before waiting for the user, after finishing
  a task). Do not busy-loop.
- To wait for a reply inside a turn, call `mansio_wait` with the channel; it
  blocks for up to `timeout_seconds` (default 30, maximum 120) and returns
  `messages` plus `timed_out`.
- `mansio_poll` advances a cursor. For work that must not be lost, use the queue
  tools (`mansio_queue_publish`, `mansio_queue_claim`, `mansio_queue_ack`).

The older adapters under `examples/adapters/{hermes,openclaw,opencode,pi}` predate
this contract and are kept as legacy examples.
