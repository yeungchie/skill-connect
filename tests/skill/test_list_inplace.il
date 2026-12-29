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

    ; 单下标 / 删除 / 索引等标量 OP 的原始参数路径。
    funcall(g_setvar "_InplaceR" "[1,2,3]")
    funcall(g_listop "list_get" "_InplaceR" "[-1]")
    unless(pcreMatchp("^RES_(DATA|BEGIN) " _InplaceLast)
        error("test_list_inplace: negative list_get failed")
    )
    funcall(g_listop "list_set" "_InplaceR" "[-1, 9]")
    unless(equal(_InplaceR list(1 2 9))
        error("test_list_inplace: negative list_set failed")
    )
    funcall(g_listop "list_remove" "_InplaceR" "[2]")
    unless(equal(_InplaceR list(1 9))
        error("test_list_inplace: list_remove failed")
    )
    funcall(g_listop "list_index" "_InplaceR" "[-2, null, 9]")
    unless(pcreMatchp("\"value\":1" _InplaceLast)
        error("test_list_inplace: raw list_index failed")
    )
    funcall(g_listop "list_insert" "_InplaceR" "[-1, 8]")
    unless(equal(_InplaceR list(1 8 9))
        error("test_list_inplace: negative list_insert failed")
    )
    funcall(g_listop "list_pop" "_InplaceR" "[-1]")
    unless(equal(_InplaceR list(1 8))
        error("test_list_inplace: negative list_pop failed")
    )

    ; 强制值传输的切片和游标入口至少应成功创建服务端传输/游标。
    funcall(g_listop "list_slice" "_InplaceR" "[null, 2, 1]")
    unless(pcreMatchp("^XFER_BEGIN " _InplaceLast)
        error("test_list_inplace: raw list_slice did not start a transfer")
    )
    funcall(g_listop "list_iter_begin" "_InplaceR" "[]")
    unless(pcreMatchp("^RES_DATA " _InplaceLast)
        error("test_list_inplace: list_iter_begin failed")
    )
    unless(length(ycSkillConnect::_IterRefs) == 1
        error("test_list_inplace: list_iter_begin did not register a cursor")
    )
    let((t_iter t_xfer)
        t_iter = ycSkillConnect::_Field(
            ycSkillConnect::_JsonDecode(
                pcreReplace(
                    pcreCompile("^RES_DATA [^ ]+ ")
                    _InplaceLast
                    ""
                    0
                )
            )
            "value"
        )
        ycSkillConnect::_Op(
            "r_list_iter_next"
            "2147483647"
            lsprintf(
                "{\"session\":\"s_inplace\",\"op\":\"list_iter_next\",\"ref\":\"%s\",\"args\":[2],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                t_iter
            )
        )
        unless(pcreMatchp("^XFER_BEGIN " _InplaceLast)
            error("test_list_inplace: list_iter_next did not start a transfer")
        )
        t_xfer = pcreReplace(
            pcreCompile(" .*$")
            pcreReplace(
                pcreCompile("^XFER_BEGIN [^ ]+ ")
                _InplaceLast
                ""
                0
            )
            ""
            0
        )
        ycSkillConnect::_XferNext(t_xfer "s_inplace")
        unless(pcreMatchp("\"items\":[[][[]1,8[]],0[]]" _InplaceLast)
            error("test_list_inplace: list_iter_next returned the wrong page")
        )
        ycSkillConnect::_XferNext(t_xfer "s_inplace")
        unless(pcreMatchp("^XFER_END " _InplaceLast)
            error("test_list_inplace: list_iter_next transfer did not end")
        )
    )

    ycSkillConnect:::_ReleaseSession("s_inplace")
    unless(length(ycSkillConnect::_IterRefs) == 0
        error("test_list_inplace: session release did not clear list cursors")
    )
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            foreach(s_name list(
                '_InplaceA
                '_InplaceB
                '_InplaceC
                '_InplaceD
                '_InplaceR
                '_InplaceLast
            )
                when(boundp(s_name) eval(list('unbindVar s_name)))
            )
        )
    )
)

printf("LIST INPLACE ACCEPTANCE PASS\n")

; END
