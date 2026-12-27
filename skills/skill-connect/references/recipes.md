# 操作配方

以下示例都使用公开 API；把 `Client.from_config()` 换成 `Client.local()` 或 `Client.host(...)` 即可切换连接方式。示例中的变量名可按需替换，避免覆盖真实 SKILL 全局变量。

## 连接、发现实例并绑定

```python
from skill_connect import Client

with Client.from_config() as client:
    client.check_connection()

    sessions = client.sessions
    for session in sessions:
        print(session.code, session.label, session.workdir)

    with sessions[0].instance() as inst:         # 多实例时选择对应 session
        ns = inst.namespace()
        print(ns.name)                            # "IL"
```

- `sessions` 每次读取都是当前快照；已有会话时优先用 `session.instance()` 直接拿到实例句柄（等价于 `client.instance(session.code)`）。只有已知 `code` / `label` 而无需先列会话时，才直接调用 `client.instance(code, label=...)`。
- 远程 Client 已有活跃实例时先 `inst.close()` 再绑定另一个；要同时使用多个远程实例，用多个 Client。
- `code` 不区分大小写，连字符和空格会被忽略；下面示例中的 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价。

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

## 当前 cellview 与数据库对象

```python
with Client.local() as client:
    with client.instance("7K4M-2XQ9") as inst:
        ns = inst.namespace()
        cv = ns.func.geGetEditCellView()
        if not cv:
            raise RuntimeError("no current cellview")

        print(cv.__db__.libName, cv.__db__.cellName, cv.__db__.viewName)

        rect = ns.func.dbCreateRect(cv, ["MET1", "drawing"], [[0, 0], [1, 1]])
        print(rect.__skill__.printself())
        ns.func.dbDeleteObject(rect)
```

- 数据库对象的 `~>` 属性用 `obj.__db__.<name>`；普通 SKILL 属性/方法用 `obj.<name>` 或 `obj["name"]`。
- 单个数据库对象上两者通常等价（如 `cv.bBox` 与 `cv.__db__.bBox`）；需要明确 `~>` 语义或写入数据库属性时用 `__db__`。
- 不确定对象有哪些 `->` 属性时：`obj.__skill__.attributes()`；判断 `->` 属性存在性用 `obj.__skill__.has("name")`。`__db__` 是纯 `~>` 属性视图，没有 `has()` 等辅助方法（调用会被当作 `~>` 属性名）。

## 无窗口读取单元数据与 bbox（非交互）

当任务只需要读取单元数据（bbox、对象、label 等），不需要在 Virtuoso 中显示窗口或交互编辑时，可用非交互式 `dbOpenCellViewByType`：不创建 GUI 窗口、不触发交互弹窗，适合脚本与自动化。

```python
with Client.local() as client:
    with client.instance("7K4M-2XQ9") as inst:
        ns = inst.namespace()
        cv = ns.func.dbOpenCellViewByType(
            "LIB", "CELL", "layout", "maskLayout", "r"
        )  # 参数顺序：lib cell view viewType mode；"r" 只读
        if not cv:                 # 失败返回 nil，Python 侧为假值 SkillList()
            raise RuntimeError("cellview not found or cannot be opened")

        print(cv.__db__.libName, cv.__db__.cellName, cv.__db__.viewName)
        bbox = cv.__db__.bBox.to_list(deep=True)   # bbox 坐标值
        print(bbox)
        ns.func.dbClose(cv)       # 非窗口 cellview 用完后释放
```

- `dbOpenCellViewByType(lib, cell, view, viewType, mode)` 返回非窗口 cellview 活引用，`mode="r"` 只读；不依赖 GUI 窗口，也不会卡在 `Could not Edit` 之类的弹窗上。
- `cv.__db__.bBox` 是 live 列表，`to_list(deep=True)` 才展开成原生嵌套 list；返回值是坐标数值，单位以 Virtuoso / SKILL 当前设置为准，不要假定为 DBU。
- 只取当前编辑窗口的 cellview 时用 `ns.func.geGetEditCellView()`；它不一定指向只读窗口或非交互打开的对象。

## 在 GUI 中显示单元窗口

当任务需要在 Virtuoso 窗口中显示/浏览单元，或用户明确要求打开窗口时使用 `geOpen`；仅做数据读取不需要窗口时见上一节。

```python
with Client.local() as client:
    with client.instance("7K4M-2XQ9") as inst:
        ns = inst.namespace()
        win = ns.func.geOpen(
            lib="LIB",
            cell="CELL",
            view="layout",
            viewType="maskLayout",
            mode="r",              # 浏览用 "r"；编辑用 "a" 需要写权限
        )
        if not win:                # 失败时返回 nil（Python 侧为假值 SkillList()）
            raise RuntimeError("geOpen did not return a window")
        cv = win.cellView

        print(cv.__db__.libName, cv.__db__.cellName, cv.__db__.viewName)
```

- `geOpen()` 会打开/显示 GUI 窗口并返回窗口活引用，`win.cellView` 是该窗口的 cellview；失败时返回 `nil`（Python 侧为假值 `SkillList()`），访问 `win.cellView` 前先判真。只做数据读取、不需要窗口时不要用它，改用上一节的非交互读取方式。
- 浏览用 `mode="r"`；`mode="a"` 需要该单元可编辑，否则 Virtuoso 可能弹出 `Could not Edit` 模态框并使调用阻塞。遇到弹窗先查看内容再决定动作（见 X11 弹窗章节），确认是权限/只读提示后改用 `mode="r"` 或 `dbOpenCellViewByType`。
- 顶层 label 名字的批量读取见下文“大量对象：批量读取属性”；`cv~>shapes` 是当前 cellview 的顶层 shape 列表，不含子单元内部对象。

## 窗口对象与 SKILL++ 方法

```python
win = ns.func.hiGetCurrentWindow()
if win:
    print(win.__skill__.printself())
    if win.__skill__.has("dimmingOn"):
        before = win.dimmingOn
        win.dimmingOn = not bool(before)
        win.dimmingOn = before

yc_path = inst.namespace.ycPathLib
p = yc_path.func.Path("a/b.txt")
print(p.name(), p.str())   # b.txt a/b.txt
```

`Path` 的方法属性是 funobj；`p.name()` 直接调用 `Path->name`。名字与 Python 辅助方法冲突时用 `p.__skill__.call("name")`。

## 读写变量与别名语义

```python
ns = inst.namespace()
ns.var.sc_a = [1, 2, 3]
ns.var.sc_b = ns.var.sc_a          # b 与 a 指向 SKILL 中同一个 list

ns.var.sc_b.append(4)
assert inst.exec("eq(sc_a sc_b)").value is True

ns.var.sc_c = [*ns.var.sc_b]       # 显式拷贝：新 list
assert inst.exec("eq(sc_a sc_c)").value is not True

del ns.var.sc_a
assert ns.var._is_bound("sc_a") is False
```

- `ns.var.sc_b = ns.var.sc_a` 保留活引用关系；`[*...]`、切片、`to_list()` 才会产生原生外层 list 快照；`to_list(deep=True)` 还会递归物化嵌套列表。
- 变量未绑定时读取抛 `UnboundVariable`；先检查 `_is_bound` 或 `_get(name, default)`。

## `SkillList` 读写、迭代与批量

```python
from skill_connect import SkillListIter

ns.var.sc_items = [1, 2, 3, 4, 5]
items = ns.var.sc_items

items[0] = 10
items.append(6)
items[1:3] = [20, 30]

print(items[0], items[-1], len(items))
print(items[1:4])                  # 原生 list 切片
print(items.to_list())             # 原生外层 list 快照
print(items.to_list(deep=True))    # 嵌套列表也转为原生 list

for value in SkillListIter(items, page_size=256):
    print(value)
```

- `iter(items)`/`list(items)` 默认按服务端字节预算动态分页；固定页大小用 `SkillListIter(items, page_size=256)`，需要逐元素实时可见时用 `page_size=1`。
- `to_list()` 返回原生外层 list（嵌套元素仍是活 `SkillList`）；`to_list(deep=True)` 递归转换嵌套列表，对象/table 仍保持活引用。大数据逐页处理用 `SkillListIter(..., deep=True)`。
- `items.sort()`、`reverse()` 等原地操作保持链表头身份；不要把非空链表原地改空，改用 `ns.var.sc_items = []`。

## 大量对象：批量读取属性

`SkillListIter(shapes, page_size=N)` 只按页读取对象引用本身；随后逐个 `shape.__db__.attr` 每次仍是一次远端请求。要减少往返，优先使用能一次返回目标数据的 SKILL 函数；没有对应结构化 API 时，把遍历、过滤和汇总放到一次 SKILL 侧执行，只返回最终结果：

```python
# 已有目标 cellview 活引用 cv（来自 dbOpenCellViewByType、geOpen().cellView 或 geGetEditCellView()）
from skill_connect import skill_expr

# 一次性在 SKILL 侧筛选顶层 label 并取回名字；不需要逐对象发请求
cv_expr = skill_expr(cv)          # 保持 cv 存活；执行时按远端当前值解析
result = inst.exec(
    "let((shapes) "
    f'shapes = setof(s {cv_expr}~>shapes s~>objType == "label") '
    "shapes~>theLabel)"
)
result.raise_for_status()
names = result.value.to_list()     # 一次批量传输，得到原生 list[str]

# 结果很大时不要整表物化，改用分页迭代：
# from skill_connect import SkillListIter
# for name in SkillListIter(result.value, page_size=500):
#     ...
```

- 单个或少量对象仍用 `obj.__db__.<attr>` / `obj.<attr>` 结构化访问；批量扫描才是无结构化 API 时的 `inst.exec` 兜底场景。
- 返回结果尽量是扁平的标量列表；嵌套列表里的元素在 Python 侧仍是活引用 `SkillList`，继续读取仍会逐项请求。
- 能在 SKILL 侧完成的过滤、统计、去重也放在同一段 SKILL 内，只把最终结果传回客户端。
- `cv~>shapes` 是 cellview 的顶层 shape 列表（不含子单元内部对象）；label 的文本属性是 `theLabel`。
- `cv` 可以来自 `dbOpenCellViewByType(...)`、`geOpen(...).cellView` 或 `geGetEditCellView()`；`geGetEditCellView()` 返回当前编辑 cellview，不一定指向某个只读窗口或非交互打开的对象，因此对已取得的目标 `cv` 优先使用 `skill_expr(cv)`。

## `SkillTable` 与默认值

```python
from skill_connect import Symbol, SkillTable

ns = inst.namespace()
table = ns.func.makeTable("sc_cfg", 77)   # 默认值 77 的 SKILL table
ns.var.sc_cfg = table
tb = ns.var.sc_cfg

print(tb["missing"])                       # 77
tb["items"] = [10, 20]
tb["items"][1] = 99
assert tb["items"].to_list() == [10, 99]
assert tb._get("missing", "fallback") == "fallback"   # _get 缺失时返回传入的默认参数

local = SkillTable([(Symbol("count"), 3), ("note", "created from Python")])
ns.var.sc_local_table = local              # 写入时创建新的 SKILL table
lt = ns.var.sc_local_table
assert lt[Symbol("count")] == 3
assert lt["note"] == "created from Python"
```

- `tb.a` 是 symbol key，`tb["a"]` 是 string key；不要混用。
- 缺键返回 table 默认值；默认 nil 时返回 `SkillList()`，无默认值时返回 `Symbol("unbound")`。`key in tb` 判断存在性。
- `del tb[key]` 删除 key；`tb[key] = None` 只把值设为 nil。

## plist 与 DPL

```python
ns = inst.namespace()
inst.exec("putprop('sc_plist 10 'x) putprop('sc_plist 20 'y)").raise_for_status()
plist = ns.plist(Symbol("sc_plist"))
print(plist.x, plist["y"])
plist.x = 30
assert inst.exec("get('sc_plist 'x)").value == 30

inst.exec("sc_dpl = list(nil 'x 10 'y 20)").raise_for_status()
dpl = ns.dpl.sc_dpl
print(dpl.x, dpl["y"])
dpl.x = 15
assert inst.exec("get(sc_dpl 'x)").value == 15
```

plist/DPL 的属性名是 SKILL symbol；以下划线开头的属性用 `d["_x"]` 或 `Symbol`。DPL 变量未绑定或格式非法会立即报错。

## 无对应 API 的原始 SKILL 兜底

```python
ns = inst.namespace()
ns.var.sc_flag = 1
ns.var.sc_flag = ns.var.sc_flag + 1      # 常规读写走结构化访问器

# 仅当没有对应结构化 API 时才用 inst.exec 作为兜底
result = inst.exec("sc_flag = sc_flag + 1", timeout=10.0)
result.raise_for_status()
assert ns.var.sc_flag == 3
```

- 只有确实没有对应结构化 API 时才使用 `inst.exec()`；不要用它代替 `ns.var` / `ns.func` / 活引用方法，也不要用它拼接已有函数调用。
- 如果 `inst.exec` 的结果是 `uncertain`，不要重发，先用 `inst.query(result.request_id)` 查同一请求。

## 函数文档与发现

```python
ns = inst.namespace()
print("dbCreateRect" in dir(ns.func))   # 仅 IL 官方补全缓存
print(ns.func.dbCreateRect.__doc__)     # 无文档、函数不存在、实例忙或超时时可能为 None
print(ns.func.dbCreateRect.describe())  # 捕获 SKILL describe 输出，可能为 None
print(ns.func.dbCreateRect.arglist())   # tuple[Symbol | str, ...]

# 在本地 IL 官方函数缓存中按正则查找（不发远端请求）
for fn in ns.search_functions("^db.*Rect$"):
    print(fn, fn.help())                # tuple[FunctionCall, ...]

# 需要搜索缓存之外的函数（用户函数、特殊名字等）时再用 SKILL 侧 listFunctions
from skill_connect import SkillListIter
live_names = ns.func.listFunctions("db")
for name in SkillListIter(live_names, page_size=200):
    print(name)
```

- `ns.search_functions(pattern)` 只查本地 IL 官方函数补全缓存，按正则 `re.search` 匹配并返回排序去重的 `tuple[FunctionCall, ...]`，不发远端请求；空 pattern 匹配全部，需要全匹配时自行写 `^...$`；仅默认 `IL` 命名空间可用，其他命名空间抛 `ValueError`。
- `fn.help()` / `fn.__doc__` 会按需查询并缓存；用户过程与 `yc*` 函数通常没有 cdsFinder 文档，返回 `None`；不存在的函数名也可能返回 `None`，不能据此判断存在性。
- `fn.describe()` 返回捕获的 SKILL `describe` 文本，无输出为 `None`；`fn.arglist()` 返回参数元组，内置函数是类型模板，用户过程是定义中的参数名与 argstring，函数不存在抛 `FunctionNotFound`。
- 不要仅凭 `dir()` / `search_functions()` 判断函数是否存在或可调用，它们只是 IL 官方补全列表。
- 需要完整搜索时用 `ns.func.listFunctions(...)`；返回值是活引用，大结果集用 `SkillListIter(..., page_size=N)` 或 `to_list()`，不要一次性无界物化。

## 文件、服务端命令与无头实例

```python
with Client.host("eda-01", user="virtuoso-user") as client:
    with client.instance("7K4M-2XQ9") as inst:
        with client.open("notes.txt", "w", encoding="utf-8") as fh:
            fh.write("hello\n")                 # 相对目标账号 HOME

        with inst.open("result.txt", "w", encoding="utf-8") as fh:
            fh.write("from Virtuoso cwd\n")     # 相对 Virtuoso 当前工作目录

    print(client.run(["uname", "-a"], text=True).stdout)
    print(client.run("ls -l | grep foo", shell=True, text=True, timeout=5.0).stdout)

    with client.headless(
        "dbAccess -load {script}",
        code="7K4M-2XQ9",
        label="batch-job",
        startup_timeout=60.0,
    ) as headless:
        print(headless.exec("1 + 2").value)
```

- `Client.open()` / `Client.run()` 不经过 CIW 队列；`Instance.open()` 的相对路径会查询一次 Virtuoso 当前工作目录。

## X11 观测、截图与模态弹窗解阻塞

CIW 被意外模态弹窗阻塞时，通过独立的 `X11Session` 交替执行“查看 → 理解 → 决定 → 操作 → 再查看”。先看 `WindowInfo` 的结构化属性（`title`、`wm_class`、`states`、`protocols`、焦点等）；若不足以说明弹窗提示文字与按钮含义，用 `screenshot()` 查看画面并读取内容，判断该弹窗在说什么、对当前任务应选什么动作（例如错误提示通常确认/关闭后修正原操作，二选一确认框要按任务目标选 OK 或 Cancel）。决定动作后，再按成本由低到高选择手段：确实要关闭/取消窗口且窗口声明 `WM_DELETE_WINDOW` 时用 `close_window()`；需要特定按键用 `key()`；需要视觉定位按钮才 `screenshot()` + `shot.click()`。`close_window()` 是窗口关闭请求，不保证等价于语义上的 OK/Yes 按钮。核心库不自动恢复、不重试。

### 对话式 AI：短超时归还控制权

AI 通过同步工具调用执行 SKILL 时，单次调用若一直阻塞，LLM 无法中途发起 X11 操作。需要 AI 介入时，在创建 `Instance` 时显式设置较短的 `timeout`（例如 10–20 秒，并让外层工具调用超时大于它），把到期的 `uncertain` 当作“请求仍在 CIW 运行、先归还控制权”，不是失败。弹窗是否出现无需提前知道。

第一次工具调用，发起操作并在超时后输出 `request_id`：

```python
from skill_connect import Client, UncertainError

with Client.from_config() as client:
    session = client.sessions[0]
    with session.instance(lazy_init=True, timeout=15.0) as inst:
        try:
            # 有结构化入口时优先结构化调用；替换为实际函数名与参数
            value = inst.namespace().func.some_function(1, 2)
        except UncertainError as exc:
            print("PENDING", exc.request_id)  # 原请求仍在 CIW 运行，不要重发
        else:
            print("DONE", value)
```

`inst.namespace().func.xxx(...)` 直接返回 SKILL 函数返回值，失败或超时直接抛异常；`inst.exec("xxx()")` 返回 `Result` 包装，不自动抛业务异常，需要检查 `result.status`/`error`（必要时调用 `raise_for_status()`）。两者是不同入口，不要混用；`exec` 遇到 `uncertain` 时读取 `result.request_id`。

第二次工具调用，查看并理解弹窗（需要时截图；先不要动作）：

```python
with Client.from_config() as client:
    session = client.sessions[0]
    with session.x11() as x11:
        dialog = x11.wait_modal(timeout=8.0)
        if dialog is None:
            print("NO_DIALOG")      # 可能已解除，或当前没有模态窗口
        else:
            print(dialog.window_id, dialog.title, dialog.wm_class, dialog.protocols)
            # 标题/属性不足以判断提示内容与按钮时，截图查看画面中的文字与按钮：
            shot = x11.screenshot(scope="content", window_id=dialog.window_id, include_cursor=False)
            shot.save("dialog.png")
            print(shot.width, shot.height)
```

根据诊断信息与图片内容决定动作；下一轮工具调用每次只做一个动作，例如确认是错误提示并决定关闭后：

```python
with Client.from_config() as client:
    session = client.sessions[0]
    with session.x11() as x11:
        dialog = x11.wait_modal(timeout=8.0)   # 重新诊断并取得最新指纹
        if dialog is not None:
            if "WM_DELETE_WINDOW" in dialog.protocols:
                x11.close_window(
                    dialog.window_id,
                    expect_fingerprint=dialog.fingerprint,
                )
            else:
                x11.key(
                    dialog.window_id,
                    "Escape",
                    expect_fingerprint=dialog.fingerprint,
                )
```

后续工具调用，查询迟到回执：

```python
with Client.from_config() as client:
    session = client.sessions[0]
    with session.instance(lazy_init=True) as inst:
        receipt = inst.query(request_id)
        print(receipt.status, receipt.value)  # uncertain 时稍后再查，不要重发
```

- `lazy_init=True` 在 CIW 可能仍被阻塞时很重要：跳过绑定阶段的 `official_functions` 预加载，避免查询前又排入 CIW 队列。
- 外层工具调用超时必须大于 `Instance` 的 `timeout`（Agent 还会多等约 2 秒）；`exec` 可按单次覆盖 `timeout`，结构化调用只能在创建 Instance 时设置。
- `query(request_id)` 只读取原请求的迟到回执；`uncertain` 表示仍在运行，继续有限次轮询。普通长操作也按同样方式处理：先接受超时归还控制权，再轮询结果。
- `close_window()` / `key()` 是异步动作；下一轮先重新 `diagnose()` 或 `wait_modal()` 确认窗口是否消失。若仍存在，且已确定要做的动作（例如关闭错误提示），再按 `close_window()` → `key()` → `click()` 更换投递方式：已尝试协议关窗则下一步试键盘，仍无效才 `screenshot()` 定位按钮 + `shot.click(x11, px, py)`；不要连续盲发动作，也不要关闭错误提示后原样重试失败的操作。
- 新的 Client 查询可取得标量结果；若最终结果是 `SkillList` / `SkillTable` / `SkillObject` 等活引用，它仍属于原会话。需要保留原 Client/Instance 的持久 Python/REPL/MCP 进程继续交互，或在原请求完成后重新获取数据。
- 如果弹窗处理规则能完全写死在脚本里，脚本内部可以在后台线程执行阻塞调用、主线程用 X11 自动处置；那不是 LLM 在一次同步工具调用中的介入方式。
- `x11.wait_modal()` 返回结构化的 `WindowInfo`，AI 先看 `title/wm_class/states/protocols`；标题不足以说明提示内容（Motif 对话框正文与按钮通常不在窗口属性里）时，用 `screenshot()` 查看画面里的文字与按钮，再决定动作；`screenshot()` 只提供像素，不提供文字或按钮标签。需要点击按钮时用 `shot.click(x11, px, py)` 点击截图目标窗口。
- 每次动作前都会重新校验窗口归属与指纹；`close_window()` 还要求窗口声明 `WM_DELETE_WINDOW`，`click()` / `key()` 还会校验焦点/活动状态与坐标。状态变化时抛 `X11FingerprintMismatch`、`X11NotActive` 等，重新 `diagnose()` 再判断。
- 不确定 `key()` 该传什么名字时，先调用 `x11.keys(timeout=5.0)`：返回当前 Agent keymap 基础层可用的 keysym 名称元组（排序去重），且不受 CIW 弹窗阻塞影响；当前只支持单个无修饰键。
- CIW 在脚本启动前就已被弹窗阻塞时，只需要 X11 观测可直接 `session.x11()`（或 `client.x11(...)`）；若还需 `Instance` 句柄且不需要执行 SKILL，可用 `session.instance(lazy_init=True)`（或 `client.instance(code, lazy_init=True)`）跳过绑定阶段初始化。

## 后台 Job 与 X11 并行

同一进程里需要保留多步 Python 调用栈时，用 `client.submit(fn, ...)` 把流程放到后台线程：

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
        # 示例假定已确认这是预期错误提示且决定关闭；未知弹窗应先 screenshot 查看内容再决定动作
        if "WM_DELETE_WINDOW" in dialog.protocols:
            x11.close_window(dialog.window_id, expect_fingerprint=dialog.fingerprint)
        else:
            x11.key(dialog.window_id, "Escape", expect_fingerprint=dialog.fingerprint)

if job.wait(2.0):
    print(job.result())
else:
    print(job.job_id, job.status().state)
```

- `job.wait(timeout)` / `job.result(timeout)` 超时只结束本地等待，不取消任务；后台脚本会在弹窗解除后从原调用处继续。
- `Job` 只存在于当前进程，必须保持 `Client` / `Instance` 会话存活；没有取消接口，`job.close()` 仅在结束后释放结果与活引用。
- 阻塞期间不要对同一 Instance 发普通 SKILL 请求或 `busy()` / `query()`（会等待 `Instance` 锁）；同一 Instance 同时只保留一个活跃 Job。
- 结果中的活引用仍属于原会话；需要跨 MCP 工具调用保留 Job 时，由常驻适配层持有 `Job`（当前尚未提供 MCP 任务工具）。

## 忙闲、超时查询与退出

```python
print(inst.busy())

result = inst.exec(some_skill_code, timeout=10.0)   # some_skill_code 为示例占位
if result.status == "timeout" and not result.executed:
    print("未执行")
elif result.status == "uncertain":
    receipt = inst.query(result.request_id)         # 不重发原请求
    print(receipt.status, receipt.value)

inst.exit(timeout=30.0)                             # 仅在确实要退出 CIW 时调用
```

- `busy()` 返回 `idle` / `busy` / `unknown`；`unknown` 不等于进程已死。
- `timeout` 只在创建 `Instance` 时显式设置（或 `exec` 单次覆盖）才生效；默认不限制。
- `timeout` 且 `executed=False` 表示未执行；`uncertain` 表示已投递但结果未知，不能自动重试，先按 `reliability.md` 用 `query()` 做有限次查询。
