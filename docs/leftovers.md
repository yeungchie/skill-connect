# 遗留项

以下事项需要用户决策或额外实测，当前实现按安全默认值处理。

## 环境受限

- **真实 ProxyJump 成功链路**：离线测试可验证配置解析、Paramiko 拒绝与系统 SSH 参数透传；真实跳板机链路需在具备跳板环境时补一次端到端验收。

## 已知限制

- **同上下文嵌套加载**：从已经处于 `ycSkillConnect` 上下文的 CIW 再次加载本模块或单个
  `src/*.il`，文件末尾的 `unuseNamespace` 会弹出该上下文；不支持这种嵌套加载。正常从
  其他上下文（例如 `ycJson`）加载后原上下文保留。
- **`ycCodec::Missing`**：v1 不把它映射为 `null`，跨协议时仍以 `$ref` 形式出现；需要显式
  处理缺失 key 时请先使用 table 默认值语义。
- **table 存在性查找**：`key in tb` / `table_has` 仍按 key 遍历比较，结果正确但复杂度
  为 O(n)；`tb[key]` 已是直接读取，不做存在性检查。live 对象性能不是主要目标；需要
  高频查询时由用户自行物化。

- **交互式 MFA**：系统 SSH 以 `BatchMode=yes` 运行，不会提示密码或 keyboard-interactive/OTP；Paramiko 密码路径也不能完成 keyboard-interactive/MFA。初版要求公钥/agent，或在 skill-connect 之外建立可复用的 SSH 连接（例如 ControlMaster）。
- **断网回收窗口**：客户端约 120 秒无响应即退出；服务端 sshd 默认约 2 小时才判定
  对端死亡，期间 Bridge 与活引用会滞留。可选 `ClientAliveInterval 60` /
  `ClientAliveCountMax 4` 收敛到 240 秒，见 `deployment.md`。
- **Paramiko 与 ProxyJump**：密码认证走 Paramiko，不支持 `ProxyCommand` / `ProxyJump`，检测到会直接报错；需要跳板时使用系统 SSH + 公钥，并写在 `~/.ssh/config`。
- 非 local 的 Client 同时只能有一个活跃 Instance；需要互不干涉的多个远程实例时，
  创建多个 Client。
- 同一条连接按 `request_id` / `arg_id` 分发应答：`sessions`、`instance()` 可以与
  在途 `exec()` 并发；同一个 `Instance` 内部的请求仍然串行。并发调用 `close()` 会
  让同实例的在途请求以 `SessionGone` 结束。
- Virtuoso 进程仍然存活、但 CIW 卡在模态对话框/死锁/超长操作时，没有可靠的“死亡”信号；
  这类情况仍返回 `timeout` / `uncertain`，不会强行判死。
- 服务端要求 Python 3.8+；Python 3.8–3.10 需要 `tomli`（由包依赖安装），内网构建受限时使用预构建 wheel。
- 服务端只支持 Linux 部署；Windows 不作为部署目标。
- `SkillList` 是活引用，不是 `list` 子类；`isinstance(x, list)` 为假，需要原生外层列表时用
  `to_list()` / `list(x)` / 切片；`to_list(deep=True)` 递归展开嵌套列表。`len()` 和
  逐元素读取都是远端调用，不做本地缓存。
- `SkillList` 迭代创建远端游标：`iter(x)`/`list(x)` 默认按服务端字节预算动态分页，首页
  较小、客户端只持有当前页；`SkillListIter(x, page_size=N)` 使用固定条数分页，
  `page_size=1` 时每次只取一个元素、可看到后续远端修改。固定多元素页和默认页中，
  已取回页内元素是快照，尚未读取元素仍实时可见。游标保存剩余 cons 指针而不复制顶层列表。
- `SkillList.sort()` 先物化到 Python 排序，再原地写回各 cons 的 `car`；排序期间远端
  列表若被其他操作修改，会被本次写回覆盖。
- `SkillList` 的原地修改在结果变成空表时无法保持头 cons 身份（SKILL 空表是 `nil`），
  因此删除最后一个元素、`pop()` 唯一元素、切片清空、`*= 0` 等会抛 `ValueError`；
  `clear()` 不提供，需显式给槽位赋 `[]`。
- `SkillList` 的原地修改保持的是链表头别名；`items[i]` 得到的嵌套 `SkillList` 指向具体
  cons，父列表做 `reverse` / `sort` / `insert` / `del` 时值平移会改变该子列表句柄看到
  的内容。这是 SKILL 共享链表结构的固有语义；需要稳定快照时请用
  `to_list(deep=True)`。
- 超大列表不需要客户端一次性复制；但 `to_list()`、切片、`list(x)`、`+`、`*` 和
  `sort()` 仍会物化完整外层列表，`to_list(deep=True)` 还会物化全部嵌套列表（最多
  32 层）。元素级读写是 O(n)（SKILL 列表按索引定位）。
- 性能基线（dbAccess 实测）：100 万元素列表 `nth(500000)` 约 1 ms/次（10000 次 10 s），
  `setcar(nthcdr(500000))` 约 1.1 ms/次；创建 10 万个引用约 2 s。高频随机索引大列表时
  应改用批量切片或本地物化。
- 每个活引用在客户端都有一个 Python 包装对象和 `weakref.finalize`；百万级对象会产生
  相应的内存与 GC 开销。批量释放只减少网络消息，不消除单对象包装成本。
- 不可序列化对象的属性缺失可能返回 nil 也可能报错；判断存在性请用 `obj.__skill__.has(name)`，不要依赖 `hasattr`。
- 函数补全缓存只覆盖默认命名空间 `IL` 的官方函数名；不提供变量枚举，也不提供
  其他命名空间的成员补全；非标识符、下划线开头或大写开头的函数名不会出现在补全中。
- 用户级 API 始终返回完整值；分块只用于传输与背压，不提供 `stream=True`。
- `Client.run()` 返回完整的 `subprocess.CompletedProcess`，客户端必须持有完整
  `stdout`/`stderr`；超大文件使用 `Client.open()` / `Instance.open()`，`run` 不提供
  流式输出。它不提供交互式 TTY，也不支持把客户端本地文件对象传给远程的 `stdout=`/`stderr=`。
- 远程 `Client.run()` 会先完整上传 `input` 再启动进程，`timeout` 只覆盖子进程启动后的
  执行时间；需要严格总时限的场景应限制输入大小或在调用侧另设超时。
- 本地 `Client.run()` 阻塞在本机 `subprocess.run`，`Client.close()` 不会中断已经开始
  的本地命令；远程模式由 Bridge 断开时终止子进程。
- 远程 `Client.open()` / `Instance.open()` 按可 `seek` 的普通文件实现，文件位置由
  服务端 `lseek` 跟踪；管道、字符设备等不可 `seek` 的文件暂不支持。
