# API 用法示例

以下为公开 API 的使用示例，不是固定流程；示例中的 SKILL 函数名与变量名为占位符，实际名称通过函数发现接口获取。连接方式可替换为 `Client.from_config()`、`Client.local()` 或 `Client.host(...)`。

## 连接、发现实例并绑定

```python
from skill_connect import Client

with Client.from_config() as client:
    client.check_connection()

    sessions = client.sessions
    for session in sessions:
        print(session.code, session.label, session.workdir)

    with sessions[0].instance() as inst:  # 多实例时选择对应 session
        ns = inst.namespace()
        print(ns.name)  # "IL"
```

- `sessions` 每次读取都是当前快照；`session.instance()` 等价于 `client.instance(session.code)`；已知 `code` / `label` 也可直接调用 `client.instance(code, label=...)`。
- `session.origin` 为 `manual` / `headless` / `headless_gui` / `unknown`；读取 `sessions` 只做只读观察，不会终止任何实例；不要自动清理不属于当前 Client 的会话。
- 远程 Client 同时只能绑定一个活跃实例；绑定另一个前需 `inst.close()`。多个远程实例使用多个 Client。
- `code` 不区分大小写，连字符和空格会被忽略；下面示例中的 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价。

## 复用已有会话（warm-start）

已有运行中的 Virtuoso 时直接复用，不要重复调用 `headless_gui`：

```python
from skill_connect import Client, SkillConnectError

with Client.from_config() as client:
    session = next((item for item in client.sessions if item.label == "gui#123"), None)
    if session is None:
        raise SkillConnectError("no running session matched")
    with session.instance() as inst:
        print(inst.exec("1 + 2").value)
```

进程内需要连续执行多次调试时，启动一次 `headless_gui` 并复用同一个实例：

```python
with Client.from_config() as client:
    with client.headless_gui("virtuoso") as inst:
        for code in ["1 + 2", "3 + 4"]:
            inst.exec(code).raise_for_status()
```

- 跨进程不提供常驻 warm-start 守护进程或显示池；`headless_gui` 每次调用都是一次新的隔离显示会话，退出后不保留。
- 进程内测试复用单个实例即可避免每轮冷启动；需要复用时先查 `client.sessions`，没有才启动。可运行示例见 `examples/reuse_session.py`。
- 不自动终止 `origin == "headless_gui"` 的残留会话；确认属于自己启动的进程后，按正常流程显式 `inst.exit()` 或结束对应进程。

## RunPython 中连接当前实例

在 SKILL 中通过 `ycSkillConnect::RunPython` / `RunPythonCode` 启动的脚本，直接连接当前 CIW 的实例，不需要再复制实例 code：

```python
from skill_connect import Client

with Client.local() as client:
    with client.current() as inst:
        print(inst.code)
```

- `client.current()` 按 RunPython 注入的当前实例信息调用 `instance()` 并返回 `Instance`；`Client.local()` 默认使用注入的 runtime。
- `current()` 接受 `lazy_init` / `timeout`，与 `client.instance()` 同名参数一致；需要其他实例时仍用 `client.instance(code=...)`。
- 只在有活动 Agent 的 `RunPython` / `RunPythonCode` 子进程中可用，其他环境调用抛 `SkillConnectError`。

## 调用函数、读写变量与访问属性（占位名）

以下 SKILL 函数名与变量名为占位符；实际名称通过后文“函数发现与文档”接口获取。

```python
ns = inst.namespace()  # 默认 IL；其他命名空间：inst.namespace("SomeNamespace")

# 等价于 ns.func["some_skill_function"]；fn(1, 2) 返回 SKILL 值或抛异常
# 关键字参数 fn(name=value) 对应 SKILL 的 ?name
fn = ns.func.some_skill_function
value = fn(1, 2)
# 写入可传 Python 标量 / 列表 / 活引用；读取未绑定抛 UnboundVariable
ns.var.some_variable = value
read_back = ns.var.some_variable
del ns.var.some_variable
if ns.var._is_bound("some_variable"):
    ...
```

- 同一命名空间的函数对象复用：`ns.func.foo is ns.func["foo"]`；命名空间从 `inst.namespace` 选择，不支持限定名。
- 变量别名：`ns.var.b = ns.var.a` 保留活引用关系；`[*x]`、切片、`to_list()` 产生 Python 侧快照。
- 普通 SKILL 属性 / 方法用 `obj.attr` / `obj["attr"]`；数据库对象的 `~>` 属性用 `obj.__db__.attr`；`->` 属性存在性由 `obj.__skill__.has("attr")` 返回；`obj.__skill__.attributes()` 列出已知属性。
- `hasattr()` 对 SKILL 属性不可靠；`repr(obj)` 可能触发远端 `printself`，失败时回退到创建时快照并带 `*`。

## `SkillList` 读写、迭代与批量

```python
from skill_connect import SkillListIter

ns.var.sc_items = [1, 2, 3, 4, 5]
items = ns.var.sc_items

items[0] = 10
items.append(6)
items[1:3] = [20, 30]

print(items[0], items[-1], len(items))
print(items[1:4])  # 原生 list 切片

# to_list() 返回原生外层 list 快照；deep=True 递归转换嵌套列表
print(items.to_list())
print(items.to_list(deep=True))

for value in SkillListIter(items, page_size=256):
    print(value)
```

- `iter(items)`/`list(items)` 默认按服务端字节预算动态分页；固定页大小用 `SkillListIter(items, page_size=256)`，需要逐元素实时可见时用 `page_size=1`。
- `to_list()` 返回原生外层 list（嵌套元素仍是活 `SkillList`）；`to_list(deep=True)` 递归转换嵌套列表，对象/table 仍保持活引用。大数据逐页处理用 `SkillListIter(..., deep=True)`。
- `items.sort()`、`reverse()` 等原地操作保持链表头身份；非空链表原地改空会抛 `ValueError`，给槽位赋 `[]` 会断开该槽位与旧链表的关联。
- SKILL 的 `nil` 与空 list 同值：`inst.exec("nil").value` 与 `inst.exec("list()").value` 都是 `SkillList()`（不是 `None`）；判空用 `not value` / `value.to_list() == []`。`x in items` 按元素 `equal` membership 判断，不是子串或模式匹配。

## 在 SKILL 代码中使用活引用（占位名）

`skill_expr(obj)` 生成可直接拼入 `inst.exec(...)` 的 SKILL 表达式；执行时来源活对象需存活。

```python
from skill_connect import skill_expr

# 变量槽位 → 变量路径表达式；some_skill_function 为占位名
expr = skill_expr(ns.var.some_list)
result = inst.exec(f"some_skill_function({expr})")
result.raise_for_status()
```

- `skill_expr` 支持 `SkillList` / `SkillTable`（含本地字面量）/ `SkillObject` / `DPL` / `SkillPlist` / `FunctionCall` / `SkillForm`、Python `list` / `tuple` / `dict` 与 `None` / `bool` / `int` / `float` / `str` / `Symbol`。
- 变量槽位的 `SkillList` 生成变量路径表达式；其他有宿主位置的列表为 `LocValue`；无宿主列表及 `SkillTable` / `SkillObject` 为 `RefValue`。
- 一段 SKILL 代码里可以完成循环、过滤或批量处理；返回的大量数据可通过 `SkillList` / `SkillListIter` 读取或保持为活引用。
- 执行前保持来源活对象存活；`$ref` 表达式在 `release()`、对象回收或会话关闭后失效。

## 语法形式与宏调用

`foreach` / `setof` / `when` 等是 SKILL 语法形式（`getd` 返回 `(syntax:...)`）；`defmacro` 定义的用户宏也走同一路径。它们接收未求值形式；用 `.form(...)` 构造形式，不要让普通值调用代替：

```python
from skill_connect import Symbol, SkillForm

ns.func.foreach(
    Symbol("mapcar"),
    x := SkillForm("x"),
    ns.var.some_list,
    x + 1,
)
```

```python
from skill_connect import Symbol, SkillForm

ns.func.foreach(
    Symbol("mapcar"),
    row := SkillForm("row"),
    ns.var.some_rows,
    row.name,
)
```

- `FunctionCall.form(...)` 不发请求，返回 `SkillForm`；`ns.func` 调用中出现 `SkillForm` 时走形式调用。
- 选择规则：构造某个 SKILL 函数/语法形式的一次调用时优先用 `fn.form(...)`（自动处理命名空间、参数转换与关键字参数）；只有无法用单次调用表达的原始语法（赋值、属性访问 `obj->attr`、`'symbol`、运算符起点、多语句 `{}` 等）才直接写 `SkillForm(...)`。两者可互相嵌套，且都不执行。
- `foreach` / `setof` / `when` 等属于 SKILL 语法形式（`getd` 返回 `(syntax:...)`），`defmacro` 用户宏也通过同一路径执行。
- 形式参数接受 `skill_expr` 支持的所有类型：形式中的变量用 `SkillForm("x")`（参与新表达式构造），符号字面量用 `SkillForm("'x")`，`mapcar` 这类纯符号选择符用 `Symbol("mapcar")`；活引用与 `FunctionCall` 等不物化；Python `list` / `tuple` 生成 `list(...)`，`dict` 与本地 `SkillTable` 生成 table 构造表达式；原始代码用 `SkillForm("...")` 兜底。
- `SkillForm` 可用 `+ - * / // % **`、`& | ^ << >>`、`< <= > >= == !=` 与一元 `-` / `+` / `~` 组合成新形式并自动保留优先级，也支持 `x[key]` 与 `x[start:stop:step]` 切片、`abs(x)` / `math.floor(x)` / `math.ceil(x)`，例如 `(SkillForm("x") + 1) * 2`；传多个源码参数或单字符串多语句会用 `{...}` 顺序分组，单一原子/调用/已括号分组保持原样；`==` / `!=` 同样生成 SKILL 表达式，逻辑运算直接写原始 `SkillForm("...")`。
- `SkillForm` 成员访问与切片自动在服务端运行时解析：`x.name` 生成 `ycSkillConnect::FormGetAttr(x 'name)`，`x["name"]` 生成 `ycSkillConnect::FormGetItem(x "name")`，`x[start:stop:step]` 生成 `ycSkillConnect::FormGetSlice(x start stop step)`；`FormGetAttr` 对 table 按符号键索引，对 object、DPL、symbol plist 读取成员（symbol plist 的基对象需为符号值，如 `SkillForm("'sym")` 或保存符号值的变量）；`FormGetItem` 对 table 按键索引（保留符号键/字符串键和默认值），对 list 按整数下标读取（支持负索引），其他类型按属性读取；`FormGetSlice` 对 list 按 Python 切片语义读取，对 string 按 UTF-8 码点切片，省略边界传 `nil`。任意 `SkillForm` 可调用：`x.method(...)` 生成 `funcall(ycSkillConnect::FormGetAttr(x 'method) ...)`；访问结果可链式嵌套，无需指定类型。
- 高性能场景把多步操作、循环或条件合并到一个 `SkillForm`，通过一次形式调用在服务端完成，避免 Python 侧逐元素多次远端请求。

## `SkillTable` 与默认值

```python
from skill_connect import Symbol, SkillTable

ns = inst.namespace()
tb = ns.var.some_table     # 已有 SKILL table 的活引用
print(tb["missing"])       # 表默认值；默认 nil 时为 SkillList()
tb["some_key"] = [10, 20]  # 写入 string key
tb["some_key"][1] = 99
assert tb._get("missing", "fallback") == "fallback"  # _get 缺失时返回传入的默认参数

local = SkillTable([(Symbol("count"), 3), ("note", "created from Python")])
ns.var.some_local_table = local  # 写入时创建新的 SKILL table（无默认值）
```

- `tb.a` 是 symbol key，`tb["a"]` 是 string key，两者不是同一个 key。
- 缺键返回 table 默认值；默认 nil 时为 `SkillList()`，无默认值时为 `Symbol("unbound")`；`key in tb` 判断存在性。
- `del tb[key]` 删除 key；`tb[key] = None` 只把值设为 nil；需要带默认值的新 table 时，在 SKILL 侧创建后赋值。

## plist 与 DPL

```python
ns = inst.namespace()
plist = ns.plist(Symbol("some_plist"))  # 已有 plist 变量
print(plist.x, plist["y"])
plist.x = 30

dpl = ns.dpl.some_dpl  # 已有合法 DPL 变量
print(dpl.x, dpl["y"])
dpl.x = 15
```

- plist / DPL 属性名是 SKILL symbol；以下划线开头的属性用 `d["_x"]` 或 `Symbol`。
- `ns.dpl` 首次读取时校验变量已绑定且为合法 DPL；变量不存在抛 `UnboundVariable`，结构非法抛 `DPLFormatError`。

## 执行原始 SKILL 代码

```python
result = inst.exec("some_skill_expression", timeout=10.0)
result.raise_for_status()
print(result.value)
```

- `inst.exec(code)` 执行 SKILL 代码并返回 `Result`；`wrap=True`（默认）自动包 `progn(...)`，`wrap=False` 原样发送。
- 结果 `uncertain` 时可用 `inst.query(result.request_id)` 查询迟到回执，不会重放请求。

## 函数发现与文档

```python
ns = inst.namespace()

# 本地 IL 官方函数补全缓存（不发远端请求）
for fn in ns.search_functions("pattern"):
    print(fn, fn.help())
print("some_function" in dir(ns.func))

# 缓存之外 / 完整列表：SKILL 侧函数
from skill_connect import SkillListIter
live_names = ns.func.listFunctions("prefix")
for name in SkillListIter(live_names, page_size=200):
    print(name)

# 单个函数文档与参数（函数名用查到的实际名称）
fn = ns.func.some_skill_function
print(fn.help())      # 与 fn.__doc__ 相同；无文档 / 忙 / 超时可能为 None
print(fn.describe())  # SKILL describe 输出，可能为 None
print(fn.arglist())   # tuple[Symbol | str, ...]
```

- `ns.search_functions(pattern)` 只查本地 IL 官方函数补全缓存，按正则 `re.search` 匹配，返回排序去重的 `tuple[FunctionCall, ...]`；空 pattern 匹配全部；仅默认 `IL` 命名空间可用，其他命名空间抛 `ValueError`。
- `dir(ns.func)` 列出同一缓存；缓存只用于发现候选，不代表完整函数范围，函数是否存在以实际调用为准。
- `fn.help()` / `fn.__doc__` 按需查询并缓存 cdsFinder 文档；忙或超时返回 `None` 且不缓存；确认无文档（含用户自定义函数等）后缓存 `None`。需要区分忙/超时与确认无文档时用 `fn.document()`。
- `fn.describe()` 捕获 SKILL `describe` 输出并去除首尾空白，无输出返回 `None`；`fn.arglist()` 返回参数元组（元素为 `Symbol` 或字符串，零参数为 `()`，函数不存在抛 `FunctionNotFound`）。
- 需要完整搜索时用 `ns.func.listFunctions("prefix")`；返回活列表，大结果集可用 `SkillListIter(..., page_size=N)` 或 `to_list()`。

## 文件、服务端命令与无头实例

```python
with Client.host("eda-01", user="virtuoso-user") as client:
    with client.instance("7K4M-2XQ9") as inst:
        with client.open("notes.txt", "w", encoding="utf-8") as fh:
            fh.write("hello\n")  # 相对目标账号 HOME

        with inst.open("result.txt", "w", encoding="utf-8") as fh:
            fh.write("from Virtuoso cwd\n")  # 相对 Virtuoso 当前工作目录

    print(client.run(["uname", "-a"], text=True).stdout)
    print(client.run("ls -l | grep foo", shell=True, text=True, timeout=5.0).stdout)

    with client.headless(
        "<virtuoso-launcher> {script}",
        code="7K4M-2XQ9",
        label="batch-job",
        startup_timeout=60.0,
    ) as headless:
        print(headless.exec("1 + 2").value)
```

- `Client.open()` / `Client.run()` 不经过 CIW 队列；`Instance.open()` 的相对路径会查询一次 Virtuoso 当前工作目录。
- 需要真实 GUI 窗口时，把 `client.headless(...)` 换成 `client.headless_gui("virtuoso", screen="1600x1000x24", window_manager=None)`；`window_manager` 可选，服务器只有安装相应命令（如 `metacity`）时才填写。它会为 GUI 会话生成隔离的启动入口并把工作目录恢复到 `cwd`；返回的 `Instance` 配合 `client.x11(code=...)` 截图和点击。

### 隔离 `cwd` 的 `cds.lib` 夹具

`headless_gui(cwd=...)` 不会自动继承原项目的 `cds.lib`。在服务端隔离目录放置一份 `cds.lib`，以绝对路径 `INCLUDE` 原工程 `cds.lib`；Cadence 会按原文件位置继续解析其中的相对路径，PDK 与工程库即可见。`cwd` 与以下路径都是服务端路径，远程 Client 通过 `Client.run`/`Client.open` 操作目标机：

```text
INCLUDE /abs/path/to/project/cds.lib
```

```python
def prepare_isolated_cwd(client, workdir, project_dir):
    target = workdir.rstrip("/") or "/"
    source = f"{project_dir.rstrip('/') or '/'}/cds.lib"
    client.run(["mkdir", "-p", target], check=True)
    with client.open(f"{target}/cds.lib", "w", encoding="utf-8") as handle:
        handle.write(f"INCLUDE {source}\n")
    return target
```

- 这是夹具模板，不改变 `headless_gui` 默认行为；没有 `cds.lib` 时可能在 `techBindTechFile` 处静默失败，直到后续 `dbCreatePath` 才报 `Invalid layer/purpose`。
- 可运行示例见 `examples/headless_gui_cdslib.py`。

## X11 侧路

`session.x11()`（或 `client.x11(...)`）返回独立的 `X11Session`，不获取 `Instance._lock`、不进入 CIW 队列，CIW 被模态弹窗阻塞时仍可用。

```python
with session.x11() as x11:
    diag = x11.diagnose()
    print(diag.x11_state, diag.hint, diag.active_window_id)
    for window in diag.windows:
        print(window.window_id, window.title, window.wm_class, window.protocols)
    dialog = diag.windows[0]

    shot = x11.screenshot(scope="window", window_id=..., include_cursor=True)
    shot.save("window.png")

    x11.key(dialog, "Escape")
    x11.click(dialog, x, y, button="left")
    x11.close_window(dialog)
```

- `wait_modal(timeout=8.0)` 轮询 `diagnose()` 返回活动 / 聚焦的模态 `WindowInfo` 或 `None`；等指定窗口用 `wait_window(title=..., wm_class=...)`，等窗口消失用 `wait_window_closed(...)`，自定义诊断条件用 `wait_until(predicate, timeout=..., interval=...)`；超时返回 `None` / `None` / `False`。`keys(timeout=5.0)` 返回当前 keymap 基础键名；`diagnose()` 返回 `Diagnosis`（字段见 `api.md`）。
- `WindowInfo` 含 `window_id`、`frame_window_id`、`title`、`wm_class`、`pid`、`client_rect`、`frame_rect`、`window_types`、`states`、`transient_for`、`resource_base`、`viewable`、`active`、`focused`、`modal`、`fingerprint`、`protocols`。`Diagnosis.windows` 仅含归属当前 CIW 的顶层窗口；`title` 等属性可能不包含提示正文或按钮文字。
- `screenshot()` 返回 `Screenshot`（`png`、`capture_rect`、`window_fingerprint` 等；`save(path)` 保存 PNG），仅提供像素图像，不做 OCR 或语义识别；`shot.click(x11, px, py)` 按截图内像素坐标点击。
- 动作接口：`close_window(target, *, expect_fingerprint=None)` 发送 `WM_DELETE_WINDOW` ClientMessage（窗口需声明该协议）；`key(target, key, *, modifiers=(), expect_fingerprint=None)` 注入 keysym，`modifiers` 接受 keysym 名及 `ctrl`/`shift`/`alt`/`meta`/`super` 别名；`key_active(key, *, modifiers=())` 作用于当前聚焦的 CIW 窗口；`click(target, x, y, *, button="left", clicks=1, interval=0.1, modifiers=(), expect_fingerprint=None)` 按屏幕根坐标点击并可多击；`type_text(text, *, interval=0.01)` 向当前聚焦窗口输入可打印 ASCII 与 `\n`/`\t`/`\b`（无 Unicode/IME）；`scroll(target, x, y, *, direction="down", amount=3, expect_fingerprint=None)`、`drag(target, start, end, ...)`、`hover(target, x, y, *, duration=0.2, expect_fingerprint=None)` 按根坐标在单请求内完成；`activate_window(target)` 只发 EWMH `_NET_ACTIVE_WINDOW`。`target` 可传 `WindowInfo`（自动使用 `window_id` 与 `fingerprint`，不得再传 `expect_fingerprint`），或传整数 `window_id` 并显式传 `expect_fingerprint`。服务端需显式开启 `x11_actions=true`（默认 `false`），并重新校验归属、指纹、状态与范围，失败抛出对应 `X11*` 异常且不重试；动作异步生效，可再用 `diagnose()` / `wait_*()` / `screenshot()` 观察。`close_window()` 不等价于 OK/Yes 等语义按钮。
- 截图坐标换算：`root_x = capture_rect[0] + px`、`root_y = capture_rect[1] + py`。
- CIW 可能已阻塞时，`session.instance()` 默认懒加载，不会在绑定阶段进入 CIW 队列；`ns.func` 结构化调用抛异常，`inst.exec` 返回 `Result`。

## 后台 Job 与 X11 并行

`client.submit(fn, *args, **kwargs)` 在当前进程的后台线程执行 `fn` 并立即返回 `Job`。示例：

```python
def work(inst):
    inst.exec("step1()")
    value = inst.namespace().func.some_blocking_function()
    inst.exec("step3()")
    return value

job = client.submit(work, inst)

with session.x11() as x11:
    dialog = x11.wait_modal(timeout=8.0)
    if dialog is not None:
        # 示例：查看窗口属性后发送关闭请求；实际动作按窗口内容决定
        if "WM_DELETE_WINDOW" in dialog.protocols:
            x11.close_window(dialog)
        else:
            x11.key(dialog, "Escape")

if job.wait(2.0):
    print(job.result())
else:
    print(job.job_id, job.status().state)
```

- `job.wait(timeout)` / `job.result(timeout)` 超时只结束本地等待，不取消任务。
- `Job` 只存在于当前进程，必须保持 `Client` / `Instance` 会话存活；没有取消接口，`job.close()` 仅在结束后释放结果与活引用。
- `Instance` 锁在阻塞期间由该 Job 的 SKILL 调用持有，同一 Instance 的普通 SKILL 请求与 `busy()` / `query()` 会等待；同一 Instance 的多个 Job 共享该锁。
- 结果中的活引用仍属于原会话；MCP 适配层用常驻进程的 `skill_submit` / `job_*` 工具持有并释放 Job。

## 模态表单自动化

需要让 Python 后台执行 SKILL，同时在 CIW 被模态表单阻塞时通过 X11 侧路处理弹窗时，使用
`client.submit(inst.exec, code)` 保留原请求，在另一线程/当前线程查看并执行显式动作，最后
用 `job.result()` 取回原结果。不新增一键式专用 API，也不对未知弹窗做自动猜测或自动重放；
服务端需显式开启 `x11_actions=true`：

```python
code = "some_blocking_function()"  # 会弹出模态表单的 SKILL 表达式（占位名）
with Client.from_config() as client:
    session = client.sessions[0]
    with session.instance() as inst:
        job = client.submit(inst.exec, code)
        with session.x11() as x11:
            dialog = x11.wait_modal(timeout=8.0)
            if dialog is None:
                dialog = x11.wait_window(title="...", timeout=2.0)
            if dialog is not None:
                # 先看低成本属性；属性不足以判断正文/按钮时才截图
                print(dialog.window_id, dialog.title, dialog.protocols, dialog.states)
                shot = x11.screenshot(scope="content", window_id=dialog.window_id)
                shot.save("modal.png")
                # 按弹窗内容选择一种显式动作（坐标来自 shot 内容像素；勿盲目重试）
                px, py = 120, 84         # 根据截图确定按钮中心坐标（示例占位）
                shot.click(x11, px, py)  # 或 x11.key_active("Return")
                # 需要填写文本时先聚焦输入框，再：x11.type_text("value")
                closed = x11.wait_window_closed(dialog, timeout=5.0)
                if not closed:
                    print("modal still open; inspect again before another action")
        result = job.result(timeout=30.0)  # 超时只结束本地等待，不取消原任务
        result.raise_for_status()
        print(result.value)
```

- 动作接口可传 `WindowInfo`（自动使用 `window_id` 与 `fingerprint`）或整数 `window_id` 加
  `expect_fingerprint`；`x11.key_active()` / `x11.type_text()` 作用于当前聚焦且属于本 CIW
  的窗口。`shot.click(x11, px, py)` 直接按截图内容像素坐标点击截图目标窗口。
- 先低成本查看（`diagnose()` / `WindowInfo` 属性）→ 必要时 `screenshot()` → 选择动作 →
  再查看确认；不要看到弹窗就无条件 `close_window()`，也不要在未确认窗口状态变化时重复
  点击或按键（MCP 工具返回的 `observed_change` 也只是观察结果）。`job.wait()/result()`
  超时只限制本地等待，不取消任务。
- `Instance` 锁在后台 SKILL 调用等待期间由 Job 持有，同一 Instance 的普通 SKILL/`query()`/
  `busy()` 会等待；`session.x11()` 不受该锁影响。可运行示例见 `examples/modal_form.py`。

## 忙闲、超时查询与退出

```python
print(inst.busy())

result = inst.exec(some_skill_code, timeout=10.0)  # some_skill_code 为示例占位
if result.status == "timeout" and not result.executed:
    print("未执行")
elif result.status == "uncertain":
    receipt = inst.wait_receipt(result.request_id, timeout=60.0, interval=0.5)  # 不重发原请求
    print(receipt.status, receipt.value)

inst.exit(timeout=30.0)  # 会结束 CIW 进程
```

- `busy()` 返回 `idle` / `busy` / `unknown`；`unknown` 不等于进程已死。
- `timeout` 只在创建 `Instance` 时显式设置（或 `exec` 单次覆盖）才生效；默认不限制。
- `timeout` 且 `executed=False` 表示未执行；`uncertain` 表示已投递但结果未知，重试可能重复副作用，可用 `wait_receipt()` 有界等待或 `query()` 单次查询迟到回执；`wait_receipt()` 超时抛 `SkillTimeout`，不重放原请求。
