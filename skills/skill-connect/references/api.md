# API 速查

本文件只列常用公开接口的签名与最小语义；对象模型细节见 `values.md`，超时与生命周期见 `reliability.md`。

## Client

不要直接调用 `Client(...)`；使用下面三个工厂方法。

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
- `inline` / `chunk`、SSH 选项、`key` / `password` 等只用于特殊传输场景；普通使用交给配置或 `from_config()`。

常用属性与方法：

```python
client.sessions -> tuple[SessionInfo, ...]        # 每次访问重新查询
client.instance(code=None, *, label=None, lazy_init=False) -> Instance
client.active_instances -> tuple[Instance, ...]
client.config -> dict | None                      # from_config 的配置快照（深拷贝）
client.check_connection(timeout=10.0) -> None
client.run(args, *, input=None, timeout=None, check=False, text=None,
           encoding=None, errors=None, cwd=None, env=None, shell=False)
client.open(file, mode="r", buffering=-1, encoding=None, errors=None,
            newline=None)
client.headless(command=None, *, code=None, label=None, runtime=None,
                log_dir=None, log_level=None, log_max_bytes=None,
                log_code=None, cwd=None, startup_timeout=60.0) -> Instance
client.flush_releases(code=None) -> None
client.close() -> None
```

- `client.instance()` 必须给出 `code` 或 `label`；不会读取 `[current].instance`。远程 Client 同时只能有一个活跃 Instance；本地 Client 可多个。`lazy_init=True` 跳过绑定阶段初始化，留待首次需要时加载；默认 `False`。
- `client.sessions` 已过滤确认不可用的实例，只返回当前存活实例；正常返回项中 `agent_alive` / `ciw_alive` 均为真，字段用于诊断和展示。`SessionInfo` 是查询时快照；不要长期缓存旧快照，重新查询 `sessions` 或使用 `session.instance()` 都会重新校验。
- `check_connection()` 首次会建立并完成连接握手；成功后保留连接。失败不会自动重连。
- 远程首次操作才懒建连；一个远程 Client 共用一条 SSH/Bridge。`close()` 或退出 `with` 会使在途请求失败。

### `Client.run()`

- 对齐 `subprocess.run` 常用参数；返回标准库 `subprocess.CompletedProcess`。
- 默认 `shell=False`，`args` 按 argv 解释；`shell=True` 时在服务端用 shell 解释字符串。
- `text=True` / `encoding` / `errors` 返回 `str`；否则 `stdout` / `stderr` 为 `bytes`。
- 始终采集输出并完整返回，客户端持有完整 `stdout` / `stderr`；不提供 `capture_output`、文件对象重定向、交互式 TTY。
- 命令在服务端独立进程中运行；`cwd` / `env` 作用于服务端；每次调用不保留状态；超时会终止服务端进程组。
- `Client.run()` 不经过 Agent / CIW 队列；远程模式复用现有 Bridge。

### `Client.open()` / `Instance.open()`

- 参数对齐内置 `open`：`file`、`mode`、`buffering`、`encoding`、`errors`、`newline`；不支持 `opener`、`closefd`、旧式 `U` 模式；不接受整数 fd。
- `Client.open()` 的相对路径按目标账号 HOME 解析；`Instance.open()` 的相对路径按 Virtuoso 当前工作目录（`getWorkingDir()`）解析；绝对路径直接透传。不做 `~` 展开。
- 不需要自己拼 HOME 路径：相对路径交给 `open()` 解析。需要显示 Virtuoso 当前工作目录时，使用结构化访问器 `inst.namespace().func.getWorkingDir()`；不要用 `client.run(["pwd"])` 猜。
- 远程模式返回兼容 `io` 的文件对象（支持 `read` / `write` / `readline` / 迭代 / `seek` / `tell` / `truncate` / `flush` / `with`）；没有本地 fd，`fileno()` 抛 `io.UnsupportedOperation`，`isatty()` 返回 `False`。
- 文件数据按二进制块通过 Bridge 传输；`read()` 不传大小会读到内存，超大文件请分块。
- `Client.open()` 不经过 CIW；`Instance.open()` 的相对路径解析会查询一次 CIW 工作目录。

### `Client.headless()`

- 启动无头 Virtuoso/CIW 并返回普通 `Instance`；`command` 省略时使用配置档案中的 `headless_command`。
- 启动模板由服务端 `/bin/sh -c` 执行，必须包含 `{script}`，它会被替换为固定的 `headless.il` 路径；模板必须让 CIW 进程保持前台直到退出。
- 不会读取 `.bashrc` / `.cshrc`；环境模块或内部 wrapper 需写进模板。
- `headless.il` 会按需加载服务端 `load.il`：`dbAccess -load` 走自动加载，`virtuoso -nograph` 等已加载时复用。
- `with` 退出时自动 `inst.exit()`；`Client.close()` 也会清理本 Client 启动且尚未退出的无头实例。
- `startup_timeout` 只限制启动到就绪；启动失败错误含日志路径与尾部。详见 `reliability.md`。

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
```

- `session.instance(lazy_init=False)` 等价于 `client.instance(session.code, lazy_init=...)`，并返回绑定的 `Instance`。
- 这些是查询时快照；再次使用前若担心变化，重新读取 `client.sessions`。

## Instance

```python
inst.code: str
inst.display: str
inst.label: str | None
inst.session_id: str | None
inst.namespace -> NamespaceCollection
inst.exec(code, *, timeout=30.0, queue=True, wrap=True) -> Result
inst.busy(timeout=1.0) -> BusyStatus
inst.query(request_id) -> Result
inst.open(file, mode="r", buffering=-1, encoding=None, errors=None,
          newline=None)
inst.exit(timeout=30.0) -> None
inst.close() -> None
inst.flush_releases() -> None
```

- `inst.namespace` 不是命名空间本身，而是集合：`inst.namespace()` 返回默认 `IL`；`inst.namespace("ycGeom")`、`.ycGeom`、`["ycGeom"]` 返回命名空间作用域。详见 `values.md`。
- `inst.exec()` 仅在没有对应结构化 API 时作为原始 SKILL 兜底；它把 `code` 作为 SKILL 代码执行（默认用 `progn(...)` 包裹），返回 `Result`，不自动抛业务异常。常规函数、变量、list/table/object 操作应使用 `ns.func` / `ns.var` / 活引用 API，不要用 `exec` 拼接。`queue=False` 时队列忙/CIW 不空闲会立即返回 `busy`。
- `inst.exec(..., wrap=True)`（默认）会把代码包进 `progn(...)`，这是普通使用的正确选择，适合多语句或赋值；`wrap=False` 原样发送，只在代码已经自行用 `progn(...)` 包好、或确实需要发送原始单个 SKILL 表达式时使用；拿不准时保持默认 `True`。
- `inst.busy()` 返回 `BusyStatus`；会先向 CIW 发一次 `PING`，1 秒内无响应为 `unknown`。
- `inst.query(request_id)` 查询同一请求的已有迟到回执；不阻塞等待，也不会重新执行。
- `inst.exit(timeout=30.0)` 请求 CIW 优雅退出；成功后实例自动关闭；超时抛 `SkillTimeout`，不会强杀 CIW；重复调用幂等。仅在用户明确要求退出时使用。
- `inst.close()` 只解除当前客户端绑定并关闭该实例的数据连接；不发送退出请求，不关闭 CIW。退出 `with` 等同于 `close()`。
- `inst.open()` 见上文；`inst.flush_releases()` 立即冲刷待释放引用。

## 结果与状态对象

### `Result`

```python
status: str            # ok / error / busy / timeout / uncertain / rejected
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

`raise_for_status()` 的常见映射：`busy` → `BusyError`；`timeout` → `SkillTimeout`；`uncertain` → `UncertainError`（带 `request_id`）；其余带错误码时按 `skill_connect.errors` 映射，未知时抛 `SkillEvalError`。

### `BusyStatus`

```python
state: str                 # idle / busy / unknown
queue_depth: int
running_request: str | None
waited_ms: int
```

## 异常

从 `skill_connect.errors` 导入；统一基类是 `SkillConnectError`，它带 `code`、`message`、`details`、`request_id`、`retryable`。

- 协议/传输：`ProtocolError`、`WireError`、`FrameTooLarge`、`HandshakeError`、`TransportError`、`ConnectionClosed`、`ClientClosed`。
- 连接与实例：`SessionGone`、`InstanceGone`（继承 `SessionGone`）、`InstanceNotFound`、`AmbiguousInstance`、`InstanceAlreadyActive`、`NamespaceNotFound`。
- SKILL 执行：`SkillError`、`SkillEvalError`、`SkillTimeout`、`BusyError`、`UncertainError`、`UnboundVariable`、`FunctionNotFound`、`AttributeNotFound`、`MethodNotFound`、`RefInvalid`、`RefExpired`、`ArgTooLarge`、`TableKeyNotConvertible`、`DPLFormatError`、`ListIndexError`、`ListValueError`、`ListTargetInvalid`。
- 结构化访问器在失败时直接抛出对应异常；`inst.exec()` 通常把错误放进 `Result`，需要时调用 `raise_for_status()`。

## 顶层导出

```python
from skill_connect import (
    Client, LocalClient, RemoteClient, Instance, Result,
    NamespaceCollection, SkillNamespace, SkillList, SkillListIter,
    SkillTable, SkillObject, SkillPlist, DPL, Symbol, RemoteRef,
)

from skill_connect.result import SessionInfo, BusyStatus
```

实际导出列表以 `skill_connect.__all__` 为准；`RemoteRef` 是 `SkillObject` 的旧别名，新代码统一用 `SkillObject`。类型细节见 `values.md`。
