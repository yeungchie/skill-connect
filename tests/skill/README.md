# SKILL 侧验收

这些脚本需要目标 CIW/dbAccess 已能访问 skill-oo。运行前把 `SKILL_OO_LOAD` 指向
skill-oo 的 `load.il`：

```lisp
setShellEnvVar("SKILL_OO_LOAD" "/path/to/skill-oo/load.il")
load("/path/to/skill-connect/tests/skill/run_all.il")
```

`run_all.il` 会先加载 `SKILL_OO_LOAD`，再依次运行本目录的验收脚本。成功输出：

```text
SKILL CONNECT ACCEPTANCE PASS
```

需要真实 GUI CIW 的场景（编辑态 cellview、`~>` 写入）仍要由用户在实际会话中验证；
dbAccess 只覆盖无头可执行部分。
