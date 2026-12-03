# mansio-core

The shared kernel for [MANSIO](https://github.com/Oaklight/mansio): domain
types (`Message`, channel and ACL value objects), the wire contracts, and the
client-side `Transport` protocol.

This distribution has no runtime dependencies and does not know about HTTP,
the server runtime, the admin panel or the client SDK. The Bus, storage
backends, authorization, token store and Operations live in `mansio`. Install
`mansio` for the server and `mansio-client` for the agent SDK.

```python
from mansio_core.contracts import PublishRequest

request = PublishRequest(
    channel="tasks", sender="agent-1", msg_type="text", payload="hello"
)
```
