; Run the standalone SKILL acceptance scripts.
let((t_file t_dir t_oo l_files)
    ; 先不依赖 skill-oo，用原生 get_filename 定位本文件。
    t_file = get_filename(piport)
    unless(pcreMatchp("/" t_file) t_file = strcat("./" t_file))
    t_dir = pcreReplace(pcreCompile("(?<=/)[^/]+/*$") t_file "" 0)
    t_oo = getShellEnvVar("SKILL_OO_LOAD")
    unless(t_oo && t_oo != ""
        error("run_all: set SKILL_OO_LOAD to the skill-oo load.il path")
    )
    load(t_oo)
    l_files = list(
        "test_namespace_context.il"
        "test_review_values.il"
        "test_deadline.il"
        "test_ops.il"
        "test_function_cache.il"
        "test_alias.il"
        "test_list_cursor.il"
        "test_list_protocol.il"
        "test_list_inplace.il"
        "test_release_all.il"
        "test_python_run.il"
    )
    foreach(t_file l_files
        load(strcat(t_dir t_file))
    )
)

printf("SKILL CONNECT ACCEPTANCE PASS\n")

; END
