# 遗留项

以下事项需要用户决策、真实 GUI CIW 环境或额外实测，当前实现按安全默认值处理。

## 环境受限

- **完整 GUI CIW 的 L3 验收**：远端 `dbAccess` 是无头环境，`geGetEditCellView` / `hiGetCurrentWindow` / `geOpen` 等 GUI API 不存在。需在真实 Virtuoso CIW 中加载 bootstrap，重跑 cellview 读写、`~>` 写入、窗口相关引用。
- **真实 ProxyJump 成功链路**：离线测试可验证配置解析、Paramiko 拒绝与系统 SSH 参数透传；真实跳板机链路需在具备跳板环境时补一次端到端验收。

## 待实现

- **chunk 大小配置**：内联预算已可按会话配置；单块大小 `_ycSkillConnectChunk` 仍是固定 64 KiB。

## 已知限制

- **交互式 MFA**：系统 SSH 以 `BatchMode=yes` 运行，不会提示密码或 keyboard-interactive/OTP；Paramiko 密码路径也不能完成 keyboard-interactive/MFA。初版要求公钥/agent，或在 skill-connect 之外建立可复用的 SSH 连接（例如 ControlMaster）。
- **Paramiko 与 ProxyJump**：密码认证走 Paramiko，不支持 `ProxyCommand` / `ProxyJump`，检测到会直接报错；需要跳板时使用系统 SSH + 公钥，并写在 `~/.ssh/config`。
- 一个 `Client` 连接不是线程安全的；并发请求请每个线程使用独立 `Client`。
- Virtuoso 进程仍然存活、但 CIW 卡在模态对话框/死锁/超长操作时，没有可靠的“死亡”信号；
  这类情况仍返回 `timeout` / `uncertain`，不会强行判死。
- 服务端要求 Python 3.12+；旧环境需用 `uv python find 3.12` 或安装 3.12。
- 服务端只支持 Linux 部署；Windows 不作为部署目标。
- `SkillList` 是活引用，不是 `list` 子类；`isinstance(x, list)` 为假，需要原生列表时用
  `copy()` / `list(x)` / 切片。`len()` 和逐元素读取都是远端调用，不做本地缓存。
- `SkillList.sort()` 先物化到 Python 排序再整体写回；排序期间远端列表若被其他操作修改，
  会被本次写回覆盖。
- 超大列表不需要客户端一次性复制；但 `copy()`、`list(x)`、`+`、`*` 和 `sort()` 仍会
  物化完整列表。元素级读写是 O(n)（SKILL 列表按索引定位）。
- 性能基线（dbAccess 实测）：100 万元素列表 `nth(500000)` 约 1 ms/次（10000 次 10 s），
  `setcar(nthcdr(500000))` 约 1.1 ms/次；创建 10 万个引用约 2 s。高频随机索引大列表时
  应改用批量切片或本地物化。
- 每个活引用在客户端都有一个 Python 包装对象和 `weakref.finalize`；百万级对象会产生
  相应的内存与 GC 开销。批量释放只减少网络消息，不消除单对象包装成本。
- 不可序列化对象的属性缺失可能返回 nil 也可能报错；判断存在性请用 `obj.__skill__.has(name)`，不要依赖 `hasattr`。
- namespace 没有成员枚举 API；`inst.namespace.<ns>.function._names()` / `.variable._names()` 返回空列表。
- 用户级 API 始终返回完整值；分块只用于传输与背压，不提供 `stream=True`。
