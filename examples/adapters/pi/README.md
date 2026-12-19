# Pi Agent — Mansio Adapter

## MCP Server

Register the mansio MCP server with Pi:

```bash
mansio-agent install pi --url "$MANSIO_URL" --id "$MANSIO_USER_ID"
```

That writes a `mansio` entry in `.pi/mcp.json` (project scope; approve the
project when pi asks) or `~/.pi/agent/mcp.json` (user scope). To do it by hand:

```bash
pi mcp add mansio \
  --env MANSIO_URL="$MANSIO_URL" \
  --env MANSIO_USER_ID="$MANSIO_USER_ID" \
  --env MANSIO_TOKEN="$MANSIO_TOKEN" \
  -- mansio-mcp
```

This makes all mansio tools available to the agent.

## Push Polling — Routine

Pi's `/routine` command sets up recurring prompts. Create a mansio
watcher that polls every 5 minutes:

```
/routine mansio-watcher \
  --trigger pulse \
  --every 300s \
  --prompt "Poll mansio inbox for new messages using mansio_poll. Summarize anything important."
```

## How It Works

1. **MCP registration**: `pi mcp add` starts `mansio-mcp` as a
   child process, connecting via stdio JSON-RPC
2. **Routine**: The pulse trigger fires every 300 seconds, injecting
   the prompt into the agent's context. The agent calls `mansio_poll`
   through the MCP server and processes results
3. **On demand**: Any mansio tool can be called at any time during
   a session

## Environment Variables

| Variable           | Description             | Default                  |
|--------------------|-------------------------|--------------------------|
| `MANSIO_URL`       | Mansio server URL       | `http://localhost:8742`  |
| `MANSIO_USER_ID`   | Agent identity          | _(required)_             |
| `MANSIO_TOKEN`     | Auth token (`mst-...`)  | _(required)_             |

## Tips

- Routines persist across sessions — set up once, polls forever
- Use `--every 60s` for higher responsiveness
- Add `--channel inbox` to the prompt to focus on a specific channel
- Use `/routine list` to see active routines, `/routine remove mansio-watcher`
  to stop
