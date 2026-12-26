---
name: skill-connect
description: 通过 skill-connect 的 Python API 操作运行中的 Cadence Virtuoso/CIW：发现并绑定实例、调用 SKILL 函数、读写 SKILL 变量、操作活 list/table/数据库对象、在无对应结构化 API 时执行原始 SKILL 兜底，以及使用文件、服务端命令与无头实例等现有能力。只要任务涉及用 Python 通过 skill-connect 操控 Virtuoso、CIW、cellview 或 SKILL 数据，就应使用本 skill，而不是自己拼 SSH、socket 或 exec 绕路。
---

# skill-connect 使用指南

本指南面向已经运行 `skill-connect` 的 Virtuoso CIW，只说明如何在 Python 中使用现有能力；不包含安装步骤。

## 核心模型

- `Client` 是连接入口，`Instance` 对应一个运行中的 Virtuoso CIW。同一 CIW 串行执行 SKILL 请求；`timeout` 是包含排队时间的端到端期限。
- 调用链为 Python → 本地 socket 或 SSH/Bridge → Agent → CIW。`SkillList`、`SkillTable`、`SkillObject` 等是留在 CIW 的活引用，客户端只保存代理。
- **首选原则**：常规操作一律通过 `ns.func` / `ns.var` / 活引用 / 专用方法等结构化 API 完成；`inst.exec()` 只是在没有对应结构化 API 时的最后兜底，绝不能为了调用已有函数或读写变量去拼接 SKILL 字符串。循环、条件和局部逻辑写在 Python 侧。
- 远程 `Client` 有一条 SSH，同时最多绑定一个活跃 `Instance`；需要互不影响的多个远端实例时创建多个 `Client`。本地 `Client` 可以同时绑定多个实例。
- 当前没有 X11 诊断/截图或 MCP 工具。CIW 被模态窗口堵住时，`busy()` 可能是 `unknown`，请求可能 `timeout` 或 `uncertain`；进程仍可能存活，不要假设已经死亡。

## 连接与实例选择

优先复用已有配置；不要自己解析配置文件或另开 SSH。

- 项目有 `skill-connect.toml`：`Client.from_config()`，指定档案用 `Client.from_config(profile="...")`。
- 本机同一用户：`Client.local()`。
- 远程主机：`Client.host("host", user="...")`；`host` 可以是主机名、IP 或 `~/.ssh/config` 中的 Host 别名。

```python
from skill_connect import Client

with Client.from_config() as client:          # 也可用 Client.local() 或 Client.host(...)
    client.check_connection()                 # 需要时主动校验并建立连接
    for session in client.sessions:           # 每次访问都是当前快照
        print(session.code, session.label, session.workdir)

    with client.instance("7K4M-2XQ9") as inst:
        ...
```

- `client.sessions` 返回当前存活实例的 `SessionInfo` 元组：`code`、`label`、`pid`、`workdir`、`hostname`、`agent_alive`、`ciw_alive`、`last_seen`、`agent_version`。`session.instance()` 等价于 `client.instance(session.code)`；快照放置较久时重新读取 `sessions`。
- `client.instance()` 必须显式给出 `code` 或 `label`，不会自动使用 `[current].instance`。`label` 重名会抛 `AmbiguousInstance`，改用 `code`；无匹配抛 `InstanceNotFound`。`lazy_init=True` 跳过绑定阶段初始化（当前为 IL 官方函数补全列表预加载），默认 `False` 保持原行为；CIW 阻塞时不需要执行 SKILL 的控制句柄可用它。
- `code` 不区分大小写，连字符和空格会被规范化去掉，例如 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价；直接使用 `session.code` 即可。
- `client.active_instances` 查看当前绑定。远程 `Client` 已绑定实例时再绑定另一个会抛 `InstanceAlreadyActive`，先 `inst.close()`。
- `Client` 与 `Instance` 都支持 `with`。`inst.close()` 只解除绑定，不关闭 CIW；`Client.close()` 关闭整条连接。

## 唯一入口表（优先用规范入口，避免曲线救国）

| 目标 | 规范入口 | 不要这样做 |
| --- | --- | --- |
| 连接目标 | `Client.from_config()` / `Client.local()` / `Client.host(...)` | 手读 `skill-connect.toml`、自己开 SSH |
| 查连接与实例 | `client.check_connection()`、`client.sessions`、`session.instance()`、`client.instance(code, label=...)`、`client.active_instances` | 扫描 runtime 目录或日志、发空请求探测 |
| 选命名空间 | `inst.namespace()` 是默认 `IL`；`inst.namespace("ycGeom")`、`inst.namespace.ycGeom`、`inst.namespace["ycGeom"]` 等价；`ns.func` / `ns.var` 是 `.function` / `.variable` 的短别名 | 在已绑定命名空间里写 `ns.func["ycGeom::Point"]`，或嵌套命名空间 |
| 调用 SKILL 函数 | `ns.func.name(...)` 或 `ns.func["name"](...)`；同一命名空间的函数对象会复用；SKILL `alias` 定义的名字也可直接调用 | 拼 `inst.exec("name(...)")` 字符串 |
| 发现函数 / 查文档 | `fn.__doc__` 按需查询并缓存；`dir(inst.namespace().func)` 给出 IL 官方补全名；按前缀搜索用 `inst.namespace().func.listFunctions("prefix")` | 把 `dir()` 当作全部函数范围；编造未确认的函数名或签名；用 `exec` 拼 `listFunctions`/`help` |
| 读写变量 | `ns.var.x`、`ns.var["_x"]`、`ns.var.x = ...`、`del ns.var.x`；`_is_bound(name)` / `_get(name, default)` | 用 `exec("x = ...")` 代替变量访问器 |
| 操作 list | `SkillList` 的索引/切片/方法；大列表迭代用 `SkillListIter(items, page_size=N)`；需要快照时 `copy()` / `list(items)` | 用 `exec("nth ...")` 逐个拼索引；一次性物化大列表 |
| 操作 table | `tb[key]`、`tb.symbol_key`、`tb[key] = ...`、`del tb[key]`、`key in tb`；辅助接口 `_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh` / `_release_now` | 用 `exec("assoc ...")`；混用 `tb.a` 与 `tb["a"]` |
| 访问对象 | `obj.attr`、`obj["attr"]`、`obj.__skill__`（`has` / `call` / `printself` / `attributes` / `refresh` 等）、`obj.__db__` | 用 `exec("obj->attr")`；用 `hasattr()` 判断属性是否存在 |
| plist / DPL | `ns.plist`、`ns.dpl`、`Symbol("name")`；直接在活映射上读写 | 把它们当普通 Python dict/list，或拼 `get` / `putprop` 字符串 |
| 无对应 API 的原始 SKILL | `inst.exec(code, timeout=..., queue=...)`，结果用 `Result` 检查 | 用它代替常规变量、函数、list/table/object 访问 |
| 忙闲 / 超时后续查 | `inst.busy()`；`inst.query(request_id)` | 发 `1 + 1` 探测；盲目重发可能已执行的操作 |
| 文件读写 | `client.open(path, ...)`（相对目标账号 HOME）或 `inst.open(path, ...)`（相对 Virtuoso 当前工作目录） | 用 `client.run(["cat", ...])`、base64 或手工重定向 |
| 服务端普通命令 | `client.run([...], ...)`，需要 shell 语法时 `shell=True` | 用 `inst.exec("system(...)")` 或另起 SSH |
| 启动无头 CIW | `client.headless(command, ...)`，配合 `with` 自动退出；命令模板必须包含 `{script}` | 自己拼 `load.il` 路径或直接手写启动脚本 |
| 退出 CIW | `inst.exit(timeout=...)`，仅在用户明确要求时调用 | 用 `inst.exec("exit()")` 或直接杀进程 |
| 清理绑定/连接 | `with`、`inst.close()`（仅解绑）、`client.close()`；引用可由 GC 回收，必要时 `obj.release()` / `with obj:` | 用 `exec` 清 SKILL 侧状态 |

## Result、忙闲与错误处理

- `inst.exec()` 返回 `Result`，不会自动抛业务异常。先看 `result.ok` 或 `status`：`ok` / `error` / `busy` / `timeout` / `uncertain` / `rejected`；需要异常时调用 `result.raise_for_status()`。
  - 关键字段：`value`、`error`（`code`、`message`、`details`、`retryable`）、`request_id`、`executed`、`retryable`、耗时字段、`chunked`。
- 结构化访问器失败时直接抛异常；统一从 `skill_connect.errors` 捕获 `SkillConnectError` 及其子类。
- `timeout` 包含排队时间。`queue=True`（默认）等待队列；`queue=False` 在队列非空或 CIW 不空闲时快速返回 `busy`。Agent 队列有容量上限。
- 先看 `status` 和 `executed`：`timeout` 且 `executed=False` 表示 deadline 前未执行（可在确认后显式重发）；`uncertain`（通常 `executed=True`）表示已投递但结果未知，绝不能自动重试，应先 `inst.query(request_id)` 查询迟到回执。回执只由 Agent 保存在内存中（约 10 分钟、每实例最多 100 条），Agent 重启即丢失；当前没有阻塞 `wait` 或取消已投递给 CIW 的在途请求的能力。`query` 仍不确定时按合理间隔有限次轮询；超过保留期或返回 `RECEIPT_NOT_FOUND` 仍未知时，把 `request_id` 报告给用户，不要重发。
- `inst.busy()` 返回 `BusyStatus(state, queue_depth, running_request, waited_ms)`；`state` 为 `idle` / `busy` / `unknown`。`unknown` 表示 CIW 未在探测时限内响应，不代表进程已退出。
- `INSTANCE_GONE` / `InstanceGone`：CIW 或 Agent 已失联；`exec()` 在 `Result` 中给出错误码，结构化接口直接抛异常，不会自动重绑或重试。
- 详见 `references/reliability.md` 与 `references/troubleshooting.md`。

## 活引用与常见陷阱

先分清“活引用”和“快照”：

- `nil` 与空 list 都映射为 `SkillList()`，不是 `None`；空 list 为假值。判断变量是否绑定用 `ns.var._is_bound("x")` 或 `_get(default)`。
- `SkillList`：
  - 是活引用，不是 `list` 子类；`items[0]`、`len(items)`、赋值和原地方法都会访问远端。
  - 切片、`copy()`、`list(items)`、`+`、`*` 返回原生 `list`，但嵌套元素仍可能是 `SkillList`。
  - 没有 `clear()`；非空链表原地改成空会抛 `ValueError`，要清空请给槽位赋 `[]`。若多个变量共享同一链表，给一个槽位赋 `[]` 只会断开该槽位，其他变量仍指向旧链表。
  - `iter(items)` 默认页大小为 1；大列表用 `SkillListIter(items, page_size=N)`；`sort()` 会先物化整表再写回，期间远端变化可能被覆盖。
  - `repr(items)` 是服务端按 SKILL 风格截断的显示文本，不能作为数据来源。
- `SkillTable`：
  - 活映射；`tb.a` 使用 SKILL symbol key，`tb["a"]` 使用 string key，两者不是同一个 key。
  - 缺键返回表的默认值：默认 `nil` 时得到 `SkillList()`；没有默认值时得到 `Symbol("unbound")`。用 `key in tb` 判断存在性（当前实现 O(n)）；`_get(key, default)` 是存在性读取，缺失时返回传入的 `default`，不返回表默认值。
  - 辅助接口以下划线开头：`_get` / `_keys` / `_values` / `_items` / `_to_entries` / `_to_dict` / `_refresh`；`_release_now()` 或 `with tb:` 可提前释放引用。`del tb[key]` 删除 key，赋 `None` 只把值改成 nil。
  - Python 直接构造的 `SkillTable([(Symbol("k"), v), ...])` 传给 SKILL 时会创建新 table，没有默认值；需要默认值时在 SKILL 侧建表（如 `ns.func.makeTable(...)`）。
- `SkillObject`：
  - 是 CIW 中的真实对象；`obj.attr` / `obj["attr"]` 对应 SKILL 属性访问。
  - 代理辅助操作统一放在 `obj.__skill__`（`attributes()`、`attribute_pairs()`、`has()`、`get()`、`set()`、`call()`、`printself()`、`refresh()`、`release()`），避免遮蔽同名 SKILL 属性；数据库对象用 `obj.__db__` 读写 `~>` 属性。
  - funobj 和已绑定 symbol 可以直接调用；与辅助方法冲突时用 `obj.__skill__.call("name", ...)`。
  - 判断属性存在性用 `obj.__skill__.has("name")`，不要依赖 `hasattr()`；`repr(obj)` 可能发起远端 `printself`，失败会回退到创建时快照并带 `*`。
- `SkillPlist` / `DPL` / `Symbol`：`ns.plist` 与 `ns.dpl` 是活映射/活 DPL；DPL 变量不存在或结构非法会报错；属性名以下划线开头时用下标或 `Symbol`。
- 完整类型映射与边界见 `references/values.md`。

## 常用操作配方

- 当前 cellview：`cv = inst.namespace().func.geGetEditCellView()`；数据库属性用 `cv.__db__.cellName`、`cv.__db__.libName`、`cv.__db__.viewName` 读取。
- 创建/删除对象：`rect = ns.func.dbCreateRect(cv, ["MET1", "drawing"], [[0, 0], [1, 1]])`；`ns.func.dbDeleteObject(rect)`。
- 对象方法：`ns.ycGeom.func.Point([3, 4]).distanceTo(ns.ycGeom.func.Point([0, 0]))`。
- 更多连接、cellview、对象、list/table、文件、`run`、`headless` 示例见 `references/recipes.md`。

## 参考文档

- `references/api.md`：`Client`、`Instance`、`Result`、`SessionInfo`、`BusyStatus` 与异常的精简签名速查。
- `references/values.md`：SKILL ↔ Python 类型映射、命名空间与活引用完整语义。
- `references/reliability.md`：队列、超时、不确定结果、回执、断线、生命周期与 headless 细节。
- `references/recipes.md`：按当前 API 核对的操作示例。
- `references/troubleshooting.md`：常见错误、日志定位、已知限制与版本问题。
