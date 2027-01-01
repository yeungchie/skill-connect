# 协议

## 帧

Client ↔ Bridge、Bridge ↔ Agent 都使用同一种帧：

```text
4 字节大端 body 长度 | 1 字节 kind | payload
```

- `body 长度` 包含 kind 字节和 payload；单帧上限默认 4 MiB；内联预算默认 256 KiB。
- `kind = 0x01`：JSON 控制帧，payload 是 UTF-8 JSON 对象。
- `kind = 0x02`：二进制数据帧，payload 为：
  ```text
  4 字节大端 meta 长度 | UTF-8 JSON 元数据 | 原始二进制字节
  ```
  元数据包含 `type`、`request_id`、`seq` 或句柄信息；原始字节不做 Base64 转换。
- 未知 kind、空 body、元数据长度越界、非法 JSON 或超过单帧上限都直接报协议错误。
- Agent 链路只传输 JSON 控制帧；二进制数据帧仅用于 Client ↔ Bridge。
- Bridge 在 stdout 上先写一行 `SKILL-CONNECT/1\n`，客户端跳过 SSH banner 后按 magic 对齐。
- Agent 的 unix socket 不写 magic，连接后直接发帧。

## 消息

| type | 方向 | 用途 |
| --- | --- | --- |
| `HELLO` / `HELLO_ACK` | 双向 | 协议版本与会话协商 |
| `LIST` / `LIST_RESULT` | Client ↔ Bridge | 列出当前用户的存活实例 |
| `DETACH` | Client → Bridge | 丢弃指定实例的 AgentLink，不关闭 SSH |
| `RUN` / `RUN_INPUT` | Client → Bridge | 执行服务端命令与分块上传 stdin |
| `RUN_READY` | Bridge → Client | 确认可以开始上传 stdin |
| `RUN_RESULT` / `RUN_BEGIN` / `RUN_CHUNK` / `RUN_END` | Bridge → Client | 服务端命令结果 |
| `FILE_OPEN` / `FILE_READ` / `FILE_WRITE` / `FILE_SEEK` / `FILE_TRUNCATE` / `FILE_CLOSE` | Client → Bridge | 服务端文件操作 |
| `FILE_DATA` | Bridge → Client | 文件读取的二进制数据帧 |
| `FILE_OK` | Bridge → Client | 文件控制操作成功 |
| `EXEC` | Client → Agent | 提交 SKILL 代码 |
| `OP` | Client → Agent | 结构化对象操作（函数、变量、属性、方法、`~>`） |
| `ARG_BEGIN` / `ARG_CHUNK` / `ARG_END` | Client → Agent | 大参数上传 |
| `ARG_ACK` | Agent → Client | 大参数分块确认 |
| `RES_DATA` | Agent → Client | 内联结果 |
| `RES_BEGIN` / `RES_CHUNK` / `RES_END` | Agent → Client | 分块结果 |
| `XFER_GET` | Client → Agent | 取回嵌套 `$xfer` 大数据 |
| `RELEASE` | Client → Agent | 释放对象引用 |
| `ERROR` | 双向 | 协议/执行错误 |
| `BUSY` | 双向 | 忙状态查询与排队通知 |
| `QUERY` | Client → Agent | 按 `request_id` 查回执 |
| `X11_DIAGNOSE` / `X11_SCREENSHOT` / `X11_KEYMAP` | Client ↔ Agent/Bridge | X11 侧路只读诊断、截图与 keymap |
| `X11_CLOSE_WINDOW` / `X11_KEY` / `X11_CLICK` / `X11_TYPE_TEXT` / `X11_SCROLL` / `X11_DRAG` / `X11_HOVER` / `X11_ACTIVATE_WINDOW` | Client ↔ Agent/Bridge | X11 侧路受控动作 |
| `BYE` | 双向 | 优雅关闭 |

## X11 侧路

`X11_*` 请求由 Agent 的独立 sideband worker 处理，不进入 CIW 请求队列、不获取
`Instance` 锁；Bridge 只做转发与请求归属校验。请求通用字段为 `type`、`request_id`、
`instance`、`timeout`。`X11_DIAGNOSE` 与 `X11_KEYMAP` 返回 `RES_DATA`；截图返回
`RES_BINARY_BEGIN` / `RES_BINARY_CHUNK` / `RES_BINARY_END`。只读接口失败或超时仍不影响
后续诊断。

动作返回 `RES_DATA`（`value=null`）；服务端在动作开始时重新解析顶层窗口、当前 CIW
归属、活动/聚焦窗口与目标矩形，成功才投递，失败返回 `X11_*` 错误且不重试。除
`X11_ACTIVATE_WINDOW` 外，带目标的动作要求 `window_id` 与 `expect_fingerprint`；涉及
活动/聚焦窗口的动作还校验对应状态。`X11_KEY` 在省略 `window_id` 与
`expect_fingerprint` 时、以及 `X11_TYPE_TEXT`，由服务端解析当前拥有输入焦点且属于本
CIW 的窗口（`key_active` / `type_text`），不自动抢焦点。

动作字段：

| type | 字段 |
| --- | --- |
| `X11_CLOSE_WINDOW` | `window_id`、`expect_fingerprint` |
| `X11_KEY` | `key`、`modifiers`，以及可选的 `window_id` / `expect_fingerprint` |
| `X11_CLICK` | `window_id`、`x`、`y`、`button`、`clicks`、`interval`、`modifiers`、`expect_fingerprint` |
| `X11_TYPE_TEXT` | `text`、`interval` |
| `X11_SCROLL` | `window_id`、`x`、`y`、`direction`、`amount`、`expect_fingerprint` |
| `X11_DRAG` | `window_id`、`start`、`end`、`button`、`steps`、`duration`、`expect_fingerprint` |
| `X11_HOVER` | `window_id`、`x`、`y`、`duration`、`expect_fingerprint` |
| `X11_ACTIVATE_WINDOW` | `window_id`（不要求指纹） |

`x`/`y` 为 X screen 根坐标；`start`/`end` 为 `[x, y]` 根坐标；`button` 为
`left`/`middle`/`right`；`direction` 为 `up`/`down`/`left`/`right`，映射滚轮按钮
4/5/6/7；`modifiers` 为 keysym 名序列，支持别名 `ctrl`/`control`/`shift`/`alt`/`meta`/
`super`。`X11_CLICK` 的多次点击、`X11_KEY` 的修饰键组合、`X11_DRAG` 的按下-移动-释放
都在单个请求内完成，服务端异常路径负责释放已按下的键与按钮。`X11_TYPE_TEXT` 只接受
可打印 ASCII 与 `\n`/`\t`/`\b`。`X11_ACTIVATE_WINDOW` 仅发送 EWMH
`_NET_ACTIVE_WINDOW` ClientMessage，窗口管理器未声明该能力时返回明确错误。

## 握手与版本

`HELLO` 携带 `protocol` 与 `client_version`；Bridge 转发到 Agent 时附带
`client_version` 与 `bridge_version`。`HELLO_ACK` 暴露对应组件版本：

| 方向 | 字段 | 含义 |
| --- | --- | --- |
| Bridge → Client | `bridge_version` | Bridge 包版本（同时保留旧字段 `server_version`） |
| Agent → Client/Bridge | `agent_version` | Agent 包版本（同时保留旧字段 `version`） |

协议版本不一致时握手失败并返回 `PROTOCOL_ERROR`。协议兼容但包版本不一致时连接继续：
客户端首次发现偏斜时发出 `RuntimeWarning`，消息列出已识别的 `client` / `bridge` /
`agent` 版本（以及目标和实例）；Bridge 与 Agent 在各自日志中写入 `event_version_skew`。

`EXEC` 的 payload：

```json
{
  "type": "EXEC",
  "request_id": "r_...",
  "instance": "7K4M-2XQ9",
  "code": "progn(\n1 + 2\n)",
  "expr": "1 + 2",
  "timeout": 5.0,
  "queue": true
}
```

`code` 是实际交给 CIW `evalstring` 的正文，`expr` 是客户端原始表达式（日志里的
`skill_expr` 用它）；旧客户端没有 `expr` 时，Agent 退回记录 `code`。

`RES_DATA`：

```json
{"type":"RES_DATA","request_id":"r_...","status":"ok","value":3,
 "queue_ms":1,"exec_ms":3,"transfer_ms":0,"duration_ms":4,"executed":true}
```

结果帧的耗时字段都由 Agent 用单调时钟测量，`duration_ms = queue_ms + exec_ms + transfer_ms`：

| 字段 | 起点 | 终点 |
| --- | --- | --- |
| `queue_ms` | 请求到达 Agent | 开始执行 |
| `exec_ms` | 开始执行 | CIW 返回结果根（`RES_DATA` 或首个 `XFER_BEGIN`） |
| `transfer_ms` | 结果根就绪 | 最后一个结果帧交给客户端 |

内联结果只有一帧，`transfer_ms` 度量 Agent 组帧成本，通常为 0；分块结果度量
`XFER_BEGIN` 到 `XFER_END` 的整段传输。

`ERROR`：

```json
{"type":"ERROR","request_id":"r_...","status":"error",
 "error":{"code":"SKILL_EVAL_ERROR","message":"...","repr":"..."},
 "executed":true}
```

如果实例在请求回包前消失（Virtuoso/Agent 退出、被杀或连接断开），Bridge 会为每个
仍未完成的 `request_id` / `arg_id` 补一条 `INSTANCE_GONE`：

```json
{"type":"ERROR","request_id":"r_...","status":"error",
 "error":{"code":"INSTANCE_GONE","message":"instance ... is gone before replying",
          "details":{"instance":"ABCD-2345","reason":"CIW pid 1234 exited"},
          "retryable":false},
 "executed":true}
```

已经转发到 Agent 的 `EXEC` / `OP` 请求 `executed=true`，表示可能已经执行；
`BUSY` / `QUERY` / `XFER_GET` 与大参数上传中断的 `arg_id` 为 `executed=false`。
客户端不会自动重试。

## 结构化值

下图展示值在 CIW、Agent/Bridge、客户端之间的转换分工：SKILL 侧负责编码、引用登记和分块，
客户端负责解码、拼接和包装成 Python 对象；Agent/Bridge 只做校验、排队与转发。

![SKILL 与 Python 数据转换](img/wire-format.svg)

结果与参数共用一套类型信封：

```json
{"$t":"sym","v":"foo"}
{"$t":"t"}
{"$t":"false"}
{"$t":"unbound"}
{"$t":"table","v":[["a",1],["b",2]]}
[]
null
{"$ref":"r_...","kind":"db","type":"dbObject","repr":"db:0x...","repr_live":false}
{"$ref":"r_...","kind":"list","type":"list","repr":"","repr_live":true}
{"$xfer":"t_...","kind":"list","total":100000}
{"$arg":"a_...","kind":"list"}
```

- 数字、字符串直接用原生 JSON 值；
- symbol 必须显式包裹；字符串 `"foo"` 与 symbol `Symbol("foo")` 不混用；
- 服务端返回的 SKILL list（含 `nil` 与空 list）一律登记为 `kind="list"` 的 `$ref`，
  由客户端包装成活引用 `SkillList`；`nil` 对应 `SkillList()`；
- 布尔假值用 `{"$t":"false"}` 单独编码，不能与空列表混用；该标签只用于内部谓词结果；
- 客户端上传参数时，`False` 与 `None` 仍分别编码为 `[]` 与 `null`，落到 SKILL 侧都是 `nil`；
- `ycCodec::Null` 编码为 `null`；`ycCodec::True` / `ycCodec::False` 分别编码为
  `{"$t":"t"}` / `{"$t":"false"}`；`ycCodec::Missing` 暂按 `$ref` 处理；
- SKILL 的 `unbound` 符号不能作为变量值存在（赋值即解绑），因此用 `{"$t":"unbound"}`
  单独传输，客户端解码为 `Symbol("unbound")`；
- list 用 JSON 数组；Python 本地 table 字面量用 entries 数组，不用 JSON object，避免 key 类型丢失；
- SKILL 返回的 table 登记到 `_TableRefs`，返回 `kind="table"` 的 `$ref`，由客户端按需读取；
- 不可序列化对象登记到分类引用表（`_DbRefs` / `_PortRefs` / `_WinRefs` / `_TableRefs` /
  `_ListRefs` / `_IterRefs` / `_OtherRefs`），返回 `$ref`；`_ListRefs` 用单元素 holder
  持有列表，结构修改时替换 holder 内容；`_IterRefs` 保存列表迭代器的剩余 cons 指针；
- `$ref` 的 `repr_live` 可选；缺省视为 `true`。`false` 表示 `repr` 是创建时的稳定快照，客户端不应再逐次实时调用 `printself`；
- 单个超大元素返回 `$xfer`，由客户端递归取回；
- 大参数先上传到 `_ArgTemps`，参数位置只放 `$arg`。

## 分块结果

小结果用一次 `RES_DATA` 完成。超过内联预算（默认 256 KiB，可按会话配置）的顶层
list/string 改为：

```text
RES_BEGIN {"request_id":"r_...","kind":"list","total":100000}
RES_CHUNK {"request_id":"r_...","seq":0,"items":[...]}
RES_CHUNK {"request_id":"r_...","seq":1,"items":[...]}
RES_END   {"request_id":"r_...","status":"ok","chunks":2,
           "queue_ms":1,"exec_ms":40,"transfer_ms":82,"duration_ms":123}
```

| kind | `RES_CHUNK.data` | 客户端拼接 |
| --- | --- | --- |
| `list` | `{"seq":n,"items":[...]}` | 依次 `extend` |
| `string` | `{"seq":n,"text":"..."}` | 依次拼接 |

- `RES_CHUNK` 带 `request_id` 与 `seq`；`RES_END` 只带最终状态、块数与耗时；
- table 不再整体传输，统一返回 kind=table 的 `$ref`；客户端仍保留旧式 table 分块的解析能力；
- 客户端总是拼成完整原生对象后返回；分块只发生在传输层；
- string 分块按 UTF-8 字节边界切分；
- Agent 采用**拉取**模型：每收到一个 `XFER_DATA` 才发下一个 `XFER_NEXT`；
- Agent 的会话写队列有界；客户端不读时队列填满，Agent 不再发 `XFER_NEXT`，CIW 保持空闲，不会卡在写结果上。

## 嵌套大数据

单个元素超过分块预算时，父块中放占位符：

```json
{"$xfer":"t_...","kind":"list","total":50000}
```

客户端收到完整父结果后，对每个 `$xfer` 发：

```json
{"type":"XFER_GET","request_id":"r_...","instance":"7K4M-2XQ9",
 "xfer_id":"t_...","kind":"list","total":50000}
```

Agent 回复同一套 `RES_BEGIN` / `RES_CHUNK` / `RES_END`，客户端递归替换为原生值。传输游标按会话隔离并带 TTL。

## 大参数上传

顶层 list/string/table 参数超过内联预算时：

```text
ARG_BEGIN {"arg_id":"a_...","kind":"list","total":100000}
ARG_CHUNK {"arg_id":"a_...","seq":0,"data":{"items":[...]}}
ARG_ACK   {"arg_id":"a_...","seq":0}
ARG_END   {"arg_id":"a_..."}
ARG_ACK   {"arg_id":"a_...","seq":-1}
```

- 客户端一次只发一个 `ARG_CHUNK`，收到 `ARG_ACK` 再发下一块；
- CIW 只做追加，不阻塞用户操作；
- `_ArgTemps` 按会话隔离，OP 完成后释放；
- `$arg` 在单次 OP 内可重复引用，但 OP 结束后即失效；
- 嵌套的超大 list/string/table 元素会先单独上传，父参数只放 `$arg` 占位符；
- 超过上传上限返回 `ARG_TOO_LARGE`，不截断。

## 服务端命令执行

`Client.run()` 由 Bridge 直接执行，不经过 AgentLink，也不占用实例队列：

```json
{
  "type": "RUN",
  "request_id": "r_...",
  "args": ["uname", "-a"],
  "shell": false,
  "timeout": 5.0,
  "cwd": null,
  "env": null,
  "input_size": null
}
```

- `args` 可以是字符串、二进制参数或序列；二进制参数用 `{"$bytes":"<base64>"}` 表示。
  `shell=True` 时字符串按 shell 命令执行，`shell=False` 时序列按 argv 执行。
- `input_size` 为 null 表示没有 stdin；大于 0 时 Bridge 先回 `RUN_READY`，客户端收到后
  按 `seq` 顺序发送二进制 `RUN_INPUT` 帧，元数据为 `{"type":"RUN_INPUT","request_id":"...","seq":0}`，
  原始字节直接作为二进制 payload，总长度必须等于
  `input_size`；`input_size=0` 直接按空 stdin 启动。请求被拒绝或清理后到达的残留
  `RUN_INPUT` 会被忽略。
- stdin 必须完整上传后 Bridge 才启动进程；`timeout` 从子进程启动后开始计时，不包含
  输入上传耗时。
- 小结果用单个二进制 `RUN_RESULT` 返回，元数据包含 `returncode`、`timed_out`、
  `encoding`、`stdout_size`、`stderr_size`，原始 payload 为 stdout 与 stderr 顺序拼接的字节。
- 大结果（stdout 与 stderr 总字节数超过内联预算或单帧安全上限）改用：

```text
RUN_BEGIN {"returncode":0,"timed_out":false,"encoding":"UTF-8",
           "stdout_size":100000,"stderr_size":0}
RUN_CHUNK {"type":"RUN_CHUNK","request_id":"r_...","stream":"stdout","seq":0} + raw bytes
...
RUN_END   {"chunks":2}
```

- stdout 与 stderr 各自按 `seq` 从 0 递增；客户端在全部块收齐并校验字节数后才解码/返回。
  分块大小沿用协商的 `chunk`，客户端 `text=False` 时返回无损 `bytes`。
- 输出在子进程退出时按当时文件大小固定快照；后台孙进程随后继续写入不会改变本次
  结果，Bridge 也不会等待这些孙进程结束。
- `timed_out=true` 表示服务端已终止进程组；客户端按 `subprocess.TimeoutExpired` 抛出，
  部分输出仍随 `RUN_BEGIN` / `RUN_CHUNK` 传回。
- 启动失败（如可执行文件或 cwd 不存在）返回 `ERROR` 且 `code="RUN_START_FAILED"`，
  `details` 带 `errno` / `filename` / `strerror` 等信息；客户端还原为对应 `OSError`
  子类。非 `OSError` 启动异常带 `kind` / `message`，Unicode 编解码异常额外带
  `encoding` / `object` / `object_kind` / `start` / `end` / `reason` 供客户端还原。
  执行阶段内部错误返回 `RUN_FAILED`。
- 客户端可在收到最终结果前发送 JSON `RUN_CANCEL`
  `{"type":"RUN_CANCEL","request_id":"r_..."}` 取消请求。Bridge 对等待输入或上传中的
  请求删除临时输入文件；对已启动的进程终止其进程组并停止后续结果发送。未知或已完成
  的请求直接忽略，`RUN_CANCEL` 没有应答帧。
- 命令输入输出的大块原始字节通过二进制数据帧传输；`args` 等小元数据中的二进制仍用
  `$bytes` Base64 包装。文本解码在客户端按 `text` / `encoding` / `errors` 进行，未指定
  编码时使用服务端 `HELLO_ACK.encoding`。

## 文件访问

`Client.open()` 与 `Instance.open()` 由 Bridge 的 `FileService` 直接处理，不经过
AgentLink，也不占用 Virtuoso 队列。控制请求是 JSON 帧，文件数据是二进制数据帧：

```text
FILE_OPEN      {"type":"FILE_OPEN","request_id":"r_...","path":...,"base":null,"mode":"rb"}
FILE_OK        {"type":"FILE_OK","request_id":"r_...","handle":"f_...","path":...,"position":0}
FILE_READ      {"type":"FILE_READ","request_id":"r_...","handle":"f_...","size":65536}
FILE_DATA      {"type":"FILE_DATA","request_id":"r_...","position":65536} + raw bytes
FILE_WRITE     {"type":"FILE_WRITE","request_id":"r_...","handle":"f_..."} + raw bytes
FILE_OK        {"type":"FILE_OK","request_id":"r_...","written":65536,"position":131072}
FILE_SEEK      {"type":"FILE_SEEK","request_id":"r_...","handle":"f_...","offset":0,"whence":0}
FILE_TRUNCATE  {"type":"FILE_TRUNCATE","request_id":"r_...","handle":"f_...","size":null}
FILE_CLOSE     {"type":"FILE_CLOSE","request_id":"r_...","handle":"f_..."}
```

- `path` 为 `str` 或 `bytes`；`base` 为 null 时按服务端账号 HOME 解析相对路径，
  `Instance.open` 传入实时 `getWorkingDir()` 结果作为 base，绝对路径忽略 base。
- 文件句柄 `f_...` 由 Bridge 持有，绑定当前 Bridge/SSH 会话；连接关闭或 Bridge 退出时
  自动关闭全部 fd。`FILE_DATA` 是二进制帧；`FILE_WRITE` 直接在二进制 payload 中携带
  上传字节，不经 Base64。
- 文本编码、换行和缓冲在客户端标准库 `io` 包装层完成；未指定编码时使用
  `HELLO_ACK.encoding`；Bridge 只按原始字节读写文件。
- 文件系统错误返回 `ERROR` 且 `code="OS_ERROR"`，`details` 带 `errno` / `filename` /
  `strerror`，客户端还原为对应的 `OSError` 子类；非法请求参数返回 `PROTOCOL_ERROR`。

## 引用

`$ref` 由 CIW 的分类表持有，按会话隔离。引用不设 TTL 与数量上限，生命周期由客户端
对象引用计数决定。客户端把待释放 ID 攒成一批发送：

```json
{"type":"RELEASE_BATCH","instance":"7K4M-2XQ9","ref_ids":["r_...","r_..."]}
```

单条 `RELEASE` 仍被 Agent 接受（显式 `SkillList.release()`、`with table:` / `with obj:` 或
`_release_now()` 会立即发送该条），但普通回收走批量消息。
正常关闭连接时 Agent 发 `RELEASE_SESSION <session_id>`，CIW 一次释放该会话的全部引用、
传输游标与大参数；半开连接由 SSH/TCP keepalive 检测后触发同一回收路径。

## OP

`OP` 与 `EXEC` 共用队列、deadline、结果分块与回执：

```json
{
  "type": "OP",
  "request_id": "r_...",
  "instance": "7K4M-2XQ9",
  "op": "call_func",
  "name": "Path",
  "namespace": "ycPathLib",
  "args": ["a/b.txt"],
  "kwargs": {"$t":"table","v":[]},
  "loc": {"kind":"variable","namespace":"","name":"items"},
  "value": null,
  "timeout": null,
  "queue": true
}
```

`timeout` 可省略或为 `null`，表示不设 deadline；正数表示从 Agent 接收请求时起算的秒级端到端
deadline（包含排队时间）。`EXIT` 请求仍必须携带有限正数。未设置 deadline 的 `EXEC`/`OP`
不会超时返回 `timeout` 或 `uncertain`，而是等待结果；实例/通道消失时仍返回错误。

v1 的 op：`attr_get` / `attr_set` / `db_get` / `db_set` / `call` / `call_func` / `call_form` / `function_help` / `function_describe` / `function_arglist` / `funcall` / `attrs` / `items` / `preview` / `get_var` / `set_var` / `unset_var` / `plist_get` / `plist_set` / `plist_del` / `dpl_check` / `dpl_get` / `dpl_set` / `dpl_del` / `dpl_has` / `dpl_len` / `dpl_keys` / `dpl_items` / `dpl_head` / `dpl_list` / `table_get` / `table_set` / `table_del` / `table_has` / `table_len` / `table_keys` / `table_items` / `namespace_get` / `official_functions`，
以及下列列表操作。

`call` 执行 `obj->name(...)`；`funcall` 执行 `funcall(fn ...)`，其中 `fn` 可以来自
`ref`（funobj）或 `value`（symbol）。Python 侧的 `SkillObject` 在 `funobj` / `symbol`
类型上支持直接调用，服务端返回的 symbol 也会绑定实例后支持调用。

`call_form` 携带 `form` 字段（非空 SKILL 表达式文本），由服务端 `evalstring` 执行；
用于语法形式与用户宏的未求值调用。返回、错误、deadline、排队与普通 OP 相同；不要求
`ref`，也不经过 `fboundp` / `funcall` 检查。

`namespace` 是可选字段，缺省或空串按默认命名空间 `IL` 处理；带 `namespace` 的
`call_func` / `function_help` / `function_describe` / `function_arglist` / `get_var` / `set_var` / `is_bound` / `plist_get` 用
`findSymbol(name ?namespace namespace)` 解析命名空间符号。`namespace_get` 只返回该
namespace 是否存在；`IL` 是内置默认命名空间。namespace 不能嵌套；`official_functions`
只返回清洗后的 IL 官方函数名列表（`listFunctions("^")` 后仅保留 `^[a-z]\w*$`），
供客户端本地补全，不提供函数/变量成员枚举。

`official_functions` 由服务端按 `server/config.toml` 的可选
`[server].function_cache_prefixes` 过滤；未配置、为空或文件缺失时缓存全部官方函数。
服务端在首次 `Start()` 或首次收到该 OP 时建立缓存，后续 `Stop()` / `Start()` 复用，
配置变化时重建。该缓存只用于补全提示，不用 `fboundp` 判断函数是否存在。

`function_help` / `function_describe` / `function_arglist` 按 `namespace` + `name` 解析符号；
`function_help` 调用 SKILL `help` 返回捕获的文档文本，`function_describe` 调用 SKILL
`describe` 返回捕获的描述文本，空结果返回空串；`function_arglist` 调用 SKILL `arglist`，
以强制值传输返回列表，函数不存在返回 `FUNCTION_NOT_FOUND`。命名空间不存在返回
`NAMESPACE_NOT_FOUND`；对应 SKILL 函数不可用或调用异常分别返回 `HELP_UNAVAILABLE` /
`DESCRIBE_UNAVAILABLE` / `ARGLIST_UNAVAILABLE`。客户端默认以 `queue=false` 查询。

`preview` 返回活 list/table 的有界文本，供客户端 `repr` 直接显示：
由服务端 `ycPretty::Format` 以 `?maxDepth 2 ?maxItems 5 ?maxString 120 ?maxLength 2048`
生成；最多枚举 5 个元素或键值对、最多两层嵌套，超长字符串按 120 码点截断，总文本
最多 2048 码点，超出部分用 `...` 占位；list 输出形如 `(1 2)`，table 输出形如
`{a: 1, b: 2}`，空 table 输出 `{}`；循环引用按对象身份以占位符结束。

`table_*` 操作都以 `ref` 指向 `_TableRefs` 中的活表，`args` 依次是 key / value：
`table_get` 返回 `[t, value]` 或 `[false, default]`，`table_set` / `table_del` / `table_has` / `table_len` /
`table_keys` / `table_items` 分别完成写入、删除、存在性、长度、key 列表与键值对枚举。
`table_read` 直接返回 `table[key]` 的结果：缺键时是该 table 的默认值，无默认值时为
`unbound`（线上编码为 `{"$t":"unbound"}`，客户端得到 `Symbol("unbound")`），
不会折算成 `nil`。
`table_del` 在 key 存在时用 SKILL 的 `remove(key table)` 破坏性删除 key，返回是否删除。

列表操作以 `ref` 指向 `_ListRefs` 中的列表槽位；来自变量、表项或嵌套元素时同时带
`loc` 描述宿主位置，写入会写回该位置，而不是只改临时 holder：

| op | `args` | 说明 |
| --- | --- | --- |
| `list_len` | — | `length` |
| `list_get` / `list_set` / `list_del` | `[i]` / `[i, value]` / `[i]` | 单下标读写删 |
| `list_slice` / `list_delslice` | `[start, stop, step]` | 按 Python 切片语义取/删；`null` 表示省略边界 |
| `list_setslice` | `[start, stop, step, items]` | 步长为 1 时允许改变长度；边界可为 `null` |
| `list_append` / `list_extend` / `list_insert` | `[value]` / `[items]` / `[i, value]` | 追加/扩展/插入 |
| `list_pop` / `list_clear` / `list_reverse` | `[i]` / — / — | 弹出/清空/反转 |
| `list_remove` | `[value]` | 删除首个相等元素并返回旧下标；未找到返回 -1 |
| `list_contains` / `list_index` / `list_count` | `[value]` / `[start, stop, value]` / `[value]` | 用 SKILL `equal`；`index` 的边界可为 `null` |
| `list_iter_begin` / `list_iter_next` | — / `[limit]` | 创建远端迭代游标 / 按固定条数取回 `[page, more]` |
| `list_iter_next_deep` | `[limit]` | 固定条数分页并返回 `[page, more]`，页内嵌套列表递归内联 |
| `list_iter_next_page` / `list_iter_next_page_deep` | `[limit, budget]` | 按条数和字节预算分页，返回 `[page, more]` |
| `list_deep_copy` | — | 返回递归展开嵌套列表的快照（最多 32 层） |

`list_iter_begin` 接收列表的 `ref` 或 `loc`，登记 `_IterRefs` 并返回游标 ID；该 ID 作为
后续 `list_iter_*` 的 `ref` 使用。游标只保存剩余链表的 cons 指针，不复制顶层元素。
`list_iter_next*` 沿 `cdr` 取至多 `limit` 个元素，并只在成功装入页后推进剩余指针；
固定分页与自动分页均返回 `[page, more]`，`more` 表示游标后是否仍有元素，整数倍页
无需额外探测空页；`*_page*` 另外应用字节预算（`budget=0` 时由会话自动预算决定）。
客户端 `iter()` 默认使用字节预算动态分页，`SkillListIter(items, page_size=N)` 指定
固定条数分页；`deep=True` 变体把页内嵌套列表递归展开为原生 list（同样限制最多 32
层）。迭代结束或提前关闭时释放游标引用。

`list_del` / `list_delslice` / `list_setslice` / `list_insert` / `list_pop` /
`list_reverse` 对非空列表原地改写原 cons 链，保留头身份；如果结果会变成空表，
服务端返回错误，因为全局空表 `nil` 无法保留原头 cons。`list_clear` 只对空表是
空操作，非空表返回错误；客户端不暴露 `SkillList.clear()`。

`loc` 的三种形式：

```json
{"kind":"variable","namespace":"IL","name":"items"}
{"kind":"table","ref":"r_...","key":{"$t":"sym","v":"a"}}
{"kind":"plist","namespace":"IL","name":"cfg","key":{"$t":"sym","v":"items"}}
{"kind":"dpl","namespace":"IL","name":"obj","key":{"$t":"sym","v":"items"}}
{"kind":"attr","ref":"r_...","name":"parts"}
{"kind":"db","ref":"r_...","name":"lpp"}
{"kind":"index","index":1,"parent":{"kind":"variable","namespace":"IL","name":"items"}}
```

列表值没有宿主时（例如 `EXEC` 直接返回的临时列表）只带 `ref`，写入回落到 holder。
`list_slice` / `list_iter_next*` / `list_deep_copy` / `table_keys` / `table_items` /
`attrs` / `items` / `dpl_*` 等枚举结果强制走值传输，客户端拿到原生 Python list；
浅层结果中的嵌套列表仍按 `$ref` 返回，必要时可继续写回宿主；`deep` 变体递归内联
嵌套列表，对象与 table 仍保持 `$ref`。分页/深拷贝结果包含长列表时会建立嵌套 `$xfer`，
客户端在收齐父结果后递归取回。

`plist_set` 的 `args` 是 `[key, value]`，`plist_del` 的 `args` 是 `[key]`；分别调用
`putprop` / `remprop`，`plist_del` 返回是否删除；`name`（可带 `namespace`）指定 symbol
plist 的所有者。`unset_var` 在变量未绑定时返回 `UNBOUND_VARIABLE`，成功时用动态
`unbindVar` 解除绑定，删除后 `is_bound` 返回 false。

`dpl_*` 操作以 `name`（可带 `namespace`）指定 DPL 变量，DPL 是
`(head key value ...)` 形式的 list：

- `dpl_check` 校验变量已绑定且结构合法；未绑定返回 `UNBOUND_VARIABLE`，不是 DPL
  返回 `DPL_FORMAT_ERROR`；
- `dpl_get` 的 `args` 是 `[key]`，返回 `[t, value]` 或 `[]`；
- `dpl_set` 的 `args` 是 `[key, value]`，调用 `putprop`；新增属性前插到 head 后，
  更新已有属性保持位置；
- `dpl_del` 的 `args` 是 `[key]`，调用 `remprop` 并返回是否删除；
- `dpl_has` / `dpl_len` / `dpl_keys` / `dpl_items` / `dpl_head` / `dpl_list`
  分别返回存在性、属性数、属性名列表、键值对、head 与原始 DPL list；
- DPL 属性名按 SKILL 语义是 symbol；字符串 key 在查询、写入和删除时统一转成
  symbol。

## Agent ↔ CIW

Agent 通过子进程 stdin/stdout 与 CIW 里的 SKILL bootstrap 通信，每行一条控制消息。

Agent → CIW：

```text
HELLO <json>
EXEC <request_id> <deadline_epoch> <json>
OP <request_id> <deadline_epoch> <json>
PING <probe_id>
INLINE <session_id> <bytes>
CHUNK <session_id> <bytes>
XFER_NEXT <xfer_id> <session_id>
CANCEL_XFER <xfer_id>
ARG_BEGIN <arg_id> <kind> <total> <session_id>
ARG_CHUNK <arg_id> <seq> <session_id> <json>
ARG_END <arg_id> <session_id>
RELEASE <ref_id> <session_id>
RELEASE_BATCH <session_id> <ref_id> <ref_id> ...
RELEASE_SESSION <session_id>
STATUS <request_id>
```

CIW → Agent：

```text
RES_DATA <request_id> <json>
ERR <request_id> <json>
PONG <probe_id>
XFER_BEGIN <request_id> <xfer_id> <kind> <total_or_->
XFER_DATA <xfer_id> <seq> <json>
XFER_END <xfer_id>
XFER_ERR <xfer_id> <json>
ARG_ACK <arg_id> <seq>
ARG_ERR <arg_id> <json>
STATUS_RESULT <request_id> <json>
CODE <request_id> <json>
```

`EXEC` 的 JSON 是 `{"code":"...","wrap":false,"session":"s_..."}`。`EXEC`/`OP` 行中的
`<deadline_epoch>` 为 `0` 表示不设 deadline；大于 `0` 时 CIW 端用
`ycDateTime::Current()->epoch()` 做秒级 deadline 粗检。

`CODE` 是 OP 日志附加信息：`{"expr":"...","code":"...","source":"generated",
"execution":"evalstring|direct","lookup":"...","op":"..."}`；`log_code` 关闭时 SKILL
不发该行，Agent 也按自身开关丢弃。SKILL 会把 `CODE` 与紧随其后的响应合并到同一次
写入发送，Agent 仍按行拆分处理。`STATUS_RESULT` 返回 `queueDepth`、`runningRequest`
与 `state`。

Agent 的 HELLO 额外带 `runtime`、`transport`、`state`、`started_at`、`log_code`、
`log_dir`、`log_file`、`log_level`；Bridge 发给 Agent 的 HELLO 带
`bridge_id`/`bridge_pid`/`bridge_log`/`bridge_log_dir`。HELLO_ACK 返回
`agent_log`/`agent_log_dir`/`agent_pid`/`log_code`。
Bridge 的 `HELLO_ACK` 还带 `encoding`（服务端默认文本编码，供 `Client.run()` 与
`Client.open()` / `Instance.open()` 的文本模式使用）和 `runtime`（Bridge 使用的
绝对 runtime 路径，供远程 headless 在启动前校验 runtime 对齐）。

`INLINE` 由 Agent 在 `HELLO` 后按会话下发，设置该会话的结果内联预算（4 KiB–(4 MiB - 64 KiB)）；
未下发时用默认 256 KiB。预算只决定结果走 `RES_DATA` 还是 `RES_BEGIN` 分块，不影响正确性。
`CHUNK` 同样由 Agent 在 `HELLO` 后按会话下发，设置该会话的分块大小（4 KiB–512 KiB）；
未下发时用默认 64 KiB。客户端也用同一个值切分上传参数，保证上下行节奏一致。
Bridge 先接住客户端的 `HELLO`，在建立到 Agent 的 `AgentLink` 时把同一个 `inline` 放进
Agent 的 `HELLO`，`chunk` 走同一条路径；因此客户端 `HELLO` 不会直接到达 Agent。
每个远程 Client 只有一条 transport，对应一个 Bridge/session；同一时刻最多绑定一个
活跃 Instance。切换实例时 Client 发送 `DETACH`，Bridge 丢弃旧 AgentLink；local Client
则为每个 code 建立一条独立的本地 transport，可同时绑定多个实例。

`XFER_NEXT` 的会话 ID 用于校验归属。归属不匹配时 CIW 回
`XFER_ERR`（`XFER_DENIED`），不会推进其他会话的传输。`CANCEL_XFER` 只按随机传输 ID
释放，用于丢弃客户端已放弃的游标。

## 状态

| status | 含义 | 已执行 |
| --- | --- | --- |
| `ok` | 成功 | 是 |
| `error` | SKILL 求值错误 | 是 |
| `error` + `INSTANCE_GONE` | 实例在回包前消失 | 可能 |
| `busy` | 队列忙，未执行 | 否 |
| `timeout` | 配置了有限 deadline 且到期，未执行 | 否 |
| `uncertain` | 配置了有限 deadline，已投递但未按时收到回执 | 可能 |
| `rejected` | 协议/授权/参数问题 | 否 |

`INSTANCE_GONE` 使用 `status=error`。它表示实例在结果返回前已经不可用，不是
`uncertain` 的“稍后可以查询”：实例已经消失，`query()` 也不会再有结果。

## 当前范围

已实现：JSON 控制帧与二进制数据帧、内联与分块结果、`$ref` / `$xfer` / `$arg`、`ARG_*` 上传、`OP`、`RELEASE_BATCH`、
`SkillObject`、`SkillList` 活列表、`inst.namespace`、`inst.namespace().function` / `inst.namespace().variable`、`SkillPlist`、`DPL`、队列/busy/uncertain 回执、实例失联快速失败。
`Client.run()` 的本地/远程命令执行、二进制输入输出、stdin 上传、超时终止与进程组清理，以及
`Client.open()` / `Instance.open()` 的远程文件访问也已实现。
单远程实例模型（一条 SSH / `DETACH`）已在真实 GUI CIW 完成验收；其余遗留项见
`docs/leftovers.md`。

