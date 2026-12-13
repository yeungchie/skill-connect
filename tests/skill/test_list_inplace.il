; SKILL-side acceptance: structural SkillList operations keep the list head.
;
; Load skill-oo first, then load this file in the target CIW:
;   load(".../tests/skill/test_list_inplace.il")
; Success output: LIST INPLACE ACCEPTANCE PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_list_inplace: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)


_InplaceLast = nil

let((g_send g_setvar g_listop)
    unwindProtect(
        progn(
    g_send = getd('ycSkillConnect::_SendLine)

    putd(
        'ycSkillConnect::_SendLine
        lambda((t_line "t")
            _InplaceLast = t_line
            printf("SEND %s\n" t_line)
            t
        )
    )

    g_setvar = lambda((t_name t_value_json "tt")
        ycSkillConnect:::_Op(
            lsprintf("r_set_%s" t_name)
            "2147483647"
            lsprintf(
                "{\"session\":\"s_inplace\",\"op\":\"set_var\",\"name\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":%s}"
                t_name
                t_value_json
            )
        )
    )

    g_listop = lambda((t_op t_name t_args_json "ttt")
        let((t_format)
            t_format = strcat(
                "{\"session\":\"s_inplace\",\"op\":\"%s\",\"loc\":"
                "{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"%s\"},"
                "\"args\":%s,\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            ycSkillConnect:::_Op(
                lsprintf("r_%s" t_op)
                "2147483647"
                lsprintf(t_format t_op t_name t_args_json)
            )
        )
    )

    funcall(g_setvar "_InplaceA" "[1,2,3]")
    funcall(
        g_setvar
        "_InplaceB"
        "{\"$loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_InplaceA\"}}"
    )

    funcall(g_listop "list_reverse" "_InplaceA" "[]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: reverse broke the alias")
    )
    unless(equal(_InplaceA list(3 2 1))
        error("test_list_inplace: reverse produced the wrong values")
    )

    funcall(g_listop "list_insert" "_InplaceA" "[0, 9]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: insert broke the alias")
    )

    funcall(g_listop "list_setslice" "_InplaceA" "[1, 3, 1, [8, 7]]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: setslice broke the alias")
    )
    unless(equal(_InplaceA list(9 8 7 1))
        error("test_list_inplace: setslice produced the wrong values")
    )

    funcall(g_listop "list_delslice" "_InplaceA" "[1, 2, 1]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: delslice broke the alias")
    )
    unless(equal(_InplaceA list(9 7 1))
        error("test_list_inplace: delslice produced the wrong values")
    )

    funcall(g_listop "list_del" "_InplaceA" "[0]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: del broke the alias")
    )
    unless(equal(_InplaceA list(7 1))
        error("test_list_inplace: del produced the wrong values")
    )

    funcall(g_listop "list_pop" "_InplaceA" "[0]")
    unless(eq(_InplaceA _InplaceB)
        error("test_list_inplace: pop broke the alias")
    )
    unless(equal(_InplaceA list(1))
        error("test_list_inplace: pop produced the wrong values")
    )

    funcall(g_setvar "_InplaceC" "[1]")
    funcall(
        g_setvar
        "_InplaceD"
        "{\"$loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_InplaceC\"}}"
    )
    funcall(g_listop "list_del" "_InplaceC" "[0]")
    unless(pcreMatchp("operation would empty" _InplaceLast)
        error("test_list_inplace: deleting the last element should be rejected")
    )
    unless(eq(_InplaceC _InplaceD)
        error("test_list_inplace: rejected deletion changed the alias")
    )
    unless(equal(_InplaceC list(1))
        error("test_list_inplace: rejected deletion changed the list")
    )
    funcall(g_listop "list_clear" "_InplaceC" "[]")
    unless(pcreMatchp("operation would empty" _InplaceLast)
        error("test_list_inplace: clear should be rejected on a non-empty list")
    )

    ycSkillConnect:::_ReleaseSession("s_inplace")
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            foreach(s_name list(
                '_InplaceA
                '_InplaceB
                '_InplaceC
                '_InplaceD
                '_InplaceLast
            )
                when(boundp(s_name) eval(list('unbindVar s_name)))
            )
        )
    )
)

printf("LIST INPLACE ACCEPTANCE PASS\n")

; END
