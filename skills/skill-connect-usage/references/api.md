# API 速查

本文件只列常用公开接口的签名与最小语义；对象模型细节见 `values.md`，超时与生命周期见 `reliability.md`。

## Client

`Client` 实例由以下工厂方法创建：

```python
Client.local(*, runtime=None, inline=None, chunk=None) -> LocalClient
Client.from_config(path=None, *, profile=None) -> LocalClient | RemoteClient
Client.host(host, *, user=None, password=None, key=None, port=None,
            ssh_options=None, server_alive_interval=None,
            server_alive_count_max=None, remote_command=None,
            known_hosts=None, host_key_policy="reject",
            inline=None, chunk=None) -> RemoteClient
```

- `Client.local()`：访问本机同一账号的 Agent，不建立 SSH；可同时绑定多个实例。
- `Client.host()`：按 SSH destination 连接；`host` 可以是主机名、IP 或 `~/.ssh/config` 的 Host 别名。构造时不建立 SSH。
- `Client.from_config()`：读取 `skill-connect.toml`；查找优先级为显式 `path` > `SKILL_CONNECT_CONFIG` > 从当前目录逐级向上。`profile` 只选择本次档案。
- `code` 参数按规范化后的值匹配：不区分大小写，连字符和空格会被去除。
- `inline` / `chunk`、SSH 选项、`key` / `password` 用于特殊传输场景。

常用属性与方法：

```python
client.sessions -> tuple[SessionInfo, ...]  # 每次访问重新查询

client.client_version -> str         # 客户端包版本
client.bridge_version -> str | None  # Bridge 包版本；本地/未连接为 None
client.instance(code=None, *, label=None, lazy_init=True, timeout=None) -> Instance
client.current(*, lazy_init=True, timeout=None) -> Instance  # 仅 LocalClient；RunPython 子进程
client.active_instances -> tuple[Instance, ...]
client.config -> dict | None  # from_config 的配置快照（深拷贝）
client.check_connection(timeout=10.0) -> None
client.run(args, *, input=None, timeout=None, check=False, text=None,
           encoding=None, errors=None, cwd=None, env=None, shell=False)
client.open(file, mode="r", buffering=-1, encoding=None, errors=None,
            newline=None)
client.x11(code=None, *, label=None) -> X11Session
client.submit(fn, *args, **kwargs) -> Job
client.headless(command=None, *, code=None, label=None, runtime=None,
                log_dir=None, log_level=None, log_max_bytes=None,
                log_code=None, cwd=None, startup_timeout=60.0,
                timeout=None) -> Instance
client.headless_gui(command=None, *, code=None, label=None, runtime=None,
                    log_dir=None, log_level=None, log_max_bytes=None,
                    log_code=None, cwd=None, screen="1280x800x24",
                    window_manager=None, display=None,
                    startup_timeout=60.0, timeout=None,
                    exit_timeout=30.0) -> Instance
client.flush_releases(code=None) -> None
client.close() -> None
```

- `client.instance()` 至少给出 `code` 或 `label` 之一，不会读取 `[current].instance`。`session.instance()` 等价于 `client.instance(session.code, ...)`。远程 Client 同时只能有一个活跃 Instance；本地 Client 可多个。默认 `lazy_init=True`：绑定阶段不预加载官方函数，留到首次函数发现时再加载；显式 `lazy_init=False` 在绑定阶段预热。`timeout` 为该 Instance 的默认执行超时，默认 `None`（不限制）；已活跃实例只接受省略或相同值的 `timeout`，改值前先 `close()`。
- `client.current()` 仅用于 `ycSkillConnect::RunPython` / `RunPythonCode` 子进程中的 `LocalClient`：从环境注入读取当前实例 `code` / `label`，等价于用它调用 `client.instance()` 并返回 `Instance`；无活动 Agent 或不在这些入口启动时抛 `SkillConnectError`。
- `client.sessions` 已过滤确认不可用的实例，只返回当前存活实例；正常返回项中 `agent_alive` / `ciw_alive` 均为真，`origin` 标识来源（`manual` / `headless` / `headless_gui` / `unknown`）。读取会话只做观察，不会终止实例。`SessionInfo` 是查询时快照；重新查询 `sessions` 或使用 `session.instance()` 都会重新校验。
- 版本偏斜：协议兼容但客户端、Bridge、Agent 包版本不一致时，首次发现会发出 `version skew` 的 `RuntimeWarning`，消息列出相关组件、版本、目标与实例；告警不阻断连接，但应统一升级并重启。
- `check_connection()` 首次会建立并完成连接握手；成功后保留连接。失败不会自动重连。
- 远程首次操作才懒建连；一个远程 Client 共用一条 SSH/Bridge。`close()` 或退出 `with` 会使在途请求失败。

### `Client.submit()`

- `client.submit(fn, *args, **kwargs) -> Job` 在守护线程中执行普通 Python 可调用对象 `fn`，立即返回 `Job`；不单独建立连接，不改变当前会话。
- `Job` 是进程内对象；跨工具调用需要常驻进程并保持 `Client` / `Instance` 存活。`Client.close()` 或 `Instance.close()` 会让阻塞中的连接调用以 `SessionGone` / `ClientClosed` 结束，但不会强杀纯 Python 代码。
- `fn` 内部 SKILL 调用仍遵循所属 `Instance` 的 `timeout`；`Job` 本身没有执行 deadline。每次 SKILL 调用等待结果时持有 `Instance` 锁，调用之间可能被其它请求穿插；普通 SKILL / `query()` / `busy()` 请求也需要 `Instance` 锁，可能等待；同一 Instance 可同时运行多个 Job，它们共享该锁并可能相互等待。`session.x11()` 不受该锁影响。

### `Client.x11()`

- `client.x11(code=None, *, label=None) -> X11Session`：解析当前存活实例并返回独立的 X11 旁路句柄，必须给出 `code` 或 `label`。
- `session.x11()` 等价于 `client.x11(session.code)`。
- 不创建 `Instance`、不触发 `official_functions`、不占用 `RemoteClient` 的单活跃 Instance 名额；支持 `with`。

### `Client.run()`

- 对齐 `subprocess.run` 常用参数；返回标准库 `subprocess.CompletedProcess`。
- 默认 `shell=False`，`args` 按 argv 解释；`shell=True` 时在服务端用 shell 解释字符串。
- `text=True` / `encoding` / `errors` 返回 `str`；否则 `stdout` / `stderr` 为 `bytes`。
- 始终采集输出并完整返回，客户端持有完整 `stdout` / `stderr`；不提供 `capture_output`、文件对象重定向、交互式 TTY。
- 命令在服务端独立进程中运行；`cwd` / `env` 作用于服务端；每次调用不保留状态；超时会终止服务端进程组。
- 远程调用被 `KeyboardInterrupt` 等本地中断时会取消并终止服务端进程组，未完成上传的输入同时释放；Client 连接仍可继续使用。
- `Client.run()` 不经过 Agent / CIW 队列；远程模式复用现有 Bridge。

### `Client.open()` / `Instance.open()`

- 参数对齐内置 `open`：`file`、`mode`、`buffering`、`encoding`、`errors`、`newline`；不支持 `opener`、`closefd`、旧式 `U` 模式；不接受整数 fd。
- `Client.open()` 的相对路径按目标账号 HOME 解析；`Instance.open()` 的相对路径按 Virtuoso 当前工作目录解析；绝对路径直接透传。不做 `~` 展开。
- 相对路径由 `open()` 解析；Virtuoso 当前工作目录由 CIW 的运行环境决定。
- 远程模式返回兼容 `io` 的文件对象（支持 `read` / `write` / `readline` / 迭代 / `seek` / `tell` / `truncate` / `flush` / `with`）；没有本地 fd，`fileno()` 抛 `io.UnsupportedOperation`，`isatty()` 返回 `False`。
- 文件数据按二进制块通过 Bridge 传输；`read()` 不传大小会读到内存，超大文件请分块。
- `Client.open()` 不经过 CIW；`Instance.open()` 的相对路径解析会查询一次 CIW 工作目录。

### `Client.headless()`

- 启动无头 Virtuoso/CIW 并返回普通 `Instance`；`command` 省略时使用配置档案中的 `headless_command`。
- 启动模板由服务端 `/bin/sh -c` 执行，必须包含 `{script}`，它会被替换为固定的 `headless.il` 路径；模板必须让 CIW 进程保持前台直到退出。
- 不会读取 `.bashrc` / `.cshrc`；环境模块或内部 wrapper 需写进模板。
- `headless.il` 会按需加载服务端 `load.il`：未预加载服务端 skill 的启动器会自动加载，已加载的启动器直接复用。
- `with` 退出时自动 `inst.exit()`；`Client.close()` 也会清理本 Client 启动且尚未退出的无头实例。
- `startup_timeout` 只限制启动到就绪；`timeout` 是返回的 `Instance` 的默认执行超时（默认 `None` 不限制）。启动失败错误含日志路径与尾部。详见 `reliability.md`。

### `Client.headless_gui()`

- 在服务端隔离的 `Xvfb` 显示上启动 GUI Virtuoso/CIW 并返回普通 `Instance`；`command` 是 GUI 启动命令模板（通常为 `virtuoso`），省略时取 profile 的 `headless_gui_command`，不会误用无头模式的 `headless_command`。启动脚本已由隔离的 `.cdsinit` 自动加载，`{script}` 通常无需提供；出现时仍替换为 `headless_gui.il` 路径。它复用 `headless()` 的 `code`/`label`/`runtime`/`cwd`/日志、`startup_timeout` 与 `timeout` 语义。
- `exit_timeout`（默认 `30.0`）只在 `with` 退出时传给 `inst.exit(timeout=...)`；`headless_gui` 启动脚本会设置 `drmSuppressSaveDialogBox` 丢弃退出时的显示资源保存提示。退出超时时会尝试收集 `diagnose()` 文本、截图与日志尾部并在 `SkillTimeout` 中给出路径，再清理进程组。
- `screen` 为 `WIDTHxHEIGHTxDEPTH`（默认 `1280x800x24`，色深目前仅支持 24）；`window_manager` 为可选命令行字符串，默认 `None` 不启动 WM；`display` 为可选非负整数显示编号，默认自动分配空闲显示。
- 只有显式调用时才检查 `Xvfb`；`Xvfb` 缺失只让本次调用失败并报告日志，不影响普通连接、无头模式或已有 X11 会话语义。`window_manager` 省略时不需要任何 WM；显式指定但命令不存在时只让本次调用失败。
- 启动、超时、异常与退出均清理本次创建的 CIW、可选 WM 和 `Xvfb`；Agent 作为 CIW 子进程继承 `DISPLAY`，可配合 `client.x11(code=...)` 使用。
- GUI Virtuoso 通过临时 `.cdsinit` 注入启动入口，命令模板在临时初始化目录中执行，启动脚本会把 Virtuoso 工作目录恢复到 `cwd`；原项目目录的 `.cdsinit` 不加载，命令模板不要依赖相对路径。
- 隔离 `cwd` 不会自动继承原工程 `cds.lib`。在该目录放置一份 `cds.lib` 并以绝对路径 `INCLUDE` 原工程 `cds.lib`（或参考 `examples/headless_gui_cdslib.py`），即可让 PDK 与工程库可见；参考 `recipes.md` 的夹具模板。

## `SessionInfo`

`client.sessions` 返回的每一项：

```python
code: str
label: str
pid: int | None
workdir: str
hostname: str
agent_alive: bool
ciw_alive: bool
last_seen: float | None
agent_version: str
origin: str
```

- `session.instance(lazy_init=True, timeout=None)` 等价于 `client.instance(session.code, lazy_init=..., timeout=...)`，并返回绑定的 `Instance`。
- `session.x11()` 返回该会话对应的 `X11Session`，等价于 `client.x11(session.code)`，不占用活跃 Instance 名额。
- 这些是查询时快照；再次使用前若担心变化，重新读取 `client.sessions`。

## Instance

```python
inst.code: str
inst.display: str
inst.label: str | None
inst.session_id: str | None
inst.agent_version: str
inst.timeout: float | None
inst.namespace -> NamespaceCollection
inst.exec(code, *, timeout=None, queue=True, wrap=True) -> Result
inst.busy(timeout=1.0) -> BusyStatus
inst.query(request_id) -> Result
inst.wait_receipt(request_id, *, timeout=30.0, interval=0.2) -> Result
inst.open(file, mode="r", buffering=-1, encoding=None, errors=None,
          newline=None)
inst.exit(timeout=30.0) -> None
inst.close() -> None
inst.flush_releases() -> None
```

- `inst.namespace` 不是命名空间本身，而是集合：`inst.namespace()` 返回默认 `IL`；`inst.namespace("SomeNamespace")`、`.SomeNamespace`、`["SomeNamespace"]` 返回命名空间作用域。详见 `values.md`。
- `SkillNamespace.search_functions(pattern="") -> tuple[FunctionCall, ...]` 在本地 IL 官方函数补全缓存中按正则 `re.search` 查找并返回排序去重的函数对象，不发远端请求；空 pattern 匹配全部，需要全匹配时自行写 `^...$`；仅默认 `IL` 命名空间支持，其他命名空间抛 `ValueError`。`FunctionCall.help()` 与 `fn.__doc__` 等价，按需查询并缓存 cdsFinder 文档；`FunctionCall.document(*, timeout=10.0) -> str | None` 是严格版本：返回 `None` 仅表示确认无文档，忙或超时抛 `BusyError` / `SkillTimeout` 且不缓存。
- `FunctionCall.describe() -> str | None` 捕获 SKILL `describe` 输出并去除首尾空白；`FunctionCall.arglist() -> tuple` 返回参数元组。两者按需查询，详见 `values.md`。
- `ns.func.listFunctions(pattern)` 是 SKILL 侧函数，返回匹配子串或正则的公开函数名活列表；可选第二参数控制是否查询 SKILL VM。返回列表可按 `SkillListIter` 迭代。
- `inst.timeout` 是创建 `Instance` 时配置的默认执行超时，默认 `None` 表示不设 deadline。`inst.exec(..., timeout=None)` 继承该值，传正数可单次覆盖；结构化调用与活引用操作同样继承 Instance 超时。`busy(timeout=1.0)`、`exit(timeout=30.0)` 使用各自的超时；`query(request_id)` 只查询已有回执，不等待原请求完成。
- `ns.func.xxx(...)` 等结构化调用直接返回 SKILL 函数返回值，失败或超时直接抛异常（如 `UncertainError`）。
- `inst.exec(code)` 把 `code` 作为 SKILL 代码执行（默认用 `progn(...)` 包裹），返回 `Result`，不自动抛业务异常；可检查 `status` / `error` 或调用 `raise_for_status()`。`queue=False` 时队列忙或 CIW 不空闲会立即返回 `busy`。
- `inst.exec()` 执行返回 `nil` 的表达式时 `result.value` 是 `SkillList()`，与空列表同值（不是 `None`）；`SkillList` 的 `in` 是按元素 `equal` membership 判断，不是子串或模式匹配。
- `inst.exec(..., wrap=True)`（默认）会把代码包进 `progn(...)`；`wrap=False` 原样发送代码。
- `inst.busy()` 返回 `BusyStatus`；会先向 CIW 发一次 `PING`，1 秒内无响应为 `unknown`。
- `inst.query(request_id)` 查询同一请求的已有迟到回执；不阻塞等待，也不会重新执行。回执不存在或已过期时返回 `status == "rejected"`、`error.code == "RECEIPT_NOT_FOUND"` 的 `Result`。
- `inst.wait_receipt(request_id, *, timeout=30.0, interval=0.2)` 有界轮询 `query()` 直到终态：`uncertain` 与暂未找到回执会继续轮询，`ok` / 最终错误结果原样返回，超时抛携带 `request_id` 的 `SkillTimeout`；不重放原请求。`timeout`、`interval` 必须为正有限数。
- `inst.exit(timeout=30.0)` 请求 CIW 优雅退出（会结束 CIW 进程）；成功后实例自动关闭；超时抛 `SkillTimeout`（会尽力收集 X11 诊断/截图与 headless 日志尾部留证并在消息中给出路径），不会强杀 CIW；重复调用幂等。
- `inst.close()` 只解除当前客户端绑定并关闭该实例的数据连接；不发送退出请求，不关闭 CIW。退出 `with` 等同于 `close()`。
- `inst.open()` 见上文；`inst.flush_releases()` 立即冲刷待释放引用。

## X11Session

```python
x11.wait_modal(timeout=8.0) -> WindowInfo | None
x11.wait_window(predicate=None, *, title=None, wm_class=None,
                timeout=8.0, interval=0.05) -> WindowInfo | None
x11.wait_window_closed(target=None, *, title=None, wm_class=None,
                       predicate=None, timeout=8.0, interval=0.05) -> bool
x11.wait_until(predicate, *, timeout=8.0, interval=0.05) -> Diagnosis | None
x11.diagnose(timeout=5.0) -> Diagnosis
x11.keys(timeout=5.0) -> tuple[str, ...]
x11.screenshot(scope="window", window_id=None, margin=0, include_cursor=True,
               timeout=10.0) -> Screenshot
shot.click(x11, px, py, *, button="left", clicks=1, interval=0.1, timeout=5.0) -> None
x11.click(target, x, y, *, button="left", clicks=1, interval=0.1, modifiers=(),
          expect_fingerprint=None, timeout=5.0) -> None
x11.key(target, key, *, modifiers=(), expect_fingerprint=None, timeout=5.0) -> None
x11.key_active(key, *, modifiers=(), timeout=5.0) -> None
x11.type_text(text, *, interval=0.01, timeout=10.0) -> None
x11.scroll(target, x, y, *, direction="down", amount=3,
           expect_fingerprint=None, timeout=5.0) -> None
x11.drag(target, start, end, *, button="left", steps=12, duration=0.25,
          expect_fingerprint=None, timeout=5.0) -> None
x11.hover(target, x, y, *, duration=0.2, expect_fingerprint=None, timeout=5.0) -> None
x11.activate_window(target, *, timeout=5.0) -> None
x11.close_window(target, *, expect_fingerprint=None, timeout=5.0) -> None
x11.close() -> None
```

- X11 请求走 Agent 侧路，不进入 CIW 队列、不获取 `Instance._lock`；CIW 被模态弹窗阻塞时仍可用。`X11Session` 不占用远程 Client 的活跃实例名额。
- `wait_modal(timeout=8.0)` 轮询 `diagnose()` 等待 viewable 模态窗口，返回优先活动/聚焦的 `WindowInfo`，超时返回 `None`；不截图。`wait_window()` 按 `WindowInfo` 谓词（`predicate(window)`）、`title` 子串或 `wm_class` 成员匹配等待 viewable 窗口；`wait_window_closed()` 等待指定 `WindowInfo`/`window_id` 或过滤条件不再有 viewable 实例（仅 `x11_state == "ok"` 时可确认关闭，诊断不可用时继续轮询直到超时返回 `False`）；`wait_until()` 对 `Diagnosis` 做有界轮询。后三者按 `interval` 轮询、不忙等，超时分别返回 `None` / `None` / `False`。
- `keys(timeout=5.0)` 经 Agent 侧路读取当前 X keymap，返回基础层 keysym 名称（排序去重）；不进入 CIW 队列、不取 `Instance._lock`，弹窗阻塞时仍可查询。`key()` / `click()` 的 `modifiers=` 接受 keysym 名（如 `Shift_L`、`Control_L`）以及别名 `ctrl`/`control`/`shift`/`alt`/`meta`/`super`（别名不区分大小写）。
- 只读接口与动作接口分开：`diagnose()` / `wait_*()` 返回窗口与队列属性，`screenshot()` 返回图像（不提供文字或按钮标签），`keys()` 返回当前 keymap。动作接口注入输入或发送窗口请求：`close_window()` 发 `WM_DELETE_WINDOW`；`key()` / `key_active()` 发 keysym；`click()` 发可多击并带修饰键的鼠标点击；`type_text()` 只接受可打印 ASCII 与 `\n`/`\t`/`\b`，不支持 Unicode/IME；`scroll()` 发送滚轮按钮；`drag()` 在单请求内按下-分步移动-释放；`hover()` 移动并停留；`activate_window()` 仅发送 EWMH `_NET_ACTIVE_WINDOW`。`WindowInfo.title` 等属性可能不包含提示正文或按钮文字；动作异步生效，之后可用 `diagnose()` / `wait_*()` / `screenshot()` 观察状态。`X11Session` 动作返回 `None`，服务端不判定语义结果；MCP 的 `x11_*` 动作工具会额外返回有界属性观察字段（`observed_change` / `verification`，见 `mcp.md`），但那只是观察结果，不是语义成功判据。
- `Diagnosis` 字段：`agent_alive`、`ciw_alive`、`queue_depth`、`running_request`、`x11_state`、`x11_error`、`display`、`windows`、`active_window_id`、`focused_window_id`、`hint`、`observed_at`；`hint` 为 `suspected_modal_dialog` / `operation_in_progress` / `None`。
- `WindowInfo` 字段：`window_id`、`frame_window_id`、`title`、`wm_class`、`pid`、`client_rect`、`frame_rect`、`window_types`、`states`、`transient_for`、`resource_base`、`viewable`、`active`、`focused`、`modal`、`fingerprint`、`protocols`（`WM_PROTOCOLS` 声明的协议名元组）。
- `Screenshot` 字段：`png`、`width`、`height`、`captured_at`、`scope`、`include_cursor`、`window_id`、`frame_window_id`、`capture_rect`、`client_rect`、`frame_rect`、`cursor_position`、`window_fingerprint`；`save(path)` 保存 PNG 文件；`shot.click(x11, px, py, button="left", clicks=1, interval=0.1, timeout=5.0)` 用截图内像素坐标点击该截图的目标窗口（自动换算根坐标并携带截图指纹；无目标窗口的屏幕截图会报错）。
- `click` / `scroll` / `hover` 的 `x`/`y` 以及 `drag` 的 `start`/`end` 为屏幕根坐标，可由截图坐标换算：`root_x = capture_rect[0] + px`、`root_y = capture_rect[1] + py`；`button` 为 `left` / `middle` / `right`；`direction` 为 `up` / `down` / `left` / `right`，`amount` 为滚轮次数。`key` 为 X11 keysym 名称（如 `Escape`、`Tab`、`Return`）。
- `close_window()` 发送 ICCCM `WM_DELETE_WINDOW` ClientMessage（不是强杀）；目标窗口必须声明 `WM_DELETE_WINDOW`，且不需要处于活动/聚焦状态。它只表示关闭请求，不等价于语义按钮（如 OK/Yes）；协议关窗是异步请求，调用后可用 `diagnose()` 确认。
- 所有受控动作（输入注入与窗口激活）均由服务端显式开启 `x11_actions=true`（默认 `false`）；`target` 可传 `WindowInfo`（自动使用其 `window_id` 与 `fingerprint`，不得再传 `expect_fingerprint`），或传整数 `window_id` 并显式传 `expect_fingerprint`（如来自 `Screenshot.window_fingerprint`）；`activate_window()` 不需要指纹。`key_active()` / `type_text()` 没有窗口目标，由服务端解析当前聚焦且属于本 CIW 的窗口。服务端重新校验目标归属、指纹、活动/聚焦状态与范围，失败不重试；单请求内多个手势及异常清理保证不残留按下的键或按钮。`screenshot()` 的 `window_fingerprint` 可与 `WindowInfo.fingerprint` 对照。

## 结果与状态对象

### `Result`

```python
status: str  # ok / error / busy / timeout / uncertain / rejected
value: Any
error: ErrorInfo | None
request_id: str | None
instance: str | None
queue_ms: int
exec_ms: int
transfer_ms: int
duration_ms: int
executed: bool
retryable: bool
chunked: bool

result.ok -> bool
result.raise_for_status() -> Result
```

`ErrorInfo` 字段：`code`、`message`、`repr`、`details`、`request_id`、`retryable`。

`raise_for_status()` 的常见映射：`busy` → `BusyError`；`timeout` → `SkillTimeout`；`uncertain` → `UncertainError`；其余带错误码时映射到对应异常类型（未登记错误码映射为 `SkillError`），没有错误码时抛 `SkillEvalError`。抛出的异常都会携带可用的 `request_id`。

### `BusyStatus`

```python
state: str  # idle / busy / unknown
queue_depth: int
running_request: str | None
waited_ms: int
```

### `Job` / `JobStatus`

```python
job.job_id: str
job.status() -> JobStatus
job.wait(timeout=None) -> bool
job.result(timeout=None) -> Any
job.close() -> None
```

`JobStatus` 字段：`job_id`、`state`（`running` / `finished` / `failed` / `closed`）、`done`、`started_at`、`finished_at`、`duration_ms`、`error_type`、`error_code`、`error_message`。

- `wait()` / `result(timeout=...)` 的 `timeout` 只限制本地等待；到期时 `wait()` 返回 `False`，`result()` 抛 `TimeoutError`，均不取消后台任务。
- `result()` 在任务失败时重新抛出原异常；任务正常返回但内部 `Result.status` 为错误时，`Job` 仍是 `finished`，需检查返回值。
- 不能取消运行中任务；`close()` 仅释放已完成任务的结果、异常与活引用，运行中调用抛 `JobRunning`，关闭后取结果抛 `JobClosed`。
- 结果中的活引用仍绑定当前 Client/Instance 会话；会话关闭即失效。

## 异常

全部从 `skill_connect` 顶层导入；统一基类是 `SkillConnectError`，它带 `code`、`message`、`details`、`request_id`、`retryable`。

- 协议/传输：`ProtocolError`、`WireError`、`FrameTooLarge`、`HandshakeError`、`TransportError`、`ConnectionClosed`、`ClientClosed`。
- 客户端任务：`JobRunning`、`JobClosed`。
- 连接与实例：`SessionGone`、`InstanceGone`（继承 `SessionGone`）、`InstanceNotFound`、`AmbiguousInstance`、`InstanceAlreadyActive`、`NamespaceNotFound`。
- SKILL 执行：`SkillError`、`SkillEvalError`、`SkillTimeout`、`BusyError`、`UncertainError`、`UnboundVariable`、`FunctionNotFound`、`AttributeNotFound`、`MethodNotFound`、`RefInvalid`、`RefExpired`、`ArgTooLarge`、`TableKeyNotConvertible`、`DPLFormatError`、`ListIndexError`、`ListValueError`、`ListTargetInvalid`。
- X11 与截图：`X11Error`、`X11Unavailable`、`X11Disabled`、`X11CaptureFailed`、`X11TargetGone`、`X11OwnershipMismatch`、`X11NotActive`、`X11FingerprintMismatch`、`X11InvalidPoint`、`X11ActionFailed`、`X11Busy`、`X11Timeout`、`ScreenshotTooLarge`。
- 结构化访问器在失败时直接抛出对应异常；`inst.exec()` 通常把错误放进 `Result`，需要时调用 `raise_for_status()`。

## 顶层导出

```python
from skill_connect import (
    Client, LocalClient, RemoteClient, Instance, Job, JobStatus, Result,
    SessionInfo, BusyStatus, ErrorInfo,
    NamespaceCollection, SkillNamespace, SkillList, SkillListIter,
    SkillTable, SkillObject, SkillPlist, DPL, FunctionCall, SkillForm, Symbol, RemoteRef,
    Diagnosis, WindowInfo, Screenshot, X11Session, skill_expr,
)
```

异常类同样从 `skill_connect` 顶层导入。实际导出列表以 `skill_connect.__all__` 为准；`RemoteRef` 是 `SkillObject` 的旧别名，新代码统一用 `SkillObject`。类型细节见 `values.md`。
