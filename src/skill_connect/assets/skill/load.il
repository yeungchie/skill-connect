;--------------------------
; Program  : skill-connect
; Language : Cadence Skill
;--------------------------

; skill-oo is a hard prerequisite: this bootstrap never loads it implicitly.
unless(findSymbol("Path" ?namespace "ycPathLib")
    error("skill-connect: skill-oo pathlib module is not loaded; load skill-oo/load.il first")
)

; CurrentFile 只在加载期间有效，先取一次；Path->load 自带存在性预检。
; 用 absolute 而不是 resolve：保留调用方给的符号链接路径。
let((t_dir)
    t_dir = ycPathLib::CurrentFile()->absolute()->parent()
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
    t_dir->join("src" "ns.il")->load()
    t_dir->join("src" "state.il")->load()
    t_dir->join("src" "value.il")->load()
    t_dir->join("src" "arg.il")->load()
    t_dir->join("src" "exec.il")->load()
    t_dir->join("src" "op.il")->load()
    t_dir->join("src" "bootstrap.il")->load()
)

; END

