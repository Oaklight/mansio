# Namespaced send fix — contract

Worktree: `/home/pding/projects/mansio-wt-namespace-send`, base master `dd65646`.
Deployed server rejects plain channel names on send with HTTP 400: the channel
must be `<namespace>/<stream>`. Read/poll of legacy plain names still works, so
`config.DEFAULT_CHANNEL` stays `agents`; do not change it.

## Core (`mansio_client/channel_address.py`)

```python
class ChannelAddressError(ValueError): ...

def resolve_send_channel(client, channel: str) -> str:
    """Return a usable send address for *channel*.

    Already namespaced (`<namespace>/<stream>`) and structural names
    (`dm:`, `broadcast:`, `_system:` of any colon form) are returned unchanged.
    A plain name is resolved against `client.channel_list(detail=False,
    include_system=False)`: exactly one namespaced stream whose stream part
    equals the plain name wins; zero matches raises ChannelAddressError with
    an actionable message; several matches raises ChannelAddressError listing
    the candidates. Never guesses by prefix or mutates server state.
    """
```

Use `mansio_core.types.split_namespace_stream` for address detection. Stdlib +
mansio-core only, Python >= 3.10, Google-style docstrings, English comments.

## Doctor (Agent B)

Add a non-failing `Check("channel namespace", True, ...)` when visible channels
contain plain names, with a `fix` telling the user to use `<namespace>/<stream>`
for send and `mansio namespace list` to discover addresses. Doctor must stay
green. Tests in `tests/test_agent_doctor.py` with a fake transport.

## Ownership — strict

- Agent A: new `packages/mansio-client/src/mansio_client/channel_address.py`,
  new `tests/test_channel_address.py`.
- Agent B: `packages/mansio-client/src/mansio_client/agent/doctor.py`,
  `tests/test_agent_doctor.py`.
- Owner (me): `cli.py`, `mcp.py`, `docs/AGENT_CLI.md`, `docs/AGENT_COMM_MATRIX.md`,
  and CLI/MCP tests. Do not edit these.

No commit, push, live server calls, or user config changes. Tests use fakes.
