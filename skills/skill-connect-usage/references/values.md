# 值模型与命名空间

`inst.namespace` 是命名空间集合，不是单个命名空间：

```python
inst.namespace()  # 默认命名空间 IL
# 等价于 .SomeNamespace / ["SomeNamespace"]
inst.namespace("SomeNamespace")
```

## 命名空间作用域

```python
ns = inst.namespace("SomeNamespace")
ns.name      # "SomeNamespace"
ns.instance  # 所属 Instance

ns.function  # 函数访问器；短别名 ns.func
ns.variable  # 变量访问器；短别名 ns.var
ns.plist     # plist 访问器
ns.dpl       # DPL 访问器
```

- 绑定后的访问器只作用于该命名空间；不接受 `NS::name` 或 `NS:::name` 限定名，跨命名空间必须重新从 `inst.namespace(...)` 选择。
- 命名空间不能嵌套；不存在的命名空间抛 `NamespaceNotFound`；`inst.namespace._get(name)` 可返回 `None`。
- 名字是合法 Python 标识符时可用属性访问；下划线开头、含特殊字符或 Python 关键字的名字用下标访问。下划线开头保留给代理辅助方法。
- `ns.func.foo is ns.func["foo"]`：同一命名空间的同一函数对象复用；不同命名空间互不复用。函数名原样保留，不做大小写或驼峰转换。
- `ns.var.x` 与 `ns.var["x"]` 读写同一变量；`del ns.var.x` 解除绑定；`ns.var._is_bound("x")` 判断；`ns.var._get("x", default)` 带默认值读取。
- 任何变量名以 `_` 开头时只能用下标访问，例如 `ns.var["_ref"]`。`ns.variable.get` 这类名字先按 SKILL 符号解析，代理辅助方法统一以下划线开头。
- 函数调用：`ns.func.name(...)` 或 `ns.func["name"](...)`，其中 `name` 为实际查到的函数名；SKILL `alias` 定义的名字可直接调用。SKILL 命名参数（`fn(?name value)`）在 Python 中用关键字参数 `fn(name=value)` 传递，也接受带 `?` 的键，例如 `ns.func.some_function(param="value")`。
- 函数文档：`fn.help()` / `fn.__doc__` 按需查询 cdsFinder 文档并缓存；实例忙或查询超时返回 `None` 且不缓存，下次重试；确认无文档（含用户自定义函数等）后缓存 `None`。函数不存在时也可能返回 `None`，不能用 `__doc__` 判断函数是否存在；需要严格区分时用 `fn.document()`（忙/超时抛异常，`None` 仅表示确认无文档）。`inspect.getdoc(fn)` 也可用。
- 函数元数据：`fn.describe()` 捕获 SKILL `describe` 输出并去除首尾空白，无输出返回 `None`；`fn.arglist()` 返回参数元组 `tuple`（元素为 `Symbol` 或字符串，零参数为 `()`，函数不存在抛 `FunctionNotFound`）。两者以 `queue=False`、10 秒超时查询，忙或超时抛 `BusyError` / `SkillTimeout`。
- 仅默认命名空间 `IL` 有官方函数补全缓存；默认在首次函数发现/补全时取得（显式 `lazy_init=False` 时在绑定阶段预热），`dir(inst.namespace().func)` 与 `ns.search_functions(pattern="")` 只包含清洗后的小写标识符官方函数名。`search_functions` 在本地缓存中按正则 `re.search` 匹配并返回排序去重的 `tuple[FunctionCall, ...]`；空 pattern 匹配全部，需要全匹配时自行写 `^...$`；不发远端请求；仅 `IL` 命名空间可用，其他命名空间抛 `ValueError`。该列表只用于补全与发现，不代表完整函数范围；不提供变量成员枚举。

## 类型映射

| SKILL | Python |
| --- | --- |
| `nil` / 空 list | `SkillList()`（假值，不是 `None`） |
| `t` | `True` |
| 内部谓词的假值 | `False` |
| number / string | `int` / `float` / `str` |
| symbol | `Symbol("name")`；绑定实例后可直接调用 |
| funobj | `SkillObject`；可直接调用 |
| list | `SkillList` 活引用（嵌套元素也可为 `SkillList`） |
| table | `SkillTable` 活映射 |
| plist | `SkillPlist` |
| DPL | `DPL` |
| 其他不可序列化对象 | `SkillObject`（CIW 中的活引用；`RemoteRef` 是旧别名） |

Python 写入 SKILL：`None` → 空值/null（在 table 中赋值只改值、不移除 key）；`True` / `False` → 布尔；`Symbol("x")` → symbol；`list` / `tuple` → SKILL list；`dict` → 普通 table；本地构造的 `SkillTable` → 新建 table；已经持有的活引用按引用传回，不复制。大参数和嵌套大值由客户端自动分块上传，不需要手工编码。

## `SkillList`

`SkillList` 是 SKILL 链表的活引用，继承 `Sequence` 但**不是** `list` 子类。

```python
items = inst.namespace().variable.items
len(items)     # 每次都查询远端
items[0]       # 按索引读取
items[0] = 10  # 写回原位置
del items[0]
items.append(3)
items.extend([4, 5])
items.insert(1, 2)
items.pop()
items.remove(3)
items.reverse()
items.sort()
items[1:3]           # 返回原生 list
items[1:3] = [7, 8]  # 写回远端，可改变长度
items + [9]          # 返回原生 list

# to_list() 返回原生外层 list 快照；deep=True 递归转换嵌套列表
items.to_list()
items.to_list(deep=True)
list(items)  # 返回原生 list
```

- 所有 list 都返回 `SkillList`；SKILL 的 `nil` 和空 list 是同一个值，都返回 `SkillList()`（假值，不是 `None`），Python 侧无法区分。`inst.exec("nil")` 与 `inst.exec("list()")` 的 `result.value` 都是 `SkillList()`；判空用 `not value` / `len(value) == 0` / `value.to_list() == []`，需要文本断言时在 SKILL 侧用 `lsprintf("%L" nil)` 取得 `"nil"` 字符串，不要依赖 `repr(SkillList())`。
- 索引与原地修改作用于原链表槽位；`reverse()`、`sort()`、`insert()`、`del`、切片赋值保持原链表头身份，其他指向同一链表的变量能看到修改。
- 非空链表不能通过原地修改变成空表：`del` 最后一个元素、`pop()` 唯一元素、切片清空、`*= 0` 等会抛 `ValueError`；需要清空时给槽位显式赋 `[]`。不提供 `clear()`。如果有其他变量共享同一链表，给一个槽位赋 `[]` 只会断开该槽位，其他变量仍指向旧链表；没有既保持共享关系又原地清空的 API。
- 切片、`to_list()`、`list(...)`、`+`、`*` 返回原生外层 `list`；其中嵌套元素仍可能是 `SkillList`，可继续读写。`to_list(deep=True)` 与迭代器的 `deep=True` 递归把嵌套列表转为原生 list；对象、table 仍是活引用，递归最多展开 32 层，更深处的列表保留为 `SkillList`。
- 切片和 `to_list()` 会一次物化完整外层列表；`to_list(deep=True)` 同时展开嵌套列表。`iter(items)`/`list(items)` 默认按服务端字节预算动态分页，客户端只持有当前页；`SkillListIter(items, page_size=None, *, deep=False)` 可显式分页：`page_size=None` 动态分页，显式整数按固定条数分页，`deep=True` 把页内嵌套列表转为原生 list。`page_size=1` 每次只取一个元素并实时反映远端修改，`page_size > 1` 或默认分页下已取回页内元素是快照。迭代器只在需要下一页时请求远端，提前停止后不再取页，生成器关闭或被回收时释放远端游标。
- `sort()` 先把整个列表取回 Python 排序，再原地写回各元素；排序期间远处变化会被覆盖。
- `index()` / `count()` / `in` 按 SKILL `equal` 比较；`in` 是元素 membership 判断，不是子串或模式匹配；`index` 的 `start` / `stop` 与 Python 一致。
- 索引操作在 SKILL 侧按链表定位，是 O(n) 级别；每个元素访问都是一次远端请求，批量操作可放到 SKILL 侧或使用 `to_list()` / 分页。
- `repr` 由服务端生成有界 SKILL 风格文本（每层最多 5 个元素、最多两层、字符串与总长截断，循环引用以占位符结束），生成失败显示 `SkillList(<unavailable>)`；它是展示文本，数据通过索引 / `to_list()` 读取。
- 不可哈希，不能作为 dict key 或 set 元素。
- `items.release()` 或 `with items:` 可提前释放引用；不调用则由 Python GC 批量释放。引用不设 TTL；会话结束后由服务端统一清理。

## `SkillTable`

`SkillTable` 是 SKILL table 的活映射；读、写、遍历都通过独立操作访问远端。

```python
tb = inst.namespace().variable.cfg
tb["a"]  # string key
tb["a"] = 2
tb.a  # symbol key，等价于 SKILL 的 tb['a]
tb.a = 3
tb["nested"]  # 嵌套 table 仍是 SkillTable
len(tb)
"a" in tb
del tb["a"]  # 删除 key
for key in tb:
    value = tb[key]
```

- `tb.a` 使用 SKILL symbol key；`tb["a"]` 使用 string key；两者不是同一个 key。属性名必须是合法 Python 标识符；其他情况用 `tb[Symbol("...")]` 或字符串下标。
- 缺失 key 返回 table 的默认值：
  - 默认值为 `nil` → 返回 `SkillList()`；继续对它写入会在原 table 中创建该 key；
  - 无默认值 → 返回 `Symbol("unbound")`；
  - 用 `key in tb` 判断存在性（当前实现按 key 遍历，O(n)）。
- `tb._get(key, default)` 是存在性读取：key 不存在时返回你传入的 `default`，**不会**回退到 table 的默认值；要读取 table 默认值请用 `tb[key]`。
- 辅助接口以下划线开头：`_get(key, default=None)`、`_keys()`、`_values()`、`_items()`、`_to_entries()`、`_to_dict()`、`_refresh()`、`_release_now()`。`tb.keys`、`tb.values`、`tb.get`、`tb.release` 是查同名 symbol key，不是辅助方法。
- `_to_dict()` 仅在所有 key 可哈希且互不冲突时可用，否则抛 `TableKeyNotConvertible`；没有默认 `nil` 的缺失 key 语义，需要原样访问请用下标。
- `del tb[key]` 删除 key；`tb[key] = None` 只把值设置为 nil，不移除 key。
- 本地构造的 `SkillTable` 传给 SKILL 时会创建新 table，无默认值；缺键读回 `Symbol("unbound")`。需要默认值 `nil` 时在 SKILL 侧创建带默认值的 table 再赋值：

```python
from skill_connect import Symbol, SkillTable

local = SkillTable([(Symbol("name"), "top"), ("note", "created from Python")])
inst.namespace().variable.cfg = local
# 需要默认值 nil 时，可调用 SKILL 侧创建 table 的函数后赋值；函数名与参数可从函数发现接口查询
```

- `with tb:` 或 `tb._release_now()` 可提前释放引用；引用按会话隔离，不设 TTL。

## `SkillObject`

`SkillObject` 代表 CIW 中不可序列化的对象、funobj 或 symbol；它是活引用，不是快照。

```python
obj.attr  # 等价于 obj->attr
obj["attr"]
obj.attr = "x"
obj["_a"]  # 下划线开头只能下标

for name in obj:  # ->? 的属性名
    value = obj[name]
"attr" in obj
```

代理辅助操作统一放在两个视图中，避免遮蔽同名 SKILL 属性：

```python
obj.__skill__.attributes()  # list[Symbol]
obj.__skill__.attribute_pairs()
obj.__skill__.has("attr")  # 存在性检查
obj.__skill__.get("attr")
obj.__skill__.set("attr", "x")
obj.__skill__.call("methodName", arg1, arg2)
obj.__skill__.keys()
obj.__skill__.items()
obj.__skill__.to_dict()
obj.__skill__.refresh()
obj.__skill__.printself()
obj.__skill__.release()
```

数据库对象的 `~>` 属性通过 `__db__` 访问：

```python
print(obj.__db__.some_attribute)
obj.__db__.some_attribute = value
```

- 单个数据库对象通常也支持直接属性访问（`obj.attr` 走 `->`，`obj.__db__.attr` 走 `~>`，两者常返回相同结果）；`__db__` 用于明确表达 `~>` 语义。SKILL 侧 `~>` 对列表左值会逐项取值，Python 侧不隐式展开，需要显式遍历或服务端批量处理。
- `__db__` 只提供 `~>` 属性读写（属性、下标与赋值），没有 `has()` / `get()` / `attributes()` 等辅助方法；`obj.__db__.has("x")` 会被当作访问 `obj~>has` 并静默得到空 `SkillList()`。`->` 属性存在性检查用 `__skill__.has()`；`~>` 缺失属性同样返回 nil。
- funobj 与绑定实例的 symbol 可以直接调用：`fn(1)`、`fn(arg=2)`。名字与 Python 辅助方法冲突时用 `obj.__skill__.call("name", ...)`。
- `SkillObject` 传参或赋值时以活引用传回，在 CIW 端仍是同一对象。
- `hasattr(obj, "foo")` 不可靠：缺失属性可能静默返回 nil（表现为空 `SkillList()`）也可能报错；`->` 属性存在性由 `obj.__skill__.has("foo")` 返回。
- `repr(obj)` 优先实时调用 SKILL `printself`；若引用创建时的 `%A` 与 `%N` 一致，则直接使用快照，不发远程调用。实时调用因忙、断开或超时失败时回退到创建时快照并加 `*`；`obj.__skill__.printself()` 可主动刷新快照，发现变化后转为动态 `repr`。
- `cv.__skill__.attributes()` 首次查询后按对象缓存，供 REPL 补全使用；需要重新拉取时用 `refresh()`。
- 对象属性每次读写都是一次远端请求（`__db__` 同理）；遍历大量对象逐属性取值会放大往返耗时，可寻找一次返回整表数据的函数，或在没有对应结构化接口时把循环放到服务端一次性执行。
- `with obj:` 或 `obj.__skill__.release()` 可提前释放引用；对象回收时按批释放，会话结束时全部释放。

## 在 SKILL 代码中使用活引用

公共函数 `skill_expr(obj)` 接受 `SkillList`、`SkillTable`（含本地字面量）、`SkillObject`、`DPL`、`SkillPlist`、`FunctionCall`、`SkillForm`、Python `list` / `tuple` / `dict` 或其他可转换为 SKILL 的标量（`None` / `bool` / `int` / `float` / `str` / `Symbol`），返回可直接拼接进 `inst.exec(...)` 的 SKILL 表达式；生成本身不访问远端：

```python
from skill_connect import skill_expr

items = inst.namespace().variable.items
inst.exec(f"some_function({skill_expr(items)})")  # IL:::items

tb = inst.namespace().variable.cfg
inst.exec(f"some_function({skill_expr(tb)})")  # ycSkillConnect::RefValue("r_...")

nested = tb["nested"]
inst.exec(f"some_function({skill_expr(nested)})")  # ycSkillConnect::LocValue("...")

inst.exec(f"1 + {skill_expr(2)}")  # 1 + 2

fn = inst.namespace().func.getVersion
skill_expr(fn)  # 'getVersion

dpl = inst.namespace().dpl.some_dpl
skill_expr(dpl)  # IL:::some_dpl
```

- 变量槽位的 `SkillList` 直接返回命名空间变量路径（如 `IL:::items`）；其他有宿主位置的 `SkillList` 返回 `ycSkillConnect::LocValue(...)`；无宿主列表以及 `SkillTable` / `SkillObject` 返回 `ycSkillConnect::RefValue(...)`。
- `FunctionCall` 生成函数符号表达式（默认命名空间 `'name`，其他命名空间 `'ns:::name`）；`DPL` 生成变量路径；`SkillPlist` 生成 `plist('symbol)`；`SkillForm` 原样返回其形式源码；Python `list` / `tuple` 生成 `list(...)`，`dict` 与本地 `SkillTable` 生成 table 构造表达式。
- 标量映射：`None` / `False` → `nil`，`True` → `t`，整数与有限浮点用数字字面量，字符串转义为 SKILL 字符串，`Symbol` 生成 `'name`，不适合直接书写的名字生成等价的符号构造表达式；非有限浮点抛 `ValueError`，其他不支持的类型抛 `TypeError`。
- 表达式指向远端当前值，不是快照；执行时读取当时的内容。
- 表达式字符串不持有引用。执行前必须让来源活对象保持存活，例如先赋给局部变量；`skill_expr(ns.variable.cfg)` 这类临时链式结果可能在执行前被回收。依赖 `$ref` 的表达式在 `release()`、对象被回收或会话关闭后失效；变量路径指向槽位本身，执行时读取槽位当时的值。
- 该接口返回可拼入 `inst.exec(...)` 的表达式；无需拼接时也可直接使用结构化 API。

## 语法形式与宏调用

`getd` 对 `foreach` / `setof` / `when` / `if` / `let` 等返回 `(syntax:...)`，它们是 SKILL 语法形式；`defmacro` 定义的用户宏也使用同一路径。调用方无需区分，关键是传入未求值形式。`FunctionCall.form(*args, **kwargs)` 只构造形式、不发请求；当 `ns.func.name(...)` 的参数含 `SkillForm` 时，客户端发送 `call_form`，服务端用 `evalstring` 执行整条形式：

```python
from skill_connect import Symbol, SkillForm

mapped = ns.func.foreach(
    Symbol("mapcar"),
    x := SkillForm("x"),
    ns.var.items,
    x + 1,
)
```

- 选择规则：构造某个 SKILL 函数/语法形式的一次调用时优先用 `fn.form(...)`；只有无法用单次调用表达的原始语法（赋值、属性访问 `obj->attr`、`'symbol`、运算符起点、多语句 `{}` 等）才直接写 `SkillForm(...)`。`.form(...)` 返回的就是 `SkillForm`，两者可互相嵌套，且都不执行。
- 形式中的变量用 `SkillForm("x")` 表示（它参与新表达式构造）；需要符号字面量 `'x` 时用 `SkillForm("'x")`；`mapcar` 这类纯符号选择符用 `Symbol("mapcar")`。普通调用中的 `Symbol` 仍表示符号值。
- 形式参数接受 `skill_expr` 支持的所有类型：活引用与 `FunctionCall` 等生成对应 SKILL 表达式，Python 标量生成字面量，Python `list` / `tuple` 生成 `list(...)`，`dict` 与本地 `SkillTable` 生成 table 构造表达式，嵌套 `SkillForm` 原样嵌入。
- 需要原始语法时用 `SkillForm("...")`；普通调用中参数不含 `SkillForm` 时不会切换为形式模式。
- `SkillForm` 支持 `+ - * / // % **`、`& | ^ << >>`、`< <= > >= == !=` 与一元 `-` / `+` / `~` 运算符组合并保留优先级，也支持 `x[key]` 与 `x[start:stop:step]` 切片、`abs(x)` / `math.floor(x)` / `math.ceil(x)`，例如 `SkillForm("x") > 2` 得到 `x > 2`；多个源码参数或单字符串多语句会生成 `{...}` 顺序分组（返回最后一个值），例如 `SkillForm("x = 1", "x + 2")` 与 `SkillForm("x = 1 x + 2")` 都得到 `{x = 1 x + 2}`，单一原子/调用/已括号分组保持原样；`==` / `!=` 同样生成 SKILL 表达式，逻辑运算需直接使用 `SkillForm("...")`。
- `SkillForm` 成员访问与切片自动在服务端运行时解析：`x.name` 生成 `ycSkillConnect::FormGetAttr(x 'name)`，`x["name"]` 生成 `ycSkillConnect::FormGetItem(x "name")`，`x[Symbol("name")]` 生成 `ycSkillConnect::FormGetItem(x 'name)`，`x[start:stop:step]` 生成 `ycSkillConnect::FormGetSlice(x start stop step)`；`FormGetAttr` 对 table 按符号键索引，对 object、DPL、symbol plist 读取成员（对应 `x->name`、`getq`、`getqq` 语义；symbol plist 的基对象需为符号值，如 `SkillForm("'sym")` 或保存符号值的变量）；`FormGetItem` 对 table 按键索引（保留符号键/字符串键和默认值），对 list 按整数下标读取（支持负索引），其他类型按属性读取；`FormGetSlice` 对 list 按 Python 切片语义读取，对 string 按 UTF-8 码点切片，省略边界传 `nil`。任意 `SkillForm` 可调用：`x.method(...)` 生成 `funcall(ycSkillConnect::FormGetAttr(x 'method) ...)`；访问结果可链式嵌套；无需指定类型。
- `SkillForm` 仅用于表达式构建，不可迭代/解包；需要取结果元素时继续用表达式索引组合。
- 高性能场景优先把多步语句、循环或条件写进单个 `SkillForm`（多参数或单字符串多语句以 `{...}` 顺序执行），通过一次 `call_form` 在服务端完成，避免 Python 侧逐元素多次远端请求。

## plist、DPL 与 `Symbol`

```python
# 始终返回 plist 活映射，空 plist 也可以写入
a = inst.namespace().plist(Symbol("some_plist"))
a = inst.namespace().plist.some_plist  # 等价写法
a.x
a["y"] = 20
del a.x
a._to_dict()

d = inst.namespace().dpl.some_dpl  # DPL 活引用
d = inst.namespace().dpl["some_dpl"]
d.x       # 读取属性
d.x = 10  # 写入属性
del d.x   # 删除属性
d._head
d._keys()
d._items()
d._to_list()
```

- `SkillPlist` 是活映射，即使 plist 为空也可以继续写入；辅助接口以下划线开头，同名 key 用下标访问。
- `ns.dpl` 首次读取时校验变量已绑定且为合法 DPL；变量不存在抛 `UnboundVariable`，结构非法抛 `DPLFormatError`。DPL 属性名是 symbol，`d.x` 与 `d["x"]` 等价；属性名以下划线开头时用下标。缺失属性返回空值，不报错。
- plist 与 DPL 的辅助接口都以下划线开头（如 `_get` / `_keys` / `_items` / `_to_dict` / `_refresh`），避免与同名 SKILL 属性冲突。
- `Symbol("name")` 用于显式创建 symbol：`SkillTable` 的 symbol key、plist key、需要 symbol 参数的函数调用。`tb.a` 与 `tb["a"]` 不混用。
