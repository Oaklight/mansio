# Isolated bounded long-poll API prototype

The benchmark's `longpoll` arm needs a server endpoint that waits for a
message instead of returning empty immediately. Core Mansio has no such
endpoint (`GET /v1/query` returns immediately). To keep the benchmark and
the core API clean, all long-poll server surface lives in this research
directory and is not imported by `packages/`:

- `longpoll.py` registers `GET /v1/query-wait` on the benchmark server's
  existing `App` after `HttpAdapter.attach(bus)`.
- `bench_server.py` enables it only with `--enable-longpoll`.
- No file under `packages/` is modified; the core route table on `master`
  is unchanged.

## Prototype contract

```
GET /v1/query-wait?channel=<name>&after=<id>&limit=<n>&wait_seconds=<s>
Authorization: Bearer <token>
```

- Accepts the same query parameters as `GET /v1/query`.
- `wait_seconds` defaults to `0`; it must be finite, non-negative and at most
  `30` (`MAX_WAIT_SECONDS` in `longpoll.py`), otherwise `400`.
- Response body has the same `QueryResult` shape as `/v1/query`
  (`messages`, `count`, `total`, `offset`, `has_more`).
- If the first query returns messages, or `wait_seconds == 0`, it returns
  immediately with the same result as `/v1/query`.
- Otherwise it subscribes to the channel through `Bus.subscribe`, waits on
  an asyncio event until a message is published or the bound expires, then
  re-runs the normal `operations.messages.query` (authorization, visibility
  filter, transcript). On timeout it returns an empty `QueryResult`.

## What a real core implementation would need

1. **Async route handler**: `/v1/query` runs `query` in `asyncio.to_thread`.
   A long-poll handler must await an event while keeping the existing
   authorization and visibility rules in `operations.messages.query`.
2. **Bounded wait**: enforce the maximum wait server-side (30 s here);
   reject or clamp values above it.
3. **Disconnect cancellation**: when the client closes mid-wait, cancel the
   waiter immediately. The prototype relies on the bounded wait instead, so
   an abandoned request can remain parked until its timeout (a waiter can
   also wake and run one query for a closed socket). A core route needs the
   vendored `httpserver` client-disconnect hook to cancel the task.
4. **Waiter bound and memory**: each waiter is one asyncio task plus a bus
   subscription. Cap concurrent waiters per principal/server and surface a
   `429`/`503` instead of unbounded growth.
5. **Cross-process delivery**: SQLite WAL accepts publishes from another
   process; a core implementation must rely on a watchable backend or a
   notification table so cross-process publishes wake waiters. In this
   single-process benchmark `Bus._notify` delivers directly.
6. **No new `_system:*` channel / table needed for the benchmark prototype**,
   but a production version may keep a lightweight per-channel waiter map
   rather than `Bus.subscribe` registering/unregistering a callback per
   HTTP request. The benchmark prototype pays one subscribe + query +
   unsubscribe per long-poll cycle; that cost is included in the measured
   CPU and empty-poll-cycle rate.

## Measured behaviour of the prototype

See `results/summary_*.json` and `README.md`. At 1000 agents with a 5 s
bound, the idle steady-state cycle rate is about 1000/5 = 200 completions/s
(0.2 empty polls/s/agent); measured 0.1817/s/agent over a 5.5 s window
(one timeout per 5.5 s). With a 2 s bound the cycle rate doubles (we measured
0.399/s/agent over 2.5 s at 1/100 agents and saw the 1000-agent run saturate
when the bound was short), so the bound must be chosen with server
concurrency in mind.
