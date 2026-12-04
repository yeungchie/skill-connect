# 服务端部署

## 前置条件

- 服务端用户 B 的 Python 3.12+（由服务端自己配置；客户端不传解释器）。
- 服务端运行 Linux；不把 Windows 作为服务端部署目标。
- CIW 中已加载 `skill-oo`，且 `ycJson` / `ycCodec` / `ycSubProcess` / `ycDateTime` / `ycException` 可用。
- `skill-connect` 的服务端文件只能由服务端安装，客户端不上传任何服务端文件。

## 安装

```bash
python -m pip install --user skill-connect
python -m skill_connect.server install \
  --prefix ~/.skill-connect
```

`skill-connect-server install ...` 与上面等价，两个入口都指向同一个安装器。

如果登录环境没有 3.12，可用 uv 运行安装器；也可以直接让安装器通过 uv 固定解释器：

```bash
~/.local/bin/uv run --no-project --with skill-connect --python 3.12 \
  python -m skill_connect.server install
python -m skill_connect.server install --python 3.12
```

希望运行期由 uv 选择解释器、不在脚本里写死解释器路径时：

```bash
python -m skill_connect.server install --uv-python 3.12
```

生成的 `run-agent.sh` / `run-bridge.sh` 内容形如：

```sh
exec /home/B/.local/bin/uv run --no-project --python 3.12 python "$DIR/agent.py" "$@"
```

- uv 的绝对路径在安装时确定并写死；解释器由 uv 在每次启动时解析。
- `--no-project` 必须保留，否则 CIW 工作目录中若存在 `pyproject.toml`，uv 会就地创建 `.venv`。
- 首次启动时若本机没有对应版本，uv 会自动下载；后续走 uv 缓存。
- 每次启动都会多一层 uv 进程，比直接写解释器路径略慢；uv 被移动或删除后脚本会失效。
- `--uv-python` 与 `--python` 互斥。

- `--python` 不指定时：运行安装器的解释器若是 3.12+ 就直接用它；否则找 `uv`（`$PATH`、`~/.local/bin/uv`、`$SKILL_CONNECT_UV`）并用 `uv python find 3.12` 解析出绝对路径。
- `--python 3.12` / `--python 3.13` 这类版本号用 `uv python find` 解析为绝对路径；绝对路径则直接使用。
- `--python` 只接受解释器路径或版本号，不接受 `uv run ...` 这类命令前缀；需要旧解释器启动安装器时，用 `uv run ... python -m skill_connect.server install`。
- 安装器会实际启动一次解释器校验版本，uv 托管的解释器在此时被缓存。
- 生成脚本里写的是解释器绝对路径，不使用 `uv run`，因此不会在项目或源码目录里创建 `.venv`。

安装器会：

- 把 `skill/`、`agent.py`、`bridge.py`、`protocol.py`、`errors.py` 复制到
  `~/.skill-connect/runtime/versions/<version>/`；
- 生成 `run-agent.sh` / `run-bridge.sh`，写死解释器绝对路径；
- 写入 `manifest.json` 并原子切换 `~/.skill-connect/runtime/current`；
- 默认把安装目录设为 `0750`、普通文件 `0640`、脚本 `0750`，允许同组读取；
  传入 `--no-group-read` 时改为 `0700` / `0600` / `0700`。

安装根目录布局：

```text
~/.skill-connect/
  runtime/
    versions/<version>/
    current -> versions/<version>
  logs/
```

旧布局（`~/.skill-connect/current` 与 `~/.skill-connect/versions`）不再使用；升级时重新执行
`install`，确认新目录可用后再手动删除旧目录。

`status` 与 `rollback`：

```bash
python -m skill_connect.server status
python -m skill_connect.server rollback --version 0.1.0
```

## CIW 引导

在目标 CIW 中：

```lisp
load("~/.skill-connect/runtime/current/skill/load.il")
ycSkillConnect::Start()
```

`dbAccess` 等无头解释器没有空闲事件循环，`Start()` 返回后需要
`ycSkillConnect::Serve()`（可带 `?interval` / `?timeout`）泵 Agent 的 IPC 回调；
交互式 CIW 不需要，也不要调用 `Serve`（会阻塞命令行）。

`load.il` 只加载定义，不会自动启动 Agent；需要时再调用 `Start`，可用
`?script`、`?label`、`?code`、`?transport`、`?runtime` 自定义，停止用 `Stop()`。
省略 `?code` 时由 Agent 生成 8 位 code，并在启动后随 HELLO 打印；再次 `Start()`
会得到新的 code。显式指定的 code 在同一服务端用户的存活实例之间必须唯一，
冲突时 Agent 报 `CODE_IN_USE`。

日志默认写到 `~/.skill-connect/logs/<host>/<日期>/<时间>/agents/` 与 `bridges/`；
`Start` 的 `?logDir`、`?logLevel`、`?logMaxBytes`、`?logCode` 可覆盖默认值，也可用
`SKILL_CONNECT_LOG_DIR`、`SKILL_CONNECT_LOG_LEVEL`、`SKILL_CONNECT_LOG_MAX_BYTES`、
`SKILL_CONNECT_LOG_CODE`。Agent 单段默认 50 MiB、Bridge 10 MiB，顺序分段且不自动清理。
日志目录不可写时只向 stderr 报警，不影响 Agent/Bridge 工作。

运行中可用 `ycSkillConnect::Status()` 查看缓存状态，`Status(?live t)` 在 200 ms 内查询
Agent 队列；`LogDir()` / `LogFile()` 返回当前运行的日志目录与正在写的分段。

`Start` 成功后 CIW 会打印：

```text
[skill-connect] instance ready
  code  : 7K4M-2XQ9
  label : proj_a#12345
  pid   : 12345
  dir   : /projects/proj_a
```

`code` 是选择实例的精确键；`label` 只用于人读。Agent 未停止时重新 `load()`
会保留其句柄；先执行 `ycSkillConnect::Stop()` 才能用新参数再次 `Start()`。

从源码树直接加载时，目录里没有安装器生成的 `run-agent.sh`；可先设置：

```lisp
setShellEnvVar("SKILL_CONNECT_AGENT_SCRIPT" "/path/to/run-agent.sh")
load("/path/to/skill-connect/src/skill_connect/assets/skill/load.il")
ycSkillConnect::Start()
```

未设置该变量时，bootstrap 仍使用 `load.il` 相对位置下的 `../../run-agent.sh`。

## SSH 入口

skill-connect 默认复用现有 SSH 登录：客户端在目标主机上执行
`~/.skill-connect/runtime/current/run-bridge.sh`，不需要修改 `authorized_keys` 或
`sshd` 配置。

可选加固（默认关闭）：如果确实需要把某把 key 限制为只能启动 Bridge，可以在
`authorized_keys` 中给该 key 加 forced command；它只作用于那一行对应的 key，
不要加到日常登录 key 上。安装器可用 `--print-ssh-hardening` 打印示例：

```text
command="$HOME/.skill-connect/runtime/current/run-bridge.sh",no-pty,no-port-forwarding ssh-ed25519 AAAA...
```

直连命令（开发用）：

```bash
ssh -T -q B@host ~/.skill-connect/runtime/current/run-bridge.sh
```

## 运行期 socket 目录

Agent 的 socket 与实例注册表放在：

1. `$XDG_RUNTIME_DIR/skill-connect`；
2. 否则 `/run/user/<uid>/skill-connect`；
3. 否则 `/tmp/skill-connect-<uid>`。

可用 `SKILL_CONNECT_RUNTIME_DIR` 显式覆盖该目录。

安装树默认同组可读，方便团队内互相查看版本与脚本；`--no-group-read` 可关闭。
日志功能实现后，日志目录与文件沿用同一权限策略。
工具不修改 `$HOME` 权限，如果 home 本身是 `0700`，同组用户仍然无法进入安装目录，
需要由系统管理员调整 home 权限或 ACL。

运行期的 socket 与实例注册表保持 `0700` / `0600`，只对属主开放；否则同组用户可以绕过
SSH 认证直接连接 Agent。

