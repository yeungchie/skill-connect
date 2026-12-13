; SKILL-side acceptance: variable assignment must keep list identity.
;
; Load skill-oo first, then load this file in the target CIW:
;   load(".../tests/skill/test_alias.il")
; Success output: ALIAS ACCEPTANCE PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_alias: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)


let((g_send g_setvar)
    unwindProtect(
        progn(
    g_send = getd('ycSkillConnect::_SendLine)

    ; _Op normally writes to the agent job; this test only checks the protocol side.
    putd(
        'ycSkillConnect::_SendLine
        lambda((t_line "t")
            printf("SEND %s\n" t_line)
            t
        )
    )

    g_setvar = lambda((t_name t_value_json "tt")
        ycSkillConnect:::_Op(
            lsprintf("r_%s" t_name)
            "2147483647"
            lsprintf(
                "{\"session\":\"s_alias\",\"op\":\"set_var\",\"name\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":%s}"
                t_name
                t_value_json
            )
        )
    )

    funcall(g_setvar "_AliasTestA" "[1,2,3]")
    funcall(
        g_setvar
        "_AliasTestB"
        "{\"$loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_AliasTestA\"}}"
    )
    funcall(
        g_setvar
        "_AliasTestC"
        "{\"$loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_AliasTestB\"}}"
    )
    funcall(g_setvar "_AliasTestD" "[1,2,3]")

    unless(eq(_AliasTestA _AliasTestB)
        error("test_alias: A and B are not the same list")
    )
    unless(eq(_AliasTestA _AliasTestC)
        error("test_alias: A and C are not the same list")
    )
    when(eq(_AliasTestA _AliasTestD)
        error("test_alias: inline value D aliased A")
    )

    ycSkillConnect:::_ReleaseSession("s_alias")
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            foreach(s_name list('_AliasTestA '_AliasTestB '_AliasTestC '_AliasTestD)
                when(boundp(s_name) eval(list('unbindVar s_name)))
            )
        )
    )
)

printf("ALIAS ACCEPTANCE PASS\n")

; END
