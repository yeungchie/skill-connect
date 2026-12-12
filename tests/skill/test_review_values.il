; SKILL-side acceptance for table/DPL/wire/name fixes.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_review_values: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()->parent()
    t_dir->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

_Assert(not ycSkillConnect::_TableKeySame(1 1.0)  "table key: 1 and 1.0 differ")
_Assert(ycSkillConnect::_TableKeySame(1 1)  "table key: same fixnum")
_Assert(ycSkillConnect::_TableKeySame("a" "a")  "table key: same string")
_Assert(eq(ycSkillConnect::_DplKey("x") 'x)  "dpl key: string becomes symbol")

_Assert(ycSkillConnect::_Wire(ycCodec::Null "s_review" 4096) == "null"
    "wire: Null maps to null")
_Assert(ycSkillConnect::_Wire(ycCodec::True "s_review" 4096) == "{\"$t\":\"t\"}"
    "wire: True maps to t")
_Assert(ycSkillConnect::_Wire(ycCodec::False "s_review" 4096) == "{\"$t\":\"false\"}"
    "wire: False maps to false")

_Assert(ycSkillConnect::_OpNameAllowed("call" "isFoo?")  "name: predicate attribute")
_Assert(ycSkillConnect::_OpNameAllowed("get_var" "*global*")  "name: global variable")
_Assert(!ycSkillConnect::_OpNameAllowed("call" "*global*")  "name: star is not an attribute")
_Assert(!ycSkillConnect::_OpNameAllowed("call" "x y")  "name: whitespace rejected")
_Assert(!ycSkillConnect::_OpNameAllowed("call" "x->y")  "name: arrow rejected")

printf("REVIEW VALUES PASS\n")

; END
