; SKILL-side acceptance for table/DPL/wire/name fixes.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_review_values: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

unless(!ycSkillConnect::_TableKeySame(1 1.0)
    error("table key: 1 and 1.0 differ")
)
unless(ycSkillConnect::_TableKeySame(1 1)
    error("table key: same fixnum")
)
unless(ycSkillConnect::_TableKeySame("a" "a")
    error("table key: same string")
)
unless(eq(ycSkillConnect::_DplKey("x") 'x)
    error("dpl key: string becomes symbol")
)

unless(ycSkillConnect::_Wire(ycCodec::Null "s_review" 4096) == "null"
    error("wire: Null maps to null")
)
unless(ycSkillConnect::_Wire(ycCodec::True "s_review" 4096) == "{\"$t\":\"t\"}"
    error("wire: True maps to t")
)
unless(ycSkillConnect::_Wire(ycCodec::False "s_review" 4096) == "{\"$t\":\"false\"}"
    error("wire: False maps to false")
)

; ycJson 兼容：新版对象解码为 Dict，内部协议必须递归归一化为 table。
let((g_json)
    g_json = ycSkillConnect::_JsonDecode(
        "{\"a\":{\"b\":1},\"empty\":{},\"items\":[]}"
    )
    unless(ycSkillConnect::_JsonMapP(g_json)
        error("json: root must be a map")
    )
    unless(
        ycSkillConnect::_JsonMapP(ycSkillConnect::_Field(g_json "a"))
            && ycSkillConnect::_Field(
                ycSkillConnect::_Field(g_json "a")
                "b"
            ) == 1
        error("json: nested object must remain a map")
    )
    unless(
        ycSkillConnect::_JsonMapP(ycSkillConnect::_Field(g_json "empty"))
            && !ycSkillConnect::_JsonMapKeys(
                ycSkillConnect::_Field(g_json "empty")
            )
        error("json: empty object must remain an empty map")
    )
    unless(null(ycSkillConnect::_Field(g_json "items"))
        error("json: empty array must remain an empty list")
    )
    when(findNamespace("ycCollection") && classp(g_json 'ycCollection::Dict)
        g_json = ycSkillConnect::_JsonDecode("{\"z\":1,\"a\":2,\"m\":3}")
        unless(equal(
            ycSkillConnect::_JsonMapKeys(g_json)
            list("z" "a" "m")
        )
            error("json: Dict insertion order must be preserved")
        )
    )
)

unless(ycSkillConnect::_OpNameAllowed("call" "isFoo?")
    error("name: predicate attribute")
)
unless(ycSkillConnect::_OpNameAllowed("get_var" "*global*")
    error("name: global variable")
)
when(ycSkillConnect::_OpNameAllowed("call" "*global*")
    error("name: star is not an attribute")
)
when(ycSkillConnect::_OpNameAllowed("call" "x y")
    error("name: whitespace rejected")
)
when(ycSkillConnect::_OpNameAllowed("call" "x->y")
    error("name: arrow rejected")
)

; _NewRef：静态快照必须非空，%A 与 %N 相同时不应标记 live。
let((g_ref t_long)
    g_ref = ycSkillConnect::_JsonDecode(ycSkillConnect::_NewRef("abc" "s_review"))
    unless(ycSkillConnect::_Field(g_ref "repr") == "\"abc\""
        error("ref: string snapshot")
    )
    unless(ycSkillConnect::_Field(g_ref "repr_live") == ycCodec::False
        error("ref: string should be static")
    )
    g_ref = ycSkillConnect::_JsonDecode(ycSkillConnect::_NewRef(list(1 2 3) "s_review"))
    unless(ycSkillConnect::_Field(g_ref "repr") == "(1 2 3)"
        error("ref: list snapshot")
    )
    unless(ycSkillConnect::_Field(g_ref "repr_live") == ycCodec::False
        error("ref: list should be static")
    )
    t_long = "xxxxxxxxxxxxxxxx"
    for(n_i 1 11 t_long = strcat(t_long t_long))
    g_ref = ycSkillConnect::_JsonDecode(ycSkillConnect::_NewRef(t_long "s_review"))
    unless(pcreMatchp("<<< truncated >>>" ycSkillConnect::_Field(g_ref "repr"))
        error("ref: snapshot must be truncated")
    )
)

; table key：1、1.0、字符串 "1"、symbol 1 必须互不覆盖。
let((t_table g_sym)
    t_table = makeTable("dflt" nil)
    g_sym = stringToSymbol("1")
    t_table[1] = "int"
    t_table[1.0] = "float"
    t_table["1"] = "str"
    t_table[g_sym] = "sym"
    t_table[list(1 2)] = "list"
    unless(ycSkillConnect::_TableHas(t_table 1)
        error("table: fixnum key missing")
    )
    unless(ycSkillConnect::_TableHas(t_table 1.0)
        error("table: float key missing")
    )
    unless(ycSkillConnect::_TableHas(t_table "1")
        error("table: string key missing")
    )
    unless(ycSkillConnect::_TableHas(t_table g_sym)
        error("table: symbol key missing")
    )
    unless(ycSkillConnect::_TableHas(t_table list(1 2))
        error("table: equal list key missing")
    )
    when(ycSkillConnect::_TableHas(t_table list(2 1))
        error("table: different list key matched")
    )
    unless(ycSkillConnect::_TableValue(t_table 1) == "int"
        error("table: fixnum value")
    )
    unless(ycSkillConnect::_TableValue(t_table 1.0) == "float"
        error("table: float value")
    )
    unless(ycSkillConnect::_TableValue(t_table "1") == "str"
        error("table: string value")
    )
    unless(ycSkillConnect::_TableValue(t_table g_sym) == "sym"
        error("table: symbol value")
    )
    unless(ycSkillConnect::_TableValue(t_table list(1 2)) == "list"
        error("table: list value")
    )
)

; DPL：字符串 key 在检查与取值两侧都必须归一为 symbol。
let((l_dpl)
    l_dpl = list(nil 'x 1)
    unless(ycSkillConnect::_DplHas(l_dpl "x")
        error("dpl: string key lookup")
    )
    unless(get(l_dpl 'x) == 1
        error("dpl: symbol key value")
    )
)

printf("REVIEW VALUES PASS\n")

; END
