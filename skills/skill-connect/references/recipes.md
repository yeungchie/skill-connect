# 操作配方

以下示例都使用公开 API；把 `Client.from_config()` 换成 `Client.local()` 或 `Client.host(...)` 即可切换连接方式。示例中的变量名可按需替换，避免覆盖真实 SKILL 全局变量。

## 连接、发现实例并绑定

```python
from skill_connect import Client

with Client.from_config() as client:
    client.check_connection()

    for session in client.sessions:
        print(session.code, session.label, session.workdir)

    with client.instance("7K4M-2XQ9") as inst:   # 或 client.instance(label="main")
        ns = inst.namespace()
        print(ns.name)                            # "IL"
```

- `sessions` 每次读取都是当前快照；`session.instance()` 可直接拿到实例句柄。
- 远程 Client 已有活跃实例时先 `inst.close()` 再绑定另一个；要同时使用多个远程实例，用多个 Client。
- `code` 不区分大小写，连字符和空格会被忽略；下面示例中的 `"7K4M-2XQ9"` 与 `"7K4M2XQ9"` 等价。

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
- 不确定对象有哪些属性时：`obj.__skill__.attributes()`；判断属性存在性用 `obj.__skill__.has("name")`。

## 窗口对象与 SKILL++ 方法

```python
win = ns.func.hiGetCurrentWindow()
if win:
    print(win.__skill__.printself())
    if win.__skill__.has("dimmingOn"):
        before = win.dimmingOn
        win.dimmingOn = not bool(before)
        win.dimmingOn = before

yc = inst.namespace.ycGeom
p = yc.func.Point([3, 4])
print(p.x(), p.distanceTo(yc.func.Point([0, 0])))   # 3.0 5.0
```

`Point` 的方法属性是 funobj；`p.x()` 直接调用 `Point->x`。名字与 Python 辅助方法冲突时用 `p.__skill__.call("x")`。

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

- `ns.var.sc_b = ns.var.sc_a` 保留活引用关系；`[*...]`、切片、`copy()` 才会产生原生 list 快照。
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
print(items.copy())                # 原生 list 快照

for value in SkillListIter(items, page_size=256):
    print(value)
```

- `iter(items)` 默认页大小 1；大列表用 `SkillListIter` 指定页大小。
- `items.sort()`、`reverse()` 等原地操作保持链表头身份；不要把非空链表原地改空，改用 `ns.var.sc_items = []`。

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
assert tb["items"].copy() == [10, 99]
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
print(ns.func.dbCreateRect.__doc__)     # 无文档、实例忙或超时时可能为 None

# 需要更完整的发现时，用 SKILL 侧函数；结果按 live 值处理
names = ns.func.listFunctions("db")
```

- `fn.__doc__` 会按需查询并缓存；用户过程与 `yc*` 函数通常没有 cdsFinder 文档，返回 `None`。
- 不要仅凭 `dir()` 判断函数是否存在或可调用，它只是 IL 官方补全列表。
- 函数搜索同样优先走 `ns.func.listFunctions(...)`；`listFunctions` 结果按活引用处理，需要普通 Python 列表时再 `list(names)`。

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
- `timeout` 且 `executed=False` 表示未执行；`uncertain` 表示已投递但结果未知，不能自动重试，先按 `reliability.md` 用 `query()` 做有限次查询。
