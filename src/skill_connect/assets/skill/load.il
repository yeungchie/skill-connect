;--------------------------
; Program  : skill-connect
; Language : Cadence Skill
;--------------------------

; skill-oo is a hard prerequisite: this bootstrap never loads it implicitly.
unless(findSymbol("Encode" ?namespace "ycJson")
    error("skill-connect: skill-oo is not loaded; load skill-oo/load.il first")
)
unless(findSymbol("Missing" ?namespace "ycCodec")
    error("skill-connect: skill-oo codec module is not loaded")
)
unless(findSymbol("CreateJob" ?namespace "ycSubProcess")
    error("skill-connect: skill-oo subprocess module is not loaded")
)
unless(findSymbol("Current" ?namespace "ycDateTime")
    error("skill-connect: skill-oo datetime module is not loaded")
)
unless(findSymbol("_Try" ?namespace "ycException")
    error("skill-connect: skill-oo exception module is not loaded")
)
unless(findSymbol("Path" ?namespace "ycPathLib")
    error("skill-connect: skill-oo pathlib module is not loaded")
)

; CIW 的 load() 与 Agent 的 subprocess 都不展开 "~"，这里统一先规范成绝对路径。
let((t_dir)
    t_dir = ycPathLib::Path(get_filename(piport))->expandUser()->resolve()->parent()
    load(t_dir->join("src")->join("ns.il")->str())
    load(t_dir->join("src")->join("state.il")->str())
    load(t_dir->join("src")->join("value.il")->str())
    load(t_dir->join("src")->join("arg.il")->str())
    load(t_dir->join("src")->join("exec.il")->str())
    load(t_dir->join("src")->join("op.il")->str())
    load(t_dir->join("src")->join("bootstrap.il")->str())
)

; END

