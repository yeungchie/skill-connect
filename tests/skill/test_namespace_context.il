; SKILL-side acceptance: every file restores the namespace context.
;
; Load skill-oo first, then load this file:
;   load(".../tests/skill/test_namespace_context.il")
; Success output: NAMESPACE CONTEXT PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_namespace_context: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir t_src t_load l_parts t_qualified t_json)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_src = t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "src")
    t_load = t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")
    l_parts = list("ns.il" "state.il" "value.il" "arg.il" "exec.il" "op.il" "bootstrap.il")
    t_json = evalstring("'ycJson::Encode")

    ; ns.il 自身也必须在加载结束后恢复上下文。
    t_src->join("ns.il")->load()
    t_qualified = evalstring("'ycSkillConnect::_ycSkillConnectSeq")
    unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
        error("test_namespace_context: ns.il leaked the namespace context")
    )
    foreach(t_name l_parts
        when(t_name != "ns.il"
            t_src->join(t_name)->load()
            unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
                error(lsprintf("test_namespace_context: %s leaked the namespace context" t_name))
            )
        )
    )

    ; 从其他命名空间上下文加载整套入口，原上下文必须保留。
    unwindProtect(
        progn(
            useNamespace("ycJson")
            t_load->load()
            unless(eq(evalstring("'Encode") t_json)
                error("test_namespace_context: loading skill-connect changed the ycJson context")
            )
        )
        unuseNamespace("ycJson")
    )

    ; 同上下文嵌套不支持：加载后应恢复为未激活。
    unwindProtect(
        progn(
            useNamespace("ycSkillConnect")
            t_src->join("value.il")->load()
            unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
                error("test_namespace_context: same-context load did not unuse")
            )
        )
        unuseNamespace("ycSkillConnect")
    )

    ; 重复加载也不能留下上下文。
    t_src->join("value.il")->load()
    t_src->join("value.il")->load()
    unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
        error("test_namespace_context: repeated load leaked the namespace context")
    )

    ; 异常路径：进入 use 后报错，fixture 自己的 unwindProtect 必须清理。
    printf("--- BEGIN expected error output:\n")
    errset(
        t_dir->join("fixtures" "fail_after_use.il")->load()
        nil
    )
    printf("--- END expected error output ---\n")
    unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
        error("test_namespace_context: fail_after_use leaked the namespace context")
    )

    ; use 前报错不应影响调用方上下文。
    unwindProtect(
        progn(
            useNamespace("ycJson")
            printf("--- BEGIN expected error output:\n")
            errset(
                t_dir->join("fixtures" "fail_before_use.il")->load()
                nil
            )
            printf("--- END expected error output ---\n")
            unless(eq(evalstring("'Encode") t_json)
                error("test_namespace_context: fail_before_use changed the caller context")
            )
        )
        unuseNamespace("ycJson")
    )

    ; 文件不存在时 load 失败，不应留下上下文。
    errset(t_src->join("__missing__.il")->load() nil)
    unless(!eq(evalstring("'_ycSkillConnectSeq") t_qualified)
        error("test_namespace_context: missing file leaked the namespace context")
    )
)

; OP 生成代码会在调用方上下文里 evalstring；内部变量必须写全命名空间，
; 否则文件级 unuseNamespace 之后会被解析成全局未绑定变量。
let((g_send)
    g_send = getd('ycSkillConnect::_SendLine)
    _NamespaceContextLast = nil
    unwindProtect(
        progn(
            putd(
                'ycSkillConnect::_SendLine
                lambda((t_line "t")
                    when(pcreMatchp("^(RES_|ERR )" t_line)
                        _NamespaceContextLast = t_line
                    )
                    t
                )
            )
            ycSkillConnect:::_Op(
                "r_namespace_context"
                "2147483647"
                "{\"session\":\"s_namespace_context\",\"op\":\"set_var\",\"name\":\"_NamespaceContextProbe\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":123}"
            )
            unless(
                _NamespaceContextLast
                    && pcreMatchp("^RES_DATA " _NamespaceContextLast)
                error("test_namespace_context: set_var failed in global context")
            )
            unless(symeval('_NamespaceContextProbe) == 123
                error("test_namespace_context: set_var value mismatch")
            )
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            when(boundp('_NamespaceContextLast)
                eval(list('unbindVar '_NamespaceContextLast))
            )
            when(boundp('_NamespaceContextProbe)
                eval(list('unbindVar '_NamespaceContextProbe))
            )
        )
    )
)

printf("NAMESPACE CONTEXT PASS\n")

; END
