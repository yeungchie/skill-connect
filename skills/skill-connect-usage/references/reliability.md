# 可靠性、队列与生命周期

## 队列与忙闲

- 每个 CIW 串行执行 SKILL 请求；同一 `Instance` 的公开请求在客户端也会串行化。
- Agent 维护请求队列，上限 256；超过后新请求快速返回 `busy`。
- SKILL 执行默认不设 deadline：未配置 Instance 超时时，请求会一直等到结果返回，或实例/会话失联。
- `inst.exec()` 的 `queue=True`（默认）会等待队列；`queue=False` 在队列非空或已有请求运行时立即返回 `busy`，且不会把请求留在队列里。
- `inst.busy(timeout=1.0)` 返回 `BusyStatus(state, queue_depth, running_request, waited_ms)`：
  - 本地队列非空或已有运行请求 → `busy`；
  - 队列为空且向 CIW 发 `PING` 在 1 秒内收到 `PONG` → `idle`；
  - 队列为空但 CIW 未在 1 秒内响应 → `unknown`。
- `busy()` 没有后台周期探针；`unknown` 只说明 CIW 当前没回应，不等于进程已死。Virtuoso 卡在模态对话框、死锁或超长操作时仍可能保持进程存活；配置了执行超时的长请求才会得到 `timeout` / `uncertain`，未配置时一直等待。

## 超时与不确定结果

- 执行超时在创建 `Instance` 时显式配置：`session.instance(timeout=30.0)`、`client.instance(code, timeout=30.0)` 或 `client.headless(..., timeout=30.0)`；默认 `None`（不限制）。`inst.exec(code, timeout=...)` 可单次覆盖。`busy(timeout=...)`、`exit(timeout=...)` 等控制操作使用各自的超时，不受 `Instance` 默认值影响；`query(request_id)` 只查询已有回执。
- 设置了 `timeout` 时，它是包含排队等待时间的端到端 deadline；结果按 `status` 与 `executed` 区分：
  - `timeout` 且 `executed=False`：deadline 前尚未执行；
  - `uncertain`（通常 `executed=True`）：已投递给 CIW，但 deadline 内未收到最终结果，可能已执行；重试可能重复副作用；
  - `error` 且 `executed=True`：代码已经运行并报错，也可能已有部分副作用。
- 未设置超时时不会因等待时间产生 `timeout` 或 `uncertain`。CIW 被模态框或死锁阻塞时会一直等待；`inst.close()` / `client.close()` 会结束等待，等待中的客户端调用收到 `SessionGone`。实例/CIW 本身消失会返回 `INSTANCE_GONE` / `InstanceGone`。
- `inst.query(request_id)` 查询同一请求的已有迟到回执（不阻塞、不重放）；仍为 `uncertain` 表示尚未完成，最终回执为 `ok` / `error`。回执保留约 10 分钟、每实例最多 100 条，过期或不存在时 `query` 返回 `status == "rejected"` 且 `error.code == "RECEIPT_NOT_FOUND"`。
- `inst.wait_receipt(request_id, *, timeout=30.0, interval=0.2)` 有界轮询 `query()` 直到终态：`uncertain` 与暂未找到回执会继续轮询，`ok` 或最终错误结果原样返回，超时抛 `SkillTimeout`；不重放原请求。`wait_receipt()` 超时只说明在给定观察窗内没有拿到终态，不表示原请求失败或未执行。
- `Result` 字段包括 `status`、`executed`、`retryable`、`request_id`。`retryable` 是信息字段，不构成自动重试。`UncertainError`、`SkillTimeout` 等异常同样带 `request_id`；执行路径的 `SkillTimeout`（`status == "timeout"`、`executed=False`）表示未执行，`uncertain` 对应可查询的迟到回执；`wait_receipt()` 抛出的 `SkillTimeout` 只表示观察窗内未拿到终态。
- `inst.query(request_id)` 只读已有回执；Agent 只在内存中保留最近回执：约 10 分钟、每实例最多 100 条，Agent 重启即丢失。
- 没有取消已投递给 CIW 的在途请求的能力；客户端断开只能取消尚未被 Worker 取出的排队请求。`wait_receipt()` 是只读等待，不会修改或重放原请求。进程内的 `Job.wait()` / `Job.result()` 只等待本地后台任务，不改变这一语义。
- 分块传输的大结果只发送一次；完成后 `query()` 的回执带 `chunked=True` 且 `value=None`，不会重放内容。

一个等待迟到回执的示例：

```python
receipt = inst.wait_receipt(result.request_id, timeout=60.0, interval=0.5)
if receipt.ok:
    print(receipt.value)
```

## 客户端后台任务

- `client.submit(fn, *args, **kwargs)` 在当前 Python 进程的守护线程中执行 `fn`，立即返回 `Job`；不单独建立连接、不新增协议消息、不改变原会话。
- `Job` 仅在当前进程内有效；`Client` / `Instance` 必须保持存活。进程退出或 CLI 单次调用结束后不能恢复 Job。
- 任务本身没有执行 deadline；`fn` 内的 SKILL 调用仍按所属 `Instance` 的 `timeout` 运行（默认 `None` 表示不限时）。`job.wait(timeout)` / `job.result(timeout)` 只限制本地等待，不取消后台任务。
- 运行中不能取消：`job.close()` 只允许在任务结束后释放结果、异常与活引用，运行中抛 `JobRunning`；关闭后取结果抛 `JobClosed`。
- 每次 SKILL 调用等待结果时持有 `Instance` 锁，同一 Instance 的普通请求在该调用期间会等待；调用之间仍可能被其它请求穿插。`session.x11()` 不受该锁影响；同一 Instance 可同时运行多个 Job，它们共享该锁并可能相互等待。
- `Instance.close()` / `Client.close()` 会让任务内阻塞中的连接调用以 `SessionGone` / `ClientClosed` 结束，不调用客户端 API 的纯 Python 代码仍会运行到自然结束；不自动重试。
- 结果为原始 Python 对象；活引用在原会话存活期间有效，`job.close()` 或丢弃 Job 后按引用回收规则释放。跨会话/跨进程不保留活引用。

## 连接与断线

- 远程 `Client` 构造时不建立 SSH；首次 `sessions`、`instance()` 或其他远程操作时懒建连，并发首次访问只建立一条 SSH。
- `client.check_connection(timeout=10.0)`：未连接时建连、握手并做一次 `LIST`；已连接时复用现有连接做一次 `LIST`。成功后连接保留。
  - 首次建连失败会关闭临时 transport，之后仍可重试；
  - 已有连接因传输断开而校验失败会使 `Client` 失效（后续抛 `ClientClosed`）；
  - `LIST` 超时只抛本次 `TransportError`，不关闭已有连接；
  - 不自动重连。
- 远程 `Client` 只有一条 SSH/Bridge/session，同时最多绑定一个活跃 `Instance`。绑定其他实例前先 `inst.close()`（发送 `DETACH`，丢弃该 AgentLink，不关闭 SSH）；需要多个并发远程实例时创建多个 `Client`。
- 本地 `Client` 按实例建立独立本地 socket，可同时绑定多个实例；关闭一个实例只关闭它的 socket。
- 整个会话断开：`SessionGone` / 传输异常；已在途请求可能失败。断线、`SESSION_GONE` 或 `INSTANCE_GONE` 后不能续传游标或引用，重新执行需重新获取。
- 单个实例在回包前消失：Bridge 为该实例未完成请求补 `INSTANCE_GONE`；`exec()` 在 `Result` 中返回错误码，结构化访问器直接抛 `InstanceGone`；不会自动重绑或重试。
- 引用、传输游标和大参数访问权限属于会话，不跨 Bridge/会话续用。

## 生命周期与清理

- `Instance.close()`：解除客户端与该实例的绑定并关闭该实例数据连接；不向 CIW 发送退出请求，不杀进程，也不关闭整个远程 SSH。退出 `with inst:` 等同于 `close()`。
- `client.sessions` 返回的 `SessionInfo.origin` 标识来源（`manual` / `headless` / `headless_gui` / `unknown`）；读取会话列表与 MCP `status` 只做观察，不会终止实例。残留排查只报告事实，不自动清理不属于当前 Client 的会话。
- `Instance.exit(timeout=30.0)`：请求 CIW 优雅退出；会把 EXIT 排入与 `EXEC`/`OP` 相同的队列，等待 CIW 进程确实消失后才返回；成功后实例自动关闭并从 `active_instances` 摘除；重复调用幂等。
  - 等待超时抛 `SkillTimeout`，实例仍保留原绑定；如果 EXIT 还在队列中，超时后不会执行；
  - 实例已失联抛 `InstanceGone`；`close()` 后调用抛 `SessionGone`；
- `Client.close()` / 退出 `with client:`：关闭客户端拥有的传输；远程会使在途请求以 `SessionGone` 失败；同时清理本 Client 启动且尚未退出的无头实例。
- 活引用由客户端对象生命周期管理：GC 时批量发送释放；`release()` / `with` 可立即释放；正常 `BYE` 发送 `RELEASE_SESSION` 一次性释放该会话全部引用。
- 引用不设 TTL 与数量上限；`ycSkillConnect::Stop()` 或 Agent 异常退出后，CIW 侧清空所有会话引用、传输和大参数，再次 `Start()` 从空开始。
- 同一远程 Client 上 `sessions` / `instance()` 可以与在途 `exec` 并发；同一 `Instance` 内请求串行；并发 `close()` 会让同实例的在途请求以 `SessionGone` 结束。

## 无头实例

- `client.headless(command=None, ..., startup_timeout=60.0, timeout=None)` 通过命令模板启动无头 Virtuoso/CIW；`command` 省略时取 profile 的 `headless_command`。`startup_timeout` 只限制启动到就绪；`timeout` 配置返回 Instance 的默认执行超时（默认不限制）。
- 模板由服务端 `/bin/sh -c` 执行，必须把 `{script}` 作为独立 shell 参数（会被替换为固定 `headless.il` 路径）；模板必须让 CIW 进程在前台运行到退出。需要环境模块、登录环境或内部 wrapper 时要写进模板或 wrapper；不会自动读取 `.bashrc` / `.cshrc`。
- `headless.il` 按需加载服务端 `load.il`：启动器经 `.cdsinit` 已加载服务端 skill 时直接复用，未预加载时自动加载。
- `startup_timeout` 只限制从启动到就绪的时间；启动超时或进程提前退出抛 `SkillConnectError`，错误包含 stdout/stderr 日志路径和尾部。
- 返回普通 `Instance`；退出 `with` 自动 `inst.exit()`；`Client.close()` 也会清理自己启动且尚未退出的无头进程。启动失败保留日志，正常退出后清理日志。
- `cwd` 指定启动进程的工作目录；`code` 省略时客户端生成 8 位 code；`label`、`runtime`、`log_dir`、`log_level`、`log_max_bytes`、`log_code` 透传启动参数。
- 由本 Client 启动的无头/虚拟 GUI 实例注册 `origin` 为 `headless` / `headless_gui`；进程意外退出后可能留下注册条目或后台进程，客户端不会自动终止它们。

## 虚拟 GUI 实例

- `client.headless_gui(command=None, ..., screen="1280x800x24", window_manager=None, display=None, startup_timeout=60.0, timeout=None, exit_timeout=30.0)` 在隔离的 `Xvfb` 显示上启动 GUI CIW（`screen` 色深目前仅支持 24）；返回普通 `Instance`，退出、日志、`code`/`label` 等参数与 `headless()` 一致，`command` 省略时取 profile 的 `headless_gui_command`（不是 `headless_command`）。`exit_timeout` 仅用于 `with` 退出时传给 `inst.exit(timeout=...)`；退出超时时先尝试收集 `diagnose()` 文本、截图与日志尾部留证并给出路径，再清理进程组。
- `headless_gui.il` 会设置 `envSetVal("layout" "drmSuppressSaveDialogBox" 'boolean t)`，退出时自动丢弃显示资源改动，避免 `Save Display Information` 模态框阻塞 `exit()`。
- 只有显式调用时才会查找 `Xvfb` 并在缺少时报错；`xvfb-run` 和任何窗口管理器都不是硬依赖。`window_manager=None`（默认）不启动 WM；显式传入命令时命令不存在会让本次调用失败并带日志，缺失 WM 不会影响其他功能。
- 服务端启动器自动分配显示编号（或用显式 `display`），启动 `Xvfb`、可选 WM 后执行 `command`；GUI Virtuoso 从隔离临时 `.cdsinit` 加载 `headless_gui.il`，先恢复 `cwd` 再启动 Agent，Agent 继承 CIW 的 `DISPLAY`。退出、启动失败或超时按 CIW → 可选 WM → `Xvfb` 清理，并保留失败日志。
- 隔离 `cwd` 不会继承原项目 `cds.lib`；在隔离目录放一份 `cds.lib` 并 `INCLUDE /abs/path/to/project/cds.lib` 即可恢复 PDK/工程库可见性，模板与示例见 `recipes.md` 与 `examples/headless_gui_cdslib.py`。

## 服务端命令与文件

- `Client.run()` 不经过 Agent/CIW 队列；远程模式复用现有 SSH/Bridge，在服务端独立子进程与独立进程组执行。每次调用不保留状态（`cd`、环境变量不会跨调用保留）。
- `Client.run()` 输出完整返回并占用等量内存；不提供流式输出、交互式 TTY、本地文件对象重定向。服务端退出后由命令主动留在后台的孙进程不属于本次结果；超时、本地调用被 `KeyboardInterrupt` 等异常中断、Bridge 断开或 `Client.close()` 会终止对应进程组并释放未完成上传。
- `Client.open()` 由 Bridge 文件服务处理，不经过 Agent/CIW 队列；`Instance.open()` 的相对路径由 CIW 当前工作目录解析。远程文件对象每次读写按二进制数据帧传输，缺少 `fileno()`；`isatty()` 返回 `False`。
- `Client.run()` / `Client.open()` 可在一个 Client 上跨多个线程并发调用（不同请求独立路由）；`Client.run()` 的多个调用之间没有共享状态。
