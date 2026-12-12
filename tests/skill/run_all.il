; Run the standalone SKILL acceptance scripts.
let((t_dir t_oo l_files)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_oo = getShellEnvVar("SKILL_OO_LOAD")
    unless(t_oo && t_oo != ""
        error("run_all: set SKILL_OO_LOAD to the skill-oo load.il path")
    )
    load(t_oo)
    l_files = list(
        "test_namespace_context.il"
        "test_review_values.il"
        "test_alias.il"
        "test_list_inplace.il"
    )
    foreach(t_file l_files
        t_dir->join(t_file)->load()
    )
)

printf("SKILL CONNECT ACCEPTANCE PASS\n")

; END
