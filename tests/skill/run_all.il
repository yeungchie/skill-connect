; Run the standalone SKILL acceptance scripts.
let((t_file t_dir t_oo t_candidate l_files)
    ; 先不依赖 skill-oo，用原生 get_filename 定位本文件。
    t_file = get_filename(piport)
    unless(pcreMatchp("/" t_file) t_file = strcat("./" t_file))
    t_dir = pcreReplace(pcreCompile("(?<=/)[^/]+/*$") t_file "" 0)
    t_oo = getShellEnvVar("SKILL_OO_LOAD")
    if(t_oo
    then
        load(t_oo)
    else
        ; 开发布局下从本文件位置推导同级 skill-oo；独立检出请设置 SKILL_OO_LOAD。
        t_candidate = strcat(t_dir "../../../skill-oo/load.il")
        when(isFileName(t_candidate) load(t_candidate))
        unless(findNamespace("ycNamespace")
            error("run_all: set SKILL_OO_LOAD to the skill-oo load.il path")
        )
    )
    l_files = list(
        "test_namespace_context.il"
        "test_review_values.il"
        "test_alias.il"
        "test_list_inplace.il"
    )
    foreach(t_file l_files
        load(strcat(t_dir t_file))
    )
)

printf("SKILL CONNECT ACCEPTANCE PASS\n")

; END
