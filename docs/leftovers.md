# 遗留项

以下事项需要用户决策、真实 GUI CIW 环境或额外实测，当前实现按安全默认值处理。

## 环境受限

- **完整 GUI CIW 的 L3 验收**：远端 `dbAccess` 是无头环境，`geGetEditCellView` / `hiGetCurrentWindow` / `geOpen` 等 GUI API 不存在。需在真实 Virtuoso CIW 中加载 bootstrap，重跑 cellview 读写、`~>` 写入、窗口相关引用。

## 需要决策

- **MFA / 复杂跳板**：密码与公钥认证已可用；MFA、ProxyJump 等自动化策略需要决定。

## 待实现

- **chunk 大小配置**：内联预算已可按会话配置；单块大小 `_ycSkillConnectChunk` 仍是固定 64 KiB。

## 已知限制

- 一个 `Client` 连接不是线程安全的；并发请求请每个线程使用独立 `Client`。
- Virtuoso 进程仍然存活、但 CIW 卡在模态对话框/死锁/超长操作时，没有可靠的“死亡”信号；
  这类情况仍返回 `timeout` / `uncertain`，不会强行判死。
- 服务端要求 Python 3.12+；旧环境需用 `uv python find 3.12` 或安装 3.12。
- 服务端只支持 Linux 部署；Windows 不作为部署目标。
- 不可序列化对象的属性缺失可能返回 nil 也可能报错；判断存在性请用 `obj.__skill__.has(name)`，不要依赖 `hasattr`。
- namespace 没有成员枚举 API；`inst.namespace.<ns>.function._names()` / `.variable._names()` 返回空列表。
- 用户级 API 始终返回完整值；分块只用于传输与背压，不提供 `stream=True`。
