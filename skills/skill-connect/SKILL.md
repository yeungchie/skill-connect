---
name: skill-connect
description: 通过 skill-connect 的 Python API 操作运行中的 Cadence Virtuoso/CIW：发现并绑定实例、调用 SKILL 函数、读写 SKILL 变量、操作活 list/table/数据库对象、在无对应结构化 API 时执行原始 SKILL 兜底，使用文件、服务端命令与无头实例，以及在 CIW 被模态弹窗阻塞时通过 X11 侧路诊断、协议关窗、按键或截图点击解阻塞。只要任务涉及用 Python 通过 skill-connect 操控 Virtuoso、CIW、cellview 或 SKILL 数据，就应使用本 skill，而不是自己拼 SSH、socket 或 exec 绕路。
---

# skill-connect 使用指南

本指南面向已经运行 `skill-connect` 的 Virtuoso CIW，只说明如何在 Python 中使用现有能力；不包含安装步骤。

## 核心模型

- 所有公开的客户端、值类型、结果类型与异常都从 `skill_connect` 顶层导入（如 `from skill_connect import Client, UncertainError`）；不需要记住内部子模块路径。
- `Client` 是连接入口，`Instance` 对应一个运行中的 Virtuoso CIW。同一 CIW 串行执行 SKILL 请求；执行默认不设超时，需要时限时在创建 `Instance` 时传 `timeout`（包含排队时间的端到端秒数），`inst.exec(..., timeout=...)` 可单次覆盖。`busy()` / `query()` / `exit()` 等控制操作保留各自的有限超时。
- 调用链为 Python → 本地 socket 或 SSH/Bridge → Agent → CIW。`SkillList`、`SkillTable`、`SkillObject` 等是留在 CIW 的活引用，客户端只保存代理。
- **首选原则**：常规操作一律通过 `ns.func` / `ns.var` / 活引用 / 专用方法等结构化 API 完成；`inst.exec()` 只是在没有对应结构化 API 时的最后兜底，绝不能为了调用已有函数或读写变量去拼接 SKILL 字符串。循环、条件和局部逻辑写在 Python 侧。
- **不确定用哪个 SKILL 函数时先查**：不要凭记忆猜函数名或参数。先用 `ns.search_functions("regex")` 或 `dir(ns.func)` 查本地 IL 官方函数补全缓存；缓存外或需要完整列表时用 `ns.func.listFunctions("prefix")`（返回活列表，大结果配合 `SkillListIter`）；对候选函数用 `fn.help()` / `fn.__doc__`、`fn.describe()`、`fn.arglist()` 查文档与参数。缓存只用于发现候选，不代表完整函数范围；最终以实际调用结果为准。
- 远程 `Client` 有一条 SSH，同时最多绑定一个活跃 `Instance`；需要互不影响的多个远端实例时创建多个 `Client`。本地 `Client` 可以同时绑定多个实例。
- X11 诊断、截图与受控动作走独立的 `client.x11(code, label=...)`；它不创建 `Instance`、不进入 CIW 队列，CIW 被模态窗口堵住时仍可使用。当前没有 MCP 工具。CIW 阻塞时 `busy()` 可能是 `unknown`；只有配置了执行超时时，长请求才可能 `timeout` 或 `uncertain`。进程仍可能存活，不要假设已经死亡。查看与操作分开选择：先看 `diagnose()` 的结构化属性（`title` / `wm_class` / `states` / `protocols` 等），不足以判断弹窗提示文字与按钮时用 `screenshot()` 查看画面，再根据内容决定应做的动作；决定后按成本由低到高选手段：关闭/取消窗口且声明 `WM_DELETE_WINDOW` 时用 `close_window()`，特定按键用 `key()`，需要按钮定位才用 `shot.click()`；不要看到模态窗口就一律关闭。

## 连接与实例选择

优先复用已有配置；不要自己解析配置文件或另开 SSH。

- 项目有 `skill-connect.toml`：`Client.from_config()`，指定档案用 `Client.from_config(profile="...")`。
- 本机同一用户：`Client.local()`。
- 远程主机：`Client.host("host", user="...")`；`host` 可以是主机名、IP 或 `~/.ssh/config` 中的 Host 别名。
- 在 `ycSkillConnect::RunPython` / `RunPythonCode` 启动的脚本中：`client = Client.local()` 后调用 `client.current()`，直接返回当前 CIW 的 `Instance`，无需传入 `code` / `label`。

```python
from skill_connect import Client

with Client.from_config() as client:          # 也可用 Client.local() 或 Client.host(...)
    client.check_connection()                 # 需要时主动校验并建立连接
    sessions = client.sessions                # 每次访问都是当前快照
    for session in sessions:
        print(session.code, session.label, session.workdir)

    with sessions[0].instance() as inst:      # 多实例时选择对应 session
        ...
```

- `client.sessions` 返回当前存活实例的 `SessionInfo` 元组：`code`、`label`、`pid`、`workdir`、`hostname`、`agent_alive`、`ciw_alive`、`last_seen`、`agent_version`。**已有会话快照时优先用 `session.instance()`**（等价于 `client.instance(session.code)`，无需重复传 code）；快照放置较久时重新读取 `sessions`。
- `client.instance()` 用于已知 `code` 或 `label` 但尚未取得会话快照时，必须显式给出其一，不会自动使用 `[current].instance`。`label` 重名会抛 `AmbiguousInstance`，改用 `code`；无匹配抛 `InstanceNotFound`。`lazy_init=True` 跳过绑定阶段初始化（当前为 IL 官方函数补全列表预加载），默认 `False` 保持原行为；CIW 阻塞时不需要执行 SKILL 的控制句柄可用它。
- `client.current(*, lazy_init=False, timeout=None)` 仅用于 `RunPython` / `RunPythonCode` 子进程中的 `LocalClient`：按环境注入的当前实例 `code` / `label` 调用 `instance()` 并返回 `Instance`；没有活动 Agent 或不在这些入口启动时抛 `SkillConnectError`。
- `code` 不区分大小写，连字符和空格会被规范化去掉，例如 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价；传给 `client.instance()` 时可直接使用 `session.code`。
- `client.active_instances` 查看当前绑定。远程 `Client` 已绑定实例时再绑定另一个会抛 `InstanceAlreadyActive`，先 `inst.close()`。
- `Client` 与 `Instance` 都支持 `with`。`inst.close()` 只解除绑定，不关闭 CIW；`Client.close()` 关闭整条连接。

## 唯一入口表（优先用规范入口，避免曲线救国）

| 目标 | 规范入口 | 不要这样做 |
| --- | --- | --- |
| 连接目标 | `Client.from_config()` / `Client.local()` / `Client.host(...)`；RunPython 子进程用 `Client.local().current()` | 手读 `skill-connect.toml`、自己开 SSH、复制当前实例 code |
| 查连接与实例 | `client.check_connection()`、`client.sessions`、`session.instance()`、`client.instance(code, label=...)`、`client.active_instances` | 扫描 runtime 目录或日志、发空请求探测 |
| 选命名空间 | `inst.namespace()` 是默认 `IL`；`inst.namespace("ycPathLib")`、`inst.namespace.ycPathLib`、`inst.namespace["ycPathLib"]` 等价；`ns.func` / `ns.var` 是 `.function` / `.variable` 的短别名 | 在已绑定命名空间里写 `ns.func["ycPathLib::Path"]`，或嵌套命名空间 |
| 调用 SKILL 函数 | `ns.func.name(...)` 或 `ns.func["name"](...)`；同一命名空间的函数对象会复用；SKILL `alias` 定义的名字也可直接调用 | 拼 `inst.exec("name(...)")` 字符串 |
| 发现函数 / 查文档 | `ns.search_functions(pattern="")` 在本地 IL 官方缓存中按正则 `re.search` 查找并返回 `tuple[FunctionCall, ...]`（无远端请求；空 pattern 匹配全部，全匹配自行写 `^...$`）；`fn.help()` / `fn.__doc__` 按需查询并缓存；`fn.describe()` 捕获 SKILL `describe` 输出；`fn.arglist()` 返回参数元组；`dir(ns.func)` 列出同一缓存；缓存外再用 `ns.func.listFunctions("prefix")` + `SkillListIter(..., page_size=N)` 搜索 | 把 `dir()` / `search_functions()` 当作全部函数范围；一次性无界物化 `list(listFunctions(...))`；编造未确认的函数名或签名；用 `exec` 拼 `listFunctions`/`help`/`describe`/`arglist` |
| 读写变量 | `ns.var.x`、`ns.var["_x"]`、`ns.var.x = ...`、`del ns.var.x`；`_is_bound(name)` / `_get(name, default)` | 用 `exec("x = ...")` 代替变量访问器 |
| 操作 list | `SkillList` 的索引/切片/方法；大列表迭代用 `SkillListIter(items, page_size=N)`，需要完整原生快照用 `to_list()`（嵌套也转原生用 `to_list(deep=True)`） | 用 `exec("nth ...")` 逐个拼索引；一次性物化超大列表 |
| 操作 table | `tb[key]`、`tb.symbol_key`、`tb[key] = ...`、`del tb[key]`、`key in tb`；辅助接口 `_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh` / `_release_now` | 用 `exec("assoc ...")`；混用 `tb.a` 与 `tb["a"]` |
| 访问对象 | `obj.attr`、`obj["attr"]`、`obj.__skill__`（`has` / `call` / `printself` / `attributes` / `refresh` 等）、`obj.__db__` | 用 `exec("obj->attr")`；用 `hasattr()` 判断属性是否存在 |
| plist / DPL | `ns.plist`、`ns.dpl`、`Symbol("name")`；直接在活映射上读写 | 把它们当普通 Python dict/list，或拼 `get` / `putprop` 字符串 |
| 无对应 API 的原始 SKILL | `inst.exec(code, timeout=..., queue=...)`，结果用 `Result` 检查 | 用它代替常规变量、函数、list/table/object 访问 |
| 忙闲 / 超时后续查 | `inst.busy()`；`inst.query(request_id)` | 发 `1 + 1` 探测；盲目重发可能已执行的操作 |
| 后台长流程 | `client.submit(fn, *args, **kwargs)` 返回 `Job`；用 `job.status()` / `wait(timeout)` / `result(timeout)` / `close()`，期间可继续 `session.x11()` | 把不可中断的多步流程拆散后反复重发；误以为 CLI 单次调用能保留 Job |
| CIW 阻塞诊断与弹窗 | `session.x11()`（或 `client.x11(...)`）的 `wait_modal()` / `diagnose()` / `keys()` / `close_window()` / `key()` / `screenshot()` / `click()`；截图点击用 `shot.click(x11, px, py)`；闭环见 `references/recipes.md` | 假设进程已死、直接 `inst.exit()`、杀进程或重发可能已执行的长请求；默认先截图点鼠标 |
| 文件读写 | `client.open(path, ...)`（相对目标账号 HOME）或 `inst.open(path, ...)`（相对 Virtuoso 当前工作目录） | 用 `client.run(["cat", ...])`、base64 或手工重定向 |
| 服务端普通命令 | `client.run([...], ...)`，需要 shell 语法时 `shell=True` | 用 `inst.exec("system(...)")` 或另起 SSH |
| 启动无头 CIW | `client.headless(command, ...)`，配合 `with` 自动退出；命令模板必须包含 `{script}` | 自己拼 `load.il` 路径或直接手写启动脚本 |
| 退出 CIW | `inst.exit(timeout=...)`，仅在用户明确要求时调用 | 用 `inst.exec("exit()")` 或直接杀进程 |
| 清理绑定/连接 | `with`、`inst.close()`（仅解绑）、`client.close()`；引用可由 GC 回收，必要时 `items.release()`、`obj.__skill__.release()`、`tb._release_now()` 或 `with obj:` | 用 `exec` 清 SKILL 侧状态 |

## Result、忙闲与错误处理

- `ns.func.xxx(...)`、`ns.var.x` 等结构化调用直接返回 SKILL 返回值；失败或超时直接抛异常（如 `UncertainError`），统一从 `skill_connect` 导入并捕获。
- `inst.exec(code)` 返回 `Result` 包装，不会自动抛业务异常。先看 `result.ok` 或 `status`：`ok` / `error` / `busy` / `timeout` / `uncertain` / `rejected`；需要异常时调用 `result.raise_for_status()`。
  - 关键字段：`value`、`error`（`code`、`message`、`details`、`retryable`）、`request_id`、`executed`、`retryable`、耗时字段、`chunked`。
- 执行超时按 `Instance` 配置：`session.instance(timeout=...)`、`client.instance(..., timeout=...)`、`client.headless(..., timeout=...)`；默认不限制。`inst.exec(..., timeout=...)` 可单次覆盖。`timeout` 包含排队时间；`queue=True`（默认）等待队列，`queue=False` 在队列非空或 CIW 不空闲时快速返回 `busy`。Agent 队列有容量上限。
- 未设置超时时，请求不会因等待时间产生 `timeout` 或 `uncertain`；CIW 被弹窗堵住会一直等待，应通过 X11 侧路解除阻塞，或关闭 Instance/Client 结束等待。设置超时后先看 `status` 和 `executed`：`timeout` 且 `executed=False` 表示 deadline 前未执行（可在确认后显式重发）；`uncertain`（通常 `executed=True`）表示已投递但结果未知，绝不能自动重试，应先 `inst.query(request_id)` 查询迟到回执。回执只由 Agent 保存在内存中（约 10 分钟、每实例最多 100 条），Agent 重启即丢失；当前没有按 `request_id` 阻塞等待的接口，也没有取消已投递给 CIW 的在途请求的能力。`query` 仍不确定时按合理间隔有限次轮询；超过保留期或 `query` 返回 `status == "rejected"` 且 `error.code == "RECEIPT_NOT_FOUND"` 仍未知时，把 `request_id` 报告给用户，不要重发。
- 需要让同步调用立即返回、同时保留原 Python 调用栈时，用 `client.submit(fn, *args, **kwargs)` 返回 `Job`：`fn` 是 Python 可调用对象，不是 SKILL 代码字符串。后台任务阻塞时用 `session.x11()` 查看/处理弹窗，再 `job.wait(timeout)` / `job.result(timeout)` 取结果；`wait` / `result` 的超时只是本地等待，不取消任务。`Job` 仅存在于当前进程，且必须保持 Client/Instance 会话存活；不能取消，`job.close()` 只在完成后释放结果。每次 SKILL 调用等待结果时持有 Instance 锁，期间同 Instance 普通请求会等待，调用间隙也可能被其它请求穿插；同一 Instance 同时只保留一个活跃 Job，运行中不要对该 Instance 发普通 SKILL 请求或 `query()` / `busy()`。
- `inst.busy()` 返回 `BusyStatus(state, queue_depth, running_request, waited_ms)`；`state` 为 `idle` / `busy` / `unknown`。`unknown` 表示 CIW 未在探测时限内响应，不代表进程已退出。
- `INSTANCE_GONE` / `InstanceGone`：CIW 或 Agent 已失联；`exec()` 在 `Result` 中给出错误码，结构化接口直接抛异常，不会自动重绑或重试。
- 详见 `references/reliability.md` 与 `references/troubleshooting.md`。

## X11 旁路与意外弹窗

CIW 被模态弹窗阻塞时，不要重发长请求、`inst.exit()` 或杀进程；用 `session.x11()` 独立侧路，不占 `Instance._lock` 或活跃 Instance 名额。先查看并理解弹窗内容，再决定做什么，最后选择动作方式：
- **查看与理解**：`wait_modal()`/`diagnose()` 的结构化属性（`title`、`wm_class`、`states`、`protocols`、焦点等）优先；如果标题和属性不足以说明提示文字与按钮含义，用 `screenshot(scope="content", window_id=...)` 查看弹窗画面并读取内容，判断它是什么提示、对当前任务应选哪个动作（确认/取消/忽略/关闭等）。不要看到模态窗口就一律关闭。
- **决定与操作**：先确定要执行的动作（例如错误提示通常确认/关闭后修正原操作，二选一确认框要按任务目标选 OK 或 Cancel），再按成本由低到高选手段：确需关闭/取消窗口且窗口声明 `WM_DELETE_WINDOW` 时用 `close_window()`；需要特定按键时用 `key()`；需要视觉定位按钮时先 `screenshot()` 再 `shot.click()`。`close_window()` 是窗口关闭请求，不保证等价于语义上的 OK/Yes 按钮；动作后重新查看确认。
- **对话式 AI 介入**：同步工具调用若一直阻塞，LLM 无法中途行动。创建 `Instance` 时显式设置较短 `timeout`（如 10–20 秒，外层工具超时更大），把到期的 `UncertainError`（结构化调用）或 `Result.status == "uncertain"`（`exec`）当作归还控制权，输出 `request_id` 后结束本次调用；下一次调用用 `session.x11()` 处置弹窗，再用 `query(request_id)` 轮询结果。未设置超时的默认行为只适合能自行完成的长脚本。

```python
session = client.sessions[0]  # 多实例时按 code / label 选择
with session.x11() as x11:
    # 仅有 code/label 时用 client.x11("7K4M-2XQ9") / client.x11(label="...")
    dialog = x11.wait_modal(timeout=8.0)
    if dialog is not None:
        print(dialog.window_id, dialog.title, dialog.wm_class, dialog.protocols)
        # 标题/属性不足以判断提示内容与按钮时，先截图查看画面：
        # shot = x11.screenshot(scope="content", window_id=dialog.window_id, include_cursor=False)
        # shot.save("dialog.png")
        # 根据弹窗实际内容决定动作；例如确认是错误提示并决定关闭后：
        if "WM_DELETE_WINDOW" in dialog.protocols:
            x11.close_window(dialog.window_id, expect_fingerprint=dialog.fingerprint)
        else:
            x11.key(dialog.window_id, "Escape", expect_fingerprint=dialog.fingerprint)
        # 若决定点击某个按钮：shot.click(x11, px, py)（按实际截图替换坐标）
```

- 已有 `SessionInfo` 用 `session.x11()`；只有已知 `code`/`label` 时用 `client.x11(...)`。`wait_modal(timeout=8.0)` 返回活动/聚焦的模态 `WindowInfo` 或 `None`，不截图。
- `diagnose()` 返回 `x11_state`、`hint`（`suspected_modal_dialog` / `operation_in_progress`）、窗口/焦点/队列/存活事实；`WindowInfo` 含 `protocols`、`states`、`fingerprint` 等。
- 不确定 `key()` 参数时先用 `x11.keys(timeout=5.0)` 查询当前 Agent keymap 的基础键名（排序去重的名称元组）；这是只读侧路，CIW 被弹窗阻塞时仍可用。`key()` 当前只支持单个无修饰键，不支持 Shift 或 `Ctrl+C` 组合。
- `screenshot()` 返回 `Screenshot`（`png`、`capture_rect`、`window_fingerprint` 等）；`shot.click(x11, px, py)` 按截图内像素坐标点击目标窗口。核心库不做图像识别，决策由你根据结构化事实或截图完成。
- 所有动作带 `expect_fingerprint`（来自 `WindowInfo.fingerprint` 或 `shot.window_fingerprint`）；服务端重新校验归属/指纹，`click`/`key` 还校验活动/聚焦与坐标范围，失败不重试。`close_window()` 要求窗口声明 `WM_DELETE_WINDOW`，不要求活动/聚焦。
- 若还需 `Instance` 句柄而 CIW 可能已阻塞，用 `session.instance(lazy_init=True)` 跳过 `official_functions` 预加载；完整的三次工具调用示例见 `references/recipes.md`。`ns.func` 结构化调用抛 `UncertainError`，`inst.exec` 返回 `Result`；不要混淆这两种入口。

## 活引用与常见陷阱

先分清“活引用”和“快照”：

- `nil` 与空 list 都映射为 `SkillList()`，不是 `None`；空 list 为假值。判断变量是否绑定用 `ns.var._is_bound("x")` 或 `_get(default)`。
- `SkillList`：
  - 是活引用，不是 `list` 子类；`items[0]`、`len(items)`、赋值和原地方法都会访问远端。
  - 切片、`to_list()`、`list(items)`、`+`、`*` 返回原生外层 `list`，嵌套元素仍可能是 `SkillList`；`to_list(deep=True)` 递归转为原生嵌套 list（对象/table 仍是活引用，最多展开 32 层）。
  - 没有 `clear()`；非空链表原地改成空会抛 `ValueError`，要清空请给槽位赋 `[]`。若多个变量共享同一链表，给一个槽位赋 `[]` 只会断开该槽位，其他变量仍指向旧链表。
  - `iter(items)`/`list(items)` 默认按服务端字节预算动态分页；固定页大小用 `SkillListIter(items, page_size=N)`，`page_size=1` 逐元素实时可见；`deep=True` 把页内嵌套列表转为原生 list。`sort()` 会先物化整表再写回，期间远端变化可能被覆盖。
  - `repr(items)` 是服务端按 SKILL 风格截断的显示文本，不能作为数据来源。
- `SkillTable`：
  - 活映射；`tb.a` 使用 SKILL symbol key，`tb["a"]` 使用 string key，两者不是同一个 key。
  - 缺键返回表的默认值：默认 `nil` 时得到 `SkillList()`；没有默认值时得到 `Symbol("unbound")`。用 `key in tb` 判断存在性（当前实现 O(n)）；`_get(key, default)` 是存在性读取，缺失时返回传入的 `default`，不返回表默认值。
  - 辅助接口以下划线开头：`_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh`；`_release_now()` 或 `with tb:` 可提前释放引用。`del tb[key]` 删除 key，赋 `None` 只把值改成 nil。
  - Python 直接构造的 `SkillTable([(Symbol("k"), v), ...])` 传给 SKILL 时会创建新 table，没有默认值；需要默认值时在 SKILL 侧建表（如 `ns.func.makeTable(...)`）。
- `SkillObject`：
  - 是 CIW 中的真实对象；`obj.attr` / `obj["attr"]` 对应 SKILL 属性访问。
  - 代理辅助操作统一放在 `obj.__skill__`（`attributes()`、`attribute_pairs()`、`has()`、`get()`、`set()`、`call()`、`printself()`、`refresh()`、`release()`），避免遮蔽同名 SKILL 属性；数据库对象用 `obj.__db__` 读写 `~>` 属性（单个数据库对象也可直接 `cv.bBox` 等访问多数属性；`__db__` 明确对应 `~>` 语义）。`__db__` 是纯 `~>` 属性视图，没有 `has()` / `get()` 等辅助方法，`cv.__db__.has(...)` 会被当作访问 `cv~>has`；存在性检查用 `__skill__.has()`（仅覆盖 `->` 属性）。
  - funobj 和已绑定 symbol 可以直接调用；与辅助方法冲突时用 `obj.__skill__.call("name", ...)`。
  - 判断属性存在性用 `obj.__skill__.has("name")`，不要依赖 `hasattr()`；`repr(obj)` 可能发起远端 `printself`，失败会回退到创建时快照并带 `*`。
- 需要把活引用或标量拼进原始 SKILL 性能路径时，用 `skill_expr(obj)` 取得表达式（不访问远端）；活对象支持 `SkillList` / `SkillTable` / `SkillObject`，标量支持 `None` / `bool` / `int` / `float` / `str` / `Symbol`。执行前必须保持来源活对象存活；常规操作仍优先结构化 API。
- `SkillPlist` / `DPL` / `Symbol`：`ns.plist` 与 `ns.dpl` 是活映射/活 DPL；DPL 变量不存在或结构非法会报错；属性名以下划线开头时用下标或 `Symbol`。
- 完整类型映射与边界见 `references/values.md`。

## 常用操作配方

- 无窗口读取单元数据（bbox、对象、label 等，不需要显示 GUI 时）：`cv = ns.func.dbOpenCellViewByType("LIB", "CELL", "layout", "maskLayout", "r")`；非交互、不创建窗口、不会触发 GUI 弹窗，失败返回假值 `SkillList()`，非窗口 cellview 用完可 `ns.func.dbClose(cv)`。当前编辑窗口对应的 cellview 用 `cv = inst.namespace().func.geGetEditCellView()`。数据库属性用 `cv.__db__.cellName`、`cv.__db__.libName`、`cv.__db__.viewName` 读取（单个数据库对象通常也可直接 `cv.cellName`、`cv.bBox`，两者分别对应 `~>` 与 `->`）。
- 在 GUI 中显示单元窗口（用户要求查看窗口或交互编辑时）：`win = ns.func.geOpen(lib="LIB", cell="CELL", view="layout", mode="r")`，先判真再用 `cv = win.cellView`；失败返回假值 `SkillList()`。`mode="a"` 需要可编辑权限，只读单元可能弹出 `Could not Edit` 模态框并使调用阻塞；先查看弹窗内容再决定解阻塞与改用 `mode="r"` / 非交互读取方式。
- 创建/删除对象：`rect = ns.func.dbCreateRect(cv, ["MET1", "drawing"], [[0, 0], [1, 1]])`；`ns.func.dbDeleteObject(rect)`。
- 对象方法：`inst.namespace.ycPathLib.func.Path("a/b.txt").name()`；命名空间必须从 `inst.namespace` 选择。
- 更多连接、cellview、对象、list/table、文件、`run`、`headless` 示例见 `references/recipes.md`。

## 参考文档

- `references/api.md`：`Client`、`Instance`、`Result`、`SessionInfo`、`BusyStatus` 与异常的精简签名速查。
- `references/values.md`：SKILL ↔ Python 类型映射、命名空间与活引用完整语义。
- `references/reliability.md`：队列、超时、不确定结果、回执、断线、生命周期与 headless 细节。
- `references/recipes.md`：按当前 API 核对的操作示例。
- `references/troubleshooting.md`：常见错误、日志定位、已知限制与版本问题。
