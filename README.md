# skill-connect

> **项目处于 alpha 阶段**，API 与行为可能随时调整。

从 Python 驱动 Cadence Virtuoso 中的 SKILL，也可在服务端账号下执行普通命令。
客户端通过 SSH 或本机直连访问服务端用户，Bridge 把 SKILL 请求转发到该用户某个
CIW 里的 Agent，由 SKILL 执行并返回活引用。

服务端运行期要求 Python 3.8+；Python 3.8–3.10 通过 `tomli` 读取 TOML，3.11+ 不再需要它。
可选依赖按能力拆分：`ssh-password`（`paramiko`，SSH 密码认证）、`config`（`tomlkit`，
CLI 编辑 `skill-connect.toml`）、`x11`（`python-xlib`，服务端 X11 侧路）；`full` 是
一次性安装全部可选依赖的便捷入口。
服务端要求 Virtuoso 侧加载 `skill-oo` 与 `skill-connect`；`skill-oo` 随 `skill-connect` 一起安装，
安装器生成的 `~/.skill-connect/server/skill/load.il` 会依次加载两者。

![skill-connect 架构图](docs/img/architecture.svg)

## 服务端安装

在运行 Virtuoso 的账号下执行：

```bash
python -m pip install --user skill-connect
python -m skill_connect.server install
```

需要 X11 诊断与截图时，安装带 `x11` extra 的包（把基础安装替换为
`python -m pip install --user 'skill-connect[x11]'`；或安装 `skill-connect[full]` 一次性带上
全部可选依赖）；未安装时相关 API 会明确降级或返回 `X11Unavailable`。

`install` 会把执行 install 的当前 Python 解释器与 `sys.path` 固化到
`server/run-python.sh`，因此请在希望服务端长期使用的环境（venv、uv tool 或系统
Python）中运行；入口会清理继承的 Python 环境变量、启用 `PYTHONSAFEPATH=1`，
并让选定的环境可以直接 `import skill_connect`。
`skill-connect-server install ...` 与 `python -m skill_connect.server install ...`
等价。

在目标 CIW 中加载并启动：

```lisp
load("/home/you/.skill-connect/server/skill/load.il")
ycSkillConnect::Start()
```

`skill-connect-server path` 打印可直接复制的 `load()` 行。安装器会在
`~/.skill-connect/server/skill/` 下生成 `load.il`，依次加载随依赖安装的 `skill-oo` 与当前源码的
`assets/skill/load.il`，因此 `load()` 不需要写出源码路径，也无需单独加载 `skill-oo`。
`load.il` 只加载定义，不会自动启动 Agent。交互式 CIW 由事件循环自动泵 IPC 回调；
`dbAccess` 等无头解释器需要显式调用 `Serve`：

```lisp
ycSkillConnect::Start()
ycSkillConnect::Serve(?timeout 60)
```

`Start` 常用参数：`?label`、`?code`、`?logDir`、`?logLevel`、`?logCode`。
省略 `?code` 时由 Agent 生成并在启动后打印。安装布局、Python 环境、日志格式与
运行参数见 `docs/deployment.md`。

## 客户端安装

基础安装即可使用本机模式、SSH 公钥/agent 认证与只读配置读取：

```bash
uv sync
# 或
python -m pip install skill-connect
```

需要对应的可选能力时再安装指定 extra，或使用 `full` 一次安装全部可选依赖：

```bash
uv sync --extra full
# 或
python -m pip install 'skill-connect[full]'

# 仅需要单项能力时：
python -m pip install 'skill-connect[ssh-password]'  # SSH 密码认证
python -m pip install 'skill-connect[config]'        # CLI 编辑 skill-connect.toml
```

本地交互试用需要 IPython 补全时，从源码环境额外同步可选依赖组：

```bash
uv sync --group repl
```

安装后 `skill-connect` 与 `python -m skill_connect` 等价。

## 客户端配置

```bash
skill-connect init . \
  --host eda-01 \
  --user virtuoso-user \
  --key ~/.ssh/id_ed25519
```

生成 `skill-connect.toml`，之后从当前目录逐级向上查找；也可用 `--config` 或
`SKILL_CONNECT_CONFIG` 指定：

```toml
[current]
profile = "default"
instance = ""

[profiles.default]
transport = "ssh"
host = "eda-01"
user = "virtuoso-user"
auth = "key"
key = "~/.ssh/id_ed25519"
```

- `host` 是 SSH destination：主机名、IP 或 `~/.ssh/config` 中的 Host 别名；
- `user` 是运行 Virtuoso 的服务端账号，不是客户端账号；
- `inline` / `chunk` 调整结果内联预算（默认 256 KiB）与分块大小（默认 64 KiB）；
- `server_alive_interval` / `server_alive_count_max` 控制 SSH 探活，默认 15 秒 × 8 次，
  `server_alive_interval = 0` 关闭；
- `headless_command` 可选，为 `client.headless()` 提供默认启动模板，必须包含 `{script}`；
- `headless_gui_command` 可选，为 `client.headless_gui()` 提供默认 GUI 启动命令模板（例如
  `virtuoso`），不要求包含 `{script}`；
- 其余 OpenSSH 选项用 `ssh_options` 透传，例如
  `ssh_options = ["-o", "ProxyJump=jump.example"]`。

不传 `password` 时走系统 OpenSSH：支持公钥/agent 与 ProxyJump，`BatchMode=yes`
不会提示密码或 OTP。传 `password` 时走 Paramiko：支持密码，不支持 ProxyJump
与交互式 MFA；连接前同样通过系统 `ssh -G` 解析 ssh_config，因此需要本机有 `ssh` 命令。

多服务器与本机模式：

```bash
skill-connect config profile add lab --host eda-02 --user virtuoso-user
skill-connect config profile use lab
skill-connect init . --local
```

Python 端也可以直接复用这份配置：

```python
from skill_connect import Client

with Client.from_config() as client:
    for session in client.sessions:
        print(session.code, session.label)

with Client.from_config("path/to/skill-connect.toml", profile="lab") as client:
    client.check_connection()
```

`Client.from_config(path=None, *, profile=None)` 的路径优先级为：显式 `path` >
`SKILL_CONNECT_CONFIG` > 从当前目录逐级向上查找 `skill-connect.toml`。
`profile` 只覆盖本次连接选择的档案，不修改配置文件；配置缺失或非法时抛
`SkillConnectError`。与 `Client.host()` 一样，远程客户端构造时不建立连接；
`client.instance()` 仍必须显式指定 `code` 或 `label`，不会自动读取 `[current].instance`。
已有 `SessionInfo` 时直接用 `session.instance()` 绑定，无需再次传 `session.code`。
`client.config` 返回创建时配置快照的深拷贝（非 `from_config()` 构造的客户端为
`None`），修改返回值不影响客户端自身。

## Python 快速开始

所有公开的客户端、值类型、结果类型与异常都从 `skill_connect` 顶层导入；
`values` / `result` / `errors` 子模块仅作内部实现分层，不是独立 API 入口。

```python
from skill_connect import Client

with Client.host("eda-01", user="virtuoso-user") as client:
    client.check_connection()  # 主动确保并校验连接

    sessions = client.sessions
    for session in sessions:
        print(session.code, session.label, session.origin)

    with sessions[0].instance() as inst:  # 多实例时选择对应 session
        path = inst.namespace.ycPathLib.function.Path("a/b.txt")
        print(path.name())  # b.txt

        inst.namespace().variable["cfg"] = 3
        print(inst.namespace().variable.cfg)
```

构造入口是 `Client.host()`、`Client.local()`、`Client.from_config()`；
`Client` 与 `Instance` 都支持 `with`。在 `RunPython` / `RunPythonCode` 子进程中，
`Client.local()` 后可用 `client.current()` 直接获取当前 CIW 的 `Instance`。
已有会话快照时优先用 `session.instance()`；只有已知 `code` / `label` 而无需先列会话时，
才直接调用 `client.instance(code, label=...)`。

`SessionInfo` 包含 `code`、`label`、`pid`、`workdir`、`hostname`、`agent_alive`、
`ciw_alive`、`last_seen`、`agent_version` 与 `origin`。`origin` 标识会话来源：
`manual`（在 CIW 中手工启动）、`headless`、`headless_gui`，旧注册表条目或无法识别时
为 `unknown`。读取 `sessions` 与 `status` 只做观察，不会终止任何实例；排查异常退出
残留时据此识别自己启动的实例，不要自动清理不属于当前 Client 的会话。

默认执行 SKILL 不设超时：大版图加载等操作会一直等待到结果返回，或实例/会话失联。
需要防止请求长时间卡住时，在创建 `Instance` 时显式设置 `timeout`（秒，包含排队时间）：

```python
with sessions[0].instance(timeout=600) as inst:
    ...
```

同一配置也可通过 `client.instance(..., timeout=600)` 或 `client.headless(..., timeout=600)`
传入；`inst.exec(..., timeout=...)` 可单次覆盖。`busy()`、`query()`、`exit()` 等控制操作
保留各自的有限超时。

设置了执行超时且已投递给 CIW 的请求得到 `uncertain` 后，可用
`inst.wait_receipt(request_id, *, timeout=30.0, interval=0.2)` 继续等待同一请求的迟到回执：
它只轮询 `query()`，不会重放原请求；`uncertain` 或暂未找到回执会继续轮询，返回
`ok` / 最终错误结果，超时抛 `SkillTimeout`。`query(request_id)` 仍是单次只读查询；
回执由 Agent 在内存中保留约 10 分钟、每实例最多 100 条，Agent 重启即丢失。

`Client.host()` 创建时只保存配置，不建立 SSH；
首次远程操作（`sessions`、`instance` 或其他 Client 级操作）时才懒建连。
`client.check_connection(timeout=10.0)` 可主动校验：未连接时先建连并完成握手，
再通过 `LIST` 做一次往返；成功返回 `None` 并保留连接，失败抛异常且不自动重连。

非 local 的 Client 只有一条 SSH，同时最多绑定一个活跃 Instance；切换实例前先
`inst.close()`，需要同时操作多个远程实例时创建多个 Client。local 模式下每个实例
一条本地 socket，可以同时绑定多个。

版本信息可从 `client.client_version`、`client.bridge_version`（本地模式或尚未连接时为
`None`）与 `session.agent_version`（绑定后为 `inst.agent_version`）读取。协议兼容但
客户端、Bridge、Agent 包版本不一致时，首次发现会发出 `version skew` 的
`RuntimeWarning`，说明具体组件、版本、目标与实例；Bridge/Agent 日志同步记录
`event_version_skew`，告警不阻断连接。

只做 X11 旁路诊断/截图时使用独立的 `client.x11(code, label=...)`（已有 `SessionInfo`
时用 `session.x11()`）；它返回
`X11Session`，不会创建 `Instance`，不触发官方函数列表初始化，也不占用活跃 Instance
名额。

`session.instance()` / `client.instance(...)` 默认懒加载：绑定阶段不预加载 IL 官方函数
列表，留到首次函数发现（如 `dir(ns.function)` / `ns.search_functions()`）时再加载，
因此 CIW 被模态框阻塞时获取 `Instance` 句柄本身不会进入 CIW 队列。需要显式预热时传
`lazy_init=False`。

## 后台任务

`client.submit(fn, *args, **kwargs)` 在守护线程中执行普通 Python 可调用对象并立即返回
`Job`。任务复用当前进程的 `Client`/`Instance` 会话，不单独建立连接：

```python
from skill_connect import Client

def work(inst):
    inst.exec("step1()")
    value = inst.namespace().func.some_blocking_function()
    inst.exec("step3()")
    return value

with Client.from_config() as client:
    session = client.sessions[0]
    inst = session.instance()
    try:
        job = client.submit(work, inst)
        # 后台任务阻塞时，另一线程或工具调用可用 session.x11() 查看并处理弹窗
        print(job.job_id, job.status().state)
        print(job.result())  # 等待任务结束；期间保持 Client/Instance 会话存活
    finally:
        inst.close()
```

- `Job` 提供 `job_id`、`status()`（返回 `JobStatus`）、`wait(timeout=None)`、
  `result(timeout=None)` 与 `close()`；`Job`、`JobStatus` 也可从 `skill_connect` 顶层导入。
- `JobStatus` 的 `state` 为 `running` / `finished` / `failed` / `closed`，并包含耗时与
  异常摘要字段（`error_type`、`error_code`、`error_message`）。
- `wait()` 返回是否已完成；`result(timeout=...)` 在等待超时抛 `TimeoutError`，任务失败时
  重新抛出原异常。等待超时只限制本地等待，不取消或中断后台任务。
- 任务没有自己的执行 deadline；`fn` 内部的 SKILL 调用仍遵循所属 `Instance` 的 `timeout`。
  需要不限时执行时使用默认的 `Instance(timeout=None)`。
- 不能取消运行中的任务，也不能强制结束后台线程；`job.close()` 仅在任务结束后释放结果、
  异常与活引用，运行中调用抛 `JobRunning`，关闭后取结果抛 `JobClosed`。
- `Job` 是当前 Python 进程内对象：必须保持 `Client` / `Instance` 会话存活。进程退出或
  每次 CLI 单独起进程时 Job 不会保留；跨工具调用需要常驻进程（例如 `skill-connect-mcp`）。
  关闭 `Instance` / `Client` 会让阻塞中的连接调用以 `SessionGone` / `ClientClosed` 结束，
  不调用客户端 API 的纯 Python 代码会继续运行至自然结束；不会自动重试。
- 同一 `Instance` 的普通请求由 `Instance` 锁按次串行；后台任务只在每次 SKILL 调用等待
  结果时持有该锁，不同调用之间仍可能被其它请求穿插。为避免脚本被穿插，同一 Instance
  建议同时只保留一个活跃任务，任务运行期间不要对同一 Instance 发起普通 SKILL 调用或
  `query()` / `busy()`（可能等待），但可继续使用 `session.x11()`。本地 Client 的不同
  Instance 可并行。
- 任务结果中的活引用仍绑定当前会话；只要 `Instance`/`Client` 未关闭就继续有效，
  `job.close()` 或丢弃 Job 后按引用回收规则释放。跨进程/跨会话不保留活引用。
- 模态表单自动化（`client.submit(inst.exec, code)` + X11 等待/动作 + `job.result()`）
  的标准 recipe 见 Agent Skill 的 `references/recipes.md`，可运行示例见
  `examples/modal_form.py`。

## 执行服务端命令

`client.run()` 对齐 `subprocess.run` 的常用参数、返回值和异常语义：

```python
with Client.host("eda-01", user="virtuoso-user") as client:
    result = client.run(["uname", "-a"], text=True)
    print(result.returncode, result.stdout)

    binary = client.run(["cat", "/path/to/file.bin"]).stdout  # 完整 bytes

    piped = client.run(
        "ls -l | grep foo",
        shell=True,
        text=True,
        timeout=5.0,
    )
```

- 返回标准库 `subprocess.CompletedProcess`；`text=True`/`encoding`/`errors` 返回 `str`，
  否则返回原始 `bytes`。输出完整传输，不截断，不受帧大小上限影响；客户端最终持有
  完整结果，因此会占用与输出等大的内存。
- 文本模式在启动前校验 `encoding`/`errors`，正常完成时严格解码失败抛
  `UnicodeDecodeError`；未指定编码时本地使用本机默认编码、远程使用服务端默认
  编码。命令超时优先返回 `TimeoutExpired`，无法严格解码的部分输出字段为 `None`。
- `check=True` 且退出码非零时抛 `subprocess.CalledProcessError`；`timeout` 到期时
  服务端终止整个进程组并抛 `subprocess.TimeoutExpired`，保留已经产生的部分输出；
  `timeout` 从子进程启动后计时，不包含远程 stdin 上传耗时。
- 远程调用被 `KeyboardInterrupt` 等本地异常中断时，客户端取消该请求并终止服务端
  进程组，未完成上传的输入临时文件同时释放；本地模式沿用 `subprocess.run` 的终止
  行为。取消只影响被打断的那次调用，Client 连接仍可继续使用。
- 默认 `shell=False`，`args` 按可执行文件与参数列表解释；`shell=True` 时按服务端
  shell 命令字符串解释。`cwd`、`env` 都作用于服务端，`env` 接受 `str` 到 `str`
  的映射且为整体替换。
- 始终采集并返回 `stdout` / `stderr`，不提供 `capture_output`、`stdout=`、`stderr=`
  本地文件对象重定向；需要重定向时直接写在服务端命令里。
- `input` 支持 `str` 或二进制 bytes；不传时 stdin 接 `/dev/null`，不提供交互式终端。
- 远程模式复用 Client 现有的 SSH/Bridge，不需要先绑定 Instance；本地模式直接在本机执行；
  两者都不经过 Agent 或 CIW，不会占用 Virtuoso 的请求队列。
- 每次调用都是独立进程，`cd`、环境变量等状态不会跨调用保留。

## 文件读写

`client.open()` 和 `inst.open()` 对齐内置 `open` 的参数与文件对象行为：

```python
with Client.host("eda-01", user="virtuoso-user") as client:
    with client.open("/home/virtuoso-user/data.bin", "rb") as handle:
        header = handle.read(16)

    with client.instance("7K4M-2XQ9") as inst:
        with inst.open("result.txt", "w", encoding="utf-8") as handle:
            handle.write("hello\n")
```

- 保留参数：`file`（路径类，支持 `str`/`bytes`，不接受整数 fd）、`mode`、`buffering`、
  `encoding`、`errors`、`newline`；不提供 `opener` / `closefd` / 旧式 `U` 模式。
- `Client.open` 的相对路径按目标账号 HOME 解析；`Instance.open` 的相对路径每次实时
  获取 Virtuoso 当前工作目录 `getWorkingDir()`，绝对路径直接透传。路径拼接在服务端
  完成，不做 `~` 展开。
- 本地模式直接调用内置 `open()`；远程模式通过 Bridge 文件服务和标准库 `io` 包装层
  返回相同文件接口（`read` / `write` / `readline` / 迭代 / `seek` / `tell` /
  `truncate` / `flush` / `with` 等）。
- 远程文件对象没有本地 fd，打开状态下调用 `fileno()` 抛 `io.UnsupportedOperation`
  （本地模式沿用内置 `open`，`fileno()` 可用）；远程 `isatty()` 返回 `False`。
- 文件数据使用二进制数据帧按块传输，内存占用与单块大小相关；`read()` 不传大小会
  读取到内存，超大文件请分块读取或使用 `shutil.copyfileobj` 配合文件对象。
- 文件错误按内置 `open` 习惯抛出对应的 `OSError` 子类；文本编码/换行转换在客户端
  完成，远程模式未指定 `encoding` 时使用服务端握手报告默认编码，服务端文件始终
  按原始字节处理。

## 访问 SKILL

`inst.namespace` 是访问器的唯一入口：`inst.namespace()` 是默认命名空间 `IL`，
`inst.namespace.ycPathLib` 是命名空间作用域；两者都提供 `.function` / `.variable` /
`.plist` / `.dpl`，短别名为 `.func` / `.var`。

```python
ns = inst.namespace()
ns.variable.count = 3    # 普通名字可直接属性赋值
ns.variable["_ref"] = 3  # `_` 开头的名字只能用下标

ns.variable.items = [1, 2, 3]  # Python list 写入后成为 SKILL list
items = ns.variable.items      # 读回来是 SkillList 活引用
items[0] = 10
items.append(11)

ns.variable.cfg = {"count": 0}  # Python dict 写入后成为 SKILL table
cfg = ns.variable.cfg           # 读回来是 SkillTable 活映射
cfg["count"] = 3
```

- list 一律返回 `SkillList` 活引用；切片、`to_list()`、`list(...)`、`+`、`*`
  返回原生外层 list，嵌套列表元素仍可能是 `SkillList`。`to_list(deep=True)`
  递归转换嵌套列表为原生 list（对象/table 仍是活引用，最多展开 32 层）。
- `iter(items)` 默认按服务端字节预算动态分页；需要固定页大小时用
  `SkillListIter(items, page_size=N)`，`page_size=1` 仍逐元素读取。
  `SkillListIter(items, deep=True)` 将页内嵌套列表递归转换为原生 list。
- table 返回 `SkillTable` 活映射，`tb[key]` 对应 SKILL 的 `table[key]`，缺失时按
  table 默认值返回。
- 不可序列化对象返回 `SkillObject`，属性与 funobj 按 SKILL 名字访问，支持 TAB 补全。
- SKILL 的 `nil` 与空 list 是同一个值，Python 侧都呈现为 `SkillList()`（假值，不是
  `None`）：`inst.exec("nil")` 与 `inst.exec("list()")` 的 `result.value` 没有区别，
  只能按空列表判断。判空用 `not value`、`len(value) == 0` 或 `value.to_list() == []`；
  需要文本断言时在 SKILL 侧用 `lsprintf("%L" nil)` 取得 `"nil"` 字符串，不要依赖
  `repr(SkillList())` 的显示文本。
- `value in items` 对 `SkillList` 是按元素 `equal` 的 membership 判断，不是子串或模式
  匹配；字符串包含判断使用字符串本身的操作，列表元素存在于 SKILL 侧用 `member` 等函数。
- `skill_expr(obj)` 返回可拼进 `inst.exec(...)` 的 SKILL 表达式（不访问远端）；支持 `SkillList` / `SkillTable`（含本地字面量）/ `SkillObject` / `FunctionCall` / `DPL` / `SkillPlist` / `SkillForm`、Python `list` / `tuple` / `dict` 以及 `None` / `bool` / `int` / `float` / `str` / `Symbol`。执行前需保持来源活对象存活，仅用于性能场景的原始 SKILL 拼接。
- `_` 开头的名字保留给 Python；SKILL 侧同名变量用下标访问，例如 `ns.variable["_ref"]`。
- 命名空间通过 `inst.namespace.<ns>` / `inst.namespace(name)` 选择；绑定后的
  `ns.function` / `ns.variable` / `ns.plist` / `ns.dpl` 不接受 `NS::name` 这类跨命名空间限定名。
- 同一命名空间内函数访问对象（`FunctionCall`）会复用；`fn.help()` / `fn.__doc__` 按需查询 cdsFinder 文档并缓存，
  实例忙或超时返回 `None`（下次重试），用户过程与 `yc*` 函数没有 cdsFinder 文档。
  需要区分“忙/超时”与“确认无文档”时用 `fn.document()`：返回 `None` 只表示确认无文档，
  实例忙或超时直接抛 `BusyError` / `SkillTimeout` 且不缓存，成功结果会缓存。
  `fn.describe()` 捕获 SKILL `describe` 输出并去除首尾空白（无输出返回 `None`），
  `fn.arglist()` 返回参数元组 `tuple`（零参数为 `()`，函数不存在抛 `FunctionNotFound`）。
- 客户端默认在首次函数发现时取得一份官方函数名列表并缓存在实例上，仅用于默认命名空间
  `IL` 的 `dir(inst.namespace().func)` / IPython 函数补全；`lazy_init=False` 会在绑定
  阶段预热该缓存。该列表只包含可点号访问的小写官方函数名，不限制实际调用范围，也不
  提供变量成员枚举。
- `ns.search_functions(pattern="")` 在本地 IL 官方函数缓存中按正则 `re.search` 过滤，
  返回排序去重的 `tuple[FunctionCall, ...]`，不发远端请求；空 pattern 匹配全部，
  需要全匹配时自行写 `^...$`。
- SKILL 语法形式（如 `foreach`、`when`）及用户宏的参数是未求值形式。用
  `FunctionCall.form(*args, **kwargs)` 构造 `SkillForm`；调用 `ns.func` 且参数含
  `SkillForm` 时，服务端执行该形式并完成语法/宏展开。形式参数接受 `skill_expr` 支持的
  所有类型：形式中的变量用 `SkillForm("x")`（参与新表达式构造），符号字面量用
  `SkillForm("'x")`，`mapcar` 这类纯符号选择符用 `Symbol("mapcar")`；活引用与
  `FunctionCall` 等按对应 SKILL 表达式运行时解析，标量按字面量注入，Python
  `list` / `tuple` / `dict` 与本地 `SkillTable` 生成 `list(...)` / table 构造表达式，
  嵌套 `SkillForm` 原样嵌入；`SkillForm("...")` 也可用于原始形式兜底。
  `SkillForm` 可用 `+ - * / // % **`、`& | ^ << >>`、`< <= > >= == !=` 与一元 `-` / `+` / `~`
  组合成新形式，也支持 `x[key]` 与 `x[start:stop:step]` 切片、`abs(x)` / `math.floor(x)` /
  `math.ceil(x)`，并保留优先级，
  例如 `(SkillForm("x") + 1) * 2` 生成 `(x + 1) * 2`；`==` / `!=` 同样生成 SKILL 表达式，
  逻辑运算不重载，需要时直接写 `SkillForm("...")`。多个源码参数，或单个字符串中的
  多段语句，会自动用 `{...}` 顺序分组并返回最后一个值，例如
  `SkillForm("x = 1", "x + 2")` 与 `SkillForm("x = 1 x + 2")` 都生成 `{x = 1 x + 2}`；
  单一原子、单个调用或已括号分组保持原样，例如 `SkillForm("x")` 仍是 `x`；
  `SkillForm` 只构造表达式，不可迭代/解包。
  选择上，构造一次已知函数/语法形式调用优先用 `fn.form(...)`；无法用单次调用表达的
  原始语法、运算符起点或多语句再用 `SkillForm(...)`，两者可互相嵌套且都不执行。
  普通调用中的 `Symbol` 仍作为符号值传递，不会切换调用模式。
  `SkillForm` 的成员访问在服务端运行时解析：`x.name` 生成
  `ycSkillConnect::FormGetAttr(x 'name)`，`x["name"]` 生成
  `ycSkillConnect::FormGetItem(x "name")`，`x[Symbol("name")]` 生成
  `ycSkillConnect::FormGetItem(x 'name)`。`FormGetAttr` 对 table 按符号键索引，对
  object、DPL 与 symbol plist 读取对应成员（分别对应 `x->name`、`getq`、`getqq`
  语义；symbol plist 的基对象需为符号值，例如 `SkillForm("'sym")` 或保存符号值的
  变量）。`FormGetItem` 对 table 按键索引（保留符号键/字符串键和默认值），对 list
  按整数下标读取（支持负索引），其他类型按属性读取；切片生成
  `ycSkillConnect::FormGetSlice(value start stop step)`，对 list 按 Python 切片语义读取，
  对 string 按 UTF-8 码点切片，省略边界传 `nil`。任意 `SkillForm` 也可调用：
  `x.method(...)` 生成 `funcall(ycSkillConnect::FormGetAttr(x 'method) ...)`；
  访问结果可继续链式嵌套。

```python
from skill_connect import Symbol, SkillForm

mapped = ns.func.foreach(
    Symbol("mapcar"),     # foreach 的映射函数选择符
    x := SkillForm("x"),  # 循环变量
    ns.var.items,         # 活引用，不展开
    # 每次迭代计算 x + 1
    x + 1,
)
```

```python
row = SkillForm("row")
names = ns.func.foreach(
    Symbol("mapcar"),
    row,
    ns.var.rows,
    row.name,  # 运行时按 row 的类型读取成员
)
```
- `inst.exec()` 是原始 SKILL 逃生口，返回 `Result`；常规操作使用结构化接口。
- 结构化调用与活引用操作继承所属 `Instance` 的 `timeout`；未配置时不设 deadline。
  `inst.exec(..., timeout=...)` 可按次覆盖。

完整类型映射与边界见 `docs/object-model.md`。

## 在 SKILL 中运行 Python

`load.il` 加载后提供以下 SKILL 接口：

- `ycSkillConnect::Executable()` 返回服务端 `run-python.sh` 的绝对路径；
- `ycSkillConnect::RunPython(path)` 用独立进程执行 Python 文件；
- `ycSkillConnect::RunPythonCode(code)` 用独立进程执行 Python 代码。

`RunPython` / `RunPythonCode` 都通过 `ycSubProcess::CreateJob` 启动并开启 verbose，
返回已启动的 `AsyncJob`；输出实时打印到 CIW，同时保留在任务的输出流中，可用
`await()`、`wait()`、`kill()` 等控制。每次调用都是独立进程，不保留 Python 状态；
`run-python.sh` 会带入安装时的解释器与 `sys.path` 快照、清理继承的 Python 环境变量
并启用 `PYTHONSAFEPATH=1`，脚本可以直接 `import skill_connect`；Python 3.11+ 下
不再隐式把脚本所在目录加入 `sys.path`。

在 `RunPython` / `RunPythonCode` 启动的脚本中，`Client.local()` 默认使用注入的当前
runtime，`client.current()` 直接返回当前 CIW 对应的 `Instance`，无需再输入实例
`code` / `label`：

```python
from skill_connect import Client

with Client.local() as client:
    with client.current() as inst:
        print(inst.code)
```

子进程环境中注入 `SKILL_CONNECT_CURRENT_CODE`、`SKILL_CONNECT_CURRENT_LABEL` 和当前
runtime 的 `SKILL_CONNECT_RUNTIME_DIR`。不在这些入口启动、或当前没有活动 Agent 时，
`client.current()` 抛 `SkillConnectError`；`current()` 也接受 `lazy_init` / `timeout`，
默认懒加载，等价于用注入的当前 `code` / `label` 调用 `client.instance(...)`；显式
`lazy_init=False` 会在绑定阶段预热。需要其他实例时仍可显式调用 `client.instance(code=...)`。

## 退出实例

`inst.close()` 只释放客户端与实例的绑定；需要让服务端 Virtuoso 正常退出时使用
`inst.exit()`：

```python
with Client.local() as client:
    inst = client.instance("7K4M-2XQ9")
    inst.exit(timeout=30.0)
```

- `inst.exit(timeout=30.0)` 通过 Agent 请求 CIW 执行 `exit()`，确认 CIW 确实退出后
  才返回 `None`；成功后实例自动关闭并从 `active_instances` 摘除，重复调用返回 `None`。
- `timeout` 是包含排队时间在内的等待上限；等待超时抛 `SkillTimeout`，不会强行杀掉 CIW，
  实例仍按原绑定保留（如果已排队但执行时已超时，EXIT 命令不会被执行）。实例已失联时抛
  `InstanceGone`；`close()` 后再调用 `exit()` 抛 `SessionGone`。等待超时时会尽力收集
  X11 诊断/截图与（headless 实例的）启动日志尾部留证，并在 `SkillTimeout` 消息中给出路径。
- local 模式只关闭目标实例的数据连接和状态，不影响同一 `LocalClient` 的其他实例；
  远程模式退出后仍保留共享 SSH/Bridge，Client 可继续绑定其他实例。

## 无头启动

服务端没有统一的 Virtuoso 启动命令，`client.headless()` 通过命令模板启动无头 CIW：

```python
from skill_connect import Client

with Client.host("eda-01", user="virtuoso-user") as client:
    with client.headless(
        "dbAccess -load {script}",
        code="7K4M2XQ9",
        label="batch-job",
        startup_timeout=60.0,
    ) as inst:
        print(inst.exec("1 + 2").value)
```

也可以把模板写入 profile，然后在 `from_config()` 得到的客户端上省略 `command`：

```toml
[profiles.lab]
transport = "ssh"
host = "eda-01"
user = "virtuoso-user"
headless_command = "dbAccess -load {script}"
```

- `{script}` 会替换为服务端安装的固定脚本
  `~/.skill-connect/server/skill/headless.il`；模板由目标机 `/bin/sh -c` 执行，`{script}`
  应作为独立 shell 参数书写，不要放进引号内。
- 模板必须让 CIW 进程在前台运行到退出；需要 `module load`、登录环境或内部 wrapper 时
  必须写进模板或 wrapper。不会自动读取 `.bashrc` / `.cshrc`，命令不可用时会以日志尾部报错。
- `headless.il` 先检查 `ycSkillConnect` 是否已存在：`virtuoso -nograph` 等通过 `.cdsinit`
  已经加载时直接复用；`dbAccess -load` 不会读 `.cdsinit`，会自动加载服务端 `load.il`。
  该文件由 `skill-connect-server install` 生成，已有安装升级后需重新执行一次安装。
- `Start` 参数由 `code`、`label`、`runtime`、`log_dir`、`log_level`、`log_max_bytes`、
  `log_code` 控制，`cwd` 指定启动进程的工作目录；`code` 省略时客户端生成 8 位 code。
  显式传入 `log_code=True/False` 会覆盖服务端配置，省略时沿用服务端配置。
  `LocalClient` 的 runtime 必须与构造 Client 时的 runtime 一致；远程模式省略时使用服务端
  Bridge 的 runtime，显式传入时必须与 Bridge 的 runtime 指向同一目录，否则启动前报错。
- 返回普通 `Instance`；`with` 退出时自动调用 `inst.exit()`。`Client.close()` 也会清理自己
  启动且尚未退出的 headless 进程，即使之前用 `inst.close()` 解除过绑定；`inst.exit()`
  优雅退出失败或超时时按进程组兜底清理，然后抛出原异常；`inst.close()` 只解除绑定，
  不终止服务端进程。
- `startup_timeout` 只限制从启动到就绪的时间；超时抛 `SkillTimeout`，进程提前退出或
  启动失败抛 `SkillConnectError`，错误包含 stdout/stderr 日志路径和尾部。启动失败保留日志，
  正常退出后清理日志。
- `timeout` 设置返回的 `Instance` 默认执行超时（默认不限制），与 `startup_timeout` 独立。

## 虚拟 GUI 启动（可选）

需要真实 GUI 窗口、截图或点击时，可用 `client.headless_gui()` 在服务端的隔离
`Xvfb` 显示上启动 GUI CIW。它与无头模式一样返回普通 `Instance`，但只有显式调用
才会查找 `Xvfb`；普通无头模式、连接和 X11 旁路不依赖虚拟显示组件。

```python
with Client.host("eda-01", user="virtuoso-user") as client:
    with client.headless_gui(
        "virtuoso",
        screen="1600x1000x24",
        # 可选；服务器没有该 WM 时省略，默认不启动窗口管理器
        window_manager="metacity --sm-disable",
    ) as inst:
        with client.x11(code=inst.code) as x11:
            shot = x11.screenshot()
            print(shot.width, shot.height)
```

- 服务端只需在显式使用此功能时有 `Xvfb`；`xvfb-run` 和 `metacity` 都不是必需依赖。
  `window_manager` 省略时没有窗口管理器（无标题栏/边框，部分模态属性可能不完整）；
  只有显式指定且命令不可用时才让本次调用失败。
- `command` 是 GUI CIW 的启动命令模板（通常为 `virtuoso` 或包含环境加载的完整命令）；
  省略时取 profile 的 `headless_gui_command`，不会误用无头模式的 `headless_command`。
  `{script}` 在该模式下可选且通常无需提供（启动脚本已由隔离的 `.cdsinit` 自动加载）；
  若出现仍会替换为服务端生成的 `headless_gui.il` 路径。
- 服务端安装会生成 `~/.skill-connect/server/run-virtual-gui.sh` 与
  `~/.skill-connect/server/skill/headless_gui.il`，升级后需重新运行
  `skill-connect-server install`。
- GUI Virtuoso 通过隔离的临时 `.cdsinit` 注入启动入口，因此命令模板在临时初始化目录中
  执行，启动脚本会先把 Virtuoso 工作目录恢复到调用方的 `cwd`；原项目目录中的 `.cdsinit`
  不参与该启动流程。命令模板不要带 `-nograph`/`-nocdsinit`，不要自行 `cd` 或依赖相对路径；
  路径参数请使用绝对路径或通过 `cwd=` 指定。
- `headless_gui` 不会自动继承原工程的 `cds.lib`；使用隔离 `cwd=` 时在服务端该目录放
  一份 `cds.lib`，用绝对路径 `INCLUDE` 原工程 `cds.lib` 即可让 PDK 与工程库可见（默认
  行为不变；`cwd` 与包含路径均为服务端路径）：

  ```text
  INCLUDE /abs/path/to/project/cds.lib
  ```

  可复制 `examples/headless_gui_cdslib.py` 生成隔离目录与 `cds.lib` 后再启动。若遗漏，
  可能在 `techBindTechFile` 处静默失败，直到后续 `dbCreatePath` 才报
  `Invalid layer/purpose`。
- `screen` 默认 `1280x800x24`（色深目前仅支持 24）；`window_manager` 接受普通命令行字符串；
  `display` 可指定固定显示编号，默认自动选择空闲编号。
- 返回的 `Instance` 由 Client/启动器托管：正常退出、超时或失败都会按
  CIW → 可选 WM → Xvfb 清理本次进程；失败信息包含日志路径和尾部。Agent 作为 CIW
  子进程继承 `DISPLAY`，因此 `client.x11(code=...)` 可直接截图与操作窗口。
- `exit_timeout`（默认 `30.0`）只在 `with` 退出时传给 `inst.exit(timeout=...)`；
  显式调用 `inst.exit(timeout=...)` 的参数语义不变。
- `headless_gui` 启动脚本设置 `envSetVal("layout" "drmSuppressSaveDialogBox" 'boolean t)`：
  退出时自动丢弃显示资源改动，不再被 `Save Display Information` 模态框阻塞。
- 退出等待超时时，先尝试通过 X11 旁路收集 `diagnose()` 文本、整屏或窗口截图和启动日志
  尾部，写到客户端临时目录并在 `SkillTimeout` 消息中给出路径，再按进程组兜底清理；
  `with` 主体无异常但退出超时时，错误信息会额外标明
  `with-block completed without error (exit/teardown timeout)`。
- 返回时 Agent 已就绪并可执行请求；GUI 窗口可能稍后才完成映射，首次截图或点击前可先用
  `x11.diagnose()` 确认目标窗口已出现。
- `skill-connect-server status` 会报告 `python-xlib`、`DISPLAY`/`XAUTHORITY`、`Xvfb`、
  `xvfb-run`、可用窗口管理器及当前 X11 配置；缺失组件只影响显式虚拟 GUI 调用。

若希望在 profile 中固定默认 GUI 启动命令：

```toml
[profiles.lab]
transport = "ssh"
host = "eda-01"
user = "virtuoso-user"
headless_gui_command = "virtuoso"
```

## 实例失联

实例在结果返回前退出时，客户端尽快得到 `INSTANCE_GONE`，不会等到请求超时。
`inst.exec()` 通过 `Result` 返回（`ok`、`error.code`、`raise_for_status()`），
结构化接口直接抛 `InstanceGone`；实例消失后不会自动重试。

## X11 诊断、截图与受控动作

CIW 被模态弹窗阻塞时，可通过 Agent 的 X11 侧路查看和操作现场，不进入 CIW 队列，也不获取 `Instance._lock`。查看与操作分开选择：

- **查看**：优先 `diagnose()` 读取窗口属性、焦点和状态；只有属性不足以判断画面内容时才 `screenshot()`。
- **操作**：优先 `close_window()` 协议事件（`WM_DELETE_WINDOW`），其次 `key()` 键盘事件，最后 `click()` 鼠标事件。

两者在循环中交替：查看事实 → 选择动作 → 再查看确认。

对话式 AI 通过同步工具调用执行长 SKILL 时，不要让单次调用一直卡在未知弹窗上：创建
`Instance` 时显式设置较短 `timeout`，把 `UncertainError`（结构化调用）或
`Result.status == "uncertain"`（`inst.exec`）当作归还控制权，输出 `request_id` 结束本次
调用；下一次调用用 `session.x11()` 查看并处置弹窗，最后用 `wait_receipt(request_id, ...)`
有界等待终态，或用 `query(request_id)` 查询当前回执。
Agent Skill 的 `references/recipes.md` 给出了完整三步示例。下面的片段演示 CIW 已阻塞时的
X11 操作：

```python
from skill_connect import Client

with Client.from_config() as client:
    session = client.sessions[0]
    with session.x11() as x11:
        dialog = x11.wait_modal(timeout=8.0)
        if dialog is not None:
            print(dialog.protocols, dialog.states)
            if "WM_DELETE_WINDOW" in dialog.protocols:
                x11.close_window(dialog)
            else:
                x11.key(dialog, "Escape")
            # 需要视觉定位按钮时才截图，再按截图内像素坐标点击：
            # shot = x11.screenshot(scope="content", window_id=dialog.window_id)
            # shot.click(x11, 54, 60)
```

- `session.x11()`（或仅有 code/label 时 `client.x11(code=..., label=...)`）返回 `X11Session`，支持 `with`；不创建 `Instance`、不触发 `official_functions`、不占用 `RemoteClient` 单活跃 Instance 名额。
- `x11.wait_modal(timeout=8.0)` 轮询 `diagnose()`，返回活动/聚焦的 viewable 模态 `WindowInfo`，超时返回 `None`。`wait_window(predicate=None, *, title=None, wm_class=None, timeout=8.0, interval=0.05)` 按 `WindowInfo` 谓词、`title` 子串或 `wm_class` 成员匹配等待 viewable 窗口；`wait_window_closed(target=None, ...)` 等待指定窗口或过滤条件不再存在 viewable 实例（仅 `x11_state == "ok"` 时可确认关闭，诊断不可用不会被当作已关闭）；`wait_until(predicate, *, timeout=8.0, interval=0.05)` 对 `Diagnosis` 做有界轮询。后三者按 `interval` 非忙等轮询，超时分别返回 `None` / `None` / `False`。
- `x11.diagnose(timeout=5.0)` 返回 `Diagnosis`：存活/队列/当前请求、X11 状态/错误、`DISPLAY`、窗口列表、活动与聚焦窗口、`hint`（`suspected_modal_dialog` / `operation_in_progress` / `None`）；窗口带 `protocols`、`states`、`fingerprint`、`title`、几何等属性。缺少 `DISPLAY` 或 `python-xlib` 时 `x11_state="unavailable"`，不抛异常。
- `x11.keys(timeout=5.0)` 返回当前 Agent X display 上基础 keymap 的 keysym 名称元组（排序、去重，例如 `Escape`、`Tab`、`Return`、`Left`、`F1`、`a`）；只读侧路，CIW 被弹窗阻塞时仍可查询，keymap 变化后重新查询即可。`key()` / `click()` 的 `modifiers=` 接受 keysym 名（如 `Shift_L`、`Control_L`）及别名 `ctrl`/`control`/`shift`/`alt`/`meta`/`super`（别名不区分大小写），在一次服务端请求内按下并逆序释放，异常路径也会清理已按下的键。
- `x11.screenshot(scope="window", window_id=None, margin=0, include_cursor=True, timeout=10.0)` 返回 `Screenshot`（`png`、尺寸、`capture_rect`、窗口矩形、光标位置、`window_fingerprint` 等，`save(path)` 保存文件）；`scope` 支持 `window`/`content`/`screen`，`margin` 向外扩展，`include_cursor` 尝试叠加鼠标指针。显式 `window_id` 必须属于当前 CIW，否则抛 `X11OwnershipMismatch` 或 `X11TargetGone`。
- `shot.click(x11, px, py, *, button="left", clicks=1, interval=0.1, timeout=5.0)` 直接按截图内像素坐标点击该截图的目标窗口，自动换算根坐标并携带截图指纹；屏幕截图没有目标窗口时抛 `ValueError`，仍可用 `x11.click()`。
- 动作接口：`click(target, x, y, *, button="left", clicks=1, interval=0.1, modifiers=(), expect_fingerprint=None, timeout=5.0)` 使用根坐标，可多击并带修饰键；`key(target, key, *, modifiers=(), expect_fingerprint=None, timeout=5.0)` 发送 keysym；`key_active(key, *, modifiers=(), timeout=5.0)` 由服务端在动作时解析当前聚焦且属于本 CIW 的窗口；`type_text(text, *, interval=0.01, timeout=10.0)` 只接受可打印 ASCII 与 `\n`/`\t`/`\b`，不支持 Unicode/IME；`scroll(target, x, y, *, direction="down", amount=3, expect_fingerprint=None, timeout=5.0)` 发送滚轮按钮 4/5/6/7；`drag(target, start, end, *, button="left", steps=12, duration=0.25, expect_fingerprint=None, timeout=5.0)` 在单请求内完成按下、分步移动和释放；`hover(target, x, y, *, duration=0.2, expect_fingerprint=None, timeout=5.0)` 移动并停留；`activate_window(target, *, timeout=5.0)` 仅发送 EWMH `_NET_ACTIVE_WINDOW`（WM 不支持时返回明确错误，不强行 `XSetInputFocus`）；`close_window(target, *, expect_fingerprint=None, timeout=5.0)` 发送 ICCCM `WM_DELETE_WINDOW` ClientMessage（要求窗口声明该协议，不要求活动/聚焦；不是强杀）。`target` 可直接传 `WindowInfo`（自动使用其 `window_id` 与 `fingerprint`，此时不得再传 `expect_fingerprint`），也可传整数 `window_id` 并显式传 `expect_fingerprint`（例如指纹来自 `shot.window_fingerprint`）。
- 服务端动作前重新校验归属、指纹、活动/聚焦与坐标范围；有时序的手势在一次 sideband 请求内完成，失败不自动重试，异常路径释放已按下的键和鼠标按钮；多击、逐字符输入、拖拽和悬停的预计时长若超过剩余 `timeout` 会在执行前返回 `X11Timeout`。`X11Session` 动作返回 `None`，仅表示事件已发送，需稍候再查看确认（优先 `diagnose()` / `wait_*`，需要画面时才 `screenshot()`）；服务端不判定动作的语义结果。MCP 的 `x11_*` 动作工具会在有界观察窗内做一次轻量属性对比并返回 `observed_change` / `verification`，但同样只是观察结果，不是语义成功判据。
- 侧路关闭/超时抛 `SessionGone`/`X11Timeout`；其余常见错误：`X11Unavailable`、`X11Disabled`、`ScreenshotTooLarge`、`X11Busy`、`X11CaptureFailed`、`X11TargetGone`、`X11OwnershipMismatch`、`X11NotActive`、`X11FingerprintMismatch`、`X11InvalidPoint`、`X11ActionFailed`。
- 服务端需安装 `skill-connect[x11]`（`python-xlib`；`full` 含全部可选依赖）；`~/.skill-connect/server/config.toml` 的 `[server]` 支持 `x11_screenshot`、`x11_screen_scope`、`x11_actions`、`x11_max_pixels`、`x11_max_bytes`。`x11_actions` 默认 `false`（模板显式写出），需要输入注入或窗口激活时设为 `true` 并重启 Agent/Bridge。不提供自动恢复、图像识别或自动重试。

## MCP 适配层（AI Agent）

`skill-connect` 附带可选的 MCP stdio 适配层，供不能直接运行 Python 的 AI 客户端调用。
它只是 `Client` / `Instance` / `Result` 的薄封装，不改变核心库语义，也不需要额外第三方依赖：

```bash
skill-connect-mcp --config /path/to/skill-connect.toml --profile eda-01
# 或
python -m skill_connect.mcp --config /path/to/skill-connect.toml
```

- 传输：MCP stdio JSON-RPC，支持当前无状态协议 `2026-07-28`（`server/discover` + 每请求 `_meta`），并兼容旧版 `initialize` 握手；stdout 只输出 JSON-RPC，日志写 stderr。`initialize` / `server/discover` 返回简短的 `instructions`。
- 目标选择：`profile` 每次调用可选，缺省用当前配置 profile；实例工具必须且只能给 `code` 或 `label` 之一；不隐式切换实例。配置路径由 `--config` / `SKILL_CONNECT_CONFIG` 或从当前目录搜索 `skill-connect.toml` 确定。
- 连接与并发：按目标实例持有独立 Client；`instance_busy` / `query_request` / `lookup_skill` / `describe_skill` 使用独立 probe Client，不被同一 Instance 上运行中的任务锁阻塞；MCP 服务用线程化分发，长调用不阻塞其他工具请求。退出时只关闭自己持有的 Client，不终止 Virtuoso/Agent。

| 类别 | 工具 | 说明 |
| --- | --- | --- |
| 基础 | `status`、`list_instances`、`instance_busy` | 连接、实例快照与 `idle`/`busy`/`unknown` 探测；`status` 把连接失败作为 `connected=false` 数据返回 |
| 发现 | `lookup_skill`、`describe_skill` | 在 IL 官方函数名缓存中按正则查找（带 `offset`/`limit` 与截断元数据）；查单函数文档，返回 `ok` / `no_document`，忙或超时返回 `BUSY` / `TIMEOUT` 错误 |
| 执行 | `skill_exec`、`query_request` | `skill_exec` 默认 60 秒执行超时（范围 1–600 秒），只返回最终 SKILL 返回值（`printf`/stdout 不采集），超时/不确定结果带 `request_id`，不自动重放；`query_request` 只查回执 |
| 长任务 | `skill_submit`、`job_status`、`job_result`、`job_close` | 后台执行 SKILL（沿用 `Client.submit` / `Job`）；`job_result` 可短时间等待并返回 `pending` 或结果；运行中不可取消/关闭 |
| X11 侧路 | `x11_diagnose`、`x11_screenshot`、`x11_keys`、`x11_wait_window`、`x11_wait_modal`、`x11_wait_window_closed`；动作：`x11_close_window`、`x11_key`、`x11_key_active`、`x11_type_text`、`x11_click`、`x11_scroll`、`x11_drag`、`x11_hover`、`x11_activate_window` | 只读诊断/截图/键名/有界等待；动作需服务端 `x11_actions=true`（默认 false），带指纹的动作需 `expect_fingerprint`，不自动重试，返回 `delivered` 与有界属性观察 `observed_change` / `verification`；`x11_click` 支持 `clicks`/`interval`/`modifiers`，`x11_key` 支持 `modifiers`；`x11_screenshot` 返回 MCP `image` 内容块（PNG base64）与结构化元数据 |

- 副作用标注：`skill_exec` / `skill_submit` 标为 `readOnlyHint=false`、`destructiveHint=true`、`idempotentHint=false`、`openWorldHint=true`；`x11_close_window` 同样为破坏性动作。工具描述与 `instructions` 说明超时不要自动重试。
- 输出限制：默认文本 64 KiB、结构化 JSON 64 KiB、列表/字典最多 200 项、嵌套深度 8、单字符串 8 KiB；超出时返回截断标记与续取提示，不返回无界数据。可用 `--max-text-bytes` / `--max-structured-bytes` / `--max-items` 调整。活引用只给有界预览与类型，不提供跨调用句柄表。
- 后台 Job 上限：MCP 进程最多保留 256 个 Job；新提交优先淘汰并 `close()` 最早的已结束 Job。256 个 Job 都仍在运行时，`skill_submit` 不启动新任务，返回 `status="busy"`、`error.code="JOB_LIMIT"`、`retryable=true` 与当前 `limit` / `running` / `pending` 计数；运行中 Job 不会被淘汰。
- 限流：默认 `skill_exec` 120 次/分钟、`skill_submit` 60、`x11_screenshot` 60、`x11_click`/`x11_key`/`x11_key_active` 240、`x11_type_text` 60、`x11_scroll`/`x11_drag`/`x11_hover`/`x11_activate_window`/`x11_close_window` 120、`x11_wait_window`/`x11_wait_modal`/`x11_wait_window_closed` 60；超限返回 `RATE_LIMITED` 与 `retry_after_ms`。可用 `--rate-limit TOOL=N` 逐项覆盖（`N=0` 关闭该项），`--no-rate-limit` 或环境变量 `SKILL_CONNECT_MCP_UNLIMITED=1` 关闭全部。
- 初版不暴露 `headless`、`exit`、`run`、`open`；`skill_exec` / `skill_submit` 可执行任意 SKILL 副作用，由 MCP 客户端按注解进行审批。

在 MCP 客户端中配置示例（按实际路径替换）：

```json
{
  "mcpServers": {
    "skill-connect": {
      "command": "skill-connect-mcp",
      "args": ["--config", "/path/to/skill-connect.toml", "--profile", "eda-01"]
    }
  }
}
```

## CLI

```bash
skill-connect sessions
skill-connect config instance use 7K4M-2XQ9
skill-connect busy
skill-connect status
```

`skill-connect.toml` 只是提供默认值的可选配置；不创建配置文件时，也可以通过
`--host`（与 `--user`）或 `--local`，以及 `--code` / `--label` 直接指定目标：

```bash
skill-connect sessions --host eda-01 --user virtuoso-user
skill-connect exec --host eda-01 --user virtuoso-user --code 7K4M-2XQ9 '1 + 2'
skill-connect exec --host 192.0.2.10 --user virtuoso-user --label 'main#123' --verbose '1 + 2'
skill-connect busy --host eda-01 --user virtuoso-user --code 7K4M-2XQ9
skill-connect run --host eda-01 --user virtuoso-user uname -a
skill-connect run --host eda-01 --user virtuoso-user -- bash -lc 'echo "$HOME"'

skill-connect sessions --local
skill-connect exec --local --code 7K4M-2XQ9 '1 + 2'
skill-connect run --local uname -a
```

`exec` 默认只输出结果本身；`--verbose` 分多行输出执行详情，`--json` 输出结构化详情
JSON。`--host` 与 `--local` 互斥，`--local` 不使用 SSH/Bridge 且不能与 `--user` 同用，
`--code` 与 `--label` 互斥；显式目标参数会绕过配置文件。`init` 创建配置；
`config profile add|list|remove|use` 管理服务器档案，
`config instance use|clear` 管理当前实例选择。
`exec` 默认不限制执行时间，需要时用 `--timeout N` 显式设置秒数。

`status` 只读取本地配置，显示生效的 profile、host、user 与实例选择，不连接服务器；
实时实例列表使用 `sessions`，实例忙闲使用 `busy`。
`sessions` 的文本行依次为 `code`、`label`、`workdir`、`origin`；`sessions --json` 的
每一项同时包含 `origin`、`client_version`、`bridge_version` 与 `agent_version`。

`run` 对应 `Client.run`，在目标机器上执行普通进程，不要求也不使用实例 code/label，
不经过 Agent 或 Virtuoso 队列。参数默认按 argv 解释；需要 shell 语法时使用
`--shell '命令字符串'`（Linux 上为服务端 `/bin/sh`），需要 Bash 时直接运行
`bash -lc '...'`。stdout/stderr 原样输出，命令退出码作为 CLI 退出码；`--timeout`、
`--cwd`、`--text`、`--encoding`、`--errors` 与 `Client.run` 同名语义一致。

各 CLI 的帮助支持中英文自适应：只读取 `$LANG`，值以 `zh` 开头时显示中文，其他或
未设置时显示英文；也可用互斥的 `--zh` / `--en` 强制指定，写在子命令前后均可。
该开关只影响帮助文本与参数解析提示，不改变命令输出及 `--json` 结构。

## 文档

`docs/deployment.md`（部署、日志与运行参数）、`docs/object-model.md`（类型映射）、
`docs/protocol.md`（协议）、`docs/lifecycle.md`（生命周期）、
`docs/leftovers.md`（已知限制）、`docs/e2e.md`（真实端到端测试）；
`examples/` 提供隔离 `cwd` 的 `cds.lib` 夹具、模态表单与复用已有会话的可运行示例。

真实端到端测试依赖外部 SSH/CIW 环境，默认跳过；复制 `.env.example` 为 `.env` 并配置后，
用 `uv run pytest --run-e2e` 触发。密码认证与 GUI 附加脚本的用法见 `docs/e2e.md`。

## License

本仓库以 [MIT License](LICENSE) 发布。
