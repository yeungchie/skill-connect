# 值模型与命名空间

`inst.namespace` 是命名空间集合，不是单个命名空间：

```python
inst.namespace()              # 默认命名空间 IL
inst.namespace("ycPathLib")   # 等价于 inst.namespace.ycPathLib / inst.namespace["ycPathLib"]
```

## 命名空间作用域

```python
ns = inst.namespace("ycPathLib")
ns.name          # "ycPathLib"
ns.instance      # 所属 Instance

ns.function      # 函数访问器；短别名 ns.func
ns.variable      # 变量访问器；短别名 ns.var
ns.plist         # plist 访问器
ns.dpl           # DPL 访问器
```

- 绑定后的访问器只作用于该命名空间；不接受 `NS::name` 或 `NS:::name` 限定名，跨命名空间必须重新从 `inst.namespace(...)` 选择。
- 命名空间不能嵌套；不存在的命名空间抛 `NamespaceNotFound`；`inst.namespace._get(name)` 可返回 `None`。
- 名字是合法 Python 标识符时可用属性访问；下划线开头、含特殊字符或 Python 关键字的名字用下标访问。下划线开头保留给代理辅助方法。
- `ns.func.foo is ns.func["foo"]`：同一命名空间的同一函数对象复用；不同命名空间互不复用。函数名原样保留，不做大小写或驼峰转换。
- `ns.var.x` 与 `ns.var["x"]` 读写同一变量；`del ns.var.x` 解除绑定；`ns.var._is_bound("x")` 判断；`ns.var._get("x", default)` 带默认值读取。
- 任何变量名以 `_` 开头时只能用下标访问，例如 `ns.var["_ref"]`。`ns.variable.get` 这类名字优先按 SKILL 符号解析，代理辅助方法统一以下划线开头。
- 函数调用：`ns.func.name(...)` 或 `ns.func["name"](...)`；SKILL `alias(f ff)` 定义的名字可直接调用，位置参数和关键字参数按原语义传递。
- 函数文档：`fn.__doc__` 按需查询 cdsFinder 文档并缓存；实例忙或查询超时返回 `None` 且不缓存，下次重试；确认无文档（含用户过程和 `yc*` 函数）后缓存 `None`。`inspect.getdoc(fn)` 也可用。
- 仅默认命名空间 `IL` 有官方函数补全缓存；默认在首次绑定实例时取得（`lazy_init=True` 时在首次补全时取得），`dir(inst.namespace().func)` 只包含清洗后的小写标识符官方函数名。该列表只用于补全，不代表完整函数范围；不提供变量成员枚举。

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
len(items)                  # 每次都查询远端
items[0]                    # 按索引读取
items[0] = 10               # 写回原位置
del items[0]
items.append(3)
items.extend([4, 5])
items.insert(1, 2)
items.pop()
items.remove(3)
items.reverse()
items.sort()
items[1:3]                  # 返回原生 list
items[1:3] = [7, 8]         # 写回远端，可改变长度
items + [9]                 # 返回原生 list
items.copy()                # 返回原生 list
list(items)                 # 返回原生 list
```

- 所有 list 都返回 `SkillList`；`nil` 和空 list 都返回 `SkillList()`，布尔值为假。
- 索引与原地修改作用于原链表槽位；`reverse()`、`sort()`、`insert()`、`del`、切片赋值保持原链表头身份，其他指向同一链表的变量能看到修改。
- 非空链表不能通过原地修改变成空表：`del` 最后一个元素、`pop()` 唯一元素、切片清空、`*= 0` 等会抛 `ValueError`；需要清空时给槽位显式赋 `[]`。不提供 `clear()`。如果有其他变量共享同一链表，给一个槽位赋 `[]` 只会断开该槽位，其他变量仍指向旧链表；没有既保持共享关系又原地清空的 API。
- 切片、`copy()`、`list(...)`、`+`、`*` 返回原生 `list`；其中嵌套元素仍可能是 `SkillList`，可继续读写。
- `copy()`、切片和 `list(...)` 会物化完整列表；大列表批量取值优先 `copy()`，`list(items)` 使用默认页大小 1 的迭代器。
- `iter(items)` 默认页大小为 1，每次 `next()` 才取一个元素，迭代期间对尚未读取元素的远端修改可见。`SkillListIter(items, page_size=N)` 可自定义分页；`N > 1` 时已取回页内元素是快照，看不到页内后续修改。
- `sort()` 先把整个列表取回 Python 排序，再原地写回各元素；排序期间远处变化会被覆盖。
- `index()` / `count()` / `in` 按 SKILL `equal` 比较；`index` 的 `start` / `stop` 与 Python 一致。
- 索引操作在 SKILL 侧按链表定位，是 O(n) 级别；大列表避免逐元素远程调用，优先在 SKILL 侧批量处理或使用 `copy()` / 分页。
- `repr` 由服务端生成 SKILL 风格文本（每层最多 5 个元素、最多两层、超长字符串截断），生成失败显示 `SkillList(<unavailable>)`；不要用它作为数据源。
- 不可哈希，不能作为 dict key 或 set 元素。
- `items.release()` 或 `with items:` 可提前释放引用；不调用则由 Python GC 批量释放。引用不设 TTL；会话结束后由服务端统一清理。

## `SkillTable`

`SkillTable` 是 SKILL table 的活映射；读、写、遍历都通过独立操作访问远端。

```python
tb = inst.namespace().variable.cfg
tb["a"]        # string key
tb["a"] = 2
tb.a           # symbol key，等价于 SKILL 的 tb['a]
tb.a = 3
tb["nested"]   # 嵌套 table 仍是 SkillTable
len(tb)
"a" in tb
del tb["a"]    # 删除 key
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
- 本地构造的 `SkillTable` 传给 SKILL 时会创建新 table，无默认值；缺键读回 `Symbol("unbound")`。需要默认值 `nil` 时在 SKILL 侧建表再赋值：

```python
from skill_connect import Symbol, SkillTable

local = SkillTable([(Symbol("name"), "top"), ("note", "created from Python")])
inst.namespace().variable.cfg = local

table = inst.namespace().func.makeTable("cfg", None)  # 默认值 nil 的活引用
inst.namespace().variable.cfg = table
```

- `with tb:` 或 `tb._release_now()` 可提前释放引用；引用按会话隔离，不设 TTL。

## `SkillObject`

`SkillObject` 代表 CIW 中不可序列化的对象、funobj 或 symbol；它是活引用，不是快照。

```python
obj.attr                # 等价于 obj->attr
obj["attr"]
obj.attr = "x"
obj["_a"]               # 下划线开头只能下标

for name in obj:        # ->? 的属性名
    value = obj[name]
"attr" in obj
```

代理辅助操作统一放在两个视图中，避免遮蔽同名 SKILL 属性：

```python
obj.__skill__.attributes()       # list[Symbol]
obj.__skill__.attribute_pairs()
obj.__skill__.has("attr")        # 不要用 hasattr 判断存在性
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

数据库对象的 `~>` 属性通过 `__db__` 访问，例如 cellview 的库/单元/视图名：

```python
print(cv.__db__.libName, cv.__db__.cellName, cv.__db__.viewName)
cv.__db__.lpp = value
```

- funobj 与绑定实例的 symbol 可以直接调用：`fn(1)`、`fn(arg=2)`。名字与 Python 辅助方法冲突时用 `obj.__skill__.call("name", ...)`。
- `SkillObject` 传参或赋值时以活引用传回，在 CIW 端仍是同一对象。
- `hasattr(obj, "foo")` 不可靠：缺失属性可能返回 nil 也可能报错；用 `obj.__skill__.has("foo")`。
- `repr(obj)` 优先实时调用 SKILL `printself`；若引用创建时的 `%A` 与 `%N` 一致，则直接使用快照，不发远程调用。实时调用因忙、断开或超时失败时回退到创建时快照并加 `*`；`obj.__skill__.printself()` 可主动刷新快照，发现变化后转为动态 `repr`。
- `cv.__skill__.attributes()` 首次查询后按对象缓存，供 REPL 补全使用；需要重新拉取时用 `refresh()`。
- `with obj:` 或 `obj.release()` 可提前释放引用；对象回收时按批释放，会话结束时全部释放。

## plist、DPL 与 `Symbol`

```python
a = inst.namespace().plist(Symbol("a"))   # plist 活映射
a = inst.namespace().plist.a              # 等价写法
a.x
a["y"] = 20
del a.x
a._to_dict()

d = inst.namespace().dpl.a                # DPL 活引用
d = inst.namespace().dpl["a"]
d.x                                       # get(d 'x)
d.x = 10                                  # putprop(d 10 'x)
del d.x                                   # remprop
d._head
d._keys()
d._items()
d._to_list()
```

- `SkillPlist` 是活映射，即使 plist 为空也可以继续写入；辅助接口以下划线开头，同名 key 用下标访问。
- `ns.dpl` 首次读取时校验变量已绑定且为合法 DPL；变量不存在抛 `UnboundVariable`，结构非法抛 `DPLFormatError`。DPL 属性名按 SKILL 语义是 symbol，`d.x` 与 `d["x"]` 等价；属性名以下划线开头时用下标。缺失属性按 SKILL `get` 的结果返回空值，不报错。
- plist 与 DPL 的辅助接口都以下划线开头（如 `_get` / `_keys` / `_items` / `_to_dict` / `_refresh`），避免与同名 SKILL 属性冲突。
- `Symbol("name")` 用于显式创建 symbol：`SkillTable` 的 symbol key、plist key、需要 symbol 参数的函数调用。`tb.a` 与 `tb["a"]` 不混用。
