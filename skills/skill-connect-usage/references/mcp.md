# MCP 工具接口

MCP 适配层把同一套 `skill-connect` 能力暴露为 MCP 工具。本文说明工具选择、参数、返回结构与跨工具注意事项；各工具参数细则以运行中 MCP server 返回的 `tools/list` schema 为准。

Codex 中工具名带服务器前缀：`mcp__skill_connect__<tool>`，例如 `mcp__skill_connect__status`、`mcp__skill_connect__skill_exec`。其他 MCP 客户端的命名以宿主显示为准。

MCP 不是 skill-connect 的必需入口：批处理脚本、一次性自动化，或 agent 具备 Python/shell 执行能力时，直接按 `SKILL.md` 使用 Python API 即可，不必提醒加载 MCP。仅在以下场景 MCP 有高度依赖或明显收益：① AI 客户端不能执行 Python/shell，只能通过工具调用操作（MCP 是唯一路径）；② 需要多轮交互式“观察 → 决策 → 动作”的任务（例如 CIW 被未知模态弹窗阻塞，需要对话中反复诊断/截图后决定动作）。属于这些场景且当前工具列表没有 `mcp__skill_connect__*` 时，再提醒用户启用或重载 MCP 适配层；否则直接走 Python API。

## 目标选择

- `profile` 可选，缺省使用服务端启动时配置的当前 profile。需要其他 profile 时每次调用显式传入。
- 实例类工具必须且只能传 `code` 或 `label` 之一；`code` 不区分大小写，连字符和空格会被忽略，`label` 重名时改传 `code`。
- 不要假设存在隐式的“当前实例”。先调用 `list_instances` 获取最新快照（每次调用重新查询），找不到实例时报告 `INSTANCE_NOT_FOUND`，不要换一个实例重试。
- `status` 只报告连接与实例可见性：连接失败时返回 `ok=false`、`connected=false` 和 `error`，本身不抛工具错误；配置/profile 错误才是工具错误。成功时 `status` / `list_instances` 含 `client_version`、`bridge_version`，每个实例含 `agent_version` 与 `origin`（`manual` / `headless` / `headless_gui` / `unknown`）；读取状态不会终止实例。

## 工具总览

| 场景 | 工具 |
| --- | --- |
| 状态/发现 | `status`、`list_instances`、`instance_busy` |
| 函数发现 | `lookup_skill`、`describe_skill` |
| 执行/查询 | `skill_exec`、`query_request` |
| 后台长任务 | `skill_submit`、`job_status`、`job_result`、`job_close` |
| X11 侧路只读 | `x11_diagnose`、`x11_screenshot`、`x11_keys`、`x11_wait_window`、`x11_wait_modal`、`x11_wait_window_closed` |
| X11 受控动作 | `x11_close_window`、`x11_key`、`x11_key_active`、`x11_type_text`、`x11_click`、`x11_scroll`、`x11_drag`、`x11_hover`、`x11_activate_window` |

未暴露能力：`headless` 启动、`exit` 退出、服务端 shell（`run`）、文件 `open`；需要这些操作时使用 Python API。

## 返回结构

`tools/call` 的结果包含：

- `content`：首块是 `text`，内容为 `structuredContent` 的 JSON 文本，已受限截断；`x11_screenshot` 另有 PNG `image` 内容块。
- `structuredContent`：机器可读的数据；`isError=true` 表示业务失败，此时读取 `error.code` / `error.message` / `request_id` / `retryable`。
- 常见成功字段：`ok`、`status`、`value`、`instance`、`request_id`、`executed`、`retryable`、耗时字段。
- `status` 取 `ok` / `error` / `busy` / `timeout` / `uncertain` / `rejected`；`error.code` 给出具体原因（如 `BUSY`、`TIMEOUT`、`UNCERTAIN`、`INSTANCE_NOT_FOUND`、`INVALID_ARGUMENT`、`RATE_LIMITED`）。
- 输出有界：默认文本 64 KiB、结构化 JSON 64 KiB、列表/字典 200 项、嵌套深度 8、字符串 8 KiB；出现 `truncated=true` / `truncation` 或 `$type` 截断包装时按提示缩小查询范围（例如分段/切片重新执行），不要把截断预览当成完整数据。
- 活对象（`SkillList`、`SkillTable`、`SkillObject` 等）只返回有界预览，例如 `{"$type": "SkillList", "preview": "SkillList(...)", "live": true}`；没有跨工具调用可持有的句柄。需要更多内容就在 `skill_exec` 中执行精确表达式读取部分数据。
- `skill_exec` / `job_result` 的 `value` 只来自 SKILL 代码的最终返回值；`printf` / stdout 输出不会进入 MCP 响应。要把数据带回给 AI，请把表达式作为 SKILL 返回值（需要完整嵌套数据时先在 SKILL 侧转成字符串/标量或分段返回；嵌套 `SkillList` 的预览可能折叠为 `...`，不要从预览反推完整数据）。

## 执行与恢复

- `skill_exec` 在目标 CIW 执行原始 SKILL 代码，可能产生任意不可逆副作用。默认执行超时 60 秒（范围 1–600 秒，由 `timeout` 参数覆盖）。
- `status` 为 `timeout` 或 `uncertain` 时保留 `request_id`，绝不自动重放同一请求；副作用可能已经发生。
- `query_request(code=..., request_id=...)` 只查已有回执、不重放。`error.code == "RECEIPT_NOT_FOUND"` 可能表示请求仍在运行、回执已过期或未知，不等于请求失败；可结合 `instance_busy` / `x11_diagnose` 判断后再决定是否发起新请求。回执由 Agent 保存在内存中（约 10 分钟、每实例最多 100 条）。MCP 不提供阻塞等待回执的工具，可在后续调用中继续 `query_request`。
- `instance_busy` 使用独立探测连接，返回 `state`（`idle` / `busy` / `unknown`）、`queue_depth`、`running_request`、`waited_ms`；`unknown` 只表示探测未得到响应，不等于进程退出。
- 相同请求不要并发重复提交；多个工具调用由 MCP 服务端并行处理，但同一 `Instance` 上的普通执行仍按 `Instance` 锁串行。

## 后台长任务

- `skill_submit` 立即返回 `job_id`，不等待执行完成；省略 `timeout` 表示不设置服务端执行 deadline。
- `job_status` 查看 `state`（`running` / `finished` / `failed` / `closed`）与耗时/错误摘要。
- `job_result(job_id, wait_seconds=0)`：在 `wait_seconds`（0–60 秒）内等待；仍在运行返回 `pending=true`、`state="running"`；完成后返回与 `skill_exec` 相同的结果结构；失败返回 `isError=true`。
- `job_close` 仅在任务结束后释放结果与活引用；运行中会返回 `JOB_RUNNING`，任务不可取消；Job 由当前 MCP 服务进程持有，MCP 进程重启后旧 `job_id` 失效。
- 当前 MCP 进程最多保留 256 个 Job；新提交会淘汰并关闭最早的已结束 Job。256 个 Job 都仍在运行时，`skill_submit` 返回 `isError=true`、`status="busy"`、`error.code="JOB_LIMIT"`、`retryable=true`，且不会启动新任务；应等待任一 Job 结束后再提交，不要立即循环重试。
- 长任务运行期间可直接调用 `x11_diagnose` / `x11_screenshot` 等侧路工具；`status`、`list_instances`、`instance_busy`、`query_request` 使用独立探测 Client，不被执行连接上的锁阻塞。

## 函数发现与文档

- `lookup_skill(pattern, limit=50, offset=0)`：在 IL 官方函数名缓存中按 Python 正则 `re.search` 语义匹配；返回 `matches`（名称）、`total`、`offset`、`limit`、`truncated`，有下一页时给 `next_offset`。缓存可能被服务端 `function_cache_prefixes` 限制为子集，不代表全部函数。
- `describe_skill(name, namespace="IL", timeout=10)`：返回单函数 cdsFinder 文档。`status="ok"`（`has_documentation=true`）或 `status="no_document"`（`documentation=null`，表示确认没有文档）；实例忙/超时返回 `isError=true` 且 `error.code` 为 `BUSY` / `TIMEOUT`，可稍后重试查询，不要把后者当成“无文档”。
- 先查名称再查文档，不要凭记忆拼写不存在的函数名；`lookup_skill` 只返回名称，参数与返回值语义以 `describe_skill` 和实际调用为准。

## 阻塞与 X11 侧路

CIW 被模态弹窗阻塞时，普通 `skill_exec` 会等待或超时，但 X11 侧路不进入 CIW 队列，也不取 `Instance` 锁：

1. 先调用 `x11_diagnose`（只读）：查看 `agent_alive`、`ciw_alive`、`queue_depth`、`running_request`、`x11_state`、`hint`、顶层窗口的 `title` / `wm_class` / `states` / `protocols` / `fingerprint`。`hint` 可能是 `suspected_modal_dialog` / `operation_in_progress` / `null`。等待新弹窗出现可用 `x11_wait_modal` 或 `x11_wait_window(title=..., wm_class=...)`；等待目标消失用 `x11_wait_window_closed`。三者只轮询 `diagnose`，超时分别返回 `status="timeout"` 和 `window=null` / `closed=false`。`x11_keys` 可查询当前基础键名。
2. 属性不足以判断提示内容或按钮含义时，才用 `x11_screenshot(scope="window", window_id=...)` 获取图像。结果包含 `image`（PNG）内容块和 `capture_rect`、`window_id`、`window_fingerprint` 等结构化元数据；不提供 OCR 或按钮标签。
3. 根据窗口属性和截图内容每次选择一个显式动作。除 `x11_activate_window` 外，带窗口目标的动作需要 `expect_fingerprint`（取自 `WindowInfo.fingerprint` 或截图 `window_fingerprint`）：
   - `x11_close_window(window_id, expect_fingerprint=...)`：发送 `WM_DELETE_WINDOW` 关闭请求（不是强杀，要求窗口声明该协议，不等价于 OK/Yes）。
   - `x11_key(window_id, key, expect_fingerprint=..., modifiers=[...])`：注入一个 keysym（如 `Escape`、`Tab`、`Return`）；`modifiers` 接受 keysym 名及 `ctrl`/`shift`/`alt`/`meta`/`super` 别名。
   - `x11_key_active(key, modifiers=[...])`：注入当前聚焦且属于本 CIW 的窗口，不需要 `window_id`；失焦时返回 `X11NotActive`，不抢焦点。
   - `x11_type_text(text, interval=...)`：向当前聚焦的 CIW 窗口输入可打印 ASCII 与 `\n`/`\t`/`\b`；不支持 Unicode/IME，失败不重试。
   - `x11_click(window_id, x, y, button=..., clicks=..., interval=..., modifiers=[...], expect_fingerprint=...)`：按屏幕根坐标点击活动/聚焦窗口；多击与修饰键在单请求内完成；若坐标来自截图，换算为 `x = capture_rect[0] + px`、`y = capture_rect[1] + py`。
   - `x11_scroll` / `x11_drag` / `x11_hover`：分别发送滚轮、按下-分步移动-释放、移动并停留；坐标均为屏幕根坐标，带 `expect_fingerprint`。
   - `x11_activate_window(window_id)`：仅发送 EWMH `_NET_ACTIVE_WINDOW`，不需要指纹；WM 不支持时返回明确错误，不强行设置输入焦点。
4. 动作返回 `delivered=true` 只表示事件已投递；同时带有短且有上限的 X11 属性观察：`observed_change`（`true`/`false`/`null`）、`verification`（`observed` / `unchanged` / `target_gone` / `unverified`）和 `observation`（前后目标是否存在/可见、指纹、标题、活动与聚焦状态、活动/聚焦窗口 ID、窗口集合差异、观察窗长度与检查次数）。这只是 X11 属性对比，不是语义成功：`unchanged` 不代表按键或点击无效，`observed` 也不证明因果；观察失败或超时为 `unverified` 且仍保持 `delivered=true`，不会抛观察错误或自动重试。需要更确定的事实或画面时，再调用 `x11_diagnose` / `x11_screenshot`，不要盲目重复动作。动作失败不会自动重试；指纹过期、非活动/聚焦、越界、目标消失等都会返回对应 `X11*` 错误。

服务端还需要安装 `skill-connect[x11]` 且显式设置 `x11_actions = true`（默认 `false`，新安装模板显式关闭）；否则 `x11_state` 可能是 `unavailable` 或动作返回 `X11_UNAVAILABLE` / `X11_DISABLED`。

## 限流与错误

- 默认限流：`skill_exec` 120 次/分钟、`skill_submit` 60、`x11_screenshot` 60、`x11_click` / `x11_key` / `x11_key_active` 240、`x11_type_text` 60、`x11_scroll` / `x11_drag` / `x11_hover` / `x11_activate_window` / `x11_close_window` 120、`x11_wait_window` / `x11_wait_modal` / `x11_wait_window_closed` 60；超限返回 `status="rate_limited"`、`error.code="RATE_LIMITED"` 和 `error.details.retry_after_ms`。收到限流后等待冷却再调用，不要立刻重试。
- 参数缺失、未知参数、类型/范围/枚举不符、非法正则等返回 `isError=true` 与 `INVALID_ARGUMENT`；不要通过构造越界参数绕过 schema。
- 实例不存在（`INSTANCE_NOT_FOUND`）、标签歧义（`AMBIGUOUS_INSTANCE`）、实例失联（`INSTANCE_GONE`）不会自动切换或重试；先重新查询 `list_instances` 并明确选择目标。
- 任意工具的 `error` 若带 `request_id`，保留它用于后续核对；不要把超时或 `uncertain` 当作失败而自动重新执行。
