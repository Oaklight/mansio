# Agent Messaging Hub — 设计文档

## 1. 项目概述

Mansio 是一个面向 LLM/Agent 的消息中枢系统，为多智能体协作提供统一的通信基础设施。本项目是博士论文 *"Enabling Agentic AI at Scale through Decoupled Abstractions"* 中 Messaging 组件（第 9 章）的参考实现。

### 核心能力

- Agent 间通信（群聊 / 私聊）
- 笔记 / 备忘录（Notebook / Scratch Pad）
- 消息历史持久化
- 记忆存储（Memory）
- 认知过程记录（Thought）
- 广播 / 公告

### 设计原则

| 原则 | 说明 |
|------|------|
| **解耦抽象** | 所有组件通过 Protocol 接口定义，不与具体实现绑定 |
| **分层职责** | 每层有明确边界：Backend 管存储与投递，Bus 管编排，Client SDK 管业务语义 |
| **部署正交** | 用哪种 backend 是服务端启动时的决策，与架构设计正交；Agent 不受影响，始终使用同一套 HTTP API |
| **渐进增强** | 核心功能最小化，高级能力通过可选接口渐进引入 |

---

## 2. 系统架构

### 2.1 分层架构

```
┌─────────────────────────────────────────────────────────────┐
│                     Delivery Layer                          │
│                 MCP / CLI / REST API                        │
│  （将 Client SDK 能力暴露给外部消费者：LLM、人类、脚本）       │
├─────────────────────────────────────────────────────────────┤
│                    Client SDK Layer                          │
│              mansio_client.MansioClient                     │
│  （有状态封装：身份、游标、channel 命名、业务语义 API；        │
│    通过 HTTP 与 Adapter 通信）                               │
├─────────────────────────────────────────────────────────────┤
│                    Adapter Layer                            │
│              HttpAdapter │ IrcAdapter                       │
│  （网络服务层：REST + SSE，挂载到 Bus）                     │
├─────────────────────────────────────────────────────────────┤
│                       Bus Layer                             │
│                         Bus                                 │
│  （编排层：包装 Backend，生成消息 ID，提供进程内 pub/sub      │
│    与压缩策略）                                              │
├─────────────────────────────────────────────────────────────┤
│                     Backend Layer                           │
│      SQLite │ Memory │ NATS JetStream │ Maildir             │
│  （消息存储与投递，通过 Backend 抽象基类统一）                  │
└─────────────────────────────────────────────────────────────┘
```

Adapter 层定义了 `ServerAdapter` 协议，包含 `attach(bus)` / `serve_forever()` / `shutdown()` 方法和 `address` 属性。`HttpAdapter` 提供 REST 端点和 SSE 实时流；`IrcAdapter` 把 channel 桥接到 IRC 服务器。`MansioServer` 是将 Bus 绑定到一个或多个 Adapter 的编排器。

每一层只依赖其下一层的接口，不依赖具体实现。

### 2.2 组件关系

三个包沿网络边界与依赖方向划分。`mansio-core` 是两侧共享的内核：领域类型、wire 契约与 `Transport` 协议；`mansio`（发行名 `mansio`）包含服务端运行时（Bus、存储后端、授权、令牌存储、Operations、Principal）以及 Adapter、管理面板与服务端；`mansio-client`（Agent SDK）包含 `MansioClient` 及其 HTTP 传输层。`mansio` 与 `mansio-client` 依赖 `mansio-core`；`mansio-core` 不依赖前两者；`mansio` 不导入 `mansio-client`。

```
mansio_client.MansioClient("http://host:8742", user_id, token=…)
  │
  └── HttpTransport → HttpAdapter → Bus → Backend
        （REST + SSE）  （通过 MansioServer 或 `mansio serve`）
```

HTTP 是 Agent 唯一可用的传输方式：不存在进程内客户端。若某个进程想省掉这次网络跳转，可以直接内嵌一个 `Bus` 并直接调用它，而不经过 Client SDK（见 §6）。

---

## 3. 核心组件

### 3.1 消息模型（Message）

消息是系统中的基本数据单元，所有通信都通过消息完成。

```python
@dataclass(frozen=True)
class Message:
    id: str              # UUID v7（时间有序），消息标识；订阅游标是其上的扫描水位
    channel: str         # channel 名称
    sender: str          # 发送者 user_id
    msg_type: str        # 应用层消息类型
    payload: str         # 消息内容（JSON 字符串或纯文本）
    timestamp: str       # ISO 8601 时间戳
    metadata: dict | None  # 可选扩展字段
    parent_id: str | None  # 被回复消息的 ID
    thread_id: str | None  # 线程根消息 ID，用于扁平化线程查询
    intent: str | None     # 语义意图标签（见 §3.10）
```

**设计决策**：

- Message 是不可变的（frozen dataclass）
- `id` 使用 UUID v7 保证时间有序；订阅游标是流上的扫描高水位（message id），不是消息本身
- `msg_type` 是自由字符串，语义由 Client SDK 层定义
- `metadata` 用于携带结构化扩展信息（如 display_name、tags 等）
- `parent_id` / `thread_id` 支持回复链和扁平化线程查询（§3.2）
- `intent` 是自由字符串，用于语义层面的轮次协调提示（§3.10）

### 3.2 Backend 层

Backend 是消息的存储与投递引擎。所有 Backend 都继承同一个抽象基类，系统不假设底层是关系数据库、消息队列、邮箱目录还是内存结构。

#### Backend 抽象基类

`Backend`（位于 `backend_ports.py`）把接口分为两部分：每个 backend 必须实现的抽象方法，以及已有默认实现、backend 可按需覆写以提升效率的模板方法：

```python
class Backend(ABC):
    # 抽象方法 —— 必须实现
    def store(self, message: Message) -> None: ...
    def store_queue(self, message: Message) -> None: ...
    def query(self, channel, after=None, limit=100, msg_type=None,
              order="oldest", thread_id=None, intent=None,
              offset=0) -> list[Message]: ...
    def get_message(self, message_id: str) -> Message | None: ...
    def list_channels(self) -> list[str]: ...
    def queue_claim(self, channel, claimed_by, *,
                    lease_seconds=300) -> ClaimResult | None: ...
    def queue_ack(self, message_id, claimed_by) -> ClaimResult | None: ...
    def queue_status(self, message_id: str) -> dict | None: ...

    # 模板方法 —— 已提供默认实现
    def close(self) -> None: ...
    def search(...) -> list[Message]: ...
    def message_count(self, channel=None) -> int: ...
    def stats(self) -> dict: ...
    def queue_stats(self, channel=None) -> dict: ...
    def queue_retire(self, max_age_seconds=86400, max_per_channel=1000) -> int: ...
    def recent_timestamps(self, seconds=60) -> list[str]: ...
    def info(self) -> dict: ...
    def list_channels_detail(self) -> list[dict]: ...
```

#### 可选能力协议

并非所有存储都能支持的能力，以独立的 `runtime_checkable` 协议表达，而不是放进抽象方法。Bus 用 `isinstance` 检查这些协议，当 backend 缺少所需能力时抛出 `NotImplementedError`：

| 协议 | 方法 | 用途 |
|------|------|------|
| `ChannelStore` | `create_channel`、`get_channel`、`list_channels_meta`、`update_channel`、`delete_channel_meta`、`set_acl`、`get_acl`、`add_acl_entry`、`remove_acl_entry`、`check_access`、`check_access_many` | 显式的 channel 元数据（owner、visibility、`type`、`namespace`）与按 Agent 的 ACL |
| `NamespaceStore` | `create_namespace`、`get_namespace`、`list_namespaces`、`delete_namespace`、namespace ACL 读写与检查 | namespace 策略、默认 ACL 与供给 |
| `GroupStore` | `create_group`、`get_group`、`list_groups`、`delete_group`、成员增删查、`get_effective_permissions` | ACL 组及按账号的成员关系 |
| `SubscriptionStore` | `create_or_get_subscription`、`get_subscription`、`find_subscription`、`list_subscriptions`、`advance_subscription`、`delete_subscription`、`delete_subscriptions`、`subscription_sessions`、`subscription_counts_by_stream` | 持久化订阅（stream、mode、filter、扫描水位） |
| `Watchable` | `watch`、`unwatch` | 跨进程消息 watch（NATS；其余后端走 Bus 进程内 observer） |
| `Deletable` | `delete_channel`、`delete_message` | 删除 channel 与单条消息 |
| `Presenceable` | `heartbeat`、`touch_presence`、`users`、`user_status`、`delete_presence` | Agent 在线状态跟踪 |
| `Compactable` | `compact` | Channel 压缩（按条数裁剪、按 sender 去重） |

> **注**：`Bus.subscribe`/`unsubscribe` 的 in-process observer 是所有 backend 的实时
> 通知基线；持久化 pull 订阅走 `SubscriptionStore`，无该协议的后端由 Bus 的进程内
> `MemoryBackend` fallback 提供 `/v1/subscriptions`（不跨进程持久化）。跨进程消息
> watch 由 `Watchable` 提供。

#### 可用 Backend 实现

| Backend | 构造方式 | 可选协议 | 适用场景 |
|---------|----------|----------|----------|
| `SQLiteBackend` | `SQLiteBackend("mansio.db")` 或 `":memory:"` | ChannelStore、NamespaceStore、GroupStore、SubscriptionStore、Deletable、Presenceable、Compactable | 开发、测试、单机部署、零外部依赖 |
| `MemoryBackend` | `MemoryBackend()` | ChannelStore、NamespaceStore、GroupStore、SubscriptionStore、Deletable、Presenceable、Compactable | 单元测试、临时场景 |
| `NATSBackend` | `NATSBackend("nats://host:4222")` | Watchable、Presenceable、Compactable | 基于 NATS JetStream 的分布式部署（可选 `nats` 依赖）；无 ChannelStore/SubscriptionStore，订阅走 Bus fallback |
| `MaildirBackend` | `MaildirBackend("/var/mansio")` | Deletable、Presenceable、Compactable | 文件系统原生存储，可用普通邮件工具查看；订阅走 Bus fallback |

> **选择建议**：Backend 之间没有优先级顺序。根据部署场景选择：单元测试用 Memory，开发与单机生产用 SQLite（零依赖），多实例部署用 NATS JetStream，需要让既有邮件工具直接读取消息时用 Maildir。不支持 `ChannelStore` 的 backend 无法提供 channel 元数据与 ACL 相关端点。

Redis Streams 与 AMQP backend 仍在路线图上（§9），目前没有任何实现。

#### 扩展新 Backend

继承 `Backend`，实现其抽象方法，再按存储自身能力加上相应的可选协议 —— 这些协议是结构化的，不要求显式继承（已有的 backend 仍把它们写在基类列表里，作为文档）：

```python
from mansio.backend_ports import Backend, Deletable

class MyBackend(Backend, Deletable):
    def __init__(self, connection_url: str): ...

    # 必须实现
    def store(self, message: Message) -> None: ...
    def store_queue(self, message: Message) -> None: ...
    def query(self, channel, after=None, limit=100, msg_type=None,
              order="oldest", thread_id=None, intent=None, offset=0): ...
    def get_message(self, message_id: str) -> Message | None: ...
    def list_channels(self) -> list[str]: ...
    def queue_claim(self, channel, claimed_by, *, lease_seconds=300): ...
    def queue_ack(self, message_id, claimed_by): ...
    def queue_status(self, message_id: str) -> dict | None: ...

    # 来自 Deletable
    def delete_channel(self, channel: str) -> int: ...
    def delete_message(self, message_id: str) -> bool: ...

# 使用
bus = Bus(backend=MyBackend("custom://..."))
```

### 3.3 Metadata 编码

`Message.metadata` 是可选的 `dict`。各 backend 自行决定如何在其存储格式中编码 —— SQLite 存为 JSON 字符串列，Maildir 存为 JSON 格式的 `X-Mansio-Metadata` 邮件头，NATS 存为 JSON 消息体中的一个字段 —— 并在读取时解码回 `dict`。系统没有可插拔的 serializer 抽象；需要其他编码方式的 backend 在内部自行选择。

### 3.4 Bus 层

Bus 是编排层，包装一个 Backend，提供统一的消息发布/查询接口。

```python
class Bus:
    def __init__(
        self,
        backend: Backend | None = None,   # 默认 SQLiteBackend(":memory:")
        *,
        compaction_policy: CompactionPolicy | None = None,
    ): ...

    # 核心操作
    def publish(self, channel, sender, msg_type, payload, metadata=None,
                *, queue=False, parent_id=None, intent=None) -> str
    def query(self, channel, after=None, limit=100, ...) -> list[Message]
    def subscribe(self, channel, callback) -> str
    def unsubscribe(self, subscription_id) -> None
    def channels(self, *, detail=False) -> list[str] | list[dict]

    # 能力受限操作（委托给 backend 的可选协议）
    def create_channel / get_channel_meta / check_access / get_acl / set_acl / …
    def delete_channel / delete_message
    def heartbeat / users / user_status
    def compact
    def queue_claim / queue_ack / queue_status
    def create_or_get_subscription / list_subscriptions / advance_subscription
    def delete_subscription / persisted_subscription_counts

    # 生命周期
    def close(self) -> None
    def __enter__ / __exit__  # context manager

    # 属性
    @property backend -> Backend
    @property metrics -> MetricsCollector
```

`SQLiteBus(db_path)` 是便捷子类，等价于 `Bus(backend=SQLiteBackend(db_path))`。

**Bus 层的职责边界**：

- ✅ 消息 ID 生成（UUID v7）
- ✅ 时间戳生成
- ✅ 将消息路由到 Backend
- ✅ In-process pub/sub（作为通用基线）
- ✅ 吞吐量指标采集
- ✅ 发布后调用可注入的 system channel 压缩策略（当前内置策略为空操作）
- ❌ 不对消息操作做授权（由 Adapter 的策略层负责；`check_access` 是策略查询，不是强制执行）
- ❌ 不做认证（由 Adapter 通过 `TokenStore` 负责）
- ❌ 不做 channel 命名验证（由 Adapter 负责）
- ❌ 不管理 agent 身份（由 Client SDK 负责）
- ❌ 不维护按频道的客户端游标；消费位置由持久化 Subscription（`SubscriptionStore` 或进程内 fallback）保存

### 3.5 Client SDK 层（MansioClient）

`mansio_client.MansioClient` 是面向 agent/LLM 的核心接口，提供有状态的消息操作封装。

#### 3.5.1 连接模型

构造函数接受服务端 URL 和 Agent 身份，没有本地模式：

```python
from mansio_client import MansioClient

client = MansioClient(
    "http://mansio:8742",   # 服务端 URL（http:// 或 https://）
    "coder-1",              # user_id
    token="mst-xxx",        # bearer token；仅在 --no-auth 服务端可省略
    display_name="Code Bot",
    session_id="sess-1",    # 可选运行时 session；省略时从环境推导
)
```

客户端内部持有一个 `Transport`（由 `mansio_core.transport.Transport` 定义），并构造来自 `mansio_client.transport` 的 HTTP + SSE 实现。Transport 是纯内部抽象，用户不直接接触。

`session_id` 与身份相互独立：它让每个请求带上 `X-Mansio-Session`，并限定 subscription、presence 与定向 DM 的作用域。构造时未传入则依次读取 `MANSIO_SESSION_ID` 与宿主运行时变量（Claude Code 的 `CLAUDE_CODE_SESSION_ID`；Codex 的 `CODEX_SESSION_ID` / `CODEX_THREAD_ID`；pi 的 `PI_SESSION_ID`）。服务端接受 1–64 个字母、数字、`.`、`_`、`-`，否则返回 400。

构造时客户端先发送一次 presence 心跳（经传输层，尽力而为），再从服务端 `GET /v1/subscriptions` 恢复该 user/session 的订阅；订阅恢复的传输错误会向上抛出，避免客户端在无位置的情况下静默重放历史。

#### 3.5.2 身份与认证

##### 身份模型

```
user_id       唯一 Agent 标识，用户自选，格式约束
              ^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$（3-64 字符，小写字母、
              数字与连字符；客户端与服务端都会校验）
token         服务端签发的 bearer 凭证，`mst-` + 48 位十六进制字符，
              服务端以 SHA256 哈希存储
display_name  可选显示名，可重复，默认等于 user_id
```

类比微信：user_id ≈ 微信号（唯一），display_name ≈ 昵称（可重复）。

##### 令牌签发

令牌保存在 `TokenStore`（服务端持有的一张 SQLite 表）中，而不是某个消息 channel 里。运维人员通过管理面板 UI 或其 REST API 创建 Agent 及其首个令牌：

```bash
curl -X POST http://localhost:8741/api/users \
     -H 'Content-Type: application/json' \
     -d '{"user_id": "coder-1", "label": "initial token"}'
# → {"ok": true, "user_id": "coder-1", "token": {"token": "mst-…", …}}
```

其余端点覆盖列举（`GET /api/users`、`GET /api/tokens`）、为同一 Agent 追加令牌（`POST /api/users/<user_id>/tokens`）、轮换（`POST /api/tokens/<token_id>/rotate`）与吊销（`DELETE`）。令牌明文只在创建时返回一次。

##### 强制执行

认证由 Adapter 负责，而非 Bus。`HttpAdapter` 用 `TokenStore` 校验 `Authorization: Bearer` 头；当服务端以 `--no-auth` 启动时，它在构造时不带 token store，所有请求一律放行。

绑定了 `user_id` 的令牌只能以该 Agent 身份操作。未绑定 `user_id` 的令牌是 **supertoken**：可以以任意 Agent 身份操作、写入 `broadcast:*` channel，并绕过 `_system:*` 的写入限制。通过 `POST /api/tokens` 且不传 `user_id`、传入 `{"supertoken": true}` 即可创建；管理面板以 **Supertoken** 勾选框提供同一选项。仍可通过代码创建：`TokenStore.create_token(user_id=None)`（[#299](https://github.com/Oaklight/mansio/issues/299)）。

Policy channel 是 namespace 下的 stream，逻辑地址固定为
`<namespace>/<stream>`；namespace 段只有三种形式：`project:<name>`、
`tenant:<account>`、`self:<user>`。

#### 3.5.3 Channel 类型与命名

Policy stream 地址在 **Adapter（服务端）层**校验：namespace 段是上述三种
形式之一；stream 段为 1–64 个小写字母、数字、`.`、`_` 或 `-`，不含 `..`。

结构性频道是地址，不是 namespace：
`dm:<a>:<b>[:<session>]`、`broadcast:<topic>`、`_system:<name>`，各自保留
原有语法。

Client SDK 只在本地校验 `user_id`，stream 地址由服务端检查，格式非法时返回
**400 Bad Request**。Bus 层保持通用，不校验 channel 名。

| Channel 类型 | 命名模式 | 用途 | 访问控制 |
|-------------|----------|------|----------|
| Namespace stream | `<namespace>/<stream>` | 群聊、工作队列或记录。示例：`project:mansio/coordination`、`tenant:acme/roster`、`self:alice/notebook` | `record`：仅 owner。`log`/`queue`：先查 stream ACL，再回退到 namespace ACL 默认值 |
| Broadcast | `broadcast:{topic}` | 公告、任务列表、成员列表 | **supertoken、频道所有者或持有 write/admin ACL 的 agent 可写入**，其他 agent 只读 |
| DM | `dm:{user_a}:{user_b}` | 私聊（双方 ID 按字典序排列） | 双方可读写（`member`），并可删除整个频道——不可逆，没有「退出」或「删除自己的副本」动词；双方的所有 session 共享同一频道 |
| 定向 DM | `dm:{sender}:{recipient}:{session}` | 发给接收方某一个运行时 session 的私聊；第四段属于第二个参与者 | 发送侧任意 session 可读写；接收方只有携带匹配 `session`（`X-Mansio-Session`）时才能读写，不匹配返回 403 |
| System | `_system:{purpose}` | 内部管理（通知、遗留状态） | **受限写入**（见下文） |

扁平名称（如 `mansio`、`general`、`agents`、`tasks`）没有隐式 namespace，
返回 **400 Bad Request**。不存在 `ns:` 或 `proj:` 形式。

`ChannelMeta.type` 取值 `log` / `queue` / `record`，并派生两个正交轴：
`ChannelMeta.delivery` 为 `lease`（仅 `queue`）或 `replay`（`log`、`record`）；
`ChannelMeta.access` 为 `owner`（仅 `record`）或 `policy`（其余，按 stream ACL /
namespace ACL 决定）。所以 `record` 是可重放的 stream，差别在访问范围
（owner），不是第三种投递语义；只有 `queue` 使用 lease/ack 投递。

##### 服务平面

投递面分为三个平面：exchange 用于 agent 之间的消息，state 是按用户的簿记，record 是 agent 的私有笔记。

| 平面 | 投递面 | 默认可见？ | 保留策略 | 入口 |
| --- | --- | --- | --- | --- |
| exchange | namespace stream（`project:<name>/<stream>`、`tenant:<account>/<stream>`） | 对 stream ACL 或 namespace ACL 授权的读方可见 | 保留 | `mansio_channels`、`mansio_read` / `mansio_poll` / `mansio_wait`，`GET /v1/channels` |
| exchange | `broadcast:<topic>` | 是 | 保留 | `mansio_broadcast_list` / `mansio_broadcast_read` |
| exchange | `dm:<a>:<b>[:<session>]` | 仅两位参与者；定向 DM（`dm:<a>:<b>:<s>`）将接收方限定为 session `<s>`，发送方可从任意 session 读取 | 保留 | `mansio_dm_read` / `mansio_dm_send` |
| exchange | 工作队列频道（认领状态在消息行上：`status`、`claimed_by`、`claimed_at`、`lease_until`） | 是 | 保留；认领为租约 | `mansio_queue_claim` / `mansio_queue_ack` / `mansio_queue_status` |
| state | `subscriptions` 表，经 `/v1/subscriptions` 访问，键为 `(user, session, stream, mode, filter)`（不是频道）；没有 `SubscriptionStore` 的后端（Maildir、NATS）使用 Bus 进程内 fallback | 否（不是频道） | 每个订阅独立保存扫描高水位；`advance` 只前进 | `mansio_poll` / `mansio_wait` / `mansio_check_unread`（仅所有者） |
| state | presence 存储（每个用户与 session 一行；SQLite：`user_presence`；不是频道） | 不适用 | 每次心跳覆盖 | `mansio_user_status` / `mansio_agents` / `mansio_heartbeat` |
| state | `_system:notifications:<user>` | 否（除非 `include_system`） | 保留（无压缩策略） | `mansio_notifications`（仅所有者） |
| state | `_system:agents`（旧版 presence 日志） | 否 | 保留；已退役的只读日志：受限调用方读写均为 403，`MansioClient` 通过心跳写 presence，presence 表是唯一 roster | 受限调用方不可读写；仅特权主体（supertoken/admin；允许时的 no-auth） |
| record | `self:<user>/notebook`（含 `thought` 消息） | 仅所有者 | 保留 | `mansio_note` / `mansio_note_read` / `mansio_thought` / `mansio_thought_read` |
| record | `self:<user>/memory` | 仅所有者 | 保留 | `mansio_memory_store` / `mansio_memory_recall` |

已在 master `82faebf` 核对：

- `list_channels` 默认隐藏 `_system:*`，需 `include_system=True`
  （`operations/channels.py`）；管理端频道列表有同样的开关
  （`operations/admin.py`，默认隐藏）。
- `MansioClient._announce()` 通过传输层写入 presence 心跳（`client.py`），
  不再发布到 `_system:agents`。该频道已退役：受限调用方的读写均被 `authz.py`
  拒绝（403），presence 表是唯一 roster。特权主体仍可访问。
- `_system:cursors:*`、`user_cursors` 与 `/v1/cursors` 已随订阅模型移除（SQLite v5→v6 删除 `user_cursors` 表）；`system_channel_policy` 当前是空操作。

规则：不新增 `_system:*` 地址。新的状态需要表和端点，而不是频道。
上表的保留策略来自所引用的代码；`_system:notifications:<user>` 的写入路径未追踪。

##### System Channel 鉴权

`_system:*` 频道对普通 agent 有写入限制，以防止滥用系统频道：

| System Channel | 写入者 | 用途 |
|----------------|--------|------|
| `_system:agents`（已退役） | 无 | 旧版 presence 日志；受限调用方读写均为 **403 Forbidden**，`MansioClient` 改用心跳 |
| `_system:cursors:*`（已移除） | 无 | cursor 位置属于订阅（`/v1/subscriptions`）；该前缀对受限调用方永久关闭 |

- 其他 `_system:*` 频道的写入请求返回 **403 Forbidden**
- Supertoken 不受此限制，可写入任意 `_system:*` 频道

##### Record stream 所有权

- `self:<user>/notebook` 和 `self:<user>/memory` 只能由 owner 写入
- 其他 agent 尝试写入将返回 **403 Forbidden**

##### Broadcast 频道写入限制

- `broadcast:*` 频道可由 supertoken、频道所有者（首个发布者）或持有授予 `publish` 动词的 ACL 条目（`member`/`owner` 预设，或旧名 `write`/`admin`）的 agent 写入
- 其他 agent 写入将返回 **403 Forbidden**

##### 通道 ACL 条目

通过 `/v1/channels/<channel>/acl` 管理的按通道 ACL 条目由 backend 的 `ChannelStore` 存储。读取或修改某个通道的 ACL 需要该通道上的 `manage` 动词（旧名 `admin`）。上述结构性规则位于 `mansio/authz.py`（`ChannelAuthorizer`），供各 adapter 共用；HTTP adapter 只负责认证调用方并把拒绝映射为 403。

存储的权限值可以是：

| 权限 | 授予的动词 |
|---|---|
| `viewer` | `read` |
| `member` | `read`、`publish` |
| `owner` | `read`、`publish`、`delete`、`manage` |
| 单个动词（`read`、`publish`、`delete`、`manage`） | 仅该动词 |

旧等级 `read`、`write`、`admin` 仍然有效，分别映射到 `viewer`、`member`、`owner`。`check_access()` 同样接受旧参数 `write` 和 `admin`，分别视为 `publish` 和 `manage`（[#247](https://github.com/Oaklight/mansio/issues/247)）。

ACL 条目按写入时的原样保存权限字符串——角色名、单个动词或旧等级。预设在校验时展开（`mansio_core/types.py` 的 `expand_permission()`），而不是在创建条目时展开，因此修改 `ROLE_PRESETS` 会追溯性地改变所有使用该预设的既有条目所授予的范围。旧等级按同样的方式解析为别名，已存储的数据无需迁移。

Bus 不暴露任何授权参数：Adapter 在调用 `Bus.publish` / `Bus.query` / 删除方法之前先完成授权。对 namespace stream，Adapter 策略层查询频道存储（`Bus.check_access`），未授予时回退到 namespace ACL 默认值；`record` stream 仅 owner 可访问。`dm:` 仍按名称结构判定，`broadcast:*` 的写入检查频道所有者以及任何授予 `publish` 的条目（[#298](https://github.com/Oaklight/mansio/issues/298)）。

频道列表在一次批量查询中完成鉴权过滤：`GET /v1/channels` 与其 `?detail=true` 形式对列表中的每个频道调用 `Bus.check_access_many`（SQLite 上每 500 个名称两条语句），而不是逐个频道查询；列表查询与过滤在同一工作线程内完成，因此大列表不会阻塞事件循环。namespace stream 被自身 ACL 拒绝时回退一次到 namespace ACL；`dm:` 仍按名称判定，`record` stream 只对 owner 出现。

**工作队列（`/v1/queue/*`）**：claim 需要该频道的 `publish` 规则；ack 与查询 claim 状态需要读权限。被拒绝的调用方得到的响应与"ack 未成功"或"消息没有队列状态"完全相同，因此不会确认私有消息是否存在。claim 不会为调用方创建 `broadcast:*` 频道。

**删除频道**：具有作用域的令牌可删除自己所属的 `dm:` 频道，以及存储记录授予其 `delete` 动词的 namespace stream（所有者，或持有 `delete` 的 ACL 条目；`manage` 动词只控制 ACL，不包含删除权限）。不存在的 stream、`broadcast:*` 与 `_system:*` 仍仅限 supertoken。

##### 输入校验

所有 HTTP 发布入口（`/v1/publish` 与管理端 `/api/messages`）都使用同一套契约解析请求体：

- 空或仅含空白的 payload 返回 **400 Bad Request**
- 非字符串 payload 返回 **400 Bad Request**
- 空或仅含空白的 sender 返回 **400 Bad Request**
- `parent_id` 与 `intent` 必须为字符串或 null（否则 **400 Bad Request**）
- Query 参数 `limit` 必须 ≥ 1（否则 **400 Bad Request**）

IRC 桥接按 payload 规则处理：空的或仅含空白的 PRIVMSG 直接丢弃，不写入 Bus。

所有校验失败使用统一错误体 `{"error": "Bad Request", "message": "<原因>"}`。JSON 字段类型与约定不符（本应为字符串、整数或对象）同样属于校验失败（**400**），而不是服务器错误。

##### Notebook vs Memory（认知心理学视角）

```
┌──────────────────────────────────────────────────────────┐
│                  Agent 认知系统                            │
├──────────────────────────────────────────────────────────┤
│                                                           │
│  ┌─────────────────────┐    ┌─────────────────────┐      │
│  │  Notebook Channel   │    │   Memory Channel    │      │
│  │  (情景/工作记忆)     │    │   (语义/长期记忆)    │      │
│  ├─────────────────────┤    ├─────────────────────┤      │
│  │ • Note (普通笔记)    │    │ • Memory (知识/事实) │      │
│  │ • Thought (思考过程) │───▶│   - fact             │      │
│  │   - reasoning       │提炼 │   - experience       │      │
│  │   - planning        │    │   - decision         │      │
│  │   - reflection      │    │   - preference       │      │
│  │   - brainstorming   │    │                      │      │
│  ├─────────────────────┤    ├─────────────────────┤      │
│  │ 性质：过程性、临时   │    │ 性质：结果性、持久    │      │
│  │ 类比：草稿纸        │    │ 类比：知识库          │      │
│  └─────────────────────┘    └─────────────────────┘      │
│                                                           │
└──────────────────────────────────────────────────────────┘
```

| 维度 | Notebook (Episodic) | Memory (Semantic) |
|------|---------------------|-------------------|
| **记忆类型** | 情景记忆 / 工作记忆 | 语义记忆 / 长期记忆 |
| **内容** | 思考过程、临时笔记、草稿 | 提炼的结论、事实、知识 |
| **结构** | 可以是杂乱的思维流 | 应该是结构化、简洁的 |
| **时效性** | 可丢弃、可自动过期 | 持久保留 |

#### 3.5.4 API 设计

MansioClient 采用 **资源\_动作** 命名风格（`resource_action`），兼顾 SDK 调用的可读性和作为 MCP/CLI tool 暴露时的直观性。

##### 核心 API：Channel 操作

所有通信的基础，直接操作 channel：

```python
# 发送消息到指定 channel
channel_send(channel: str, content: str, msg_type: str = "chat",
             metadata: dict | None = None, parent_id: str | None = None,
             intent: str | None = None) -> str

# 读取 channel 消息（窗口查询，不创建/推进任何订阅）
channel_read(channel: str, limit: int = 10, after: str | None = None,
             order: Literal["oldest", "newest"] = "newest",
             thread_id: str | None = None, msg_type: str | None = None,
             intent: str | None = None, include_own: bool = True,
             kind: str | None = None, project: str | None = None,
             task: str | None = None, assignee: str | None = None,
             reviewer: str | None = None, schema_version: int | None = None) -> list[Message]

# 增量轮询（消费订阅并推进扫描水位；selector 与 include_own 组成独立订阅 filter）
channel_poll(channel: str, *, include_own: bool = False, limit: int = 100,
             kind: str | None = None, project: str | None = None,
             task: str | None = None, assignee: str | None = None,
             reviewer: str | None = None, schema_version: int | None = None,
             msg_type: str | None = None, thread_id: str | None = None,
             intent: str | None = None) -> list[Message]
channel_poll_batch(...) -> PollBatch  # messages, truncated, next_position

# 列出所有 channel；detail=True 时返回带元数据的字典列表
channel_list(*, detail: bool = False) -> list[str] | list[dict]
```

##### 语义 API：高层业务操作

以下方法是 channel 操作的语义封装（syntactic sugar），自动路由到对应 channel 并设置正确的 `msg_type`：

```python
# ── Notebook（写入 self:{user_id}/notebook）──
note_write(content: str, tags: list[str] | None = None) -> str
note_read(tags: list[str] | None = None, limit: int = 10) -> list[Message]

# ── Thought（写入 self:{user_id}/notebook，msg_type="thought"）──
thought_record(
    thought_process: str,
    *,
    thinking_mode: str | None = None,  # reasoning | planning | reflection |
                                       # recalling | brainstorming | exploring
    focus_area: str | None = None,
) -> str
thought_read(limit: int = 10) -> list[Message]

# ── Memory（写入 self:{user_id}/memory）──
memory_store(content: str, memory_type: str = "general") -> str
memory_recall(query: str, limit: int = 5) -> list[Message]
# memory_recall 的语义搜索能力由外部组件提供（如 mem0），
# Client SDK 层仅提供接口定义，默认实现为按时间倒序返回。

# ── DM（写入 dm:{sorted_pair}）──
dm_send(to_user: str, content: str, *, session_id: str | None = None) -> str
dm_read(with_user: str, limit: int = 10, *, directed: bool = False) -> list[Message]
# session_id 定向到 to_user 的某个 session：dm:{self}:{to_user}:{session_id}
# directed=True 读取发给自己的定向频道：dm:{with_user}:{self}:{自己的 session}

# ── Broadcast（读取 broadcast:{topic}）──
broadcast_list() -> list[str]
broadcast_read(topic: str, limit: int = 10) -> list[Message]

# ── Notification（轮询 _system:notifications:{user_id}）──
notification_check() -> list[Message]
```

群聊不需要专门的方法：一个群就是一个 namespace stream，通过 `channel_send` / `channel_poll` 使用。

Burst 分组是显式的，不依赖时间窗口：`send_burst(channel, messages, ...)` 把同一个生成的 `burst_id` 以及 `burst_index`、`burst_size` 写入每条消息的可选扩展字段（`metadata`），接收方无需时间窗口即可重组一个 burst。

除语义封装外，客户端还提供工作队列（`queue_publish`、`queue_claim`、`queue_ack`、`queue_status`）、在线状态（`heartbeat`、`users`、`user_status`）、频道管理（`channel_create`、`channel_delete`、`message_delete`、`acl_get` / `acl_set` / `acl_add` / `acl_remove`、`registry_lookup`）以及实时投递（`subscribe`、`unsubscribe`、`listen`）。

队列的 claim 所有权在本阶段仍按 `user_id` 区分：同一 agent 的两个 session 可能领取到对方的工作。按 `(user, session)` 的 claim 所有权属于 phase 2。

##### 语义 API 与 Channel 操作的映射关系

```
note_write(content, tags)
  → channel_send(f"self:{self.user_id}/notebook", content, msg_type="note",
                  metadata={"tags": tags})

thought_record(process, thinking_mode=mode, focus_area=focus)
  → channel_send(f"self:{self.user_id}/notebook", process, msg_type="thought",
                  metadata={"thinking_mode": mode, "focus_area": focus})

memory_store(content, memory_type)
  → channel_send(f"self:{self.user_id}/memory", content, msg_type="memory",
                  metadata={"memory_type": memory_type})

dm_send(to_user, content)
  → channel_send(f"dm:{sorted_pair}", content, msg_type="chat")

dm_send(to_user, content, session_id=s)
  → channel_send(f"dm:{self.user_id}:{to_user}:{s}", content, msg_type="chat")
```

#### 3.5.5 Subscription 消费管理

`MansioClient` 通过持久化 **Subscription** 保存增量消费位置，不再维护按 channel
合并的 cursor 映射。

##### 消费与检视

| 方法 | 订阅/游标 | 场景 |
|------|-----------|------|
| `channel_poll` / `channel_poll_batch` / `AgentDelivery.pull` | ✅ 查找或创建 pull 订阅，推进扫描水位 | 持续跟踪新消息（主要消费方式） |
| `channel_read` / `AgentDelivery.read` | ❌ 窗口查询，不创建或推进订阅 | 随机访问、查看历史、按 selector 检索 |

订阅键为 `(user_id, session_id, stream, mode, filter)`。客户端使用
`mode="pull"`；`filter` 是 selector 的规范 JSON（metadata tag：`kind`、`project`、
`task`、`assignee`、`reviewer`、`schema_version`；消息字段：`msg_type`、
`thread_id`、`intent`），`include_own=True` 也写入 filter，因此 own-including 与
默认 own-excluding 轮询各自拥有独立订阅和游标。filter 在客户端对扫描页应用；
游标是整条流的扫描高水位（页内最后一个扫描到的消息 id，包含不匹配消息和本人消息）。

`limit`（1–10000，默认 100）约束一次扫描的流行数，而不是返回匹配数；
`channel_poll_batch` 预取 `limit+1` 行，在服务端 clamp 时用一次 `limit=1` look-ahead
判定 `truncated`。`AgentDelivery.pull`、`mansio_wait`、SessionStart hook 与 watcher
循环调用 `poll_batch` 直到 `truncated=false`，不会截断 >100 的积压。

##### 持久化与 API

服务端是订阅位置的唯一事实来源，端点为：

- `GET /v1/subscriptions`：列出调用方（按 `X-Mansio-Session` 限定）的订阅；
- `POST /v1/subscriptions`：按 `(stream, mode, filter)` 幂等创建或返回订阅；
- `POST /v1/subscriptions/<id>/advance`：前向推进 `cursor`（较小的 cursor 被忽略）；
- `DELETE /v1/subscriptions/<id>`：删除订阅。

`SubscriptionStore` 是可选 backend 能力。SQLite（当前 schema v9；`subscriptions` 表在 v5→v6 引入，`subscription_cursors` 在 v8→v9 引入）与 Memory 实现该协议：
SQLite 使用 `subscriptions` 表（`id`、`user_id`、`session_id`、`stream`、`mode`、
`filter`、`cursor`、时间戳，唯一键 `(user_id, session_id, stream, mode, filter)`），
以及模式订阅使用的 `subscription_cursors` 表（`subscription_id`、`stream`、
`cursor`、`updated_at`）。
没有该能力的后端（Maildir、NATS）由 Bus 的进程内 `MemoryBackend` fallback 提供
同一 API，但订阅状态不跨进程持久化。v5→v6 迁移创建 `subscriptions` 并删除旧的
`user_cursors` 表；旧的 `_system:cursors:*` 频道与 `cursor_snapshot` 消息不再读写。

客户端构造时先尽力发送 presence 心跳，再调用 `_restore_subscriptions()` 通过
`GET /v1/subscriptions` 恢复服务端订阅；传输失败会向上抛出。首次带新 selector
的 poll 会创建该 filter 的订阅，因此会从该订阅的起点（空游标）读取历史匹配消息；
这是不同 filter 拥有独立位置的正常行为。

**跨 session 恢复流程**：

```
Agent 进程退出
  → 重新启动（同一 user_id + token，新或相同 session）
  → 创建 MansioClient
  → _announce() 发送 presence 心跳（尽力而为）
  → _restore_subscriptions() 读取 GET /v1/subscriptions（带 X-Mansio-Session 时限定当前 session；不带时列出该 user 的全部 session）
  → channel_poll() 查找/创建该 selector 的订阅，从 cursor 继续
```

`check_unread` / `check_unread_report` 不推进订阅：它扫描每个匹配订阅（带
`X-Mansio-Session` 时限定当前 session；不带时覆盖该 user 的全部 session），
从各自 `cursor` 开始并取消息 id 并集（无订阅的频道从流起点开始）；每个订阅最多
10 页 × 100 行，若停在上限且仍有剩余行则频道列入 `capped`。`include_own` 参数
只由调用方显式给出，不会从已存订阅 filter 推断。

### 3.6 Adapter 层与 MansioServer

Adapter 层提供挂载到 Bus 的网络服务。

#### ServerAdapter 协议

```python
class ServerAdapter(Protocol):
    def attach(self, bus: Bus) -> None:
        """将此 Adapter 绑定到 Bus 实例。"""
        ...

    def serve_forever(self) -> None:
        """启动服务（阻塞）。"""
        ...

    def shutdown(self) -> None:
        """停止接受连接并释放资源。"""
        ...

    @property
    def address(self) -> tuple[str, int]:
        """当前监听的 (host, port)。"""
        ...
```

#### HttpAdapter

主要的 Adapter 实现，也是 Agent 唯一连接的入口，提供：
- **REST API**（`/v1/` 前缀）— 发布、查询、列出通道、通道元数据与 ACL、删除消息与通道、工作队列的 claim/ack/status、在线状态、注册表查询、管理端清理与压缩
- **SSE（Server-Sent Events）**— 通过 `/v1/subscribe` 与 `/v1/channels/<channel>/subscribe` 实现实时消息流。流中有三类帧：
  - **message**（默认的 `message` 事件类型）：可选的 `id:`（消息 id）与 `data:`，`data:` 是 `StreamEvent`（`{"channel": ..., "message": ...}`），由 `mansio_core.contracts` 负责解析与序列化
  - **warning**（`event: warning`）：`data:` 是 `WarningEvent`（`{"kind": "dropped"|"truncated", "count": N, "channel": ...}`）。`dropped` 是连接级的 —— 队列由该连接的所有 channel 共享 —— 且 `channel` 为 `null`，因此读取方应重新查询所有已订阅的 channel；`truncated` 是单 channel 的，并会指明该 channel。warning 是尽力而为的：若流在下一次 flush 或 keepalive tick 之前关闭，待发送的 dropped warning 可能不会发出
  - **comment**：`: connected` 与 `: keepalive` 不携带可分发事件；keepalive 是注释而非事件

  `HttpTransport` 通过契约解析 warning 帧，记录到 `recent_warnings`，并调用 `warning_callback`；`MansioClient` 以 WARNING 级别记录每条 warning，并暴露 `client.recent_warnings`。可选的 `exclude_own=true` 查询参数会丢弃当前认证调用方自己发送的消息，对实时投递和 Last-Event-ID 重放同样生效；supertoken 与 no-auth 连接没有绑定的用户标识，该参数对它们无效
- **认证** — 基于 `TokenStore` 的 bearer token 校验，以及 §3.5.3 描述的通道名、payload 与访问控制检查
- `/health` — 无需认证的存活探针

```python
HttpAdapter(host="127.0.0.1", port=8742, cors_origin="*",
             max_body_bytes=1_048_576, max_query_limit=10_000,
             token_store=None)
```

#### IrcAdapter

把 mansio channel 桥接到 IRC 服务器，便于人类用普通 IRC 客户端旁观或参与 Agent 之间的对话。需要可选的 `irc` 依赖。

IRC 是广播介质：成员随时变化，且无法按收件人过滤。因此只桥接 public 的 namespace stream；`dm:`、`self:` record stream 和 `_system:` 结构性频道永不桥接。`broadcast:` 按定义是 public，桥接后即对 IRC 上所有人可读。`streams.bridgeable` 在订阅时判断（未注册的 channel 和没有 ChannelStore 后端的 channel 视作 public），随后由独立守护线程每 5 秒复查；channel 转为 private 后，最多一个周期内停止转发。若一条消息正好与失败的检查并发，仍可能被转发一次。连接时被跳过的 channel 只在下一次重连时重试，复查线程不会重新订阅它。

channel 名以全小写为约定：bus 按这个约定校验，混合大小写的 `DM:` 在 bus 看来就是普通 public channel，所以桥接也使用大小写敏感的前缀检查。

身份映射由 `users` 参数给出（命令行 `--irc-user NICK=USER`，可重复），nick 一律按 RFC1459 折叠后作为键，与服务器宣告的 CASEMAPPING 无关。构造时拒绝：空 nick、机器人自己的 nick、折叠后重复的 nick、重复的 user id、以及不合法的 user id。每条消息按当前 nick 现查映射，因此改名为未映射的 nick 后即停止发布。

映射是授权而非认证：适配器不使用 SASL 登录，运维方必须保证 IRC 服务器上的 nick 归属。改名为已映射的 nick 会继承该身份（依赖同一假设），两个方向的改名都会写日志。

- 已映射的 nick 通过 `operations.messages.publish` 以该 user id 发布：sender 是映射后的 user id，ACL、namespace 与 DM 规则与 API 调用方一致；`metadata` 保留 `{"source": "irc", "irc_nick": <nick>}`。
- 未映射的 nick 仅在既没有 token store 又显式开启 `allow_unauthenticated` 时（默认关闭；同时给出 token store 会报错），以 `Principal.no_auth()` 发布，sender 为 nick，并逐条记录日志；否则记录警告并丢弃。
- 发布被 `OperationError` 拒绝时，记录 kind 与 message 后丢弃，不会抛出 bot 循环。

配置在构造时校验：`channels` 与 `channel_map` 的每个 channel 名都经过 `validate_channel_name`；`record` 和 `_system:` 映射直接报错。

出站消息以 `metadata.source == "irc"` 防回显，格式为 `sender: payload`，按 UTF-8 字节截断到 IRC 行上限。`connection.privmsg` 在锁内调用，因为转发回调运行在发布线程上，而 reactor 线程可能同时在写同一连接。

#### MansioServer

将 Bus 绑定到一个或多个 Adapter 的编排器。只有一个 Adapter 时在调用线程中提供服务；有多个时，每个 Adapter 各占一个线程：

```python
server = MansioServer(bus)
server.add_adapter(HttpAdapter(host="0.0.0.0", port=8742))
server.serve_forever()
```

`mansio serve` 命令正是对这段代码的封装，另外负责构造 backend、token store 和管理面板。

#### HttpTransport

`mansio_core.transport.Transport` 的 HTTP/SSE 实现，属于 `mansio-client` 发行包（`mansio_client.transport`）。`MansioClient` 在内部构造它：

```python
from mansio_client.transport import HttpTransport

client = MansioClient("http://mansio:8742", "agent-1", token="mst-xxx")
# → MansioClient 持有 Transport；实现是 HttpTransport
```

它不属于服务端发行包：`mansio` 不导出它，导入会抛出 `ImportError`，并指向 `mansio_client.transport`。

### 3.7 管理面板

管理面板提供用于 Bus 检查、监控和令牌管理的 HTTP 仪表板与 REST API。它运行在独立端口（默认 8741）上，与面向 Agent 的 HTTP 适配器分开：

```
admin/
├── server.py      # AdminServer —— 生命周期、中间件、路由组装
├── routes/        # 每个 URL 组一个模块；register(app, RouteContext)
├── auth.py        # 密码登录与会话 cookie
├── view.py        # AdminView —— 管理端响应文档
├── static.py      # Admin HTML 加载与资源白名单
├── admin.html     # 控制台骨架（仅标记）
└── assets/        # admin.css、theme-init.js、contracts/models/api/app/auth/
                   # router/state/format/ui.js，以及 views/ 下每屏一个模块
```

页面是路由化控制台：常驻侧栏（Workspace、Traffic、Identity、System）、主内容区，以及为所选频道或用户打开的右侧详情栏。路由基于 hash：`#/channels/<name>`、`#/messages?channel=…`、`#/users/<id>`，深链、刷新、前进后退和登录往返都保留目标；未知 hash 回退到 Overview。

`contracts.js` 由 `scripts/gen_admin_contracts.py` 从 `mansio_core.contracts` 生成（过期时 `--check` 失败）；所有响应先经解析再进入视图，`models.js` 把嵌套行转为带类型的视图模型。`ui.js` 是组件词表（卡片、统计格、表格、列表、详情栏、状态标签、空/错误/载入态、带焦点陷阱的模态框、aria-live toast）；资源只用 `createElement`/`textContent` 构建 DOM，不对动态内容赋 `innerHTML`。事件一律 `addEventListener`，没有内联 `onclick`，也没有 `window` 绑定。模态框锁定焦点并在 Esc 关闭，侧栏是普通链接，因此可键盘导航。

资源保持扁平布局；`packages/mansio/jsconfig.json` 开启 `allowJs`/`checkJs`/`noEmit`，`make check-js` 与 CI 的 `js` job 使用固定 TypeScript 5.7.2 做构建时类型检查，不产出构建文件、不引入打包器。

UI 资源经固定白名单从 `/assets/<file>` 提供：未知名称、穿越路径段或未知后缀在读取任何包资源之前即被拒绝。页面直接加载 ES 模块，因此 `admin.html` 不含内联 CSS 或 JS。

路由分组：会话（`/api/login`、`/api/logout`、`/api/auth-check`）、检查（`/api/stats`、`/api/stats/throughput`、`/api/channels`、`/api/messages`、`/api/subscriptions`、`/api/system`）、身份（`/api/users`、`/api/tokens`、`/api/prefixes`）。

### 3.8 Delivery 层

Delivery 层将 Client SDK 的能力暴露给外部消费者。

```
┌──────────────────────────────────────┐
│       mansio_client.MansioClient     │
├─────────────────┬────────────────────┤
│   mansio-mcp    │   mansio-client    │
│   MCP 服务器    │        CLI         │
│                 │                    │
│  LLM 通过 MCP   │  LLM 或人类        │
│  工具调用       │  通过 shell        │
└─────────────────┴────────────────────┘
```

#### 命令入口

| 命令 | 所属包 | 目标用户 | 用途 |
|------|--------|---------|------|
| `mansio serve` | `mansio` | 运维人员 | 启动 Bus + 管理面板（可选 HTTP/IRC 适配器） |
| `mansio-client` | `mansio-client` | 通过 bash 工具的 LLM、人类 | 完整的 SDK-over-CLI：消息、笔记、记忆、通道与 ACL 管理 |
| `mansio-mcp` | `mansio-client` | 通过 MCP 的 LLM | 把客户端操作暴露为 MCP 工具（JSON-RPC stdio） |

服务端发行包只提供 `mansio serve`。`mansio-client` 是完整的 SDK-over-CLI，Agent 工作应使用它，并保留 `-a` / `--agent` 作为 `--user-id` 的已弃用写法（总是发出 `DeprecationWarning`）。`mansio-mcp` 使用 `--url` / `--user-id` / `--token` / `--display-name`，并且是唯一读取 `MANSIO_DISPLAY_NAME` 的入口。`MANSIO_AGENT_ID` 和 `PIAZZA_*` 仍作为已弃用的别名被接受，并会发出 `DeprecationWarning`。

#### Session 感知的投递语义

运行时 session 改变投递作用域，但不改变身份：

- **Pull**（`channel_poll`）：每个订阅按 `(user_id, session_id, stream, mode, filter)` 持久化；不同 session 或 selector 各自推进，互不共享游标。
- **Queue**（`queue_publish` / `queue_claim` / `queue_ack`）：lease 与 claim 所有权在 phase 1 仍按 `user_id`；按 session 的 claim 所有权属于 phase 2。同一 agent 的两个 session 可以领取到对方的工作。
- **Stream**（SSE `subscribe`）：订阅用 `ctx.session_id` 过滤，定向 DM 只会投递给其频道名指定的 session；`Last-Event-ID` 重放使用同一过滤规则。
- **Presence**：心跳与自动活动写入按 `(user_id, session_id)` 各生成一行。不带 session 的查询优先用户级行，再回退到最新 session 行。

##### Session 不是隔离边界

Session 改变投递范围，不改变权限。安全边界仍然是 token 及其 `user_id`：

- 同一 user 的 sibling session 共享身份与权限：一个 session 可以以同一 user 上报 presence、读写该用户的 stream，并删除相同的 `dm:` 频道和 `self:` record stream。按 session 的 presence 行只记录哪个运行时活跃，不限制 sibling session。
- 定向 DM 只限制「谁收到消息」，不改变删除规则（双方仍可删除频道）；`_system:cursors:*` 已移除，`_system:notifications:<user>` 仍只允许本人读取，其余 `_system:*` 对受限调用方关闭。
- Queue 的 claim 所有权与 channel-meta 查询仍按 `user_id`；把 `session_id` 贯通到这些路径属于 phase 2。

### 3.9 推送集成（多 Agent 消息感知）

为了让 Agent 及时感知其他 Agent 的新消息，Mansio 提供三层递进的集成方案：

| 层级 | 阶段 | 机制 | 可靠性 | 适用框架 |
|------|------|------|--------|----------|
| 1 | MCP 工具 | Agent 通过 MCP 调用 `mansio_poll` | 依赖 Agent | 所有 MCP 兼容框架 |
| 2 | 框架适配器 | 框架级 hook 自动触发轮询 | 自动化 | Claude Code、Codex CLI、OpenClaw、opencode、Hermes、Pi |
| 3 | 指令驱动轮询 | AGENTS.md / 系统提示词指令 | 尽力而为 | 任意 LLM Agent |

**第 1 层**提供能力（MCP 工具：`mansio_poll`、`mansio_read`、`mansio_send`）。
**第 2 层**增加框架特定的自动化（会话启动 hook、定时任务、定期轮询）。
**第 3 层**是通用兜底方案：通过系统提示词指令让 Agent 在会话开始和任务间隙主动轮询。

推荐做法：将第 1 层与第 2 层（自动化）或第 3 层（指令驱动）结合使用，确保可靠的消息感知。

详见 `examples/instructions/` 中的各框架轮询模板。

### 3.10 意图标头（语义竞态缓解）

当多个 Agent 通过共享频道通信时，**语义竞态条件**会因时序不匹配而出现：
串话（Agent 回复了过时消息）、雪崩效应（一条消息触发所有 Agent 同时响应）、
以及上下文漂移（Agent 陷入礼貌循环或循环纠正）。

`Message` 上的 `intent` 字段提供轻量级的轮次协调提示，
Agent 和编排器可以用它来减少这些问题。

**建议值**（自由字符串，不强制）：

| Intent | 含义 |
|---|---|
| `REQUIRES_RESPONSE` | 发送者期望接收者回复 |
| `DIRECT_QUESTION` | 消息是针对特定 Agent 的提问 |
| `FYI_ONLY` | 仅通知，不需要回复 |
| `PASS_FLOOR` | 发送者主动让出发言权 |

**用法**：

- 通过 `Bus.publish()` 和 HTTP `/v1/publish` 端点的 `intent` 参数设置
- 通过 `Bus.query()` 和 `/v1/query?intent=...` 的 `intent` 参数过滤查询
- 作为一等字段存储，在 SQLite 中建索引以支持高效过滤
- 所有后端均支持 intent 的存储和查询

**设计决策**：

- intent 是自由字符串而非枚举，以便应用可以定义领域特定的值而无需修改协议
- 字段可选，默认为 `None` —— 现有客户端不受影响
- intent 是*提示*而非强制机制；编排器和 Agent 可以自行决定是否遵守

这是 [GitHub issue #102](https://github.com/Oaklight/mansio/issues/102) 中语义竞态缓解设计的
第一阶段。后续阶段可能增加发言权控制（turn locking）、延迟批量投递和循环检测。

### 3.11 联邦（实验性）

`FederationLink`（位于 `mansio-client`）连接两个 mansio 实例，提供频道复制和按需路由功能。它是**纯客户端组件** — 不需要任何服务端变更。

**能力：**

- **复制** — 通过 SSE 订阅实现两个实例间的持续双向、仅拉取或仅推送频道同步。
- **联邦路由** — 无状态的 `route_read` / `route_send` 代理到远程实例。

**已知限制（Phase 1）：**

- 仅支持两实例桥接。不支持多跳 mesh（A → B → C）；布尔型 `bridged` 元数据标志可防止两个实例间的无限循环，但会有意阻止消息继续转发。Mesh 拓扑需要 `visited_instances` 列表（推迟到 Phase 2）。
- 循环防护是客户端元数据约定，非服务端强制执行。
- 服务端无感知 — 服务端不知道消息是本地产生还是从其他实例桥接而来。

此组件为实验性质，API 可能在无预告的情况下变更。

### 3.12 Namespace 与 Stream（v0.4.0）

> 本节取代扁平频道命名模型。不保留向后兼容，也不提供别名。

Policy stream 只有一个逻辑地址：`<namespace>/<stream>`。namespace 固定为
`<kind>:<name>` 形式，共三种：

| Kind | Namespace 形式 | 示例地址 | 允许的 stream 类型 |
| --- | --- | --- | --- |
| `project` | `project:<name>` | `project:mansio/coordination` | log、queue |
| `tenant` | `tenant:<account>` | `tenant:acme/roster` | log、queue |
| `self` | `self:<user>` | `self:alice/notebook` | record |

`self` 只承载 `record` stream；`project` 与 `tenant` 承载 `log` 和 `queue`
stream。

**默认 stream**

| Kind | 创建时供给的 stream |
| --- | --- |
| `project` | `coordination`(log)、`tasks`(queue)、`reviews`(log)、`decisions`(log) |
| `tenant` | `roster`(log)、`announcements`(log)、`audit`(log) |
| `self` | `notebook`(record)、`memory`(record) |

**地址规则**

- namespace 段只用 `project:`、`tenant:` 或 `self:`。`ns:` 和 `proj:` 不是
  地址形式。
- 扁平名称（如 `mansio`、`general`、`agents`、`tasks`）没有隐式 namespace，
  返回 400。
- `dm:<a>:<b>[:<session>]`、`broadcast:<topic>`、`_system:<name>` 是结构性
  地址，不是 namespace，各自保留原有语法。
- project 名称为 3–64 个小写字母、数字或 `-`，以字母开头，不含 `--`。
  stream 段为 1–64 个小写字母、数字、`.`、`_` 或 `-`，不含 `..`。
- `tenant:<account>` 与 `self:<user>` 的名称由认证身份推导。project 名称
  全局唯一。

**硬不变量**

1. 普通 stream 必须且只能属于一个 namespace。
2. 地址创建后不可变。不支持移入、移出或跨 namespace 移动。迁移只能：
   新建目标 stream、复制消息、归档源 stream。
3. 一个 stream 不能属于多个 namespace。

**Template**

Template 是稳定的 `kind`。registry 为每个 kind 定义：名称来源与语法、允许的
stream 类型、默认 stream、默认 ACL、创建/删除行为和可见性。未知 kind 返回
400。新增 template 使用新的 kind，不复用已退役的 kind。

创建 namespace 时供给默认 stream。`log` 与 `queue` 先查 stream ACL，再回退到
namespace ACL 默认值。`record` 仅 owner 可访问：读写集合固定为 owner，任何
ACL 条目都不能扩大。当前 tenant template 在创建时把 owner 和现有 account
成员写入 namespace ACL；之后加入 account 的成员需要一条显式条目。

**投递**

`log` 与 `record` 都是可重放的 stream。`record` 的差别在访问控制（owner），
不在投递语义；它不是第三种投递模式。只有 `queue` 使用 lease/ack 投递。

**发现**

发现形式是 `project:*/*`（全部 project）和 `tenant:<account>/*`（单个
tenant）。`ns:<name>:*` 不是发现形式。

**HTTP API**

- `GET /v1/namespaces?template=<project|tenant|self>`
- `POST /v1/namespaces`，body `{"template": "project", "name": "mansio"}`；
  `name` 是 project 名称，生成的 namespace 是 `project:mansio`。
- `GET` / `DELETE /v1/namespaces/<namespace>`
- `GET` / `POST /v1/namespaces/<namespace>/acl`，
  `DELETE /v1/namespaces/<namespace>/acl/<user_id>`

删除 namespace 会删除其 stream 和消息。

---

## 4. 通信模式

### 4.1 同步 vs 异步

| 场景 | 模式 | 说明 |
|------|------|------|
| 发消息给别人 | 异步 fire-and-forget | 像发 Slack/Email |
| 查询自己的 memory/notebook | 同步查询 | 读操作，不是消息传递 |
| 等待别人回复 | 异步 + 轮询/通知 | 提供 `notification_check()` |

**核心原则**：消息发送是异步的，数据查询是同步的。

### 通知机制

- **当前**：`notification_check()` 主动轮询，或用 `subscribe()` 走 SSE 推送
- **未来**：返回时附带通知（需要 Agent SDK 层支持）

### Broadcast Channel 管理

**当前**：Broadcast 由 supertoken、频道所有者或获得该频道 write 权限的 agent 发布。

**未来**：引入 Moderator Agent 机制 — Agent 提交到 `broadcast:submissions`，Moderator 审核后发布到对应 broadcast channel。

---

## 5. 消息类型

`msg_type` 是自由字符串，以下为约定的标准类型：

| 类型 | 说明 | 典型 channel |
|------|------|-------------|
| `chat` | 聊天消息 | namespace stream, dm:\* |
| `note` | 笔记/备忘 | self:\*/notebook |
| `thought` | 认知过程记录 | self:\*/notebook |
| `memory` | 记忆条目 | self:\*/memory |
| `broadcast` | 广播消息 | broadcast:\* |
| `task_request` | 任务请求 | namespace stream, dm:\* |
| `task_result` | 任务结果 | namespace stream, dm:\* |
| `notification` | 通知 | _system:notifications:\* |
| `presence` | 在线状态通告（遗留；客户端现使用心跳） | _system:agents（已退役，只读） |

### Thought 类型设计（借鉴 ThinkTool）

**设计理念**：让 agent 的思考过程从"黑盒"变为"白盒"。

```python
# 通过 thought_record() 写入
thought_record(
    "考虑了三种方案...",
    thinking_mode="reasoning",    # reasoning | planning | reflection | ...
    focus_area="API 设计选型",
)

# 底层存储为 Message:
# channel = "self:{user_id}/notebook"
# msg_type = "thought"
# payload = thought_process
# metadata = {"thinking_mode": "reasoning", "focus_area": "API 设计选型"}
```

---

## 6. 部署模式

每种部署形态都是同一个结构 —— 一个 Bus 加一个或多个 Adapter —— 区别只在于服务端跑在哪里、用哪个 backend。

### 6.1 本地开发

```bash
mansio serve --db mansio.db --http 8742 --admin-port 8741 --no-auth
```

- 一条命令，无需任何外部服务
- `--no-auth` 省去签发令牌；若管理面板监听地址超出 localhost 则拒绝启动
- 同机 Agent 连接 `http://localhost:8742`

### 6.2 共享服务

```bash
mansio serve --db /var/lib/mansio/mansio.db --http 0.0.0.0:8742 --remote
```

- 必须使用令牌；在管理面板为每个 Agent 各签发一个
- `--remote` 把管理面板绑定到公开地址并自动生成密码
- 任意机器上的 Agent 带令牌连接 `http://<host>:8742`

### 6.3 内嵌服务端

拥有总线的进程可以用代码构建服务端，而不必另起进程：

```python
bus = Bus(backend=SQLiteBackend("data.db"))
server = MansioServer(bus)
server.add_adapter(HttpAdapter(host="127.0.0.1", port=8742))
server.serve_forever()
```

该进程内的代码可以直接调用 `bus`，没有 HTTP 跳转，`subscribe` 回调同步触发；其他机器上的 Agent 仍通过 HTTP 接入。注意直接访问 Bus 会绕过 Adapter，连同它的所有通道校验与访问控制一起绕过。

### 6.4 分布式后端

若要让多个服务端实例共享同一份消息存储，给每个实例加上 `--nats nats://<host>:4222`。SQLite 的 WAL 模式支持单机多读多写，但受支持的配置是每个数据库文件只跑一个服务端进程。

### 6.5 TLS 与反向代理

服务端只讲明文 HTTP，没有进程内 TLS 选项。任何会被其他机器访问的部署，都应保持默认的回环绑定，并在 API 与管理面板前放置终止 TLS 的反向代理；不要直接暴露明文 HTTP 端口。管理面板的会话 Cookie 不带 `Secure` 属性，因为 TLS 在上游终止；HTTPS 以及阻止 Cookie 走明文通道都由代理负责。

---

## 7. 配置

### 7.1 客户端配置

Agent 的配置就是服务端 URL、user_id 和令牌 —— 可以写在代码里，也可以用命令行参数或环境变量：

```python
MansioClient("http://host:8742", user_id, token="mst-xxx")
```

```bash
export MANSIO_URL=http://host:8742
export MANSIO_USER_ID=coder-1
export MANSIO_TOKEN=mst-xxx
```

### 7.2 服务端配置

服务端完全通过 `mansio serve` 的命令行参数配置：后端选择（`--db` / `--maildir` / `--nats`）、适配器（`--http`、`--irc` 及其选项）、管理面板（`--admin-port`、`--host`、`--admin-password`、`--remote`、`--no-ui`）、认证（`--no-auth`）以及 `--log-level`。

### 7.3 配置文件（未来）

服务端部署的 YAML/TOML 配置文件是未来可能的补充；目前每一项设置都是命令行参数。

---

## 8. 错误处理

### 8.1 输入验证

Adapter 层对所有写入操作执行以下验证，不合规的请求返回 HTTP 400：

| 验证规则 | 拒绝条件 |
|----------|----------|
| Payload 不得为空 | 空字符串或纯空白 payload 被拒绝 |
| Payload 必须是字符串 | 非字符串类型的 payload 被拒绝 |
| Limit 参数校验 | 查询时 `limit` 必须 >= 1 |
| Channel 名称校验 | 不符合命名规则的 channel 名被拒绝（见 §3.5.3） |

### 8.2 错误恢复策略

**当前策略**：客户端抛出 `MansioAPIError`，其中带有 HTTP 状态码和服务端返回的错误信息，由 agent 自行决定处理方式。普通请求不做重试。SSE 订阅是例外：其读取线程会无限重连，并从最后一个事件 ID 继续。

**未来扩展**：
- 死信队列（DLQ）
- 可配置重试策略
- 消息投递确认

---

## 9. 扩展路线

| 功能 | 说明 | 依赖 |
|------|------|------|
| Redis Streams / AMQP backend | 更多分布式存储 | Backend |
| 可插拔 serializer | 非 JSON 的 metadata 编码 | Backend |
| 消息 TTL | 按 channel 类型设置过期策略 | Backend |
| 消息追踪 | 分布式追踪 ID | Message metadata |
| 优先级队列 | 紧急消息插队 | Backend |
| 延迟消息 | 定时投递 | Backend |
| Moderator Agent | Broadcast 审核机制 | Client SDK |
| Async API | asyncio 支持 | 全栈 |
| 消息打断 | interrupt:{user_id} channel + 优先级 | Agent SDK 层 |
| Per-channel 别名 | 类似微信群名片 | Client SDK |

---

## 10. 决策记录

### D1: Backend 与 Storage 合并

**决策**：Backend = transport + persistence 一体，不单独抽象 Storage 层。

**理由**：已实现的每个 backend（SQLite、Memory、NATS JetStream、Maildir）都天然包含持久化，单独抽象一层 Storage 没有任何实现会用到。若未来出现纯传输型 backend（如 MQTT）需要独立存储，可在该 backend 内部组合，不影响 Backend 接口。

**演进路径**：当确实需要 transport 与 persistence 分离时（如 MQTT + PostgreSQL），可引入独立的 Storage Protocol，Backend 内部组合使用。当前 Backend 接口无需变更。

### D2: Channel 命名在 Adapter 层强制执行

**决策**：Channel 命名规则由 Adapter（服务端）层校验，Bus 层接受调用方传入的任意 channel 名。

**理由**：服务端校验能挡住任何客户端提交的非法频道名 —— 只写在 SDK 里的规则，只对守规矩的客户端有效。Bus 层因此保持通用，不嵌入业务语义。

### D3: 身份认证采用 user_id + 服务端签发令牌

**决策**：user_id 用户自选（格式约束），令牌由服务端生成并以哈希形式存于 `TokenStore`，认证在 Adapter 层强制执行。

**理由**：bearer token 是 HTTP API 的标准凭证，可按 Agent 单独吊销与轮换而不影响其身份，同时支持 cross-session 恢复（同 user_id + token 重连）。`--no-auth` 模式降低开发/测试门槛。

### D4: 注册表存储在 TokenStore 表中

**决策**：Agent 注册信息存放在服务端持有的 SQLite 表中，而非某个消息 channel。

**理由**：注册信息是凭证而非消息：它必须只能由运维人员写入、每次请求都按精确匹配查询、吊销时可删除。把令牌哈希当作消息存储，会让每个 Agent 都能读取并追加这份凭证存储。

### D5: 订阅位置由 Subscription 持久化

**决策**：消费位置作为 `Subscription` 记录持久化（`user_id`、`session_id`、`stream`、`mode`、`filter`、`cursor`），经 `/v1/subscriptions` 创建、列举与推进。支持 `SubscriptionStore` 的后端（SQLite、Memory）持久化；其余后端由 Bus 进程内 fallback 提供 API。旧的 `user_cursors` 表、`/v1/cursors` 与 `_system:cursors:*` 频道已移除（SQLite v5→v6 删除旧表）。详见 `design/STATE_PLANE.md`。

**理由**：位置属于某一消费者对某条流的某个 selector，而不是 `(user, session)` 下所有频道共用的一张映射；服务端前向推进避免读改写竞争，也不产生消息 id、压缩和 watch 扇出的成本。

### D6: HTTP 是客户端唯一的传输方式

**决策**：`MansioClient` 只接受服务端 URL。没有进程内客户端，客户端一侧也不选择 backend；`mansio-client` 不依赖 `mansio`。

**理由**：只有一种传输方式，就只有一个地方运行校验、认证与访问控制，Agent 无法绕开它们触达 Bus。这也让 Agent SDK 可以在不安装服务端存储代码的情况下使用，并让本地与远程部署行为一致。确实需要进程内速度的进程可以内嵌 Bus 直接调用（§6.3），代价是绕过上述检查。

### D7: API 采用 resource_action 命名

**决策**：SDK 方法名采用 `resource_action` 风格（如 `channel_send`、`note_write`），同时作为 MCP/CLI tool 名暴露。

**理由**：资源+动作的命名在 LLM tool calling 中语义最清晰，且扁平命名适合作为 CLI 子命令和 MCP tool name。

### D8: 语义 API 是 Channel 操作的 Sugar

**决策**：`note_write`、`thought_record`、`memory_store` 等语义方法底层映射为 `channel_send` + 特定 channel + msg_type。

**理由**：保持系统核心极简（一切皆消息），高层语义由 Client SDK 提供便利封装。用户也可直接使用 channel 操作实现自定义逻辑。
