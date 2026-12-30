;--------------------------
; Program  : skill-connect
; Language : Cadence Skill
;--------------------------

; skill-oo is a hard prerequisite: this bootstrap never loads it implicitly.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("skill-connect: skill-oo is not loaded; load skill-oo/load.il first")
)
ycNamespace::AssertFunction('Path "skill-connect: skill-oo pathlib module is not loaded" ?namespace "ycPathLib")
ycNamespace::AssertFunction('ToString "skill-connect: skill-oo io module is not loaded" ?namespace "ycIO")
ycNamespace::AssertFunction('Decode "skill-connect: skill-oo toml module is not loaded" ?namespace "ycToml")

; CurrentFile 只在加载期间有效，先取一次；Path->load 自带存在性预检。
; 用 absolute 而不是 resolve：保留调用方给的符号链接路径。
let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    ycNamespace::AssertFunction('Encode "skill-connect: skill-oo json module is not loaded" ?namespace "ycJson")
    ycNamespace::AssertVariable('Missing "skill-connect: skill-oo codec module is not loaded" ?namespace "ycCodec")
    ycNamespace::AssertFunction('CreateJob "skill-connect: skill-oo subprocess module is not loaded" ?namespace "ycSubProcess")
    ycNamespace::AssertFunction('Current "skill-connect: skill-oo datetime module is not loaded" ?namespace "ycDateTime")
    ycNamespace::AssertFunction('ycTry "skill-connect: skill-oo exception module is not loaded")
    ycNamespace::AssertFunction('ycWith "skill-connect: skill-oo lang module is not loaded")
    ycNamespace::AssertFunction('Slice "skill-connect: skill-oo utf8 module is not loaded" ?namespace "ycUtf8")
    ycNamespace::AssertFunction('CharCount "skill-connect: skill-oo utf8 module is not loaded" ?namespace "ycUtf8")
    ycNamespace::AssertFunction('Escape "skill-connect: skill-oo string module is not loaded" ?namespace "ycString")
    ycNamespace::AssertFunction('Format "skill-connect: skill-oo pretty module is not loaded" ?namespace "ycPretty")
    t_dir->join("src/ns.il")->load()
    t_dir->join("src/state.il")->load()
    t_dir->join("src/value.il")->load()
    t_dir->join("src/arg.il")->load()
    t_dir->join("src/exec.il")->load()
    t_dir->join("src/op.il")->load()
    t_dir->join("src/bootstrap.il")->load()
    t_dir->join("src/python.il")->load()
)

; END

