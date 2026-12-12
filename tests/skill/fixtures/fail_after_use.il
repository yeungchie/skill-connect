useNamespace("ycSkillConnect")
unwindProtect(
    progn(
        error("fail_after_use: intentional failure")
    )
    unuseNamespace("ycSkillConnect")
)

; END
