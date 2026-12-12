; SKILL-side acceptance: every file restores the namespace context.
;
; Load skill-oo first, then load this file:
;   load(".../tests/skill/test_namespace_context.il")
; Success output: NAMESPACE CONTEXT PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_namespace_context: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir l_parts)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()->parent()
    l_parts = list("ns.il" "state.il" "value.il" "arg.il" "exec.il" "op.il" "bootstrap.il")

    ; ns.il 自身也必须在加载结束后恢复上下文。
    t_dir->join("src" "ns.il")->load()
    unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
        error("test_namespace_context: ns.il leaked the namespace context")
    )
    foreach(t_name l_parts
        when(t_name != "ns.il"
            t_dir->join("src" t_name)->load()
            unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
                error(lsprintf("test_namespace_context: %s leaked the namespace context" t_name))
            )
        )
    )

    ; 从其他命名空间上下文加载整套入口，原上下文必须保留。
    unwindProtect(
        progn(
            useNamespace("ycJson")
            t_dir->join("load.il")->load()
            unless(eq(evalstring("'Null") 'ycJson::Null)
                error("test_namespace_context: loading skill-connect changed the ycJson context")
            )
        )
        unuseNamespace("ycJson")
    )

    ; 同上下文嵌套不支持：加载后应恢复为未激活。
    unwindProtect(
        progn(
            useNamespace("ycSkillConnect")
            t_dir->join("src" "value.il")->load()
            unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
                error("test_namespace_context: same-context load did not unuse")
            )
        )
        unuseNamespace("ycSkillConnect")
    )

    ; 重复加载也不能留下上下文。
    t_dir->join("src" "value.il")->load()
    t_dir->join("src" "value.il")->load()
    unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
        error("test_namespace_context: repeated load leaked the namespace context")
    )

    ; 异常路径：进入 use 后报错，fixture 自己的 unwindProtect 必须清理。
    errset(
        t_dir->join("fixtures" "fail_after_use.il")->load()
        nil
    )
    unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
        error("test_namespace_context: fail_after_use leaked the namespace context")
    )

    ; use 前报错不应影响调用方上下文。
    unwindProtect(
        progn(
            useNamespace("ycJson")
            errset(
                t_dir->join("fixtures" "fail_before_use.il")->load()
                nil
            )
            unless(eq(evalstring("'Null") 'ycJson::Null)
                error("test_namespace_context: fail_before_use changed the caller context")
            )
        )
        unuseNamespace("ycJson")
    )

    ; 文件不存在时 load 失败，不应留下上下文。
    errset(t_dir->join("src" "__missing__.il")->load() nil)
    unless(!eq(evalstring("'_ycSkillConnectSeq") 'ycSkillConnect::_ycSkillConnectSeq)
        error("test_namespace_context: missing file leaked the namespace context")
    )
)

printf("NAMESPACE CONTEXT PASS\n")

; END
