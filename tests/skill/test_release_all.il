; SKILL-side acceptance: _ReleaseAll clears every session-scoped table.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_release_all: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

let((g_ref l_tables)
    ; 造引用、传输、参数与会话预算条目，覆盖 _ReleaseAll 负责的每一张表。
    g_ref = ycSkillConnect::_NewRef(list(1 2 3) "s_release_all")
    unless(g_ref error("test_release_all: _NewRef failed for list"))
    g_ref = ycSkillConnect::_NewRef(makeTable("tc_release_all") "s_release_all")
    unless(g_ref error("test_release_all: _NewRef failed for table"))
    ycSkillConnect::_ListXfers["x_release_all"] = list("s_release_all" 0 0)
    ycSkillConnect::_IterRefs["i_release_all"] = list(
        "s_release_all"
        list(1 2)
        ycSkillConnect::_Now()
    )
    ycSkillConnect::_ArgTemps["a_release_all"] = makeTable("arg_release_all" nil)
    ycSkillConnect::_ycSkillConnectInlineBySession["s_release_all"] = 1024
    ycSkillConnect::_ycSkillConnectChunkBySession["s_release_all"] = 1024
    ycSkillConnect::_ycSkillConnectUsedArgs = list("a_release_all")
    ycSkillConnect::_ycSkillConnectObj = list("o_release_all")
    ycSkillConnect::_ycSkillConnectArgs = list("g_release_all")
    ycSkillConnect::_ycSkillConnectArgsTail = list("t_release_all")
    ycSkillConnect::_ycSkillConnectStatusId = "st_release_all"
    ycSkillConnect::_ycSkillConnectStatusReply = list("r_release_all")
    ycSkillConnect::_ycSkillConnectHello = list("h_release_all")

    unless(length(ycSkillConnect::_ListRefs) > 0
        error("test_release_all: setup did not create a list ref")
    )
    unless(length(ycSkillConnect::_TableRefs) > 0
        error("test_release_all: setup did not create a table ref")
    )

    ycSkillConnect::_ReleaseAll()

    l_tables = list(
        ycSkillConnect::_DbRefs
        ycSkillConnect::_PortRefs
        ycSkillConnect::_WinRefs
        ycSkillConnect::_TableRefs
        ycSkillConnect::_ListRefs
        ycSkillConnect::_IterRefs
        ycSkillConnect::_OtherRefs
        ycSkillConnect::_ListXfers
        ycSkillConnect::_StringXfers
        ycSkillConnect::_TableXfers
        ycSkillConnect::_ArgTemps
        ycSkillConnect::_ycSkillConnectInlineBySession
        ycSkillConnect::_ycSkillConnectChunkBySession
    )
    foreach(tbl l_tables
        unless(length(tbl) == 0
            error("test_release_all: a session-scoped table was not cleared")
        )
    )
    unless(ycSkillConnect::_ycSkillConnectXfers == 0
        error("test_release_all: transfer counter was not reset")
    )
    unless(null(ycSkillConnect::_ycSkillConnectUsedArgs)
        error("test_release_all: used-args chain was not reset")
    )
    foreach(g_value list(
        ycSkillConnect::_ycSkillConnectObj
        ycSkillConnect::_ycSkillConnectArgs
        ycSkillConnect::_ycSkillConnectArgsTail
        ycSkillConnect::_ycSkillConnectStatusId
        ycSkillConnect::_ycSkillConnectStatusReply
        ycSkillConnect::_ycSkillConnectHello
    )
        unless(null(g_value)
            error("test_release_all: scratch state was not reset")
        )
    )

    ; 换表后新表仍可正常登记引用。
    g_ref = ycSkillConnect::_NewRef(list(4 5 6) "s_release_all")
    unless(g_ref error("test_release_all: _NewRef failed after reset"))
    unless(length(ycSkillConnect::_ListRefs) == 1
        error("test_release_all: ref table is not usable after reset")
    )
    ycSkillConnect::_ReleaseAll()

    ; 没有 Agent 时 Stop() 也必须清空状态，确保 Stop 接线本身被覆盖。
    g_ref = ycSkillConnect::_NewRef(list(7 8 9) "s_stop_only")
    unless(g_ref error("test_release_all: _NewRef failed for Stop"))
    ycSkillConnect::_ycSkillConnectHello = list("h_stop_only")
    ycSkillConnect::Stop()
    unless(null(ycSkillConnect::_ycSkillConnectHello)
        error("test_release_all: Stop did not clear hello")
    )
    unless(length(ycSkillConnect::_ListRefs) == 0
        error("test_release_all: Stop did not clear refs")
    )
)
printf("RELEASE ALL ACCEPTANCE PASS\n")

; END
