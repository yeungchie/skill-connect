# 遗留项

以下事项需要用户决策、真实 GUI CIW 环境或额外实测，当前实现按安全默认值处理。

## 环境受限

- **完整 GUI CIW 的 L3 验收**：远端 `dbAccess` 是无头环境，`geGetEditCellView` / `hiGetCurrentWindow` / `geOpen` 等 GUI API 不存在。需在真实 Virtuoso CIW 中加载 bootstrap，重跑 cellview 读写、`~>` 写入、窗口相关引用。
- **TTL 到期的长跑实测**：引用 30 分钟、传输/大参数 5 分钟的清理路径已实现，但未做真实等待到期的长跑验证；当前以代码路径与短 TTL 单测覆盖。

## 需要决策

- **MFA / 复杂跳板**：密码与公钥认证已可用；MFA、ProxyJump 等自动化策略需要决定。

## 待实现

- **OP `call`/`funcall` 参数直传**：目前调用参数会生成 `nth(n _ycSkillConnectArgs)` 后再 `evalstring`；参数多时是 O(n²)。已实测可直接用 `apply(_ycSkillConnectObj->foo l_call)` / `apply(_ycSkillConnectObj l_call)`，`call` 只需一次 `evalstring` 取 funobj。作为独立性能优化项，暂不与日志实现混做。
- **SKILL `cond`→`case`**：把对单一值做 `==` 的分派改成 `case`，重点检查 `op.il` 的 `t_op`、`bootstrap.il::_HandleLine` 的 `t_kind`、`arg.il` 的 `kind`/`t_tag`、`state.il` 的传输 `kind`。类型判断类 `cond` 不在此列。
- **SKILL `append1` 热点**：`_RefLog` 每次建引用追加，且清理/计数/淘汰/删除都会扫全表，存在 O(n²) 风险，改 `tconc`/`lconc` 并考虑计数表；`op.il` 的 `_ycSkillConnectArgs` kwargs/attr_set/db_set/set_var 追加也改用 `tconc`/`lconc`。`bootstrap.il::Start` 的 args 已改 `tconc`。
- **SKILL `member` 查表**：`op.il` 的 `member(t_op list(...))` 在每次 OP 上线性遍历。改为函数内 `#.makeTable(...)` 读期表，配合 `unless(tbl~>?)` 一次性填充；不重建 table，也不新增模块级变量。`bootstrap.il::Start` 的 transport 校验优先级低。
- **SKILL 正则预编译**：高频的 `pcreMatchp`/`pcreReplace` 改 `pcreExecute`/`pcreReplace` + `#.pcreCompile` 读期预编译；重点 `op.il::_OpNameOk`、`bootstrap.il::_HandleLine` 行尾清理、`state.il::_RefKind`；`Start` 里的 code/path 正则优先级低。
- **chunk 大小配置**：内联预算已可按会话配置；单块大小 `_ycSkillConnectChunk` 仍是固定 64 KiB。
- **二进制字符串回退**：NUL / 非法 UTF-8 仍没有 Base64 回退；`bytes` 在客户端明确拒绝。
- **耗时字段**：`Result.queue_ms` / `exec_ms` / `transfer_ms` 尚未赋值。

## 已知限制

- 一个 `Client` 连接不是线程安全的；并发请求请每个线程使用独立 `Client`。
- 服务端要求 Python 3.12+；旧环境需用 `uv python find 3.12` 或安装 3.12。
- 服务端只支持 Linux 部署；Windows 不作为部署目标。
- 不可序列化对象的属性缺失可能返回 nil 也可能报错；判断存在性请用 `obj.__skill__.has(name)`，不要依赖 `hasattr`。
- namespace 没有成员枚举 API；`inst.namespace.<ns>.function._names()` / `.variable._names()` 返回空列表。
- 用户级 API 始终返回完整值；分块只用于传输与背压，不提供 `stream=True`。
