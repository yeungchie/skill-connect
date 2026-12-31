# 端到端测试

真实链路测试默认跳过。它需要一台可 SSH 登录、能在 CIW 中加载 `skill-oo` 的 Linux 机器、
一个能 `import skill_connect` 与 `skill_oo` 的服务端 Python 解释器，以及可启动无头 CIW 的
外部命令。测试会用该解释器在远端临时目录安装隔离的 skill-connect 服务端，不依赖也不修改
用户的 `~/.skill-connect`。测试中所有由环境决定的变量都从进程环境或仓库根目录的 `.env`
读取；`.env` 已在 `.gitignore` 中，可参考 `.env.example`。

## 自动化套件

```bash
cp .env.example .env
# 填写 .env 后：
uv run pytest --run-e2e
```

不传 `--run-e2e` 时，e2e 用例只收集并跳过，不影响普通单元与本地集成测试。

### 必填配置

| 变量 | 含义 |
| --- | --- |
| `SKILL_CONNECT_E2E_HOST` | SSH destination：主机名、IP 或 `~/.ssh/config` Host 别名 |
| `SKILL_CONNECT_E2E_REMOTE_WORKDIR` | 服务端绝对工作目录，作为 CIW 的 cwd |
| `SKILL_CONNECT_E2E_CIW_COMMAND` | 启动无头 CIW 的 shell 命令模板，必须包含 `{script}` |
| `SKILL_CONNECT_E2E_SKILL_OO_LOAD` | 服务端 `skill-oo` 的 `load.il` 路径 |
| `SKILL_CONNECT_E2E_SERVER_PYTHON` | 服务端 Python 解释器绝对路径；需可 `import skill_connect` 与 `skill_oo` |

`{script}` 会替换为测试生成的 SKILL 脚本路径。命令负责启动 CIW 并保持其运行，脚本自身会加载
`skill-oo` 与 `skill-connect`，调用 `ycSkillConnect::Start(...)` 和 `Serve(...)`。例如：

```text
sh "$HOME/work/dbAccess.sh" {script}
```

`SKILL_CONNECT_E2E_SKILL_OO_LOAD` 的相对路径按 `REMOTE_WORKDIR` 解析，也可填写远端绝对路径。

### 可选配置

- `SKILL_CONNECT_E2E_USER` / `SKILL_CONNECT_E2E_PORT` / `SKILL_CONNECT_E2E_KEY` /
  `SKILL_CONNECT_E2E_KNOWN_HOSTS` / `SKILL_CONNECT_E2E_HOST_KEY_POLICY`：SSH 连接参数。
- `SKILL_CONNECT_E2E_SSH_OPTIONS`：JSON 字符串数组形式的额外 OpenSSH 参数。
- `SKILL_CONNECT_E2E_SERVER_ALIVE_INTERVAL` / `SKILL_CONNECT_E2E_SERVER_ALIVE_COUNT_MAX`：
  SSH 探活参数。
- `SKILL_CONNECT_E2E_DOC_FUNCTION` / `SKILL_CONNECT_E2E_DOC_NAMESPACE`：用于真实验证
  cdsFinder 文档查询与缓存的函数；函数未设置时只跳过该条可选断言。
- `SKILL_CONNECT_E2E_GUI_COMMAND`：可选的虚拟 GUI CIW 启动命令模板（例如 `virtuoso`）；
  配置后额外覆盖 `Client.headless_gui()` 的真实 Xvfb + GUI 窗口测试，留空时跳过该条。
- `SKILL_CONNECT_E2E_INLINE` / `SKILL_CONNECT_E2E_CHUNK`：结果内联预算与分块大小，默认使用
  较小的值以稳定覆盖大参数、大结果与分块传输。
- `SKILL_CONNECT_E2E_START_TIMEOUT` / `SKILL_CONNECT_E2E_REQUEST_TIMEOUT` /
  `SKILL_CONNECT_E2E_SERVE_SECONDS` / `SKILL_CONNECT_E2E_STOP_START_WINDOW`：等待与服务时长。
- `SKILL_CONNECT_E2E_KEEP_TEMP=1`：保留服务端临时目录并在输出中打印路径，便于排查。

测试开始时会用 `SKILL_CONNECT_E2E_SERVER_PYTHON` 在远端临时目录安装隔离的
`run-python.sh`、`server/skill/load.il`、`config.toml`、runtime、日志与生成脚本，结束时清理；
不会读取或修改用户 `~/.skill-connect` 的安装、runtime 和日志。`SKILL_CONNECT_E2E_KEEP_TEMP=1`
会保留整个隔离目录。`test_remote_server_config_fallback` 另外写入临时 `config.toml`，通过
`SKILL_CONNECT_SERVER_TOML` 覆盖隔离安装的默认配置，验证 `Start()` 省略运行参数时的回退。

覆盖范围包括：

- 真实 `Client -> SSH/OpenSSH -> run-python.sh -m skill_connect.bridge -> Agent -> CIW` 链路；
- 实例发现、实时重查、label/code 绑定、单活跃实例限制、关闭与重新绑定、`with` 生命周期；
- `Instance.exit()` 正常退出、重复调用、外部失联、排队超时、注册表/socket 回收与本地多实例隔离；
- `Client.headless()` 通过真实 `SKILL_CONNECT_E2E_CIW_COMMAND` 启动、执行、退出，以及启动失败时
  日志尾部报告、启动超时进程组回收与 runtime 对齐校验；
- `exec` 返回值与错误、超时/不确定结果及 `query`、`busy`；
- namespace 访问器、函数实例复用、官方函数补全缓存、函数文档缓存、真实 IPython 补全；
- live 列表、表、plist、DPL、SkillObject 的读写与释放、列表别名身份；
- 大参数上传、大结果读取、真实官方大列表分块、`Client.run` 文本/二进制/stdin/env/cwd/超时；
- `Client.open` / `Instance.open` 的二进制与文本文件读写、分块、seek/truncate 和错误映射；
- CLI `sessions` / `exec` / `busy` / `run`、`Start/Stop` 重启恢复、配置回退与实例失联恢复；
- 通过服务端 `run-python.sh` 执行的 `Client.local` 本地模式检查与本地 CLI。

## 附加测试：密码认证

密码认证可能导致 keyboard-interactive/MFA 或 ProxyJump 环境差异，因此单独交互执行：

```bash
uv run python tests/e2e/password_check.py
```

脚本用 `getpass` 询问密码（也可由当前进程环境显式提供 `SKILL_CONNECT_E2E_PASSWORD`），
不会把密码写入 `.env`、日志或命令行。它使用 Paramiko 验证启动、实例访问、值读写与
`Client.run`；Paramiko 不支持 ProxyJump 与交互式 MFA。

## 附加测试：GUI CIW

无头测试不能覆盖编辑态 cellview、窗口属性写回和数据库对象创建。用户先在 GUI CIW 中执行：

```lisp
load("/home/you/.skill-connect/server/skill/load.il")
ycSkillConnect::Start()
```

然后执行脚本并按其提示输入实例 code 或 label：

```bash
uv run python tests/e2e/gui_check.py \
  --lib <scratch-library> --cell <scratch-cell> --view layout \
  --layer <layer> --purpose <purpose> --window-property <property>
```

`--lib` / `--cell`、`--layer` / `--purpose`、`--window-property` 都来自用户环境，不写死在测试
代码中；不需要的附加项可省略，脚本会明确打印 `SKIP`。若 GUI 实例使用了自定义 runtime，再传
`--runtime`；否则脚本沿用服务端 `config.toml` 的默认 runtime。
