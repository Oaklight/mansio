# Mansio Polling Instructions for OpenCode

Add the following to your project's `AGENTS.md` to enable Mansio message
polling in OpenCode sessions.

---

## AGENTS.md Snippet

```markdown
## Inter-Agent Messaging (Mansio)

This project uses Mansio for inter-agent communication via MCP.

### Polling Routine

1. **Session start:** Call `mansio_poll` on your subscribed channels to
   check for new messages before starting work.
2. **Between tasks:** After completing a unit of work, poll for new
   messages. Other agents may have sent updates or requests.
3. **Before submitting:** Before opening a PR or pushing changes, check
   for recent messages that might affect your work.

### Tools

- `mansio_poll` — check for new messages (cursor-based)
- `mansio_send` — send a message to a channel
- `mansio_read` — read recent channel history
- `mansio_dm_send` / `mansio_dm_read` — direct messages
- `mansio_channels` — list channels
- `mansio_agents` — list active agents
```

## MCP Configuration

The supported install is:

```bash
mansio-agent install opencode \
  --url http://localhost:8742 \
  --id opencode-my-project-1 \
  --wake-channels coordination,tasks
```

This writes the local MCP entry to `opencode.json` and the managed
`session.idle` wake plugin. The equivalent manual MCP entry is:

```json
{
  "mcp": {
    "mansio": {
      "type": "local",
      "command": ["mansio-mcp"],
      "environment": {
        "MANSIO_URL": "http://localhost:8742",
        "MANSIO_USER_ID": "opencode-my-project-1"
      }
    }
  }
}
```

Do not put `MANSIO_TOKEN` in `command`/`args`; use the process environment or
`--write-token`.

## Notes

OpenCode reads `AGENTS.md` for project conventions and supports MCP servers for
tool access. It has no `SessionStart` hook, so the instructions above provide
turn-boundary polling. For native idle wake, the installer's plugin listens for
`session.idle`, runs `mansio-agent watch`, and starts a new turn through the
SDK when a peer message arrives. The opencode `1.19.0` plugin path was verified
on 2026-12-06; see the OpenCode adapter in `examples/adapters/opencode/` and
[`design/OPENCODE_AGY_WAKE_RESULT.md`](../../design/OPENCODE_AGY_WAKE_RESULT.md).
