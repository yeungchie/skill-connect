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
python -m pip install 'skill-connect[ssh-password]'   # SSH 密码认证
python -m pip install 'skill-connect[config]'         # CLI 编辑 skill-connect.toml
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
`client.config` 返回创建时配置快照的深拷贝（非 `from_config()` 构造的客户端为
`None`），修改返回值不影响客户端自身。

## Python 快速开始

```python
from skill_connect import Client

with Client.host("eda-01", user="virtuoso-user") as client:
    client.check_connection()  # 主动确保并校验连接

    for session in client.sessions:
        print(session.code, session.label)

    with client.instance("7K4M-2XQ9") as inst:
        point = inst.namespace.ycGeom.function.Point([1, 2])
        print(point.distanceTo(point))

        inst.namespace().variable["cfg"] = 3
        print(inst.namespace().variable.cfg)
```

构造入口是 `Client.host()`、`Client.local()`、`Client.from_config()`；
`Client` 与 `Instance` 都支持 `with`。

`Client.host()` 创建时只保存配置，不建立 SSH；
首次远程操作（`sessions`、`instance` 或其他 Client 级操作）时才懒建连。
`client.check_connection(timeout=10.0)` 可主动校验：未连接时先建连并完成握手，
再通过 `LIST` 做一次往返；成功返回 `None` 并保留连接，失败抛异常且不自动重连。

非 local 的 Client 只有一条 SSH，同时最多绑定一个活跃 Instance；切换实例前先
`inst.close()`，需要同时操作多个远程实例时创建多个 Client。local 模式下每个实例
一条本地 socket，可以同时绑定多个。

只做 X11 旁路诊断/截图时使用独立的 `client.x11(code, label=...)`；它返回
`X11Session`，不会创建 `Instance`，不触发官方函数列表初始化，也不占用活跃 Instance
名额。

`client.instance(code, label=..., lazy_init=True)`（或 `session.instance(lazy_init=True)`）
可跳过绑定阶段的初始化（当前为 IL 官方函数列表预加载），留到首次需要时再加载；
默认 `lazy_init=False` 保持原有行为。CIW 阻塞时如果只需要一个不执行 SKILL 的
`Instance` 控制句柄，可使用该参数。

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
`inst.namespace.ycGeom` 是命名空间作用域；两者都提供 `.function` / `.variable` /
`.plist` / `.dpl`，短别名为 `.func` / `.var`。

```python
ns = inst.namespace()
ns.variable.count = 3  # 普通名字可直接属性赋值
ns.variable["_ref"] = 3  # `_` 开头的名字只能用下标

ns.variable.items = [1, 2, 3]  # Python list 写入后成为 SKILL list
items = ns.variable.items  # 读回来是 SkillList 活引用
items[0] = 10
items.append(11)

ns.variable.cfg = {"count": 0}  # Python dict 写入后成为 SKILL table
cfg = ns.variable.cfg  # 读回来是 SkillTable 活映射
cfg["count"] = 3
```

- list 一律返回 `SkillList` 活引用；切片、`copy()`、`list(...)` 才返回原生 list。
  `iter(items)` 默认按页大小 1 逐元素读取；`SkillListIter(items, page_size=256)`
  可自定义分页以减少远端往返，客户端不一次拉取完整列表。
- table 返回 `SkillTable` 活映射，`tb[key]` 对应 SKILL 的 `table[key]`，缺失时按
  table 默认值返回。
- 不可序列化对象返回 `SkillObject`，属性与 funobj 按 SKILL 名字访问，支持 TAB 补全。
- `nil` 与空 list 都是 `SkillList()`。
- `_` 开头的名字保留给 Python；SKILL 侧同名变量用下标访问，例如 `ns.variable["_ref"]`。
- 命名空间通过 `inst.namespace.<ns>` / `inst.namespace(name)` 选择；绑定后的
  `ns.function` / `ns.variable` / `ns.plist` / `ns.dpl` 不接受 `NS::name` 这类跨命名空间限定名。
- 同一命名空间内函数访问对象会复用；`fn.__doc__` 按需查询 cdsFinder 文档并缓存，
  实例忙或超时返回 `None`（下次重试），用户过程与 `yc*` 函数没有 cdsFinder 文档。
- 首次创建实例时客户端会取得一份官方函数名列表并缓存在实例上，仅用于默认命名空间
  `IL` 的 `dir(inst.namespace().func)` / IPython 函数补全；该列表只包含可点号访问的
  小写官方函数名，不限制实际调用范围，也不提供变量成员枚举。
- `inst.exec()` 是原始 SKILL 逃生口，返回 `Result`；常规操作使用结构化接口。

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
  `InstanceGone`；`close()` 后再调用 `exit()` 抛 `SessionGone`。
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

## 实例失联

实例在结果返回前退出时，客户端尽快得到 `INSTANCE_GONE`，不会等到请求超时。
`inst.exec()` 通过 `Result` 返回（`ok`、`error.code`、`raise_for_status()`），
结构化接口直接抛 `InstanceGone`；实例消失后不会自动重试。

## X11 诊断与截图

当 CIW 被模态对话框或其它界面操作卡住时，可通过 Agent 的 X11 侧路读取现场，
不进入 SKILL 队列，也不获取 `Instance._lock`。因此另一个线程中的 `ns.func.xxx()`
请求或 `inst.exec()` 正在等待时，`diagnose()` / `screenshot()` 仍可调用：

```python
with client.x11("7K4M-2XQ9") as x11:   # 也支持 label="..."
    diag = x11.diagnose(timeout=5.0)
    print(diag.x11_state, diag.hint)
    for window in diag.windows:
        print(hex(window.window_id), window.title, window.client_rect, window.states)

    shot = x11.screenshot(scope="window", margin=0, include_cursor=True, timeout=10.0)
    shot.save("ciw.png")
```

- `client.x11(code=None, *, label=None)` 返回 `X11Session`；`code` / `label` 的匹配与
  `client.instance()` 一致。它只用于 X11 旁路，不创建或注册 `Instance`、不触发
  `official_functions` 初始化、不占用 `RemoteClient` 的单活跃 Instance 名额；支持
  `with` 和 `close()`。X11 能力不在 `Instance` 上提供。
- `x11.diagnose(timeout=5.0)` 返回 `Diagnosis`：包含 Agent/CIW 存活、SKILL 队列深度、
  当前请求 ID、X11 状态与错误、`DISPLAY`、当前 CIW 的顶层窗口信息、活动/焦点窗口 ID
  以及保守提示 `hint`（`suspected_modal_dialog` / `operation_in_progress` / `None`）。
  缺少 `DISPLAY` 或 `python-xlib` 时仍返回诊断对象，`x11_state="unavailable"`，不抛异常。
- `x11.screenshot(scope="window", window_id=None, margin=0, include_cursor=True, timeout=10.0)`
  返回 `Screenshot`：`png` 为完整 PNG 字节，带宽度、高度、实际裁剪矩形（根坐标）、
  客户端/frame 矩形、光标位置和采集时间；`save(path)` 直接写入文件。
- `scope` 支持 `window`（含窗口管理器边框/标题栏）、`content`（仅客户端内容区）和
  `screen`（整屏）；`margin` 向外扩展并裁剪到屏幕范围。不传 `window_id` 时优先选择
  本 CIW 的活动/聚焦窗口，否则选择最大的可见普通窗口；显式 `window_id` 必须属于当前
  CIW，否则抛 `X11OwnershipMismatch` 或 `X11TargetGone`。
- `include_cursor=True` 时尝试通过 XFIXES 叠加鼠标指针；XFIXES 不可用只跳过指针，
  不影响截图。文本光标（caret）属于应用内容，只有当前可见时才会出现在截图里。
- 侧路请求仍复用当前连接与 `request_id` 路由；关闭 X11Session/Client 会让等待中的侧路
  请求以 `SessionGone` 结束，超时抛 `X11Timeout`。X11 不可用、被配置禁用、截图过大、
  服务端正忙分别有对应异常：`X11Unavailable`、`X11Disabled`、`ScreenshotTooLarge`、
  `X11Busy`、`X11CaptureFailed`。
- 服务端需在运行 Agent 的 Python 环境中安装可选的 `x11` extra（`skill-connect[x11]`，提供
  `python-xlib`；`full` 包含全部可选依赖）；未安装时诊断降级为
  `x11_state="unavailable"`，截图抛 `X11Unavailable`。阶段一只提供只读诊断与截图，
  不提供点击/按键/自动恢复。服务端上限与开关在 `~/.skill-connect/server/config.toml`
  的 `[server]` 中配置：`x11_screenshot`（默认 `true`）、`x11_screen_scope`（默认
  `true`）、`x11_max_pixels`（默认 `16777216`）、`x11_max_bytes`（默认 `33554432`）。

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

`status` 只读取本地配置，显示生效的 profile、host、user 与实例选择，不连接服务器；
实时实例列表使用 `sessions`，实例忙闲使用 `busy`。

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
`docs/leftovers.md`（已知限制）、`docs/e2e.md`（真实端到端测试）。

真实端到端测试依赖外部 SSH/CIW 环境，默认跳过；复制 `.env.example` 为 `.env` 并配置后，
用 `uv run pytest --run-e2e` 触发。密码认证与 GUI 附加脚本的用法见 `docs/e2e.md`。

## License

本仓库以 [MIT License](LICENSE) 发布。
