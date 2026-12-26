; SKILL-side acceptance: deadline 0 disables timeout, positive deadline still expires.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_deadline: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)


_DeadlineLast = nil

let((g_send)
    unwindProtect(
        progn(
            g_send = getd('ycSkillConnect::_SendLine)
            putd(
                'ycSkillConnect::_SendLine
                lambda((t_line "t")
                    _DeadlineLast = t_line
                    t
                )
            )

            _DeadlineLast = nil
            ycSkillConnect::_Op(
                "r_deadline_op"
                "0"
                "{\"session\":\"s_deadline\",\"op\":\"namespace_get\",\"name\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(_DeadlineLast && pcreMatchp("^RES_DATA r_deadline_op " _DeadlineLast)
                error("deadline: OP deadline 0 must execute")
            )

            _DeadlineLast = nil
            ycSkillConnect::_Op(
                "r_deadline_op_expired"
                "1"
                "{\"session\":\"s_deadline\",\"op\":\"namespace_get\",\"name\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(and(
                _DeadlineLast
                pcreMatchp("^ERR r_deadline_op_expired " _DeadlineLast)
                pcreMatchp("\"code\":\"timeout\"" _DeadlineLast)
            )
                error("deadline: expired OP deadline must fail")
            )

            _DeadlineLast = nil
            ycSkillConnect::_Exec(
                "r_deadline_exec"
                "0"
                "{\"session\":\"s_deadline\",\"code\":\"1 + 2\",\"wrap\":false}"
            )
            unless(_DeadlineLast && pcreMatchp("^RES_DATA r_deadline_exec " _DeadlineLast)
                error("deadline: EXEC deadline 0 must execute")
            )

            _DeadlineLast = nil
            ycSkillConnect::_Exec(
                "r_deadline_exec_expired"
                "1"
                "{\"session\":\"s_deadline\",\"code\":\"1 + 2\",\"wrap\":false}"
            )
            unless(and(
                _DeadlineLast
                pcreMatchp("^ERR r_deadline_exec_expired " _DeadlineLast)
                pcreMatchp("\"code\":\"timeout\"" _DeadlineLast)
            )
                error("deadline: expired EXEC deadline must fail")
            )

            ycSkillConnect::_ReleaseSession("s_deadline")
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            when(boundp('_DeadlineLast) eval(list('unbindVar '_DeadlineLast)))
        )
    )
)

printf("DEADLINE ACCEPTANCE PASS\n")

; END
