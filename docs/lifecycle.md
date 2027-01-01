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

- SKILL 执行默认不设 deadline：`Instance.timeout=None` 时请求会一直等待结果；适合大版图加载等长操作。
- 需要超时保护时，在创建 Instance 时显式配置 `timeout`（`session.instance(timeout=...)`、
  `client.instance(..., timeout=...)` 或 `client.headless(..., timeout=...)`），作用于该实例的
  SKILL 请求并包含排队时间；`inst.exec(..., timeout=...)` 可单次覆盖。`busy()` / `query()` /
  `exit()` 保留各自独立的有限控制超时。
- 配置了有限 `timeout` 时：deadline 前未执行 → `timeout`，明确未执行；已投递但 CIW 未在
  deadline + 2 秒内回答 → `uncertain`，Agent 保留回执 10 分钟。
- `inst.query(request_id)` 可稍后查询：
  - 迟到结果到达后，回执会被替换为真实 `ok` / `error` 帧；
  - 回执只由 Agent 保存，实例级最多 100 条。
- 未配置超时时不会产生 `timeout` / `uncertain`；CIW 阻塞或死锁会一直等待。用 X11 侧路诊断并
  解除阻塞，或 `inst.close()` / `client.close()` 让等待中的调用以 `SessionGone` 结束；实例/CIW
  消失仍会尽快返回 `INSTANCE_GONE` / `InstanceGone`。

## 客户端后台任务

- `client.submit(fn, *args, **kwargs)` 在当前 Python 进程的守护线程中执行 `fn`，立即返回
  `Job`；不单独建立连接，不改变原 Client/Instance 会话，也不经过新的协议路径。
- `Job` 是进程内对象，不入库、不跨进程恢复。`Client`/`Instance` 必须保持存活；关闭会话会
  让任务内阻塞中的连接调用以 `SessionGone` / `ClientClosed` 失败，但不会强杀任意 Python
  代码，也没有取消接口。
- 后台任务本身没有执行 deadline；任务内 SKILL 调用仍遵循所属 `Instance` 的 `timeout`。
  `wait(timeout)` / `result(timeout)` 只限制本地等待时间，不修改或中断任务。
- 任务每次 SKILL 调用等待结果时持有 `Instance._lock`，同一 Instance 的普通请求会在该
  调用期间等待；调用间隙仍可能被其它请求穿插。`X11Session` 侧路不获取该锁，可继续诊断
  和解除弹窗；建议每个 Instance 同时只保留一个活跃任务。
- 任务结果保存在 `Job` 中：活引用在会话存活期间继续有效，`job.close()` 在任务结束后
  释放结果/异常/活引用。运行中不能 `close()`，也不能取消。

## 断线与会话

- SSH 断开或 Bridge 退出 → 该会话的引用、传输游标与大参数由 Agent/CIW 释放。
- 整个 SSH/Bridge 会话断开 → 客户端得到 `SESSION_GONE` / 传输异常。
- 单个实例在回包前消失 → Bridge 为每个未完成请求补 `INSTANCE_GONE`，不会静默重试。
- 仍在队列中、尚未开始的请求随会话一起取消，不会在 CIW 上继续执行。
- 引用、传输游标与大参数的访问权限属于会话，不跨 Bridge 续用。
- `inst.exec()` 返回 `Result`，错误码为 `INSTANCE_GONE`；`raise_for_status()` 抛
  `InstanceGone`。结构化接口（`inst.namespace().function` /
  `inst.namespace().variable` / `SkillObject` 操作）在内部直接抛该异常。
- 非 local 的 `Client` 只有一条 SSH/Bridge/session，同时最多一个活跃 `Instance`；
  `Instance.close()` 发送 `DETACH` 丢弃对应 AgentLink，不关闭 SSH，Client 仍可绑定
  下一个实例，并使同一实例上正在等待的无超时请求以 `SessionGone` 结束。
  `Client.close()` 关闭整条 SSH，并使在途请求以 `SessionGone` 失败。
- 远程 `Client` 创建时不建连；首次 `sessions`、`instance` 或其他远程操作通过统一
  入口建立并握手，并发首次访问只建立一条 SSH。`Client.check_connection(timeout)`
  可主动校验：未连接时建连、握手并发送一次 `LIST`，已连接时只复用现有 SSH 做一次
  `LIST` 往返；`timeout` 为本次校验的总 deadline，成功后连接保留。首次建连失败会
  关闭临时 transport 并保持可重试；
  已有连接因传输断开而校验失败会使 `Client` 失效（后续操作抛 `ClientClosed`），
  `LIST` 超时只抛本次 `TransportError`、不关闭已有连接；不自动重连。
- local 的 `Client` 为每个 code 建立独立 transport，可同时绑定多个实例；关闭一个
  Instance 只关闭它自己的本地 socket；`check_connection()` 校验本机 runtime 目录
  存在且可访问。
- 实例被确认失联时（服务端返回 `INSTANCE_GONE`，或本地 Agent socket 断开），客户端
  只把该 `Instance` 标记关闭并从 `active_instances` 摘除；`Client` 保持可用，本地
  模式下其它实例不受影响，远程模式仍保留 SSH。远程 Client 的整条传输失败才会封闭
  `Client`。
- `Instance.exit(timeout)` 发送专用 `EXIT` 请求；Agent 将其排入与 `EXEC`/`OP` 相同的
  队列，先发 `EXIT_PREPARE <request_id>`；SKILL bootstrap 回 `EXIT_READY <request_id>`
  后，Agent 立即清理注册表/socket、冲刷带 CIW PID 的成功回复，再发 `EXIT_GO` 并唤醒
  SKILL 侧 `exit()`。发出 `EXIT_GO` 后 Agent 保持存活并继续通过已建立的连接提供 X11
  侧路服务（实例注册表/socket 已摘除，按 code 重新发现会找不到），直到 CIW 管道关闭/
  进程消失才由看门狗完成清理并退出；这样即使 CIW 退出立即向子进程发信号，回复和资源回收
  也已完成，退出阻塞期间客户端仍可诊断/截图。`Instance.exit()` 超时时会先尽力收集这些
  诊断与日志尾部留证，再执行 headless 进程组兜底清理。
  随后客户端按 CIW PID 等待进程真正消失（local 检查进程存活，远程经 `Client.run`
  等待 `/proc/<pid>` 消失），成功后才摘除 `active_instances` 并关闭本地 transport；
  重复调用幂等。
- 远程 Client 只清理对应实例绑定，SSH/Bridge 保持可用。排队超时或等待 CIW 退出超时
  抛 `SkillTimeout`，实例保持原绑定；实例失联抛 `InstanceGone`，`close()` 后抛
  `SessionGone`。

## 服务端命令执行

- `Client.run()` 是 Client 级能力，不依赖活跃 Instance；远程模式复用现有 SSH/Bridge，
  Bridge 在服务端直接启动子进程，不经过 Agent/CIW，不占用 Virtuoso 请求队列。
- 每次调用使用独立子进程与独立进程组；不传 `input` 时 stdin 接 `/dev/null`，没有 PTY。
- 远程 `input` 经分块完整上传后才会启动子进程；`timeout` 只计子进程启动后的执行时间。
- 输出先写入服务端临时文件，再按需内联或分块发送；服务端内存不随输出增长，客户端
  最终持有完整的 `CompletedProcess.stdout` / `stderr`。输出大小在子进程退出时固定，
  后台孙进程继续写 stdout/stderr 不会改动本次结果。
- 超时、Bridge 收到 `BYE`、SSH 断开或 `Client.close()` 时，服务端终止对应进程组；
  客户端调用被 `KeyboardInterrupt` 等本地异常中断时会发送 `RUN_CANCEL`，服务端终止
  对应进程组或释放尚未传完的输入临时文件。Bridge 关闭会等待在途 worker 收尾，未完成
  的输入与输出临时文件随取消或 worker 结束清理；正常退出后由命令主动留在后台的孙
  进程不属于本次结果，Bridge 不会等待。
- 同一个 Client 上多个线程可以并发调用 `run()`，请求按 `request_id` 独立路由；
  shell 命令之间没有共享状态。

## 文件访问

- `Client.open()` / `Instance.open()` 是 Client 级能力，不依赖活跃 Instance；远程模式
  由 Bridge 的 `FileService` 直接处理文件操作，不经过 Agent/CIW，也不占用 Virtuoso
  请求队列。
- 文件句柄由当前 Bridge 持有；文件对象 `close()` 发送 `FILE_CLOSE` 释放 fd，Bridge 收到
  `BYE`、SSH 断开或进程退出时关闭全部未释放句柄。
- 文本编码、换行与缓冲在客户端标准库 `io` 包装层完成；未指定 `encoding` 时使用
  `HELLO_ACK.encoding`，服务端始终按原始字节读写文件。

## 无头解释器的 IPC 泵

- `AsyncJob.start()` 只做 `ipcBeginProcess` 与 `ipcWaitForProcess`；stdout/stderr/post
  回调由 `ipcWait` 驱动，不是后台线程。
- 交互式 CIW 空闲时事件循环会泵回调；`dbAccess` 单线程脚本在 `Start()` 返回后不会。
- 无头脚本在 `Start()` 后调用 `Serve(?interval 1)`；它循环 `job->wait(interval)`，
  直到 Agent 退出或 `?timeout` 到期。
- `Serve` 只负责泵回调，不改变队列、deadline、busy 或转发语义。

## 实例失联

- Bridge 为每个 AgentLink 记录已转发但未收到终止帧的 `request_id` / `arg_id`。
  Agent socket 断开时，这些请求立即收到 `INSTANCE_GONE`，而不是等到客户端超时。
- Bridge 每秒检查一次 Agent/CIW 的 PID 与 `/proc/<pid>/stat` start ticks；发现进程
  死亡或被 PID 复用，就关闭对应 AgentLink 并走同一失败路径。
- Agent 在 CIW 管道断开时由自身看门狗退出；本地模式由 Agent socket EOF 结束等待。
- 这些检查只读 OS 进程状态，不向 CIW 发周期 `PING`，不会干扰用户正在操作的 Virtuoso。
- Virtuoso 进程还活着但 CIW 卡在模态对话框、死锁或超长操作时，没有可靠“死亡”信号，
  配置了超时时仍按 `timeout` / `uncertain` 处理；未配置超时时会一直等待。进程存活不等于响应正常。

## 结果传输与背压

- 每个会话有独立的传输队列和发送线程。CIW 读取线程只把 `RES_*` 注册到队列，真正的
  发送由该会话自己的线程完成；一个慢客户端不会卡住同一 CIW 的其他会话。
- 结果内联预算按会话配置（构造入口的 `inline=...`，默认 256 KiB，范围 4 KiB–(4 MiB - 64 KiB)）；
  预算小只会增加分块次数，不影响结果完整性。
- 分块大小按会话配置（构造入口的 `chunk=...`，默认 64 KiB，范围 4 KiB–512 KiB）；
  它只影响单块大小和传输次数，不影响结果内容。
- Agent 采用拉取模型：客户端确认上一块（`RES_*` 已写出）后才发 `XFER_NEXT`；客户端不读时
  该会话停止拉取，CIW 保持空闲，不会阻塞用户操作。
- 分块结果完成后，`query(request_id)` 的回执带 `chunked=True`；结果只发送一次，`query`
  返回 `value=None`，不会重放数据。
- OP 参数转换失败（例如 `$arg` 已过期或占位符损坏）返回 `SKILL_EVAL_ERROR`，不会留下
  已投递但永远没有回包的请求。

## 引用与上限

| 资源 | 生命周期 | 每会话上限 | 清理时机 |
| --- | --- | --- | --- |
| 对象/table/list 引用 | 跟随客户端对象引用计数 | 无 | 对象回收后客户端批量 `RELEASE_BATCH` |
| 列表迭代游标 | 跟随客户端迭代器生命周期 | 无 | 迭代结束/提前关闭时释放，或 `RELEASE_SESSION` |
| 传输游标 | 5 分钟 | 8 | 新建传输时顺带清理 |
| 大参数临时值 | 5 分钟 | 8 | 新建上传时顺带清理 |

- 引用不再按 TTL 或数量淘汰，避免长时间运行的任务中途失去对象；
- 客户端把待释放 ID 攒批发送（默认 256 条一批）；显式 `SkillList.release()`、
  `with table:` / `with obj:` 或 `_release_now()` 立即发送；
- 正常 `BYE` 发 `RELEASE_SESSION`，一次释放该会话全部资源；
- `ycSkillConnect::Stop()` 或 Agent 意外退出后，CIW 侧清空所有会话的引用、传输与
  大参数；再次 `Start()` 从空表开始。
- `Stop()` 后 `Status()` 返回 `stopped`，`LogDir()` / `LogFile()` 返回空串；
  新 `Start()` 在 HELLO 到达前状态为 `allocated`。

## 升级

- 服务端升级由用户重新 `load()` bootstrap；未停止的旧 Agent 句柄会保留，
  先 `ycSkillConnect::Stop()` 再 `ycSkillConnect::Start()` 才会用新版本/新参数启动。
- 旧 Agent 退出时删除注册文件与 socket；Bridge 过滤 pid 已失效的实例。
- 协议版本不匹配时握手失败并报 `PROTOCOL_ERROR`。
- 协议兼容但包版本不一致时连接继续；客户端发出 `version skew` 告警，Bridge/Agent
  日志记录 `event_version_skew`，用于定位未同步升级的组件。
