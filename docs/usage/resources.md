# Resource 客户端

`MansioClient` 提供了 `resource.request` 与 `resource.result` envelope 的辅助方法，服务器会校验这些
envelope（见[远程传输](remote.md)）。服务器是权威：这些辅助方法使用相同的字段名并在本地应用相同规则，
因此调用方能在消息上线之前发现格式错误的 envelope。错误以 `ResourceEnvelopeError` 抛出。

## 请求资源

| 方法 | 作用 |
|---|---|
| `resource_request(channel, *, job_id, resource, params=None, params_ref=None, ...)` | 向频道发布请求，返回消息 id |
| `resource_request_dm(to_user, *, job_id, resource, ...)` | 以 DM 发布请求；`session_id` 指向 `to_user` 的某个 session |
| `resource_request_and_wait(channel, *, job_id, resource, ..., timeout=30.0)` | 发布后等待终态结果，返回结果的 metadata |
| `resource_request_dm_and_wait(to_user, *, job_id, resource, ..., timeout=30.0)` | 上一个方法的 DM 形式 |

`resource` 取 `tool`、`board` 或 `hpc`。状态为 `requested` 的请求需要回复通道，默认是指向本客户端自己 session
的定向 DM，所以客户端需要有 session（或显式传入 `reply_to`）。省略 `params` 与 `params_ref` 时默认为
`params={}`。

等待使用请求本地游标读取回复，不会推进客户端持久化的轮询游标，因此无关消息仍可被之后的读取看到。它会忽略非终态
和不匹配的结果，超过 `timeout` 时抛出 `ResourceWaitTimeout`。

## 发布结果

`client.resource_manager()` 返回 `ResourceManager`：

- `build_result(...)` 构造结果的 metadata。
- `publish(metadata, *, channel=None, content=None)` 发布它。
- `publish_terminal(metadata, ...)` 对每个 `(requester, job_id)` 只发布一次终态结果：更高的 `attempt` 获胜，
  相同或更低的会被忽略（返回 `None`）。
- `wait_for_result(request_msg_id, *, reply_channel, ...)` 是请求辅助方法使用的等待逻辑。

单发布者保护属于某个 manager 实例，不是进程级或持久的，所以第二个 manager、另一个进程或重启都在保护之外；
请为每个 job 保持唯一的终态发布者。服务器会把用户 token 的 `requester` 绑定到该用户，因此替其他 requester
回复的 manager 需要特权 token。

## 构造函数

`build_request(...)`、`build_result(...)` 与 `validate_result(metadata, *, sender=None)` 是
`mansio_client.resource` 中的普通函数。前两个返回要发布的 metadata 映射；`validate_result` 检查收到的结果并以映射返回。
