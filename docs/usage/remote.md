# Remote Transport

Mansio supports remote agent communication via HTTP REST API + Server-Sent Events (SSE) push notifications.

## Architecture

```
Remote Agent ←→ HttpTransport ←→ (HTTP) ←→ HttpFrontend ←→ Bus ←→ Backend
```

## Server Setup

Start a server with HttpFrontend:

```python
from mansio import Bus, SQLiteBackend, MansioServer
from mansio.frontends import HttpFrontend

bus = Bus(backend=SQLiteBackend("mansio.db"))
server = MansioServer(bus)
server.add_frontend(HttpFrontend(host="0.0.0.0", port=8742))
server.serve_forever()
```

Or via CLI:

```bash
mansio serve --http 0.0.0.0:8742
```

## Client Connection

```python
from mansio import MansioClient

# URL-based connection automatically uses HttpTransport
client = MansioClient("http://server:8742", "my-agent")
client.channel_send("tasks", "hello from remote")
client.close()
```

## HTTP API Endpoints

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/publish` | Publish a message |
| `GET` | `/v1/query` | Query messages from a channel |
| `GET` | `/v1/channels` | List all channels |
| `POST` | `/v1/queue/claim` | 认领工作队列消息 |
| `POST` | `/v1/queue/ack` | 确认已认领的消息 |
| `GET` | `/v1/queue/status` | 查询单条消息的认领状态 |
| `GET` | `/v1/cursors` | 读取调用方的轮询 cursor |
| `PUT` | `/v1/cursors` | 合并轮询 cursor |
| `GET` | `/v1/subscribe` | SSE stream for real-time notifications |
| `GET` | `/v1/auth/check` | Check auth requirements |
| `GET` | `/v1/registry/lookup` | Look up agent registration |
| `GET` | `/health` | Health check |

## 工作队列

`POST /v1/queue/claim` 认领工作队列频道中最早的未认领或租约已过期的消息。
两个可选选择器用于缩小范围，二者按 AND 组合：

- `message_id`：只认领该消息。
- `assignee`：只认领 `metadata.kind == "task"` 且 `metadata.assignee` 匹配的消息。
  空白选择器会被拒绝，而不是当作"未指定"。

受限 token 的归属规则：只能认领未指派或指派给自己的消息；`assignee` 只能填自己
（否则 403）；无论按最早优先还是按 `message_id` 认领，都会跳过或拒绝指派给他人的
消息，表现得如同该消息不存在。特权 token 可以为任意 assignee 派发并认领任意消息。
频道鉴权先于选择器执行，因此选择器无法触及其他频道的消息。

认领状态仍是以 user 为键的租约（`claimed_by` 即 `user_id`）。
`POST /v1/queue/ack` 完成认领并记录 `acked_at`。
`GET /v1/queue/status?message_id=...` 始终返回 `claimed_by`、`claimed_at`、
`lease_until`、`acked_at`，未设置的值为 `null`；认领或 ack 的结果在这两个字段未设置
时会省略 `lease_until` 与 `acked_at`。对无权限的调用方，拒绝与不存在的表现一致。

## 控制元数据

`metadata.kind` 为 `task`、`status`、`review`、`decision`、`resource.request`
或 `resource.result` 的消息属于控制消息。

- **Legacy**（没有 `metadata.schema_version`）：原样接受，元数据自由格式，旧的生产者
  继续可用。
- **Strict**（带 `schema_version`）：必须等于当前版本，且该 kind 的必填字段必须是非空
  字符串（`review`：`reviewer`、`verdict`；`decision`：`verdict`；resource 类：
  `job_id`、`status`、`requester`、`resource`）。未知键会保留。
- **例外：** `resource.request` 与 `resource.result` 始终要求 `schema_version`，
  缺失则返回 400。

未知的 `kind` 值以及不带 `kind` 的元数据不做校验。

### Resource envelope

对这两种 resource kind，服务器在发布时还会校验 envelope：

- 请求的 `status` 必须是 `requested` 或 `cancel`，结果必须是 `running`、`succeeded`、
  `failed` 或 `cancelled`；`resource` 必须是 `tool`、`board` 或 `hpc`。
- `requester` 必须是合法的 user id。受限 token 只能填自己的 id；请求中它必须等于发送者。
- 状态为 `requested` 的请求需要 `reply_to`（指向发送者的定向 DM 频道），并且
  `params`（JSON 对象）与 `params_ref`（字符串）恰有其一；`cancel` 两者都不带。请求
  禁止携带 `result`、`result_ref`、`attempt`、`manager_job_id`、进度字段和 `error`。
- 结果需要 `request_msg_id`（请求的 UUID）。`attempt` 与 `manager_job_id` 必须成对出现，
  `running` 结果和 `hpc` 结果必须带上它们。`succeeded` 结果恰好带 `result` 或
  `result_ref` 之一，其他状态都不带。进度字段仅允许出现在 `running` 上，`error` 仅允许
  出现在 `failed` 上。
- JSON 对象与字符串上限为 8192 字节。

任何违规都返回 400；requester 不是调用方时返回 403。

## 轮询 cursor

`GET /v1/cursors` 返回调用方的 cursor 映射（`channel -> message id`）；
`PUT /v1/cursors` 合并提交的 `{"cursors": {...}}` 并返回合并结果供客户端采用，
每个频道取较大的 message id。受限 token 只能读写自己的映射；特权调用方用
`user_id` 指定所有者。

映射按调用方的 session（`X-Mansio-Session` 头）划分。session 的映射缺少的频道由用户级
映射补全，因此升级后的第一个 session 会接续旧位置。

**旧版频道（第 3 阶段）。** 在有 cursor 表的后端上，表是唯一的存储。服务器启动时把每个旧版
`_system:cursors:<user>[:<session>]` 快照导入表一次，每个频道保留较大的 message id，
因此导入是幂等的，也不会降低任何位置。导入只在 `mansio serve` 命令行路径中运行：以编程方式组装的服务器（例如你自己代码里的 `MansioServer`）
不会导入，除非你自己调用 `mansio.operations.cursors.import_legacy_cursors`。读取不再查询旧版频道，受限 token 尝试写入旧版频道会
收到 403。已存储的旧版频道及其消息保持原样。没有 cursor 表的后端（如 NATS）不变：旧版频道
是它们唯一的存储，始终读取并写入。

回退：用 `mansio serve --legacy-cursor-mirror`、环境变量 `MANSIO_LEGACY_CURSOR_MIRROR`
或可实时修改的 `legacy_cursor_mirror` 设置（`PATCH /api/config`，需要管理员会话、请求头 `X-Mansio-Admin-Action: config` 且必须同源），服务器会把每次合并后的
映射同时发布到旧版频道，只读该频道的旧客户端因此可以继续工作。该设置默认关闭，读取会忽略它。
服务器支持 `/v1/cursors` 时 `MansioClient` 使用它，不支持时回退到旧版频道。

## 账户（第 1 阶段）

token 带有可为空的 `account_id`。它被回填为 token 的 `user_id`，未设置时读取为
`user_id`，因此现有部署行为不变。已认证的 `USER` principal 带有 `account_id`
（默认为其 `user_id`）；特权 principal（supertoken、admin、service、no-auth）不带。
第 1 阶段只记录并报告账户，不改变任何授权决定。

## SSE Push Notifications

Subscribe to real-time notifications:

```python
from mansio.transport_http import HttpTransport

transport = HttpTransport("http://server:8742", agent_id="listener")

def on_message(msg):
    print(f"{msg.sender}: {msg.payload}")

transport.subscribe("tasks", on_message)
# Messages arrive in background thread
```

Or via CLI:

```bash
mansio client poll -s http://server:8742 -a listener -c tasks --follow
```
