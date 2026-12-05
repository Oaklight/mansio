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
| `POST` | `/api/users/{user_id}/deprovision` | 移除某个 agent 拥有的记录（支持 `dry_run`） |

## 下线（deprovision）agent

`POST /api/users/{user_id}/deprovision` 移除某个 agent 拥有的全部记录。需要管理员会话、
请求头 `X-Mansio-Admin-Action: deprovision`，且必须是同源请求。可选请求体
`{"dry_run": true}` 只报告将会发生的变化，不做任何修改。

它会移除该用户的 token、ACL 条目、presence 行、cursor（表中的行以及旧版
`_system:cursors:*` 频道）和队列 claim，claim 回到队列。用户拥有的频道绝不会被删除：
会转移给同一 account 的其他成员；没有其他成员时则归档。归档频道保持原有的读取权限，但没有人能
再向其发布。`dm:*` 频道从不转移。共享消息、review 结论和 decision 记录不受影响。

响应包含各项计数、已转移与已归档的频道名，以及写入 `_system:audit` 的审计事件 id。
对已经下线的用户重复调用是空操作，并报告 `already_deprovisioned`。

| 状态码 | 含义 |
|---|---|
| `404` | 该用户没有任何记录，也没有此前的 deprovision 审计事件 |
| `503` | 未配置 token store |
| `403` | 缺少操作请求头、跨源请求，或不是管理员 |

## Remote Access

Enable remote access with authentication:

```bash
mansio serve --remote --token my-secret-token
```

The admin panel will bind to `0.0.0.0` and require the token for all API requests.
