# 值模型

## SKILL → Python

| SKILL | Python |
| --- | --- |
| `nil` / 空 list | `SkillList()` |
| `t` | `True` |
| 内部谓词的假值（`{"$t":"false"}`） | `False` |
| number / string | `int` / `float` / `str` |
| symbol | `Symbol("name")`；绑定实例后可直接调用 |
| funobj | `SkillObject`；可直接调用 |
| list | `SkillList` 活引用（含嵌套元素） |
| table | `SkillTable` 活映射（`$ref`，可读写） |
| 枚举结果（切片、`table_items` 等） | 原生 `list`；默认嵌套列表仍是 `SkillList`，`deep` 变体递归转原生 list |
| 不可序列化对象 | `RemoteRef`（CIW 中的活引用） |

所有 list 都返回活引用；SKILL 中 `nil` 与空 list 是同一个值，都呈现为 `SkillList()`（假值，不是 `None`），Python 侧无法区分。`inst.exec("nil")` / `inst.exec("list()")` 的 `result.value` 都是 `SkillList()`；判空用 `not value` / `to_list() == []`，需要文本断言时在 SKILL 侧用 `lsprintf("%L" nil)` 取得 `"nil"` 字符串。
客户端不会为了判断真假而静默复制列表，只有切片、`to_list()`、`list(...)`、`+`、`*`
等显式派生操作才返回原生 `list`；`to_list(deep=True)` 与迭代器的 `deep=True` 会递归
把嵌套列表也转成原生 list。

## Python → SKILL

| Python | 线上值 |
| --- | --- |
| `None` | `null` |
| `True` / `False` | `{"$t":"t"}` / `[]` |
| `Symbol("a")` | `{"$t":"sym","v":"a"}` |
| list / tuple | JSON 数组 |
| dict | `{"$t":"table","v":[[k,v],...]}` |
| 本地 `SkillTable` | `{"$t":"table","v":[[k,v],...]}` |
| SKILL 返回的 `SkillTable` | `{"$ref":"r_...","kind":"table"}` |
| SKILL 返回的 `SkillList`（有宿主） | `{"$loc":{...}}`，按宿主位置实时解析 |
| SKILL 返回的 `SkillList`（无宿主） | `{"$ref":"r_...","kind":"list"}` |
| 超过内联预算的顶层 list/string/table | 先 `ARG_*` 上传，参数位置放 `{"$arg":"a_..."}` |

## 大数据

- 顶层普通 list 值默认返回 `$ref`，不整体传输；显式批量枚举或切片按需返回原生
  list；`SkillList` 按需读取和写回。
- 需要原生值的枚举结果（切片、`table_items`、`attrs` 等）走
  `RES_BEGIN` / `RES_CHUNK` / `RES_END` 或一次 `RES_DATA`；用户拿到完整原生 `list`。
- table 结果返回 `$ref` 活映射，不整体传输；读取 key、遍历、长度都按需向 CIW 查询。
- 嵌套超大 list/string 在父结果中表现为 `$xfer` 占位符；客户端自动 `XFER_GET` 并替换。
- 大参数由客户端自动分块上传；嵌套的超大 list/string/table 元素会先单独上传，
  父参数里只放 `$arg` 占位符，不会因为单个元素过大而失败。
- 断线、`SESSION_GONE` 或 `INSTANCE_GONE` 后不能续传；重新执行即可。

## SkillTable

`table` 返回 SKILL 中同一张表的活映射；读、写、遍历都通过独立操作完成，不会整体拷贝。
成员访问专门映射 SKILL symbol key，其他 key 用下标：

```python
# 普通名字，与 variable["cfg"] 读取同一变量
table = inst.namespace().variable.cfg
table["a"]      # 读取 SKILL 表
table["a"] = 2  # 原地写入 SKILL 表
# table.a 等价于 table[Symbol("a")]，即 SKILL 的 tb['a]
table.a          # symbol key 读取
table.a = 3      # 写 symbol key
table["nested"]  # 嵌套 table 也是 SkillTable 活映射
len(table)
"a" in table
for key in table:
    value = table[key]

table._get("missing", 0)  # 0
table._keys()
table._values()
table._items()
table._to_entries()
table._to_dict()      # key 不可哈希或互相冲突时抛 TableKeyNotConvertible
table._release_now()  # 提前释放 $ref；也可用 with table:
```

- 辅助接口统一以下划线开头：`_get` / `_keys` / `_values` / `_items` /
  `_to_entries` / `_to_dict` / `_release_now`；`table.keys`、`table.values`、
  `table.get`、`table.release` 不是方法，而是查同名 symbol key；string key 用
  `table["keys"]` 读取；
- `table.release` 和 `obj.release` 同样是 SKILL 属性名；显式提前释放用 `with table:`
  / `with obj:`，或 `obj.__skill__.release()`；
- `repr` 显示为 `SkillTable({a: 1, b: 2, ...})`：服务端用 `ycPretty` 生成有界预览，
  最多枚举 5 个键值对（顺序为 table 自身遍历顺序）、最多两层、字符串 120 码点、
  总文本 2048 码点，超出显示 `...`，循环引用以占位符结束；空表显示
  `SkillTable({})`；本地字面量显示 `SkillTable(N entries)`；
- `_to_dict()` 只在所有 key 都可哈希且不冲突时可用，否则抛 `TableKeyNotConvertible`。
- `table.a` 使用 SKILL symbol key；`table["a"]` 使用 string key，两者不是同一个 key；
  symbol key 的属性名必须是合法 Python 标识符，其他情况用 `table[Symbol("...")]`；
- 不存在的 key 返回该 table 的默认值：默认值为 nil 时是空 `SkillList`，对这个空列表继续
  写入时会在原 table 中创建该 key；无默认值时 SKILL 返回 `unbound` 符号，Python 侧同样
  得到 `Symbol("unbound")`；用 `key in table` 判断 key 是否真实存在；
- `SkillTable` 引用按会话隔离，不设 TTL 与数量上限；对象被回收时客户端按批发送
  `RELEASE_BATCH`，连接正常结束时由 `RELEASE_SESSION` 统一回收；
- `del table[key]` 会删除原表 key；赋 `nil`/`None` 只改值、不移除 key。

Python 端也可以直接构造 `SkillTable`，传给 SKILL 后会还原成一个新的原生 table：

```python
from skill_connect import SkillTable, Symbol

cfg = SkillTable(
    [
        (Symbol("name"), "top"),
        (Symbol("count"), 3),
        ("note", "created from Python"),
    ]
)
inst.namespace().variable["cfg"] = cfg
inst.namespace().function.someFunc(cfg)
```

- `Symbol("name")` 生成 SKILL symbol key；普通字符串是 string key，两者不会混用；
- 这种手动构造的 `SkillTable` 是本地字面量；传给 SKILL 时创建一张新 table；
- 手动构造的 `SkillTable` 与 Python `dict` 都还原成无默认值的 table：缺键读回
  `Symbol("unbound")`；本地字面量上的缺键读取同样如此；
- Python 字面量无法指定 table 默认值；需要默认值 `nil` 时在 SKILL 侧建表再赋值：

  ```python
  table = ns.func.makeTable("a", None)  # 默认值 nil 的活引用
  ns.var.a = table  # a 与 table 指向同一张表
  ```

- 从 SKILL 返回的 `SkillTable` 是活引用，读写会直接作用到原表，不需要再使用 `exec`。

## SkillList

SKILL 返回的所有 list 都是 `SkillList` 活引用；`nil` 与空 list 返回
`SkillList()`。它不是 `list` 的子类，但实现了 `Sequence` 并提供受控的原地修改
方法，用法与 Python 列表基本一致；`clear()` 不提供：

```python
items = inst.namespace().variable.items  # SKILL 中的 items 变量
len(items)
items[0]
items[-1]
items[0] = 10  # SKILL: items[0] = 10
del items[0]
items.append(3)
items.extend([4, 5])
items.insert(1, 2)
items.pop()
items.remove(3)
items.reverse()
items.sort()

items[1:3]           # 返回原生 list
items[1:3] = [7, 8]  # 写回远端，允许改变长度
del items[1:3]
items + [9]  # 返回原生 list
items * 2    # 返回原生 list

# to_list() 返回原生外层 list 快照；deep=True 递归转换嵌套列表
items.to_list()
items.to_list(deep=True)
list(items)  # 返回原生 list
```

- `SkillList` 按槽位绑定：变量、table key、plist/DPL 属性、`obj->` / `obj~>` 属性、
  嵌套索引。修改会写回原槽位，不是改本地副本；
- 从 `EXEC` 直接返回的临时列表没有宿主槽位，修改只作用于该列表自身；
- `reverse()` / `sort()` / `insert()` / `del` / 切片修改会原地改写远端链表，保留
  原头 cons，因此其他指向同一链表的变量能看到修改；
- 如果一次修改会把非空链表变成空表（例如删除最后一个元素、`pop()` 唯一元素、
  切片清空、`*= 0`），因为 SKILL 的空表必须是 `nil`，无法保留原头 cons，会抛
  `ValueError`；需要清空时请显式给槽位赋 `[]`，不要依赖原地修改；
- 切片、`to_list()`、`list(...)`、`+`、`*` 返回原生外层 `list`；其中的嵌套列表
  元素仍是 `SkillList`，可以继续读写。`to_list(deep=True)` 与迭代器的 `deep=True`
  会递归把嵌套列表转为原生 list；对象、table 仍是活引用。递归展开最多 32 层，
  更深处的列表保留为 `SkillList`，以避免无界递归和环形结构；
- `sort()` 会先把列表取回 Python 排序，再原地写回各 cons 的 `car`；排序期间远端
  列表的变化会被覆盖；
- `index()` / `count()` / `contains` 使用 SKILL `equal` 比较；`in` 是元素 membership 判断，不是子串或模式匹配；`index()` 的
  `start` / `stop` 参数与 Python 一致；
- `len()` 与按索引读取每次都向 CIW 查询，不做本地缓存；
  `iter(items)` 与 `list(items)` 默认按服务端字节预算动态分页：首页较小，
  后续按页预算扩展，客户端只持有当前页；`SkillListIter(items, page_size=N)`
  使用固定条数分页，`page_size=1` 仍保持逐元素实时可见。默认/`page_size>1` 下，
  已取回页内元素是快照，尚未读取的元素仍可看到远端修改；
- 切片和 `to_list()` 使用一次批量请求物化完整外层列表；`to_list(deep=True)`
  在服务端一次生成深快照。大列表批量物化优先用 `to_list()`，逐页处理优先用
  `SkillListIter`（需要原生嵌套列表时加 `deep=True`）；
- `repr` 由服务端用 `ycPretty` 生成有界 SKILL 风格文本，例如 `SkillList((1 2) (3 4))`：
  每层最多 5 个元素、最多两层，超长字符串按 120 码点截断，总文本最多 2048 码点，
  超出部分显示 `...`，循环引用以占位符结束；空列表显示 `SkillList()`，生成失败显示
  `SkillList(<unavailable>)`；
- `SkillList` 不可哈希，因此不能作为 `dict` key 或 `set` 元素；
- 显式提前释放用 `items.release()`；不调用则由 Python 对象回收自动批量释放。

## SkillObject

不可序列化对象返回 `SkillObject`（`RemoteRef` 是它的旧别名），是 CIW 中的真实对象，不是快照。

```python
cv.cellName        # cv->cellName
cv["cellName"]     # 等价
cv.cellName = "x"  # cv->cellName = "x"
cv["_a"]           # 下划线开头的属性只能下标访问

for name in cv:  # ->? 的属性名
    value = cv[name]
len(cv)
"cellName" in cv
```

代理操作全部放在 `__skill__` / `__db__`，因此不会遮蔽同名 SKILL 属性：

```python
cv.__skill__.attributes()       # cv->?
cv.__skill__.attribute_pairs()  # cv->??
cv.__skill__.get("cellName")
cv.__skill__.set("cellName", "x")
cv.__skill__.has("cellName")
cv.__skill__.keys()
cv.__skill__.items()
cv.__skill__.to_dict()
cv.__skill__.refresh()
cv.__skill__.call("distanceTo", other)
cv.__skill__.printself()  # 实时调用 SKILL printself
cv.__skill__.release()

cv.__db__.lpp
cv.__db__["lpp"]
cv.__db__.lpp = value
```

- `funobj` / `symbol` 类型的 `SkillObject` 可以直接调用：

  ```python
  p = inst.namespace.ycPathLib.function.Path("a/b.txt")
  p.name()  # "b.txt"，等价于 p->name()
  p.__skill__.call("name")  # 等价写法；名字与 Python 辅助方法冲突时使用
  ```

- 传参时 `SkillObject` 自动编码为 `$ref`，在 CIW 端还原为同一对象；
- `repr(obj)` 优先实时调用 SKILL `printself`；若 `$ref` 创建时 `%A` 与 `%N`
  一致（默认 `printself` 或等价实现），直接使用快照、不再发起远程调用。实时调用
  因实例忙、断开或超时失败时回退到创建时的 `%A` 快照，并加 `*` 标记。
  `obj.__skill__.printself()` 可主动获取实时值；结果与快照不同时会更新快照并将对象转为动态；
- 在 IPython 等 REPL 中，`cv.<TAB>` 通过 `->?` 列出可点号访问的 SKILL 属性；
  首次触发一次 `attrs` 查询并按对象缓存，实例忙时跳过（不排队），避免补全阻塞；
  需要重新获取属性列表时用 `cv.__skill__.refresh()`；
- 引用按会话隔离，不设 TTL 与数量上限；对象回收时按批发送 `RELEASE_BATCH`；
- `Path->name` 这类 SKILL++ 方法是函数对象，`p.name` 返回方法的 `SkillObject`；
  `p.name()` 直接调用；名字与 Python 辅助方法冲突时用 `p.__skill__.call("name")`；
- 服务端返回的 symbol 也绑定到实例，可以直接 `fn(1)` 调用，等价于 SKILL 的
  `funcall(fn 1)`；
- `hasattr(cv, "foo")` 不可靠：缺失属性可能返回 nil，也可能直接报错；判断存在性用 `cv.__skill__.has("foo")`。

## 活引用的 SKILL 表达式

公共函数 `skill_expr(obj)` 接受 `SkillList`、`SkillTable`（含本地字面量）、
`SkillObject`、`DPL`、`SkillPlist`、`FunctionCall`、`SkillForm`、Python `list` /
`tuple` / `dict` 或可转换为 SKILL 的标量（`None` / `bool` / `int` / `float` /
`str` / `Symbol`），返回可直接拼接进 `inst.exec(...)` 的 SKILL 表达式，生成本身
不发起远端请求：

```python
from skill_connect import skill_expr

items = inst.namespace().variable.items
inst.exec(f"length({skill_expr(items)})")  # IL:::items

cfg = inst.namespace().variable.cfg
inst.exec(f"tablep({skill_expr(cfg)})")  # ycSkillConnect::RefValue("r_...")

inst.exec(f"1 + {skill_expr(2)}")  # 1 + 2

fn = inst.namespace().func.getVersion
skill_expr(fn)  # 'getVersion

dpl = inst.namespace().dpl.some_dpl
skill_expr(dpl)  # IL:::some_dpl
```

- 变量槽位的 `SkillList` 返回命名空间变量路径；其他有宿主位置的 `SkillList`
  返回 `ycSkillConnect::LocValue(...)`；无宿主列表以及 `SkillTable` / `SkillObject`
  返回 `ycSkillConnect::RefValue(...)`；
- `FunctionCall` 返回函数符号表达式（默认命名空间为 `'name`，其他命名空间为
  `'ns:::name`）；`DPL` 返回变量路径（如 `IL:::name`）；`SkillPlist` 返回
  `plist('symbol)`；`SkillForm` 原样返回其形式源码；
- 标量按既有类型映射生成 SKILL 字面量：`None` / `False` → `nil`，`True` → `t`，
  数字、字符串和 `Symbol` 按字面量或 `stringToSymbol(...)` 输出；非有限浮点抛
  `ValueError`，不支持的类型抛 `TypeError`；
- 表达式每次执行都解析远端当前值，不是快照；表达式字符串本身不持有引用，执行前
  来源活对象必须保持存活。依赖 `$ref` 的表达式在 `release()`、对象回收或会话关闭
  后失效；变量路径指向槽位本身，执行时读取槽位当时的值；
- 只用于确需拼接原始 SKILL 的性能场景；常规操作仍优先使用结构化接口。

## inst.namespace()：默认命名空间 IL

```python
functions = inst.namespace().function
variables = inst.namespace().variable

functions.geGetEditCellView()
functions["dbCreateRect"](cv, ["metal1", "drawing"], [0, 0, 1, 1])

variables["x"]  # 未绑定抛 UnboundVariable
variables["x"] = 1
del variables["x"]  # unbindVar
variables._get("x", 0)
variables._is_bound("x")
```

- `variables["items"]` 与 `variables.items` 等价，读写都走同一个 `_set` / `_get`；
  点号只适用于合法 Python 标识符，`_` 开头保留给代理；带 `::`、非标识符或下划线开头的
  SKILL 变量用下标访问；
- 控制流和局部状态在 Python 侧完成：循环、条件、局部变量不需要 `exec`；`exec` 只作为
  原始 SKILL 代码的逃生口，不是常规变量/控制流接口。
- 函数名原样保留，不做驼峰/蛇形转换；
- 同一命名空间的函数访问会复用同一个对象（`ns.func.foo is ns.func["foo"]`），
  不同命名空间的同名函数互不复用；
- 函数访问对象（`FunctionCall`）的 `help()` / `__doc__` 按需查询 cdsFinder 文档并缓存：查询不排队
  （`queue=False`）、超时 10 秒；实例忙或超时返回 `None` 且不缓存、下次访问重试；
  服务端确认无文档（含用户过程与 `yc*` 函数）缓存为 `None`；`inspect.getdoc()`
  可直接使用；
- `FunctionCall.document(*, timeout=10.0)` 是严格文档接口：返回文档或 `None`（仅表示确认无文档），
  实例忙或超时抛 `BusyError` / `SkillTimeout` 且不缓存；成功结果会被缓存；
- `FunctionCall.describe()` 捕获 SKILL `describe` 输出并去除首尾空白（无输出返回 `None`）；
  `FunctionCall.arglist()` 返回参数元组 `tuple`（零参数为 `()`，函数不存在抛 `FunctionNotFound`），
  两者以 `queue=False`、超时 10 秒查询，忙或超时抛 `BusyError` / `SkillTimeout`；
- SKILL `alias(f ff)` 定义的名字可以直接调用：服务端会先把 alias 展开到目标函数再调用，
  位置参数与关键字参数都按原语义传递；Python 侧名字保持 `f`；
- Python 关键字、非标识符或与代理方法冲突的名字用下标；
- `variables` 的代理辅助接口统一以下划线开头：`_get()` / `_set()` / `_is_bound()`；
  因此 `variables.get` 等名字优先按 SKILL 符号解析；
- 默认在首次函数发现时客户端取得并缓存服务端清洗后的 IL 官方函数名（显式 `lazy_init=False` 在绑定阶段预热）；`dir(functions)` /
  IPython 补全将官方函数名与代理自身属性合并，仅对默认命名空间 `IL` 生效。
  该列表只用于补全提示，不限制实际调用范围；不提供变量枚举或其他命名空间的成员补全；
  函数文档缓存随函数访问对象持有，没有单独的刷新接口。
- `ns.search_functions(pattern="")` 在本地 IL 官方函数缓存中按正则 `re.search` 匹配，
  返回排序去重的 `tuple[FunctionCall, ...]`；空 pattern 匹配全部，需要全匹配时自行写
  `^...$`；不发远端请求，仅默认 `IL` 命名空间可用。

## 语法形式与宏调用

`getd` 对 `foreach`、`setof`、`when` 等返回 `(syntax:...)`，它们是 SKILL 语法形式；
`defmacro` 定义的用户宏也走同一路径。两者都接收未求值的 `form`，不能用普通值参数
调用。`FunctionCall.form(*args, **kwargs)` 只构造 `SkillForm`，不发送请求；当
`ns.func` 调用参数中出现 `SkillForm` 时，客户端发送 `call_form`，服务端直接
`evalstring` 该形式并返回普通结果。

```python
from skill_connect import Symbol, SkillForm

mapped = ns.func.foreach(
    Symbol("mapcar"),
    x := SkillForm("x"),
    ns.var.items,
    x + 1,
)
```

- 形式中的变量用 `SkillForm("x")` 表示（它参与新表达式构造），需要符号字面量时用
  `SkillForm("'name")`；`mapcar` 这类纯符号选择符用 `Symbol("mapcar")`。普通调用中的
  `Symbol` 仍表示符号值。
- 形式参数接受 `skill_expr` 支持的所有类型：活引用与 `FunctionCall` 等编码为对应
  SKILL 表达式（变量路径或 `LocValue`/`RefValue`），不会提前物化；Python 标量按
  字面量注入；Python `list` / `tuple` 生成 `list(...)` 值表达式，`dict` 与本地
  `SkillTable` 生成 table 构造表达式（元素中的 `Symbol` 仍为符号值）；嵌套
  `SkillForm` 直接嵌入。
- 需要原始语法时使用 `SkillForm("...")`；可写单个表达式或多段语句（多段语句会自动
  用 `{...}` 分组），复杂中缀表达式可自行加括号。`ns.func` 只在参数含 `SkillForm`
  时切换为 `call_form`，避免把普通调用中的 `Symbol` 误判为宏形式。
- 选择规则：构造某个 SKILL 函数/语法形式的一次调用时优先用 `fn.form(...)`（自动处理
  命名空间、参数转换与关键字参数）；只有无法用单次调用表达的原始语法（赋值、属性访问
  `obj->attr`、`'symbol`、运算符起点、多语句 `{}` 等）才直接写 `SkillForm(...)`。
  `.form(...)` 返回的就是 `SkillForm`，两者可互相嵌套，且都不执行。
- `SkillForm` 支持 `+ - * / // % **`、`& | ^ << >>`、`< <= > >= == !=` 与一元 `-` / `+` / `~`
  运算符组合，也支持 `x[key]` 与 `x[start:stop:step]` 切片、`abs(x)` / `math.floor(x)` /
  `math.ceil(x)`，并按表达式
  优先级补必要括号，例如 `SkillForm("x") > 2` 得到 `x > 2`，`(SkillForm("x") + 1) * 2`
  得到 `(x + 1) * 2`；`==` / `!=` 同样生成 SKILL 表达式，逻辑运算需直接使用
  `SkillForm("...")`。多个源码参数，或单个字符串中的多段语句，会生成 `{...}` 顺序分组
  （返回最后一个值），例如 `SkillForm("x = 1", "x + 2")` 与
  `SkillForm("x = 1 x + 2")` 都得到 `{x = 1 x + 2}`；单一原子、单个调用或已括号分组
  保持原样。
- `SkillForm` 仅构造表达式：不可迭代/解包，`==` / `!=` 同样只生成表达式而不做 Python
  对象比较；需要判断身份用 `is`，比较表达式源码用 `skill_expr(...)`。
- 常用语法形式的映射写法与 SKILL 官方语法一致：`foreach(mapcar x list ...)` 中
  `mapcar` 是纯符号选择符，写成 `Symbol("mapcar")`；绑定变量 `x` 参与新表达式构造，
  写成 `SkillForm("x")`；不是嵌套调用 `ns.func.mapcar(...)`。
- `SkillForm` 的成员访问在服务端运行时解析：`x.name` 生成
  `ycSkillConnect::FormGetAttr(x 'name)`，`x["name"]` 生成
  `ycSkillConnect::FormGetItem(x "name")`，`x[Symbol("name")]` 生成
  `ycSkillConnect::FormGetItem(x 'name)`。`FormGetAttr` 对 table 按符号键索引，对
  object、DPL 与 symbol plist 读取对应成员（分别对应 `x->name`、`getq`、`getqq`
  语义；symbol plist 的基对象需为符号值，例如 `SkillForm("'sym")` 或保存符号值的
  变量）。`FormGetItem` 对 table 按键索引（保留符号键/字符串键和默认值），对 list
  按整数下标读取（支持负索引），其他类型按属性读取；切片生成
  `ycSkillConnect::FormGetSlice(value start stop step)`，对 list 按 Python 切片语义读取，
  对 string 按 UTF-8 码点切片，省略边界传 `nil`。任意 `SkillForm` 可调用：
  `x.method(...)` 生成 `funcall(ycSkillConnect::FormGetAttr(x 'method) ...)`；
  访问结果可继续链式嵌套，例如 `x.child.value`。

## inst.namespace.<ns>：命名空间作用域

`inst.namespace` 本身是命名空间集合；`inst.namespace.ycPathLib`、`inst.namespace("ycPathLib")`、
`inst.namespace["ycPathLib"]` 等价。namespace 不能嵌套；只按名字查找，不提供枚举：

```python
ns = inst.namespace.ycPathLib
ns = inst.namespace("ycPathLib")
ns = inst.namespace["ycPathLib"]
ns.name      # "ycPathLib"
ns.instance  # 该命名空间所属的 Instance

ns.function.Path("a/b.txt")  # ycPathLib::Path
ns.function["Path"]("a/b.txt")
ns.variable.someVar
ns.variable["someVar"] = 1
ns.variable._is_bound("someVar")
ns.func.Path("a/b.txt")  # ns.function 的短别名
ns.var.someVar           # ns.variable 的短别名
ns.plist(Symbol("someVar"))
ns.plist.someVar
ns.dpl.someVar
```

- `ns.func` / `ns.var` 分别是 `ns.function` / `ns.variable` 的短别名，返回同一个访问器；
- `inst.namespace()` 是默认命名空间 `IL`；`inst.namespace.<ns>.*` 与
  `inst.namespace().*` 使用同一套访问器，只是绑定了 namespace；
- namespace 代理用 `findSymbol(name ?namespace ns)` 解析符号，不经过字符串拼接；
- 导出符号为 `ns::sym`，私有符号为 `ns:::sym`；代理按实际符号访问，不伪造导出表；
- 不存在的 namespace 抛 `NamespaceNotFound`；`inst.namespace._get(name)` 可返回 `None`；
- 绑定后的访问器只作用于该 namespace，不接受跨 namespace 限定名；传入含 `::`/`:::`
  的名字会抛 `ValueError`。切换 namespace 必须重新从 `inst.namespace.<ns>`（或
  `inst.namespace(name)` / `inst.namespace[name]`）选择；例如先取
  `ns = inst.namespace.ycPathLib`，再用 `ns.function.Path("a/b.txt")`，不能写成
  `inst.namespace().function["ycPathLib::Path"]` 或 `ns.function["ycPathLib::Path"]`。

## plist / dpl / DPL

```python
# 始终返回活映射；空 plist 也可以写入
a = inst.namespace().plist(Symbol("a"))
a.x           # 10
a["y"]        # 20
a.x = 30      # putprop 写回
del a.y       # remprop 删除
a._to_dict()  # {"x": 30}

# 读取 SKILL 变量 a 并返回活 DPL；key 也可以是字符串
d = inst.namespace().dpl.a
d = inst.namespace().dpl["a"]
d.x       # 对应 SKILL 的 get(d 'x)
d.x = 10  # putprop(d 10 'x)
del d.x   # remprop(d 'x)
len(d)    # 属性数量
"x" in d
d._head       # DPL 的 head
d._keys()     # 属性名（symbol）
d._items()    # [(属性名, 值), ...]
d._to_list()  # [head, 属性名, 值, ...]
```

- 这些对象的辅助方法统一以下划线开头：`_get` / `_keys` / `_values` / `_items` /
  `_to_dict` / `_to_list` / `_refresh`；同名 plist/DPL key 用下标访问，例如 `a["keys"]`；
- `SkillPlist` 是活映射；`inst.namespace().plist.a.b = 1` 等价于 SKILL 的 `a.b = 1`，
  读写分别通过 `plist_get` / `plist_set` / `plist_del`；
- `inst.namespace().dpl` 是活映射：首次访问时校验变量已绑定且值为合法 DPL，变量不存在抛
  `UnboundVariable`，结构非法抛 `DPLFormatError`；之后的读写直接作用于 CIW 中的
  同一个 list；
- namespace 作用域下用 `ns.plist` / `ns.dpl`，它们与全局访问器形状一致；
- DPL 属性名按 SKILL 语义是 symbol；`d.x` 与 `d["x"]` 等价，字符串 key 会转成
  symbol；`putprop` 新增属性时前插到 head 之后，更新已有属性时保持位置；
- DPL 缺失属性按 SKILL 的 `get` 结果返回 `[]`；属性名以下划线开头时用 `d["_x"]`
  访问；
- symbol plist 用 `inst.namespace().plist`，DPL 变量用 `inst.namespace().dpl`，
  普通 list 保持为 Python list，三者不自动互转；DPL 只提供与 CIW 同步的活引用。

