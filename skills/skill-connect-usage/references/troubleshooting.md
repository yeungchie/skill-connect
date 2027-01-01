# 排障与已知限制

本 skill 不包含安装或服务端配置步骤；服务端不可用、版本不匹配或配置问题向用户报告处理。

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
| `result.value` 是 `SkillList()` | SKILL 的 `nil` 与空 list 同值，不是 `None` | 判空用 `not value` / `len(value) == 0` / `value.to_list() == []`；需要文本断言时在 SKILL 侧用 `lsprintf("%L" nil)`；`x in items` 是元素 membership，不是子串匹配 |
| `InstanceGone` / `INSTANCE_GONE` | CIW 或 Agent 在请求完成前消失 | 不要自动重试；向用户报告实例失联 |
| `BusyError` / `status == "busy"` | 队列忙（`queue=False` 快速失败或队列达到上限） | 该结果表示未执行；确认无副作用冲突后可显式重试或改用 `queue=True` |
| `SkillTimeout` / `status == "timeout"` | 设置了有限超时且 deadline 前未执行（`executed=False`） | 明确未执行；用户确认仍要执行时可显式重发，不要当成未知结果卡住 |
| `UncertainError` / `status == "uncertain"` | 设置了有限超时，已投递但结果未知（通常 `executed=True`） | 用 `inst.wait_receipt(request_id, timeout=..., interval=...)` 有界等待或 `inst.query(request_id)` 单次查询；绝不自动重放；超过保留期仍未知就报告 `request_id` |
| `SkillTimeout`（来自 `wait_receipt`） | 观察窗内未拿到终态回执，不代表原请求未执行或失败 | 可继续在有意义的时限内等待或查询；不要重新执行有副作用的原请求 |
| `query()` 返回 `status == "rejected"` 且 `error.code == "RECEIPT_NOT_FOUND"` | 回执不存在或已过期（约 10 分钟、100 条上限） | 结果无法再确认；向用户报告，不要重发有副作用的请求 |
| `UnboundVariable` | SKILL 变量未绑定 | 先用 `_is_bound` / `_get` 检查；必要时初始化变量 |
| `NamespaceNotFound` | 命名空间不存在 | 核对大小写与命名空间名；检查服务端是否加载了对应库 |
| `FunctionNotFound` / `AttributeNotFound` / `MethodNotFound` | 名称/大小写错误或对象没有该成员 | 用 `ns.search_functions()` / `dir(ns.func)` 核对本地 IL 缓存，缓存外可调用 `ns.func.listFunctions(prefix)`；用 `fn.help()` / `fn.__doc__` / `fn.describe()` / `fn.arglist()` 确认签名；用 `obj.__skill__.has()` 检查 `->` 属性 |
| `RefInvalid` / `RefExpired` | 活引用所属会话已失效或引用已过期 | 重新从实例读取并获取新引用；旧引用不能跨会话使用 |
| `ListIndexError` / `ListValueError` / `ListTargetInvalid` | 索引越界、原地操作把非空链表变成空表，或宿主槽位失效 | 检查索引；清空改用 `slot = []`；重新获取活引用 |
| `TableKeyNotConvertible` | `_to_dict()` 遇到不可哈希或冲突的 key | 改用 `_items()` / `_to_entries()` 逐项处理 |
| `DPLFormatError` | 变量不是合法 DPL 结构 | 确认目标变量确实是 DPL；必要时检查变量内容 |
| `ArgTooLarge` / `FrameTooLarge` | 参数或帧超过协议限制 | 拆分操作或数据；不要手工绕协议 |
| `ProtocolError` / `unsupported OP` | 客户端与服务端资产版本不匹配或协议不支持 | 让用户更新服务端资产并重新 `Start()`；不要继续混用旧服务端 |
| `RuntimeWarning`：`version skew` | 协议兼容但客户端、Bridge、Agent 包版本不一致 | 按告警列出的组件、目标与实例定位旧版本；统一安装同一发布版本并重启 Virtuoso/实例，不要忽略后继续混用 |
| `TransportError` / `ConnectionClosed` / `HandshakeError` | SSH、本地 socket 或连接握手失败 | 报告具体传输错误；由用户检查网络/服务；不要静默切换连接或重放副作用操作 |
| `X11Unavailable` / `X11Disabled` | 服务端无可用 X display/缺依赖，或截屏/动作被配置禁用 | 报告用户检查服务端 `x11` 可选依赖、`DISPLAY`/`XAUTHORITY` 与 `config.toml` 的 `x11_*` 开关 |
| `X11Busy` / `X11Timeout` | X11 侧路队列满或操作超时 | 稍后重试诊断；不要因此判断 CIW 已死 |
| `X11FingerprintMismatch` / `X11NotActive` / `X11InvalidPoint` / `X11TargetGone` / `X11OwnershipMismatch` / `X11ActionFailed` | 动作前校验失败（窗口变化、失焦、坐标越界、目标不属于当前 CIW、未声明 `WM_DELETE_WINDOW`、WM 不支持 EWMH 激活）或事件注入失败 | 重新 `diagnose()` 后再决定下一步；不要盲目重试同一动作 |
| SKILL 执行出错或出现模态弹窗 | 函数报错、参数不符、权限不足或其它状态提示 | 读取异常信息或弹窗内容（`WindowInfo.title`、必要时 `screenshot()`）确认原因，再调整调用或按需使用 X11 侧路 |

`timeout` / `uncertain` 只在为 `Instance`（或 `exec`）配置了有限超时时出现；默认不设超时，CIW 阻塞会一直等待。X11 侧路独立于 CIW 队列；`inst.close()` / `client.close()` 会结束等待。

## 日志与诊断入口

服务端日志默认位于 `~/.skill-connect/logs`：

```text
<log_dir>/<host>/<YYYY-MM-DD>/<HH-MM-SS>/agents/<CODE>-ciw<pid>-agent<pid>/agent-1.jsonl
<log_dir>/<host>/<YYYY-MM-DD>/<HH-MM-SS>/bridges/bridge-<pid>/bridge-1.jsonl
```

- 每个文件一行一个 JSON 事件；单文件超过上限后继续写 `agent-2.jsonl`、`agent-3.jsonl`…，不轮转也不自动清理旧文件。
- Agent 日志包含实例 `code`、CIW PID、执行耗时、状态、错误、以及截断后的 SKILL 代码/表达式（由服务端日志配置控制）；Bridge 日志记录连接与请求转发。
- 三方版本不一致时，客户端发 `RuntimeWarning`；Bridge/Agent 日志写入 `event_version_skew`，字段包含 `client_version` / `bridge_version` / `agent_version` 及对应实例、日志定位信息。
- 客户端侧可用 `skill-connect sessions`、`skill-connect busy`、`skill-connect exec --verbose`、`skill-connect exec --json` 辅助定位；`status` 只读取本地配置，不代表服务端状态。
- 这些 CLI 用于人工排障/诊断；常规操作通过 Python API 完成。
- 日志可能包含项目名、变量名或部分代码文本；不要把日志中的敏感信息直接粘贴或写入无关位置。

## 已知限制

- X11 只提供侧路只读 `diagnose()` / `screenshot()` / `keys()` / `wait_*()` 与显式动作 `close_window()` / `key()` / `key_active()` / `type_text()` / `click()` / `scroll()` / `drag()` / `hover()` / `activate_window()`（服务端默认 `x11_actions=false` 禁用，需要时显式开启）；没有自动恢复、图像识别、语义按钮或自动重试。`WindowInfo` 仅含顶层窗口，`title` 等属性可能不包含提示正文或按钮文字；`screenshot()` 返回像素图像。`close_window()` 是 `WM_DELETE_WINDOW` 关闭请求，不等价于 OK/Yes 等语义按钮；动作异步生效，可用 `diagnose()` / `wait_*()` / `screenshot()` 观察状态。
- 没有变量成员枚举，也没有所有命名空间的函数枚举；`ns.search_functions(pattern)` 与 `dir(ns.func)` 只覆盖本地 IL 官方函数补全缓存且不发远端请求。缓存外需要完整搜索时用 `ns.func.listFunctions("prefix")` 并配合 `SkillListIter(..., page_size=N)` 或 `to_list()`；查签名用 `fn.help()` / `fn.__doc__`（返回 `None` 也可能表示函数不存在）、`fn.describe()`、`fn.arglist()`。
- 同一 `Instance` 的公开请求串行；`wait_receipt()` 可等待已有回执，但没有取消已投递请求的能力，也没有流式输出 API。`client.submit()` 的 `Job` 只管理当前进程内的后台调用，不能取消任务。
- `x11.keys()` 列出当前 keymap 的基础层键名；`x11.key(..., modifiers=[...])` / `x11.click(..., modifiers=[...])` 支持 keysym 名与 `ctrl`/`shift`/`alt`/`meta`/`super` 别名；`type_text()` 只支持可打印 ASCII 与 `\n`/`\t`/`\b`，不支持 Unicode/IME。
- 远程 `Client` 同时最多一个活跃实例；本地 `Client` 可多实例。需要多个远程实例时使用多个 Client。
- `SkillTable` 的 `key in tb` 查找是 O(n)；活列表按索引访问是 O(n) 级别；`to_list()` / `list()` / `sort()` 会物化完整外层列表，`to_list(deep=True)` 还会物化嵌套列表。`SkillListIter`、`to_list()` 与 SKILL 侧批量处理适用于不同数据规模。
- 对象属性每次读写都是一次远端请求（`__db__` 同理）；`SkillListIter(..., page_size=N)` 只批量读取对象引用，不批量读取每个对象的属性。遍历大量对象逐属性扫描会产生往返开销；可寻找一次返回整表数据的 SKILL 函数，或在 SKILL 侧一次性执行。
- `SkillList` 不是 `list` 子类，没有 `clear()`；原地修改无法把非空链表变为空。
- `SkillObject` 的 `hasattr()` 不可靠；属性存在性用 `__skill__.has()`；`repr(SkillObject)` 可能触发远端 `printself`。
- `Client.run()` 输出完整保存在内存中，不提供流式输出、TTY 或文件对象重定向；远程模式会先完整上传 `input` 再启动进程，`timeout` 只计算启动后的执行时间。
- 服务端只支持 Linux；客户端与服务端资产必须版本配套（包当前处于 alpha 阶段）。协议或服务端版本错误时不要自行降级或伪造协议消息。
- `Client.open()` / `Instance.open()` 不支持管道、字符设备等不可 `seek` 的远程文件；远程文件对象没有本地 `fileno()`。
