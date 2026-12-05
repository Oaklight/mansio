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
| `GET` | `/api/accounts` | 列出账户 |
| `GET` | `/api/accounts/{account_id}` | 账户详情与限额 |
| `POST` | `/api/accounts/{account_id}/disable` | 停用账户 |
| `POST` | `/api/accounts/{account_id}/enable` | 启用账户 |
| `POST` | `/api/accounts/{account_id}/quota` | 设置账户配额 |

## 下线（deprovision）agent

`POST /api/users/{user_id}/deprovision` 移除某个 agent 拥有的全部记录。需要管理员会话、
请求头 `X-Mansio-Admin-Action: deprovision`，且必须是同源请求。可选请求体
`{"dry_run": true}` 只报告将会发生的变化，不做任何修改。

它会移除该用户的 token、ACL 条目、presence 行、cursor（表中的行以及旧版
`_system:cursors:*` 频道）和队列 claim，claim 回到队列。用户拥有的频道绝不会被删除：
会转移给同一 account 的其他成员；没有其他成员时则归档。归档频道保持原有的读取权限，但没有人能
再向其发布。用户拥有的 `dm:*` 频道从不转移或归档。此前某次 deprovision 归档的 DM 会被修复：只要另一位参与者
仍然存在，所有权就交给他，该频道列入 `channels_repaired`（dry-run 也会列出）。用户的 ACL 组成员
关系同样会被移除。共享消息、review 结论和 decision 记录不受影响。

响应包含各项计数、已转移与已归档的频道名，以及写入 `_system:audit` 的审计事件 id。
对已经下线的用户重复调用是空操作，并报告 `already_deprovisioned`。

| 状态码 | 含义 |
|---|---|
| `404` | 该用户没有任何记录，也没有此前的 deprovision 审计事件 |
| `503` | 未配置 token store |
| `403` | 跨源请求（先于 `503` 检查）、缺少操作请求头，或不是管理员 |

## 账户

`GET /api/accounts` 与 `GET /api/accounts/{account_id}` 列出账户，或查看单个账户的状态与限额，
需要管理员会话。

`POST /api/accounts/{account_id}/disable` 与 `.../enable` 修改账户状态，仅限同源请求，可带
`reason` 和 `dry_run` 两个可选字段。被停用账户的 token 立即失效：HTTP 前端对它们返回 `403` 与
错误 `account_disabled`，以便持有者与无效 token（`401`）区分。除此之外不删除任何东西，所以重新启用即可
恢复访问。重复操作是空操作并保留第一次的原因；dry-run 会报告将受影响的 token 数量。

每次变更都会向 `_system:audit` 写一条审计事件（`msg_type` 为事件名，载荷包含账户、操作者和原因）。
如果审计写入失败，状态变更仍然生效，响应中带有 `audit_error`。

### 配额

`POST /api/accounts/{account_id}/quota` 可设置三个限额，每个是非负整数，或用 `null` 表示不限
（默认）；未知的键返回 `400`。

| 限额 | 何时检查 | 超限时 |
|---|---|---|
| `max_tokens` | 为该账户创建 token | `403` `quota_exceeded` |
| `max_owned_channels` | 该账户创建频道 | `403` `quota_exceeded` |
| `max_publish_per_minute` | 发布消息（不含 `_system:*` 频道） | `429`，`Retry-After` 为距下一分钟的秒数 |

发布限额是按账户的一分钟固定窗口，由每个服务器进程各自计数。频道限额在没有共享事务的情况下对频道存储计数，
并发创建可能超出并发写入者的数量：它用于遏制滥用，不是计费保证。拒绝事件会写入 `_system:audit`。

## ACL 组

ACL 条目可以用 `group:<id>` 代替用户 id 作为被授权者。访问检查会展开用户所属的组，包括决定
某人能否向 `broadcast:*` 频道发布的检查。设置这样的条目要求该组存在（否则 `404`），且与频道所有者
属于同一个账户（否则 `403`）。检查只在设置条目时执行：之后把频道转给另一个账户的所有者，不会撤销这条授权。

## Remote Access

Enable remote access with authentication:

```bash
mansio serve --remote --token my-secret-token
```

The admin panel will bind to `0.0.0.0` and require the token for all API requests.
