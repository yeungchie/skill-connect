# 生命周期与故障

## 队列与忙状态

- 每个 CIW 串行执行；Agent 维护请求队列。
- `queue=True`（默认）排队；`queue=False` 在队列非空或已有请求运行时立即返回 `busy`。
- `queue=False` 的“空闲”不只检查 Agent 本地队列：入队与检查在同一把锁内完成，并先向
  CIW 发一次 `PING`，1 秒内收到 `PONG` 才接受请求；超时返回 `busy`，不把请求留在队列里。
- Agent 队列上限 256；超过后新请求直接返回 `busy`，不无限增长。
- `inst.busy(timeout=1.0)` 返回 `idle` / `busy` / `unknown`：
  - Agent 本地队列非空或已有运行请求 → `busy`；
  - 队列为空 → 向 CIW 发 `PING`，1 秒内收到 `PONG` → `idle`，否则 `unknown`；
  - 不设周期性探针。

## 超时与不确定

- `timeout` 是端到端 deadline，包含排队时间。
- deadline 前未执行 → `timeout`，明确未执行。
- 已投递但 CIW 未在 deadline + 2 秒内回答 → `uncertain`；Agent 保留回执 10 分钟。
- `inst.query(request_id)` 可稍后查询：
  - 迟到结果到达后，回执会被替换为真实 `ok` / `error` 帧；
  - 回执只由 Agent 保存，实例级最多 100 条。

## 断线与会话

- SSH 断开或 Bridge 退出 → 该会话的引用、传输游标与大参数由 Agent/CIW 释放。
- 已开始的请求返回 `SESSION_GONE` / 传输异常；不会静默重试。
- 仍在队列中、尚未开始的请求随会话一起取消，不会在 CIW 上继续执行。
- 引用、传输游标与大参数的访问权限属于会话，不跨 Bridge 续用。

## 结果传输与背压

- 每个会话有独立的传输队列和发送线程。CIW 读取线程只把 `RES_*` 注册到队列，真正的
  发送由该会话自己的线程完成；一个慢客户端不会卡住同一 CIW 的其他会话。
- 结果内联预算按会话配置（构造入口的 `inline=...`，默认 256 KiB，范围 4 KiB–4 MiB）；
  预算小只会增加分块次数，不影响结果完整性。
- Agent 采用拉取模型：客户端确认上一块（`RES_*` 已写出）后才发 `XFER_NEXT`；客户端不读时
  该会话停止拉取，CIW 保持空闲，不会阻塞用户操作。
- 分块结果完成后，`query(request_id)` 的回执带 `chunked=True`；结果只发送一次，`query`
  返回 `value=None`，不会重放数据。
- OP 参数转换失败（例如 `$arg` 已过期或占位符损坏）返回 `SKILL_EVAL_ERROR`，不会留下
  已投递但永远没有回包的请求。

## TTL 与上限

| 资源 | 默认 TTL | 每会话上限 | 清理时机 |
| --- | --- | --- | --- |
| 对象/table 引用 | 30 分钟（访问刷新） | 1024 | 新建引用、OP 取参时顺带清理 |
| 传输游标 | 5 分钟 | 8 | 新建传输时顺带清理 |
| 大参数临时值 | 5 分钟 | 8 | 新建上传时顺带清理 |

- 超过上限时删除该会话最早创建的条目，不截断结果；
- 正常 `BYE` 发 `RELEASE_SESSION`，一次释放该会话全部资源；
- Agent/CIW 退出后引用随进程消失。

## 升级

- 服务端升级由用户重新 `load()` bootstrap；未停止的旧 Agent 句柄会保留，
  先 `ycSkillConnect::Stop()` 再 `ycSkillConnect::Start()` 才会用新版本/新参数启动。
- 旧 Agent 退出时删除注册文件与 socket；Bridge 过滤 pid 已失效的实例。
- 协议版本不匹配时握手失败并报 `PROTOCOL_ERROR`。
