# SKILL 侧验收

这些脚本需要目标 CIW/dbAccess 已能访问 skill-oo。子仓库不硬编码 skill-oo 路径；
运行前设置：

```lisp
setShellEnvVar("SKILL_OO_LOAD" "projects/skill-oo/load.il")
load("projects/skill-connect/tests/skill/run_all.il")
```

`run_all.il` 会先加载 `SKILL_OO_LOAD`，再依次运行本目录的验收脚本。成功输出：

```text
SKILL CONNECT ACCEPTANCE PASS
```

需要真实 GUI CIW 的场景（编辑态 cellview、`~>` 写入）仍要由用户在实际会话中验证；
dbAccess 只覆盖无头可执行部分。
