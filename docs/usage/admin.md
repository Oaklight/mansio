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
| `GET` | `/api/accounts` | List accounts |
| `GET` | `/api/accounts/{account_id}` | Account details and limits |
| `POST` | `/api/accounts/{account_id}/disable` | Disable an account |
| `POST` | `/api/accounts/{account_id}/enable` | Enable an account |
| `POST` | `/api/accounts/{account_id}/quota` | Set account quotas |
| `GET` | `/api/groups` | List ACL groups |
| `POST` | `/api/groups` | Create a group |
| `GET` | `/api/groups/{group_id}` | Group details and members |
| `DELETE` | `/api/groups/{group_id}` | Delete a group |
| `POST` | `/api/groups/{group_id}/members` | Add a member |
| `DELETE` | `/api/groups/{group_id}/members/{user_id}` | Remove a member |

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
`dm:*` channels owned by the user are never transferred or archived. A DM that
an earlier deprovision archived is repaired: ownership goes to the surviving
participant if that user still exists, and the channel is listed in
`channels_repaired` (a dry run lists it too). A DM with oneself (the surviving
participant would be the departing user) stays archived. The legacy
`_system:cursors:*` channels are deleted only on a backend that can delete
channels; elsewhere they are left in place. The user's ACL group memberships
are removed as well. Shared messages, review verdicts and decision records are
not touched.

The response lists the counts, the transferred and archived channel names, and
the id of an audit event written to `_system:audit`. Repeating the call for a
user that is already deprovisioned is a no-op and reports
`already_deprovisioned`.

| Status | Meaning |
|---|---|
| `404` | The user has no records and no earlier deprovision audit event |
| `503` | The token store is not configured |
| `403` | Cross-origin request (checked before the `503`), missing action header, or not an admin |

## Accounts

`GET /api/accounts` and `GET /api/accounts/{account_id}` list accounts and show
one with its state and limits. They need an admin session.

`POST /api/accounts/{account_id}/disable` and `.../enable` change the account
state. Both are same-origin only and take an optional body with `reason` and
`dry_run`. A disabled account's tokens stop working: the HTTP frontend answers
them with `403` and the error `account_disabled`, which tells the holder apart
from a bad token (`401`). Nothing else is removed, so enabling the account
restores access with no other change. Repeating a change is a no-op that keeps
the first reason, and a dry run reports how many tokens would be affected.

A refused request leaves no trace on the token or the agent: the token's
`last_used_at` is not refreshed and no presence row is written. Supertokens
carry no account and are never disabled.

Every refused request is audited, but the events are coalesced: one
`account_login_denied` event per account and token per minute, whose
`detail.suppressed` counts the further attempts in that window. Only a token
that matched is audited; an unknown token is not. The audit write is best
effort: if it fails, the failure is logged, the answer stays `403`, and the
denial is carried to a later event instead of being lost.

Each change writes an audit event to `_system:audit` (`msg_type` is the event
name, the payload holds the account, the actor and the reason). If the audit
write fails the state change stays applied and the response carries
`audit_error`.

### Quotas

`POST /api/accounts/{account_id}/quota` sets any of three limits, each a
non-negative integer or `null` for unlimited (the default); unknown keys are
rejected with `400`.

| Limit | Enforced when | Over the limit |
|---|---|---|
| `max_tokens` | a token is created for the account | `403` `quota_exceeded` |
| `max_owned_channels` | the account creates a channel (counts plain channels only; `dm:`, `notebook:`, `memory:`, `broadcast:` and `_system:` channels are exempt) | `403` `quota_exceeded` |
| `max_publish_per_minute` | a message is published (not to `_system:*` channels) | `429` with `Retry-After` set to the seconds until the next minute |

The publish limit is a fixed one-minute window per account, counted by each
server process. The channel limit is checked against the channel store without a
shared transaction, so concurrent creates can overshoot by the number of
concurrent writers: it contains abuse and is not a billing guarantee. Denials
are written to `_system:audit`.

## ACL groups

An ACL entry can name a group as its grantee with `group:<id>` instead of a user
id. Access checks expand the groups a user belongs to, including the check that
lets someone publish to a `broadcast:*` channel. Groups are managed with the
`/api/groups` routes above: creating one takes `group_id`, `account_id` and an
optional `name` (the account must exist), and a member must belong to the
group's account. Every change is same-origin only, needs an admin session, and
writes an audit event to `_system:audit`. Setting such an entry needs the
group to exist (`404` otherwise) and to belong to the same account as the
channel's owner (`403` otherwise). The check runs when the entry is set: moving
the channel to an owner in another account later does not revoke the grant.

## Remote Access

Enable remote access with authentication:

```bash
mansio serve --remote --token my-secret-token
```

The admin panel will bind to `0.0.0.0` and require the token for all API requests.
