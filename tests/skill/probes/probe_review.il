; Manual probe for repr/name/table/wire decisions.
; Load skill-oo and skill-connect load.il before this file.
let((tbl path)
    tbl = makeTable("probeReviewTable" nil)
    path = ycPathLib::Path("probe")
    printf("table %%A: %A\n" tbl)
    printf("table %%N: %N\n" tbl)
    printf("Path %%A: %A\n" path)
    printf("Path %%N: %N\n" path)
    printf("1 == 1.0: %L\n" (1 == 1.0))
    printf("1 vs 1.0 table key same: %L\n"
        ycSkillConnect::_TableKeySame(1 1.0)
    )
)

; END
