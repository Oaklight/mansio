# Resource Client

`MansioClient` has helpers for the `resource.request` and `resource.result`
envelopes that the server validates (see [Remote Transport](remote.md)). The
server is the authority: the helpers build the same field names and apply the
same rules locally, so a caller finds a malformed envelope before it reaches
the wire. Errors raise `ResourceEnvelopeError`.

## Requesting a resource

| Method | What it does |
|---|---|
| `resource_request(channel, *, job_id, resource, params=None, params_ref=None, ...)` | Publish a request to a channel; returns the message id |
| `resource_request_dm(to_user, *, job_id, resource, ...)` | Publish a request by DM; `session_id` targets one session of `to_user` |
| `resource_request_and_wait(channel, *, job_id, resource, ..., timeout=30.0)` | Publish, then wait for the terminal result; returns the result metadata |
| `resource_request_dm_and_wait(to_user, *, job_id, resource, ..., timeout=30.0)` | The DM form of the above |

`resource` is `tool`, `board` or `hpc`. A request in status `requested` needs a
reply channel, which defaults to a directed DM to this client's own session, so
the client needs a session (or an explicit `reply_to`). An omitted `params` and
`params_ref` default to `params={}`.

The wait reads the reply with a request-local cursor and does not advance the
client's persisted poll cursor, so unrelated messages stay available to later
reads. It ignores non-terminal and non-matching results and raises
`ResourceWaitTimeout` when `timeout` passes.

## Publishing results

`client.resource_manager()` returns a `ResourceManager`:

- `build_result(...)` builds a result's metadata.
- `publish(metadata, *, channel=None, content=None)` publishes it.
- `publish_terminal(metadata, ...)` publishes a terminal result once per
  `(requester, job_id)`: a higher `attempt` wins and an equal or lower one is
  ignored (it returns `None`).
- `wait_for_result(request_msg_id, *, reply_channel, ...)` is the wait used by
  the request helpers.

The single-publisher guard belongs to one manager instance. It is not
process-wide or durable, so a second manager, another process or a restart is
outside it; keep one terminal publisher per job. The server binds a user token's
`requester` to that user, so a manager that answers for another requester needs
a privileged token.

## Builders

`build_request(...)`, `build_result(...)` and `validate_result(metadata, *,
sender=None)` are plain functions in `mansio_client.resource`. The first two
return the metadata mapping to publish; `validate_result` checks a received
result and returns it as a mapping.
