---
name: skill-connect-usage
description: 通过 skill-connect 的 Python API 或 MCP 工具接口访问运行中的 Cadence Virtuoso/CIW：发现并绑定实例、调用 SKILL 函数、读写 SKILL 变量、操作活 list/table/数据库对象、执行原始 SKILL 代码、读写文件、执行服务端命令与无头实例，以及使用独立的 X11 侧路进行诊断、截图与受控动作。任务涉及通过 Python 或 MCP 使用 skill-connect 操作 Virtuoso、CIW、cellview 或 SKILL 数据时使用。
---

# skill-connect 使用指南

本指南面向已经运行 `skill-connect` 的 Virtuoso CIW，只说明如何在 Python 中使用现有能力；不包含安装步骤。

## 核心模型

- 所有公开的客户端、值类型、结果类型与异常都从 `skill_connect` 顶层导入（如 `from skill_connect import Client, UncertainError`）；不需要记住内部子模块路径。
- `Client` 是连接入口，`Instance` 对应一个运行中的 Virtuoso CIW。同一 CIW 串行执行 SKILL 请求；执行默认不设超时，需要时限时在创建 `Instance` 时传 `timeout`（包含排队时间的端到端秒数），`inst.exec(..., timeout=...)` 可单次覆盖。`busy(timeout=1.0)` / `exit(timeout=30.0)` 等控制操作使用各自的超时，不受 `Instance` 默认执行超时影响；`query(request_id)` 只查询已有回执（不等待原请求完成）。
- 调用链为 Python → 本地 socket 或 SSH/Bridge → Agent → CIW。`SkillList`、`SkillTable`、`SkillObject` 等是留在 CIW 的活引用，客户端只保存代理。
- Python 侧的调用形态：`ns.func` / `ns.var` 与活引用方法直接传 Python 值并返回 SKILL 结果或抛出异常；语法形式与用户宏用 `ns.func.name.form(...)` 构造 `SkillForm` 作为参数，例如 `ns.func.foreach(x := SkillForm("x"), ns.var.items, x + 1)`；`inst.exec(code)` 执行 SKILL 代码并返回 `Result`（不自动抛业务异常）；`client.run(args, ...)` 在服务端执行普通进程并返回 `CompletedProcess`；`client.submit(fn, ...)` 在当前进程的后台线程执行 Python 可调用对象并返回 `Job`；`skill_expr(obj)` 生成活引用、形式、Python 容器/标量或本地 `SkillTable` 的 SKILL 表达式，供需要把表达式拼入 SKILL 代码时使用。
- 需要查询可用函数时：`ns.search_functions(pattern="")` 在本地 IL 官方函数补全缓存中按正则 `re.search` 查找，`dir(ns.func)` 列出同一缓存；`ns.func.listFunctions("prefix")` 返回 SKILL 侧活列表（大结果可配合 `SkillListIter`）；`fn.help()` / `fn.__doc__`、`fn.describe()`、`fn.arglist()` 返回单个函数的文档与参数信息。本地缓存只用于补全发现，不代表完整函数范围；实际调用结果为准。
- 远程 `Client` 有一条 SSH，同时最多绑定一个活跃 `Instance`；需要互不影响的多个远端实例时创建多个 `Client`。本地 `Client` 可以同时绑定多个实例。
- X11 侧路通过 `client.x11(code, label=...)` 或 `session.x11()` 获取，不创建 `Instance`、不进入 CIW 队列，也不占用远程 Client 的活跃 Instance 名额。只读接口为 `wait_modal()` / `wait_window()` / `wait_window_closed()` / `wait_until()` / `diagnose()` / `keys()` / `screenshot()`；受控动作为 `close_window()` / `key()` / `key_active()` / `type_text()` / `click()` / `scroll()` / `drag()` / `hover()` / `activate_window()`（服务端需显式开启 `x11_actions=true`，默认 `false`）。带窗口目标的动作可传 `WindowInfo`（自动使用 `window_id` 与 `fingerprint`）或整数 `window_id` 并显式传 `expect_fingerprint`；`key_active()` / `type_text()` 作用于服务端解析的当前聚焦 CIW 窗口，`activate_window()` 只发 EWMH `_NET_ACTIVE_WINDOW`。`WindowInfo` 含 `title`、`wm_class`、`states`、`protocols` 等字段，`diagnose()` 的 `windows` 只包含归属当前 CIW 的顶层窗口；`screenshot()` 返回 PNG 图像与矩形元数据，不提供文字或按钮标签。动作异步生效，可用 `diagnose()` / `wait_*` / `screenshot()` 观察后续状态。`close_window()` 只是窗口关闭请求，不等价于 OK/Yes 等语义按钮。CIW 阻塞时 `busy()` 可能是 `unknown`，进程仍可能存活；只有配置执行超时时长请求才可能 `timeout` 或 `uncertain`。
- 另提供可选的 MCP stdio 适配层（`skill-connect-mcp` / `python -m skill_connect.mcp`），供不能运行 Python 的 AI 客户端使用；其工具覆盖状态与实例、函数发现、`skill_exec`、`query_request`、`job_*` 与 X11 侧路。MCP 不是必需入口：批处理脚本或具备 Python/shell 执行能力时直接使用本指南的 Python API 即可，不必提醒加载 MCP。仅当 ① 当前 AI 客户端不能执行 Python/shell、只能靠工具调用操作，或 ② 需要多轮交互式“观察 → 决策 → 动作”（例如 CIW 被未知模态弹窗阻塞时反复诊断/截图/动作）时，若工具列表里没有 `mcp__skill_connect__*`，提醒用户启用或重载项目的 MCP 适配层；用户不启用时仍可回退 Python API。MCP 专用用法、返回结构与阻塞处理见 `references/mcp.md`。

## 连接与实例选择

连接入口：`Client.from_config()`（可传 `profile`；查找顺序见 `references/api.md`）、`Client.local()`（本机同一用户）、`Client.host("host", user=...)`（`host` 可以是主机名、IP 或 `~/.ssh/config` 中的 Host 别名）。在 `ycSkillConnect::RunPython` / `RunPythonCode` 启动的脚本中，`Client.local().current()` 按环境注入信息返回当前实例。

- 项目有 `skill-connect.toml`：`Client.from_config()`，指定档案用 `Client.from_config(profile="...")`。
- 本机同一用户：`Client.local()`。
- 远程主机：`Client.host("host", user="...")`；`host` 可以是主机名、IP 或 `~/.ssh/config` 中的 Host 别名。
- 在 `ycSkillConnect::RunPython` / `RunPythonCode` 启动的脚本中：`client = Client.local()` 后调用 `client.current()`，直接返回当前 CIW 的 `Instance`，无需传入 `code` / `label`。

```python
from skill_connect import Client

with Client.from_config() as client:  # 也可用 Client.local() 或 Client.host(...)
    client.check_connection()         # 需要时主动校验并建立连接
    sessions = client.sessions        # 每次访问都是当前快照
    for session in sessions:
        print(session.code, session.label, session.workdir)

    with sessions[0].instance() as inst:  # 多实例时选择对应 session
        ...
```

- `client.sessions` 返回当前存活实例的 `SessionInfo` 元组：`code`、`label`、`pid`、`workdir`、`hostname`、`agent_alive`、`ciw_alive`、`last_seen`、`agent_version`、`origin`。`origin` 为 `manual` / `headless` / `headless_gui` / `unknown`；读取会话只做观察，不会终止任何实例。`session.instance(lazy_init=..., timeout=...)` 等价于 `client.instance(session.code, ...)`；快照较旧时可重新读取 `sessions`。
- 版本：`client.client_version` 是客户端版本，`client.bridge_version` 是远程 Bridge 版本（本地/未连接为 `None`），`session.agent_version` / 绑定后的 `inst.agent_version` 是 Agent 版本。协议兼容但包版本不一致时会发出 `version skew` 告警；按告警定位并统一升级组件。
- `client.instance()` 用于已知 `code` 或 `label` 但尚未取得会话快照时，必须显式给出其一，不会自动使用 `[current].instance`。`label` 重名会抛 `AmbiguousInstance`，改用 `code`；无匹配抛 `InstanceNotFound`。默认懒加载：绑定阶段不预加载 IL 官方函数补全列表，留到首次函数发现时再加载；显式 `lazy_init=False` 会在绑定阶段预热。CIW 阻塞时获取 `Instance` 句柄不会进入 CIW 队列。
- `client.current(*, lazy_init=True, timeout=None)` 仅用于 `RunPython` / `RunPythonCode` 子进程中的 `LocalClient`：按环境注入的当前实例 `code` / `label` 调用 `instance()` 并返回 `Instance`；没有活动 Agent 或不在这些入口启动时抛 `SkillConnectError`。
- `code` 不区分大小写，连字符和空格会被规范化去掉，例如 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价；传给 `client.instance()` 时可直接使用 `session.code`。
- `client.active_instances` 查看当前绑定。远程 `Client` 已绑定实例时再绑定另一个会抛 `InstanceAlreadyActive`，先 `inst.close()`。
- `Client` 与 `Instance` 都支持 `with`。`inst.close()` 只解除绑定，不关闭 CIW；`Client.close()` 关闭整条连接。

## API 概览

| 能力 | 公开入口 |
| --- | --- |
| 连接 | `Client.from_config()` / `Client.local()` / `Client.host(...)`；RunPython 子进程用 `Client.local().current()` |
| 连接与实例状态 | `client.check_connection()`、`client.sessions`、`client.active_instances`、`session.instance()`、`client.instance(code, label=...)` |
| 命名空间 | `inst.namespace()` 默认 `IL`；`inst.namespace("SomeNamespace")`、`inst.namespace.SomeNamespace`、`inst.namespace["SomeNamespace"]` 等价；`ns.func` / `ns.var` 是 `.function` / `.variable` 的短别名 |
| SKILL 函数 | `ns.func.name(...)`、`ns.func["name"](...)`；语法形式与用户宏用 `ns.func.name.form(...)` 构造 `SkillForm`；同一命名空间的函数对象复用；SKILL `alias` 定义的名字可直接调用；`ns.search_functions()`、`dir(ns.func)`、`ns.func.listFunctions("pattern")`、`fn.help()` / `__doc__`、`fn.describe()`、`fn.arglist()` |
| SKILL 变量 | `ns.var.x`、`ns.var["_x"]`、赋值、`del ns.var.x`、`ns.var._is_bound(name)`、`ns.var._get(name, default)` |
| list | `SkillList` 的索引 / 切片 / 原地方法；`SkillListIter(items, page_size=None, *, deep=False)`；`to_list(deep=...)` |
| table | `tb[key]`、`tb.symbol_key`、`tb[key] = ...`、`del tb[key]`、`key in tb`；`_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh` / `_release_now` |
| 对象 | `obj.attr`、`obj["attr"]`、`obj.__skill__`（`has` / `call` / `printself` / `attributes` / `refresh` / `release` 等）、`obj.__db__`；funobj 与绑定 symbol 可直接 `obj(...)` |
| plist / DPL | `ns.plist`、`ns.dpl`、`Symbol("name")`；活映射的读写与辅助接口 |
| 原始 SKILL 代码 | `inst.exec(code, *, timeout=None, queue=True, wrap=True)` → `Result` |
| 忙闲与迟到回执 | `inst.busy(timeout=1.0)`、`inst.query(request_id)`、`inst.wait_receipt(request_id, timeout=30.0, interval=0.2)` |
| 后台任务 | `client.submit(fn, *args, **kwargs)` → `Job`（`status()` / `wait()` / `result()` / `close()`） |
| X11 侧路 | `session.x11()` / `client.x11(...)`：`wait_modal()` / `wait_window()` / `wait_window_closed()` / `wait_until()`、`diagnose()`、`keys()`、`screenshot()`；`close_window()` / `key()` / `key_active()` / `type_text()` / `click()` / `scroll()` / `drag()` / `hover()` / `activate_window()`、`shot.click(x11, px, py)` |
| 文件 | `client.open(path, ...)`（相对目标账号 HOME）、`inst.open(path, ...)`（相对 Virtuoso 当前工作目录） |
| 服务端命令 | `client.run(args, ...)`（对齐 `subprocess.run` 常用参数，默认 `shell=False`） |
| 无头 CIW | `client.headless(command=None, ...)` 返回 `Instance`，支持 `with` 自动退出；命令模板需包含 `{script}` |
| 虚拟 GUI CIW | `client.headless_gui(command=None, ..., screen=..., window_manager=None, display=None)` 在隔离的 Xvfb 显示上启动 GUI CIW，返回普通 `Instance`；`command` 为 GUI 启动命令（如 `virtuoso`，省略取 `headless_gui_command`），需服务端有显式 `Xvfb` |
| 退出 CIW | `inst.exit(timeout=30.0)` |
| 释放 | `with`、`inst.close()`、`client.close()`、`SkillList.release()`、`obj.__skill__.release()`、`tb._release_now()` |

## 语法形式与宏调用

`getd` 对 `foreach` / `setof` / `when` / `unless` / `if` / `let` 等返回 `(syntax:...)`，它们是 SKILL 语法形式；`defmacro` 定义的用户宏也使用同一路径。它们需要未求值形式，不能按普通函数参数直接求值。

- 选择规则：构造某个 SKILL 函数/语法形式的一次调用时优先用 `fn.form(*args, **kwargs)`（自动处理命名空间、参数转换与关键字参数）；只有无法用单次调用表达的原始语法（赋值、属性访问 `obj->attr`、`'symbol`、运算符起点、多语句 `{}` 等）才直接写 `SkillForm(...)`。`.form(...)` 的返回值本身就是 `SkillForm`，两者可互相嵌套，且都只是形式、不执行。
- `fn.form(*args, **kwargs)` 只构造 `SkillForm`、不发请求；`ns.func` 调用发现任一顶层参数为 `SkillForm` 时自动改发 `call_form`，服务端对整条形式执行 `evalstring`，返回普通结果或抛结构化异常。
- 形式参数接受 `skill_expr` 支持的全部类型：形式中的变量用 `SkillForm("x")`（参与新表达式构造），符号字面量用 `SkillForm("'x")`，`mapcar` 这类纯符号选择符用 `Symbol("mapcar")`；活引用与 `FunctionCall` 不物化；Python `list` / `tuple` 生成 `list(...)`，`dict` / 本地 `SkillTable` 生成 table 构造表达式；嵌套 `SkillForm` 原样嵌入。
- `SkillForm` 支持 `+ - * / // % **`、`& | ^ << >>`、`< <= > >= == !=` 与一元 `-` / `+` / `~` 运算符组合并自动保留优先级，也支持 `x[key]` 与 `x[start:stop:step]` 切片、`abs(x)` / `math.floor(x)` / `math.ceil(x)`；多参数 `SkillForm("stmt1", "stmt2")` 或单字符串多语句 `SkillForm("stmt1 stmt2")` 用 `{...}` 顺序分组并返回最后一个值，单一原子/调用/已括号分组保持原样；`==` / `!=` 同样生成 SKILL 表达式，逻辑运算直接写原始 `SkillForm("...")`。
- `SkillForm` 成员访问与切片自动在服务端运行时解析：`x.name` → `ycSkillConnect::FormGetAttr(x 'name)`，`x["name"]` → `ycSkillConnect::FormGetItem(x "name")`，`x[Symbol("name")]` → `ycSkillConnect::FormGetItem(x 'name)`，`x[start:stop:step]` → `ycSkillConnect::FormGetSlice(x start stop step)`；`FormGetAttr` 对 table 按符号键索引，对 object、DPL、symbol plist 读取成员（对应 `x->name`、`getq`、`getqq` 语义；symbol plist 的基对象需为符号值，如 `SkillForm("'sym")` 或保存符号值的变量）；`FormGetItem` 对 table 按键索引（保留符号键/字符串键和默认值），对 list 按整数下标读取（支持负索引），其他类型按属性读取；`FormGetSlice` 对 list 按 Python 切片语义读取，对 string 按 UTF-8 码点切片，省略边界传 `nil`。任意 `SkillForm` 可调用：`x.method(...)` → `funcall(ycSkillConnect::FormGetAttr(x 'method) ...)`；访问结果可链式嵌套；无需指定类型。
- 高性能场景把循环、过滤、条件与多步计算组合进一个 `SkillForm` 或一次形式调用，让服务端一次执行，避免 Python 侧逐元素读取和多次往返；普通单次调用仍用结构化 API。

```python
from skill_connect import Symbol, SkillForm

mapped = ns.func.foreach(
    Symbol("mapcar"),
    x := SkillForm("x"),
    ns.var.some_list,
    x + 1,
)
condition = x > 2
```

## Result、忙闲与错误处理

- `ns.func.xxx(...)`、`ns.var.x` 等结构化调用直接返回 SKILL 返回值；失败或超时直接抛异常（如 `UncertainError`），统一从 `skill_connect` 导入并捕获。
- `inst.exec(code)` 返回 `Result` 包装，不会自动抛业务异常。先看 `result.ok` 或 `status`：`ok` / `error` / `busy` / `timeout` / `uncertain` / `rejected`；需要异常时调用 `result.raise_for_status()`。
  - 关键字段：`value`、`error`（`code`、`message`、`details`、`retryable`）、`request_id`、`executed`、`retryable`、耗时字段、`chunked`。
- 执行超时按 `Instance` 配置：`session.instance(timeout=...)`、`client.instance(..., timeout=...)`、`client.headless(..., timeout=...)`；默认 `None` 不限制。`inst.exec(..., timeout=...)` 可单次覆盖；`timeout` 包含排队时间。`queue=True`（默认）等待队列，`queue=False` 在队列非空或 CIW 不空闲时立即返回 `busy`。Agent 队列上限 256。
- `inst.exec()` 执行返回 `nil` 的表达式时，`result.value` 是 `SkillList()`（与空列表同值，不是 `None`）；SKILL 中 `nil` ≡ 空列表，无法从 Python 侧区分。判空用 `not value` / `len(value) == 0` / `value.to_list() == []`；`SkillList` 的 `in` 按元素 `equal` membership 判断，不是子串或模式匹配。
- 未设置超时时，请求不会因等待时间产生 `timeout` / `uncertain`；CIW 被弹窗阻塞时会一直等待，直到有结果、连接关闭或实例失联。设置超时后：
  - `timeout` 且 `executed=False`：deadline 前尚未执行；
  - `uncertain`（通常 `executed=True`）：已投递但结果未知，重试可能重复副作用；可用 `inst.query(request_id)` 单次查询，或用 `inst.wait_receipt(request_id, timeout=... , interval=...)` 有界轮询直到终态（超时抛 `SkillTimeout`），两者都不重放请求。回执由 Agent 保存在内存中（约 10 分钟、每实例最多 100 条），Agent 重启即丢失；回执不存在或过期时 `query()` 返回 `status == "rejected"` 且 `error.code == "RECEIPT_NOT_FOUND"`。没有取消已投递请求的接口。
- `client.submit(fn, *args, **kwargs)` 返回 `Job`，在当前进程的后台线程执行 Python 可调用对象 `fn`（不是 SKILL 代码字符串）。`Job` 提供 `job_id`、`status()`、`wait(timeout=None)`、`result(timeout=None)`、`close()`；`wait` / `result` 的超时只限制本地等待，不取消任务；`close()` 仅释放已结束任务的结果与活引用，运行中调用抛 `JobRunning`。`Job` 仅存在于当前进程，需要保持 Client/Instance 存活；每次 SKILL 调用等待结果时持有 `Instance` 锁，普通请求与 `query()` / `busy()` 也需该锁，同一 Instance 的多个 Job 共享锁并可能相互等待。
- `inst.busy()` 返回 `BusyStatus(state, queue_depth, running_request, waited_ms)`；`state` 为 `idle` / `busy` / `unknown`。`unknown` 表示 CIW 未在探测时限内响应，不代表进程已退出。
- `INSTANCE_GONE` / `InstanceGone`：CIW 或 Agent 已失联；`exec()` 在 `Result` 中给出错误码，结构化接口直接抛异常，不会自动重绑或重试。
- 详见 `references/reliability.md` 与 `references/troubleshooting.md`。

## X11 侧路

`session.x11()`（或 `client.x11(...)`）返回独立的 `X11Session`，不获取 `Instance._lock`、不进入 CIW 队列，CIW 被模态弹窗阻塞时仍可用。相关 API：

- 只读：`wait_modal(timeout=8.0)` 轮询 `diagnose()` 返回优先活动/聚焦的 viewable 模态 `WindowInfo` 或 `None`；`wait_window(predicate=None, *, title=None, wm_class=None, timeout=8.0, interval=0.05)` 按 `WindowInfo` 谓词、`title` 子串或 `wm_class` 成员匹配等待 viewable 窗口；`wait_window_closed(target=None, ...)` 等待指定窗口或过滤条件不再存在 viewable 实例（仅 `x11_state == "ok"` 时可确认关闭）；`wait_until(predicate, *, timeout=8.0, interval=0.05)` 对 `Diagnosis` 做有界轮询；后三者按 `interval` 非忙等轮询，超时分别返回 `None` / `None` / `False`。`diagnose(timeout=5.0)` 返回 `Diagnosis`（`agent_alive`、`ciw_alive`、`queue_depth`、`running_request`、`x11_state`、`x11_error`、`display`、`windows`、`active_window_id`、`focused_window_id`、`hint`、`observed_at`）；`keys(timeout=5.0)` 返回当前 keymap 的基础键名元组；`screenshot(scope="window", window_id=None, margin=0, include_cursor=True, timeout=10.0)` 返回 `Screenshot`（`png`、`width`、`height`、`capture_rect`、`client_rect`、`frame_rect`、`cursor_position`、`window_fingerprint` 等；`save(path)` 保存 PNG）。
- `WindowInfo` 字段：`window_id`、`frame_window_id`、`title`、`wm_class`、`pid`、`client_rect`、`frame_rect`、`window_types`、`states`、`transient_for`、`resource_base`、`viewable`、`active`、`focused`、`modal`、`fingerprint`、`protocols`。`Diagnosis.windows` 仅含归属当前 CIW 的顶层窗口，Motif 按钮等子控件不在其中；`title` / 属性可能不包含提示正文或按钮文字。
- 动作：`close_window(target, *, expect_fingerprint=None)` 发送 `WM_DELETE_WINDOW` ClientMessage（要求窗口声明该协议，不要求活动/聚焦）；`key(target, key, *, modifiers=(), expect_fingerprint=None)` 注入 keysym（`modifiers=` 接受 keysym 名及 `ctrl`/`shift`/`alt`/`meta`/`super` 别名）；`key_active(key, *, modifiers=(), timeout=5.0)` 作用于当前聚焦且属于本 CIW 的窗口；`click(target, x, y, *, button="left", clicks=1, interval=0.1, modifiers=(), expect_fingerprint=None)` 按屏幕根坐标点击，多击与修饰键在单请求内完成；`type_text(text, *, interval=0.01, timeout=10.0)` 只向当前聚焦 CIW 窗口输入可打印 ASCII 与 `\n`/`\t`/`\b`（不支持 Unicode/IME）；`scroll(target, x, y, *, direction="down", amount=3, expect_fingerprint=None)`、`drag(target, start, end, *, button="left", steps=12, duration=0.25, expect_fingerprint=None)`、`hover(target, x, y, *, duration=0.2, expect_fingerprint=None)` 均按根坐标在单请求内完成；`activate_window(target, *, timeout=5.0)` 只发 EWMH `_NET_ACTIVE_WINDOW`；`shot.click(x11, px, py, *, button="left", clicks=1, interval=0.1, timeout=5.0)` 按截图内像素坐标点击并自动换算。`target` 可传 `WindowInfo`（自动使用其 `window_id` 与 `fingerprint`，不得再传 `expect_fingerprint`）或整数 `window_id`（必须显式传 `expect_fingerprint`，例如来自 `shot.window_fingerprint`）；`activate_window()` 不要求指纹。服务端需显式开启 `x11_actions=true`（默认 `false`），并会重新校验归属、指纹、状态与范围，失败抛出对应 `X11*` 异常且不重试。Python `X11Session` 动作返回 `None`，只表示事件已发送；动作异步生效，之后可用 `diagnose()` / `wait_*` / `screenshot()` 观察状态；`close_window()` 不等价于 OK/Yes 等语义按钮。MCP 的 `x11_*` 动作工具会额外返回有界属性观察字段（`observed_change` / `verification`，见 `references/mcp.md`），但那只是观察结果，不是语义成功判据。
- `screenshot()` 只返回像素图像，不做 OCR 或图像 / 语义识别；`x11.keys()` 返回当前 keymap 基础层键名，可作为 `key()` / `click()` 的 `modifiers=` 参考。
- `X11Session` 支持 `with` / `close()`；截图坐标换算：`root_x = capture_rect[0] + px`、`root_y = capture_rect[1] + py`。

```python
session = client.sessions[0]  # 多实例时按 code / label 选择
with session.x11() as x11:
    dialog = x11.wait_modal(timeout=8.0)
    if dialog is not None:
        print(dialog.window_id, dialog.title, dialog.wm_class, dialog.protocols)
        shot = x11.screenshot(scope="content", window_id=dialog.window_id, include_cursor=False)
        shot.save("dialog.png")  # 查看图片中的提示文字与按钮；按内容选择后续动作
        # 示例：窗口声明 WM_DELETE_WINDOW 时发送关闭请求（也可用 key() 或 shot.click()）
        if "WM_DELETE_WINDOW" in dialog.protocols:
            x11.close_window(dialog)
```

- `diagnose()` 的 `hint` 可取 `suspected_modal_dialog` / `operation_in_progress` / `None`；`WindowInfo` 字段见 `references/api.md`。
- `session.instance()` 默认懒加载；只有需要显式预热官方函数缓存时才传 `lazy_init=False`。
- 完整示例见 `references/recipes.md`；`ns.func` 结构化调用抛 `UncertainError`，`inst.exec` 返回 `Result`。

## 活引用与常见陷阱

先分清“活引用”和“快照”：

- `nil` 与空 list 都映射为 `SkillList()`，不是 `None`；空 list 为假值。判断变量是否绑定用 `ns.var._is_bound("x")` 或 `_get(default)`。
- `SkillList`：
  - 是活引用，不是 `list` 子类；`items[0]`、`len(items)`、赋值和原地方法都会访问远端。
  - 切片、`to_list()`、`list(items)`、`+`、`*` 返回原生外层 `list`，嵌套元素仍可能是 `SkillList`；`to_list(deep=True)` 递归转为原生嵌套 list（对象/table 仍是活引用，最多展开 32 层）。
  - 没有 `clear()`；非空链表原地改成空会抛 `ValueError`；给槽位赋 `[]` 会断开该槽位，其他共享同一链表的变量仍指向旧链表。
  - `iter(items)`/`list(items)` 默认按服务端字节预算动态分页；固定页大小用 `SkillListIter(items, page_size=N)`，`page_size=1` 逐元素实时可见；`deep=True` 把页内嵌套列表转为原生 list。`sort()` 会先物化整表再写回，期间远端变化可能被覆盖。
  - `repr(items)` 是服务端按 SKILL 风格截断的显示文本（每层最多 5 个元素、最多两层、总长有上限）；数据读取使用索引 / `to_list()`。
- `SkillTable`：
  - 活映射；`tb.a` 使用 SKILL symbol key，`tb["a"]` 使用 string key，两者不是同一个 key。
  - 缺键返回表的默认值：默认 `nil` 时得到 `SkillList()`；没有默认值时得到 `Symbol("unbound")`。`key in tb` 返回是否存在（当前实现 O(n)）；`_get(key, default)` 是存在性读取，缺失时返回传入的 `default`，不返回表默认值。
  - 辅助接口以下划线开头：`_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh`；`_release_now()` 或 `with tb:` 可提前释放引用。`del tb[key]` 删除 key，赋 `None` 只把值改成 nil。
  - Python 直接构造的 `SkillTable([(Symbol("k"), v), ...])` 传给 SKILL 时会创建新 table，没有默认值；需要默认值时可在 SKILL 侧创建带默认值的 table 后赋值。
- `SkillObject`：
  - 是 CIW 中的真实对象；`obj.attr` / `obj["attr"]` 对应 SKILL 属性访问。
  - 代理辅助操作统一放在 `obj.__skill__`（`attributes()`、`attribute_pairs()`、`has()`、`get()`、`set()`、`call()`、`printself()`、`refresh()`、`release()`），避免遮蔽同名 SKILL 属性；数据库对象用 `obj.__db__` 读写 `~>` 属性（单个数据库对象也可直接 `obj.attr` 访问多数属性；`__db__` 对应 `~>` 语义）。`__db__` 是纯 `~>` 属性视图，没有 `has()` / `get()` 等辅助方法，`obj.__db__.has(...)` 会被当作访问 `obj~>has`；存在性检查用 `__skill__.has()`（仅覆盖 `->` 属性）。
  - funobj 和已绑定 symbol 可以直接调用；与辅助方法冲突时用 `obj.__skill__.call("name", ...)`。
  - `hasattr()` 对 SKILL 属性不可靠；`->` 属性存在性用 `obj.__skill__.has("name")`；`repr(obj)` 可能发起远端 `printself`，失败会回退到创建时快照并带 `*`。
- `skill_expr(obj)` 生成可拼入 `inst.exec(...)` 的 SKILL 表达式（不访问远端）；支持 `SkillList` / `SkillTable` / `SkillObject` / `DPL` / `SkillPlist` / `FunctionCall` / `SkillForm`、Python `list` / `tuple` / `dict` 与 `None` / `bool` / `int` / `float` / `str` / `Symbol`。执行时来源活对象必须存活；变量槽位表达式指向槽位本身，`$ref` 表达式依赖的引用在 `release()`、对象回收或会话关闭后失效。
- SKILL 语法形式（`foreach`、`setof`、`when` 等）与用户宏的调用方式、形式参数和高性能用法见“语法形式与宏调用”。
- `SkillPlist` / `DPL` / `Symbol`：`ns.plist` 与 `ns.dpl` 是活映射/活 DPL；DPL 变量不存在或结构非法会报错；属性名以下划线开头时用下标或 `Symbol`。
- 完整类型映射与边界见 `references/values.md`。

## 基础示例

以下只演示 skill-connect 公开 API 的调用方式；示例中的 SKILL 函数名与变量名为占位符，实际名称通过查询接口确定。

```python
ns = inst.namespace()  # 默认 IL；其他命名空间用 inst.namespace("...")

# 等价于 ns.func["some_skill_function"]；fn(...) 直接返回 SKILL 值或抛异常
fn = ns.func.some_skill_function
value = fn(...)
# 写入变量：赋值可传 Python 标量 / 列表 / 活引用
ns.var.some_variable = value
```

- 查找函数：`ns.search_functions("pattern")`、`dir(ns.func)`、`ns.func.listFunctions("prefix")`；查看文档：`fn.help()` / `fn.__doc__`、`fn.describe()`、`fn.arglist()`。
- 活引用 `SkillList` / `SkillTable` / `SkillObject` / `SkillPlist` / `DPL` 的读写与迭代方式见“活引用与常见陷阱”与 `references/values.md`。

## 参考文档

- `references/api.md`：`Client`、`Instance`、`Result`、`SessionInfo`、`BusyStatus`、`Job`、`X11Session` 与异常的精简签名速查。
- `references/values.md`：SKILL ↔ Python 类型映射、命名空间与活引用完整语义。
- `references/reliability.md`：队列、超时、不确定结果、回执、断线、生命周期与 headless 细节。
- `references/recipes.md`：公开 API 的组合示例。
- `references/troubleshooting.md`：常见错误、日志定位、已知限制与版本问题。
- `references/mcp.md`：MCP 工具接口的目标选择、工具清单、返回结构、长任务与 X11 阻塞处理。
