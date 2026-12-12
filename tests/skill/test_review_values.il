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

printf("REVIEW VALUES PASS\n")

; END
