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

let((t_self t_dir)
    t_self = get_filename(piport)
    unless(pcreMatchp("/" t_self)
        t_self = strcat("./" t_self)
    )
    t_dir = pcreReplace(pcreCompile("(?<=/)[^/]+/*$") t_self "" 0)
    load(strcat(t_dir "src/ns.il"))
    load(strcat(t_dir "src/state.il"))
    load(strcat(t_dir "src/value.il"))
    load(strcat(t_dir "src/arg.il"))
    load(strcat(t_dir "src/exec.il"))
    load(strcat(t_dir "src/op.il"))
    load(strcat(t_dir "src/bootstrap.il"))
)

; END

