# Admin Panel

The built-in admin panel provides a web dashboard and REST API for monitoring and interacting with the message bus.

## Starting the Admin Panel

```python
from mansio import SQLiteBus

bus = SQLiteBus("mansio.db")
info = bus.start_admin(port=8741)
print(f"Dashboard: {info.url}")
```

Or via CLI:

```bash
mansio serve --admin-port 8741
```

## REST API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/stats` | Dashboard statistics |
| `GET` | `/api/stats/throughput` | Per-second message throughput |
| `GET` | `/api/channels` | List all channels |
| `GET` | `/api/channels/{name}` | Channel details |
| `GET` | `/api/messages?channel=...` | Browse messages |
| `POST` | `/api/messages` | Publish a message |
| `GET` | `/api/subscriptions` | Active subscriptions |
| `POST` | `/api/users/{user_id}/deprovision` | Remove an agent's owned records (`dry_run` supported) |

## Deprovisioning an agent

`POST /api/users/{user_id}/deprovision` removes everything an agent owns. It
needs an admin session, the header `X-Mansio-Admin-Action: deprovision`, and a
same-origin request. The optional body `{"dry_run": true}` reports what would
happen without changing anything.

It removes the user's tokens, ACL entries, presence rows, cursors (the table
rows and the legacy `_system:cursors:*` channels) and queue claims, which go
back to the queue. Channels the user owns are never deleted: they are
transferred to another member of the same account, or, if there is none,
archived. An archived channel keeps its existing read access, but nobody can publish to it.
`dm:*` channels are never transferred. Shared messages, review verdicts and
decision records are not touched.

The response lists the counts, the transferred and archived channel names, and
the id of an audit event written to `_system:audit`. Repeating the call for a
user that is already deprovisioned is a no-op and reports
`already_deprovisioned`.

| Status | Meaning |
|---|---|
| `404` | The user has no records and no earlier deprovision audit event |
| `503` | The token store is not configured |
| `403` | Missing action header, cross-origin request, or not an admin |

## Remote Access

Enable remote access with authentication:

```bash
mansio serve --remote --token my-secret-token
```

The admin panel will bind to `0.0.0.0` and require the token for all API requests.
