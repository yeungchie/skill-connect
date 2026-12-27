# 排障与已知限制

本 skill 不包含安装或服务端配置步骤；遇到服务端不可用、版本不匹配或配置问题，明确报告给用户处理，不要尝试用自建 SSH、直接改服务端文件或绕过 skill-connect 的方式修复。

## 常见错误与处理

| 错误 / 现象 | 含义 | 处理 |
| --- | --- | --- |
| `InstanceNotFound` | `sessions` 中没有匹配的 `code` 或 `label` | 重新读取 `client.sessions` 核对；确认 CIW 已启动 skill-connect |
| `AmbiguousInstance` | 多个实例使用同一 `label` | 改用 `code` |
| `InstanceAlreadyActive` | 远程 `Client` 已有活跃实例 | 先 `inst.close()`；需要并发多实例时使用多个 `Client` |
| `ClientClosed` | Client 已关闭或已失效 | 重新创建 Client；不要在关闭后的对象上继续调用 |
| `JobRunning` | 试图关闭仍在运行的后台任务 | 不能取消；等待 `job.wait()` 完成后再 `close()`，或关闭 Client/Instance 结束其连接等待 |
| `JobClosed` | 对已关闭的 Job 取结果 | 结果已释放；需要时重新执行原任务 |
| `TimeoutError`（`Job.result`）或 `Job.wait()` 返回 `False` | 本地等待时间到期，后台任务仍未完成 | 任务未取消；继续轮询 `job.status()` / `job.wait()`，或先检查 X11 弹窗 |
| `SessionGone` / `SESSION_GONE` | 连接会话已断开或实例绑定已释放 | 重新建立 Client/Instance；原引用和游标不可续用 |
| `InstanceGone` / `INSTANCE_GONE` | CIW 或 Agent 在请求完成前消失 | 不要自动重试；向用户报告实例失联 |
| `BusyError` / `status == "busy"` | 队列忙（`queue=False` 快速失败或队列达到上限） | 该结果表示未执行；确认无副作用冲突后可显式重试或改用 `queue=True` |
| `SkillTimeout` / `status == "timeout"` | 设置了有限超时且 deadline 前未执行（`executed=False`） | 明确未执行；用户确认仍要执行时可显式重发，不要当成未知结果卡住 |
| `UncertainError` / `status == "uncertain"` | 设置了有限超时，已投递但结果未知（通常 `executed=True`） | 用 `inst.query(request_id)` 做有限次查询；绝不自动重放；超过保留期仍未知就报告 `request_id` |
| `query()` 返回 `status == "rejected"` 且 `error.code == "RECEIPT_NOT_FOUND"` | 回执不存在或已过期（约 10 分钟、100 条上限） | 结果无法再确认；向用户报告，不要重发有副作用的请求 |
| `UnboundVariable` | SKILL 变量未绑定 | 先用 `_is_bound` / `_get` 检查；必要时初始化变量 |
| `NamespaceNotFound` | 命名空间不存在 | 核对大小写与命名空间名；检查服务端是否加载了对应库 |
| `FunctionNotFound` / `AttributeNotFound` / `MethodNotFound` | 名称/大小写错误或对象没有该成员 | 用 `ns.search_functions()` 核对 IL 官方函数名，用 `fn.help()` / `fn.__doc__` / `fn.describe()` / `fn.arglist()` 确认签名；用 `obj.__skill__.has()` 检查 `->` 属性；确认 SKILL 侧名称 |
| `RefInvalid` / `RefExpired` | 活引用所属会话已失效或引用已过期 | 重新从实例读取并获取新引用；旧引用不能跨会话使用 |
| `ListIndexError` / `ListValueError` / `ListTargetInvalid` | 索引越界、原地操作把非空链表变成空表，或宿主槽位失效 | 检查索引；清空改用 `slot = []`；重新获取活引用 |
| `TableKeyNotConvertible` | `_to_dict()` 遇到不可哈希或冲突的 key | 改用 `_items()` / `_to_entries()` 逐项处理 |
| `DPLFormatError` | 变量不是合法 DPL 结构 | 确认目标变量确实是 DPL；必要时检查变量内容 |
| `ArgTooLarge` / `FrameTooLarge` | 参数或帧超过协议限制 | 拆分操作或数据；不要手工绕协议 |
| `ProtocolError` / `unsupported OP` | 客户端与服务端资产版本不匹配或协议不支持 | 让用户更新服务端资产并重新 `Start()`；不要继续混用旧服务端 |
| `TransportError` / `ConnectionClosed` / `HandshakeError` | SSH、本地 socket 或连接握手失败 | 报告具体传输错误；由用户检查网络/服务；不要静默切换连接或重放副作用操作 |
| `X11Unavailable` / `X11Disabled` | 服务端无可用 X display/缺依赖，或截屏/动作被配置禁用 | 报告用户检查服务端 `x11` 可选依赖、`DISPLAY`/`XAUTHORITY` 与 `config.toml` 的 `x11_*` 开关 |
| `X11Busy` / `X11Timeout` | X11 侧路队列满或操作超时 | 稍后重试诊断；不要因此判断 CIW 已死 |
| `X11FingerprintMismatch` / `X11NotActive` / `X11InvalidPoint` / `X11TargetGone` / `X11OwnershipMismatch` / `X11ActionFailed` | 动作前校验失败（窗口变化、失焦、坐标越界、目标不属于当前 CIW、未声明 `WM_DELETE_WINDOW`）或事件注入失败 | 重新 `diagnose()` 后再决定下一步；不要盲目重试同一动作 |
| `geOpen()` 弹出 `Could not Edit` 或返回假值 `SkillList()` | `mode="a"` 无编辑权限 / 单元只读，或单元不存在；只读浏览用 `mode="r"`，只做数据读取用 `dbOpenCellViewByType(..., "r")` | 先用 X11 侧路查看并理解弹窗内容再决定动作；不要关闭后原样重试编辑打开，改用只读方式 |

`timeout` / `uncertain` 只在为 `Instance`（或 `exec`）配置了有限超时时出现；默认不设超时，CIW 阻塞会一直等待。需要恢复控制时用 X11 侧路诊断并解除阻塞，或关闭 Instance/Client 结束等待。

## 日志与诊断入口

服务端日志默认位于 `~/.skill-connect/logs`：

```text
<log_dir>/<host>/<YYYY-MM-DD>/<HH-MM-SS>/agents/<CODE>-ciw<pid>-agent<pid>/agent-1.jsonl
<log_dir>/<host>/<YYYY-MM-DD>/<HH-MM-SS>/bridges/bridge-<pid>/bridge-1.jsonl
```

- 每个文件一行一个 JSON 事件；单文件超过上限后继续写 `agent-2.jsonl`、`agent-3.jsonl`…，不轮转也不自动清理旧文件。
- Agent 日志包含实例 `code`、CIW PID、执行耗时、状态、错误、以及截断后的 SKILL 代码/表达式（由服务端日志配置控制）；Bridge 日志记录连接与请求转发。
- 客户端侧可用 `skill-connect sessions`、`skill-connect busy`、`skill-connect exec --verbose`、`skill-connect exec --json` 辅助定位；`status` 只读取本地配置，不代表服务端状态。
- 这些 CLI 是给人类排障/诊断用的，不是 Agent 在 Python 流程中的替代入口；Agent 仍应通过 Python API 完成常规操作。
- 用户在 CIW 中可用 `ycSkillConnect::Status()` / `Status(?live t)`、`LogDir()`、`LogFile()` 查看实例状态与日志位置；这些是 SKILL 侧接口，不是 Python API。
- 日志可能包含项目名、变量名或部分代码文本；不要把日志中的敏感信息直接粘贴或写入无关位置。

## 已知限制

- X11 只提供侧路只读 `diagnose()` / `screenshot()` 与显式单步 `close_window()` / `key()` / `click()`；没有自动恢复、图像识别、语义按钮或自动重试。CIW 被模态对话框/死锁堵住时不要假设进程已死或强制 `exit()`；不要看到弹窗就一律关闭：先用 `diagnose()` 的 `title` / `wm_class` / `states` / `protocols` 判断，属性不足以说明提示文字与按钮时用 `screenshot()` 查看画面内容，再决定该关闭、确认、取消还是其他动作；决定后按成本顺序在 `close_window()` / `key()` / `click()` 中选择手段并重新查看确认；长请求用 `inst.query(request_id)` 取回迟到回执。
- 没有变量成员枚举，也没有所有命名空间的函数枚举；`ns.search_functions(pattern)` 与 `dir(ns.func)` 只覆盖本地 IL 官方函数补全缓存且不发远端请求。缓存外需要完整搜索时用 `ns.func.listFunctions("prefix")` 并配合 `SkillListIter(..., page_size=N)` 或 `to_list()`；查签名用 `fn.help()` / `fn.__doc__`（返回 `None` 也可能表示函数不存在）。不要用 `exec` 拼接这些已有 API。
- 同一 `Instance` 的公开请求串行；没有按 `request_id` 阻塞等待或取消已投递请求的能力，也没有流式输出 API。`client.submit()` 的 `Job` 只管理当前进程内的后台调用，不能取消任务。
- `x11.keys()` 只列当前 keymap 的基础层键名；`x11.key()` 不支持 Shift 和组合键。需要其他键名时先 `x11.keys()` 确认当前 Agent display 的可用集合。
- 远程 `Client` 同时最多一个活跃实例；本地 `Client` 可多实例。需要多个远程实例时使用多个 Client。
- `SkillTable` 的 `key in tb` 查找是 O(n)；活列表按索引访问是 O(n) 级别；`to_list()` / `list()` / `sort()` 会物化完整外层列表，`to_list(deep=True)` 还会物化嵌套列表。大列表优先用 `SkillListIter`、`to_list()` 或 SKILL 侧批量操作。
- 对象属性每次读写都是一次远端请求（`__db__` 同理）；`SkillListIter(..., page_size=N)` 只批量读取对象引用，不批量读取每个对象的属性。遍历大量对象逐属性扫描会很慢，优先找能返回整表的 SKILL 函数，或在没有对应结构化批量 API 时放到 SKILL 侧一次性执行（见 `recipes.md` 的“大量对象：批量读取属性”）。
- `SkillList` 不是 `list` 子类，没有 `clear()`；原地修改无法把非空链表变为空。
- `SkillObject` 的 `hasattr()` 不可靠；属性存在性用 `__skill__.has()`；`repr(SkillObject)` 可能触发远端 `printself`。
- `Client.run()` 输出完整保存在内存中，不提供流式输出、TTY 或文件对象重定向；远程模式会先完整上传 `input` 再启动进程，`timeout` 只计算启动后的执行时间。
- 服务端只支持 Linux；客户端与服务端资产必须版本配套（包当前处于 alpha 阶段）。协议或服务端版本错误时不要自行降级或伪造协议消息。
- `Client.open()` / `Instance.open()` 不支持管道、字符设备等不可 `seek` 的远程文件；远程文件对象没有本地 `fileno()`。
