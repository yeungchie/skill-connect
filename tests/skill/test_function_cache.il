; SKILL-side acceptance: official function cache cleaning and lifetime.
;
; Load skill-oo first, then load this file in the target CIW:
;   load(".../tests/skill/test_function_cache.il")
; Success output: FUNCTION CACHE ACCEPTANCE PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_function_cache: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

let((g_original l_names g_name t_dir t_toml t_old l_cfg)
    ; 清洗规则：只保留小写字母开头、合法标识符形式。
    unless(ycSkillConnect::_CleanOfficialFunctionName('dbCreateRect) == "dbCreateRect"
        error("function_cache: camelCase symbol failed")
    )
    unless(ycSkillConnect::_CleanOfficialFunctionName("foo_bar2") == "foo_bar2"
        error("function_cache: underscore inside name failed")
    )
    when(ycSkillConnect::_CleanOfficialFunctionName('ALIAS)
        error("function_cache: uppercase-leading symbol must be ignored")
    )
    when(ycSkillConnect::_CleanOfficialFunctionName("BadName")
        error("function_cache: uppercase-leading string must be ignored")
    )
    when(ycSkillConnect::_CleanOfficialFunctionName("dbCreateRect?")
        error("function_cache: non-identifier must be ignored")
    )
    when(ycSkillConnect::_CleanOfficialFunctionName("_hidden")
        error("function_cache: leading underscore must be ignored")
    )
    when(ycSkillConnect::_CleanOfficialFunctionName("db-edit")
        error("function_cache: hyphenated name must be ignored")
    )

    ; 前缀白名单按字面匹配；nil 表示全量。
    unless(ycSkillConnect::_OfficialFunctionPrefixMatches("dbCreateRect" nil)
        error("function_cache: nil prefixes must match all")
    )
    unless(ycSkillConnect::_OfficialFunctionPrefixMatches("dbCreateRect" list("db" "ge"))
        error("function_cache: matching db prefix failed")
    )
    unless(ycSkillConnect::_OfficialFunctionPrefixMatches("geOpen" list("db" "ge"))
        error("function_cache: matching ge prefix failed")
    )
    when(ycSkillConnect::_OfficialFunctionPrefixMatches("hiOpen" list("db" "ge"))
        error("function_cache: non-matching prefix must be rejected")
    )

    ; 配置读取：SKILL_CONNECT_SERVER_TOML 指向夹具文件，前缀列表按顺序读回。
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_toml = t_dir->join("fixtures" "function_cache_prefixes.toml")->str()
    t_old = getShellEnvVar("SKILL_CONNECT_SERVER_TOML")
    unwindProtect(
        progn(
            setShellEnvVar("SKILL_CONNECT_SERVER_TOML" t_toml)
            l_cfg = ycSkillConnect::_OfficialFunctionPrefixes()
            unless(
                listp(l_cfg)
                && length(l_cfg) == 2
                && nth(0 l_cfg) == "db"
                && nth(1 l_cfg) == "ge"
                error("function_cache: config prefix list was not read correctly")
            )
            l_names = ycSkillConnect::_EnsureOfficialFunctionCache(t)
            unless(l_names && member("dbCreateRect" l_names)
                error("function_cache: filtered cache did not include dbCreateRect")
            )
            foreach(g_name l_names
                unless(
                    ycSkillConnect::_OfficialFunctionPrefixMatches(g_name l_cfg)
                    error("function_cache: filtered cache contains non-matching name")
                )
            )
        )
        if(
            t_old
            then setShellEnvVar("SKILL_CONNECT_SERVER_TOML" t_old)
            else unsetShellEnvVar("SKILL_CONNECT_SERVER_TOML")
        )
    )

    ; 禁止配置文件干扰测试：临时覆盖读取前缀的函数，构建全量缓存。
    g_original = getd('ycSkillConnect::_OfficialFunctionPrefixes)
    unwindProtect(
        progn(
            putd(
                'ycSkillConnect::_OfficialFunctionPrefixes
                lambda(() nil)
            )
            ; 前缀配置从 ["db" "ge"] 变为全量（nil）时应自动重建缓存。
            l_names = ycSkillConnect::_EnsureOfficialFunctionCache()
            unless(l_names && member("dbCreateRect" l_names)
                error("function_cache: official list did not include dbCreateRect")
            )
            foreach(g_name l_names
                unless(ycSkillConnect::_CleanOfficialFunctionName(g_name) == g_name
                    error("function_cache: cache contains invalid name")
                )
            )

            ; Stop/_ReleaseAll 不清空官方函数缓存。
            ycSkillConnect::_ReleaseAll()
            unless(
                ycSkillConnect::_ycSkillConnectOfficialFunctionsReady
                && equal(ycSkillConnect::_ycSkillConnectOfficialFunctions l_names)
                error("function_cache: release cleared official function cache")
            )
            unless(ycSkillConnect::_EnsureOfficialFunctionCache() == l_names
                error("function_cache: cached list was not reused")
            )
        )
        if(
            g_original
            then putd('ycSkillConnect::_OfficialFunctionPrefixes g_original)
            else putd('ycSkillConnect::_OfficialFunctionPrefixes nil)
        )
    )
)

printf("FUNCTION CACHE ACCEPTANCE PASS\n")

; END
