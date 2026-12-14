# skill-connect

`skill-connect` 通过本机 runtime 或 SSH 连接到 Virtuoso 用户，Bridge 把请求转发到
该用户的某个 CIW 里的 Agent，再由 Agent 交给 SKILL 执行。服务端运行时只依赖
Python 3.12+ 标准库；客户端的第三方依赖放在 `full` extra 中。

服务端依赖 Virtuoso 侧已安装并加载 `skill-oo`；skill-connect 不安装、不加载它，
缺少 `ycJson` / `ycCodec` / `ycSubProcess` / `ycDateTime` / `ycException` 时
加载 bootstrap 会直接报错。

![skill-connect 架构图](docs/img/architecture.svg)

## 服务端安装

在 Virtuoso 所在机器、以服务端用户（运行 Virtuoso 的账号）执行：

```bash
python -m pip install --user skill-connect
python -m skill_connect.server install \
  --prefix ~/.skill-connect \
  --python /path/to/python3.12
```

安装后也可以用 `skill-connect-server install ...`，与 `python -m skill_connect.server install ...` 等价。

`install` 不复制代码，也不管理版本。它只写一个解释器 entrypoint、首次创建
`server.toml`、把两个静态 shim 链接到当前源码，并打印 `load()` 行。

解释器由安装参数决定：

```bash
python -m skill_connect.server install --python /path/to/python3.12
python -m skill_connect.server install --python 3.12
python -m skill_connect.server install --uv-python 3.12
```

- `--python /path` 直接写绝对解释器路径；
- `--python 3.12` 通过 uv 解析成绝对路径；
- `--uv-python 3.12` 写入 `uv run --no-project --python 3.12 python`，由 uv 在每次启动时选择解释器；
- `--uv-python` 与 `--python` 互斥。

如果连安装器本身都无法在旧 Python 上启动：

```bash
uv run --no-project --with skill-connect --python 3.12 \
  python -m skill_connect.server install \
  --prefix ~/.skill-connect
```

安装完成后在目标 CIW 中加载：

```lisp
load("/path/to/skill-connect/src/skill_connect/assets/skill/load.il")
ycSkillConnect::Start()
```

`skill-connect-server path` 会打印当前源码对应的 `load()` 行，直接复制即可。

`load.il` 只加载定义，不会自动启动 Agent。`Start` 可带参数：

```lisp
ycSkillConnect::Start(?label "proj_a" ?code "ABCD2345" ?transport "unix")
ycSkillConnect::Stop()
```

CIW 交互模式由事件循环自动泵 IPC 回调，`Start()` 后无需额外调用。`dbAccess` 等无头
解释器在脚本返回后不会泵回调，需要显式调用 `Serve`：

```lisp
ycSkillConnect::Start()
ycSkillConnect::Serve()             ; 一直服务到 Agent 退出
ycSkillConnect::Serve(?interval 2)  ; 每 2 秒泵一次
ycSkillConnect::Serve(?timeout 60)  ; 最多服务 60 秒
```

`Serve` 循环执行 `job->wait(interval)`，只负责泵回调，不改变队列、deadline 或 busy
语义；交互式 CIW 不要调用（会阻塞命令行）。

省略 `?code` 时由 Agent 生成 8 位 code，并在启动后随 HELLO 打印；同一个 CIW
再次 `Start()` 会得到新的 code。显式指定时用 4–16 位字母或数字（可带连字符）；
同一个服务端用户下已存活的 code 不能重复使用，冲突时 Agent 报 `CODE_IN_USE`。

`?script`、`?runtime`、`?logDir` 接受 `~` 与相对路径；相对路径按 CIW 当前工作目录解析，
启动前统一转成绝对路径再交给 Agent。

日志默认写到 `~/.skill-connect/logs/<host>/<日期>/<时间>/agents/<CODE>-ciw<pid>-agent<pid>/`，
一行一个 JSON 事件；Bridge 写到同级的 `bridges/bridge-<pid>/`。`Start` 可覆盖：

```lisp
ycSkillConnect::Start(?logDir "/data/logs" ?logLevel "debug" ?logMaxBytes 52428800)
ycSkillConnect::Start(?logCode nil)  ; 不记录所有 SKILL 代码正文（EXEC 原文与 OP 生成代码）
```

`?logLevel` 取值 `debug` / `info` / `warning` / `error`，也可用环境变量
`SKILL_CONNECT_LOG_DIR`、`SKILL_CONNECT_LOG_LEVEL`、`SKILL_CONNECT_LOG_MAX_BYTES`、
`SKILL_CONNECT_LOG_CODE`。Agent 单段默认 50 MiB、Bridge 10 MiB，按 `-1`、`-2` 顺序分段，
不自动清理旧文件。日志目录不可写时只向 stderr 报警，不影响请求。
这些默认值也可以写在服务端 `server.toml` 里，优先级为命令行 > 环境变量 > `server.toml`。

查看状态：

```lisp
ycSkillConnect::Status()          ; 只读 HELLO 缓存
ycSkillConnect::Status(?live t)   ; 200 ms 内查询 Agent 队列，超时标 live=nil
ycSkillConnect::LogDir()
ycSkillConnect::LogFile()
```

常用安装参数：

- `--prefix`：安装根目录，默认 `~/.skill-connect`
- `--python`：服务端 Python 解释器路径或版本号（例如 `3.12`），不接受 `uv run ...` 命令前缀
- `--uv-python`：运行期改用 `uv run --no-project --python <版本> python`，不写死解释器路径
- `--print-ssh-hardening`：打印可选的 authorized_keys forced-command 示例；默认不打印
- `--no-group-read`：安装目录与文件仅属主可访问；默认同组可读，方便团队内排障
- `--allow-bytecode-cache`：允许 Python 在服务端源码旁写 `__pycache__`；默认禁止，源码目录只读运行

使用非默认 `--prefix` 时，需要在 CIW 启动环境和 SSH 登录环境中设置
`SKILL_CONNECT_HOME` 指向该目录。

安装目录布局：

```text
~/.skill-connect/
  server/
    server.toml
    run-python.sh
    run-agent.sh  -> <checkout>/src/skill_connect/assets/run-agent.sh
    run-bridge.sh -> <checkout>/src/skill_connect/assets/run-bridge.sh
  logs/
```

`run-agent.sh` / `run-bridge.sh` 是源码里的静态文件，`install` 只建立链接。
旧布局的 `runtime/` 不再使用，升级后可以手动删除。

安装器生成的目录/文件默认给同组读取权限：目录 `0750`、普通文件 `0640`、脚本 `0750`；
两个 shim 是源码 checkout 的链接，目标权限由 checkout 决定，`install` 不修改源文件权限。这不是安全边界，
工具不管理服务器上的组权限；如果 `$HOME` 本身不允许同组进入，组员仍然读不到这些文件，
需要由系统管理员调整 home 权限或 ACL。运行期的 socket 与实例注册表始终只对属主开放，
避免组员绕过 SSH 认证直接连接 Agent。该策略只涉及 `~/.skill-connect/server` 与日志，
不改动 `$HOME`、运行期 socket 目录或用户的其他文件。

查看状态或获取 `load()` 行：

```bash
python -m skill_connect.server status
python -m skill_connect.server path
```

服务端 `server.toml`、可选 SSH 加固和运行期目录见 `docs/deployment.md`。

## 客户端安装

```bash
uv sync --extra full
# 或
python -m pip install 'skill-connect[full]'
```

安装后 `skill-connect` 与 `python -m skill_connect` 等价。

## 客户端配置

在当前工作目录生成 `skill-connect.toml`：

```bash
skill-connect init . \
  --alias eda-01 \
  --user virtuoso-user \
  --key ~/.ssh/id_ed25519
```

生成的核心配置是：

```toml
[current]
profile = "default"
instance = ""

[profiles.default]
transport = "ssh"
alias = "eda-01"
user = "virtuoso-user"
auth = "key"
key = "~/.ssh/id_ed25519"
```

- `--alias` 表示 `~/.ssh/config` 中定义的 Host 别名，必须由 SSH 配置解析；
- `--hostname` 表示直接使用的主机名或地址，不按别名查找；
- `--alias` 与 `--hostname` 互斥，必须二选一（本机模式用 `--local`）；
- `user` 是服务端运行 Virtuoso 的账号，不是客户端用户名；
- 不传 `--key` 时使用系统 SSH 的默认密钥和 agent；
- 客户端密码认证用 `Client.by_alias(..., password=...)` 或
  `Client.by_hostname(..., password=...)`；Paramiko 默认拒绝未知主机密钥，首次连接前需要把主机加入
  `~/.ssh/known_hosts`，或显式传 `host_key_policy="auto"`；CLI 配置模板默认走公钥；
- `inline` 可写入 profile，例如 `skill-connect server add lab --inline 65536`；
- `chunk` 控制大结果/大参数的分块大小，例如 `skill-connect server add lab --chunk 131072`；
  默认 64 KiB，范围 4 KiB–512 KiB；
- `server_alive_interval` / `server_alive_count_max` 控制 SSH 探活，默认 15 秒 × 8 次
  （约 120 秒无响应即断开）；`server_alive_interval = 0` 关闭探活；
- 其余 OpenSSH 选项用 `ssh_options` 数组透传，例如
  `ssh_options = ["-o", "ProxyJump=jump.example"]`；
- 配置会从当前目录逐级向父目录查找，也可以用 `--config` 或 `SKILL_CONNECT_CONFIG` 指定。

### SSH 认证与跳板支持范围

| 连接路径 | 触发方式 | 公钥 / agent | 密码 | ProxyJump / ProxyCommand | 交互式 MFA |
| --- | --- | --- | --- | --- | --- |
| 系统 OpenSSH | 不传 `password` | 支持 | 不支持 | 支持，继承 `~/.ssh/config` 或 `ssh_options` | 不支持自动提示 |
| Paramiko | 传 `password` | 支持 | 支持 | 不支持，显式报错 | 不支持 |
| 本地 | `Client.local()` | 不涉及 | 不涉及 | 不涉及 | 不涉及 |

- 系统 SSH 固定使用 `BatchMode=yes`，不会弹出密码或 OTP 提示；需要 MFA 时，请使用不需要键盘交互的硬件密钥，或复用已在外部建立的 SSH 连接（例如 ControlMaster）。
- 密码认证走 Paramiko，不支持 `ProxyCommand` / `ProxyJump`；需要跳板时改用系统 SSH + 公钥，并在 `~/.ssh/config` 中配置。
- CLI 配置模板只生成公钥配置；`ssh_options` 目前仅在 Python API 暴露，跳板配置建议统一写在 `~/.ssh/config`。

多服务器配置：

```bash
skill-connect server add lab --alias eda-02 --user virtuoso-user
skill-connect server add box --hostname 192.0.2.10 --user virtuoso-user
skill-connect server use lab
skill-connect sessions
skill-connect instance use 7K4M-2XQ9
```

本机直连模式：

```bash
skill-connect init . --local
```

## 快速开始

```python
from skill_connect import Client

with Client.by_alias("eda-01", user="virtuoso-user") as client:
    for session in client.sessions:
        print(session.code, session.label)

    with client.instance("7K4M-2XQ9") as inst:
        point = inst.namespace.ycGeom.function.Point([1, 2])
        print(point.distanceTo(point))

        inst.namespace().variable["cfg"] = 3
        print(inst.namespace().variable.cfg)
```

客户端统一用 `Client.by_alias(...)`、`Client.by_hostname(...)`、`Client.local()`
三个入口构造，不再直接调用 `Client(...)`。
`Client` 与 `Instance` 都支持 `with`，退出时自动调用 `close()`。

非 local 的 `Client` 只有一条 SSH，同时最多绑定一个活跃 `Instance`；需要切换实例时
先 `inst.close()`，Client 会保留 SSH 供下一次绑定。需要同时操作多个远程实例时，
创建多个 `Client`。local 模式下每个实例一条本地 Agent socket，可以同时绑定多个。
`Client.active_instances` 返回当前活跃实例的 tuple 快照。

`inst.namespace` 是访问器的唯一入口：`inst.namespace()` 是默认命名空间 `IL`，
`inst.namespace.ycGeom`（等价于 `inst.namespace("ycGeom")` / `inst.namespace["ycGeom"]`）
是命名空间作用域；两者都提供 `.function` / `.variable` / `.plist` / `.dpl`。
这些访问器直接对应 SKILL 侧的活对象，不需要拼 SKILL 代码。`inst.exec` 只保留为原始
SKILL 逃生口；常规变量、函数、table、plist、DPL 和对象操作应使用上述结构化接口。
旧的 `inst.function` / `inst.variable` / `inst.plist` / `inst.dpl` 已移除。

`Result` 带回 Agent 侧的耗时拆分：`queue_ms`（排队）、`exec_ms`（SKILL 执行）、
`transfer_ms`（结果传输），`duration_ms` 为三者之和。

大结果对用户透明：列表返回 `SkillList` 活引用，读写直接作用到 SKILL 中的原列表；
切片、`copy()`、`list(...)` 等显式派生操作才返回原生 `list`。table 返回
`SkillTable` 活映射，可以直接读写 SKILL 中的原表：

```python
items = inst.namespace().variable.items
items[0] = 10
items.append(11)
print(items[0:2])  # 原生 list

cfg = inst.namespace().variable.cfg
cfg["count"] = 3  # 等价于 SKILL 里 cfg["count"] = 3
inner = cfg["nested"]
inner["x"] = 10
```

`cfg[key]` 直接对应 SKILL 的 `table[key]`：缺失时返回该 table 的默认值（默认值为 `nil`
时是 `SkillList([])`，无默认值时为 `Symbol("unbound")`），不做 Python `dict` 式的存在性
判断。`key in cfg` 才是显式的存在性检查。Python 的 `dict` 与 `SkillTable` 字面量在 SKILL
侧都还原成无默认值的 table。

需要默认值 `nil` 的 table 时，在 SKILL 侧建表再赋值：

```python
table = inst.namespace().func.makeTable("cfg", None)  # 默认值 nil 的活引用
inst.namespace().var.cfg = table  # 两者指向同一张表
```

`nil` 与空列表都是 `SkillList([])`；`bool(SkillList([]))` 为 `False`，与 SKILL 一致。
列表元素、table 项中的嵌套列表同样是 `SkillList`，可以继续写回原位置。
对非空 `SkillList` 的结构化修改会原地改写远端链表，保持其它别名的可见性；如果
操作结果会变成空表（删除最后一个元素、切片清空、`*= 0` 等）会抛 `ValueError`，
需要清空时请显式给槽位赋 `[]`。`clear()` 不提供。

不可序列化对象返回 `SkillObject`，不是快照：

```python
point = inst.namespace.ycGeom.function.Point([1, 2])
print(point.__skill__.attributes())
print(point.distanceTo(point))
```

在 IPython 等 REPL 中输入 `point.` 后按 TAB 会列出 SKILL 侧 `->?` 的属性；
属性列表按对象缓存，`point.__skill__.refresh()` 可刷新。
`point.distanceTo` 这类 funobj 可以直接用 `point.distanceTo(...)` 调用；
名字与 Python 辅助方法冲突时用 `point.__skill__.call("distanceTo", ...)`。
`repr(point)` 会实时调用 SKILL `printself`；若引用创建时判定为静态（默认
`printself` 与 `%N` 一致），则直接使用快照、不再发起远程调用。实时调用因实例忙、
断开或超时失败时回退到创建时的 `%A` 快照，并带 `*` 标记。
`point.__skill__.printself()` 可主动获取实时值；结果与快照不同时会更新快照并将对象转为动态。

## 实例失联

如果实例在结果返回前退出、被杀或连接断开，客户端会尽快得到 `INSTANCE_GONE`，
不会一直等到请求超时：

```python
result = inst.exec("exit", timeout=5.0)
result.ok  # False
result.error.code  # "INSTANCE_GONE"
result.executed  # True，表示代码可能已经执行
result.raise_for_status()  # 抛 InstanceGone
```

`inst.exec()` 仍返回 `Result`，不主动抛异常；`inst.namespace().function...` /
`inst.namespace().variable...` / `SkillObject` 操作在内部直接抛 `InstanceGone`。
实例消失后的结果不可恢复，也不会自动重试。
如果 Virtuoso 进程还活着、只是 CIW 卡住或操作耗时很长，仍按 `timeout` / `uncertain`
处理，因为这类情况无法和正常长操作可靠区分。

## CLI

```bash
skill-connect init .
skill-connect sessions
skill-connect instance use 7K4M-2XQ9
skill-connect busy
skill-connect status
skill-connect status --live
```

CLI 的 `exec` 子命令是原始 SKILL 调试入口，不作为日常 API 使用。复杂操作写 Python
脚本，直接使用 `inst.namespace().function` / `inst.namespace().variable` /
`SkillTable` 等结构化接口。
`ns.func` / `ns.var` 是 `ns.function` / `ns.variable` 的短别名，交互时更省事。

- 三个构造入口都接受 `inline=65536`，可调小/调大结果内联预算（默认 256 KiB，范围 4 KiB–(4 MiB - 64 KiB)）；
  `skill-connect server add ... --inline 65536` 可把该值写进配置；
- 三个构造入口也接受 `chunk=131072`，控制分块传输的单块大小（默认 64 KiB，范围 4 KiB–512 KiB）；
  `skill-connect server add ... --chunk 131072` 可把该值写进配置；
- 非 local：一个 Client 一条 SSH、最多一个活跃 Instance；远程切换实例时发送 `DETACH`，
  Bridge 丢弃旧 AgentLink，Client 和 SSH 保持可用；
- local：一个 Client 可以同时绑定多个 code，每个 code 一条本地 Agent socket；
- `Client.sessions` 每次重新查询；`Client.instance(code/label)` 与
  `SessionInfo.instance()` 都会在绑定前重新查询并校验当前存活实例；
- `skill-connect.toml` 由 `skill-connect init` 生成，后续在当前目录及其父目录中查找；
- 服务端不上传或安装客户端第三方依赖；客户端不上传服务端文件。

更多文档：`docs/deployment.md`、`docs/object-model.md`、`docs/protocol.md`、
`docs/lifecycle.md`、`docs/leftovers.md`。

## License

本仓库以 [MIT License](LICENSE)（MIT）发布。允许自由使用、修改、再分发与商业使用，
仅需保留版权声明与许可声明。
