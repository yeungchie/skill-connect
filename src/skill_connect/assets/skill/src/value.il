useNamespace("ycSkillConnect")


procedure(_Join(l_items t_sep "lt")  ; -> str
    ; 用分隔符拼接字符串列表。
    ;
    ; **参数**
    ;   l_items  (list[str]) - 待拼接字符串
    ;   t_sep    (str)       - 分隔符
    ;
    ; **返回**
    ;   (str) - 拼接结果
    let((l_blocks l_block n_count n_seen)
        n_count = 0
        n_seen = 0
        cond(
            (null(l_items) "")
            (null(cdr(l_items)) car(l_items))
            (t
                foreach(t_item l_items
                    when(n_seen > 0
                        l_block = tconc(l_block t_sep)
                    )
                    l_block = tconc(l_block t_item)
                    n_count++
                    n_seen++
                    when(n_count == 64
                        l_blocks = tconc(l_blocks apply('strcat car(l_block)))
                        l_block = nil
                        n_count = 0
                    )
                )
                when(l_block
                    l_blocks = tconc(l_blocks apply('strcat car(l_block)))
                )
                _Join(car(l_blocks) "")
            )
        )
    )
)


procedure(_WireSym(g_value "g")  ; -> str
    ; 把 symbol 编码为带类型信封的 JSON 片段。
    ;
    ; **参数**
    ;   g_value  (sym) - 待编码 symbol
    ;
    ; **返回**
    ;   (str) - JSON 片段
    lsprintf("{\"$t\":\"sym\",\"v\":%s}"
        ycJson::Encode(symbolToString(g_value))
    )
)


procedure(_Wire(g_value t_session n_budget "gtn")  ; -> str | nil
    ; 在字节预算内把 SKILL 值编码为线上 JSON 片段。
    ;
    ; 预算用尽时返回 nil，调用方据此决定是否改走分块传输；不可表示的对象
    ; 登记到分类引用表并返回 `$ref` 信封。
    ;
    ; **参数**
    ;   g_value    (any) - 待编码值
    ;   t_session  (str) - 会话 ID
    ;   n_budget   (int) - 本次编码允许的字节数
    ;
    ; **返回**
    ;   (str|nil) - JSON 片段；超出预算为 nil
    prog(nil
        return(
            let((t_text t_key l_parts n_used s)
                cond(
                    (null(g_value) "[]")
                    ((g_value == t) "{\"$t\":\"t\"}")
                    (numberp(g_value)
                        when(n_budget < 32 return(nil))
                        ycJson::Encode(g_value)
                    )
                    (stringp(g_value)
                        when(length(g_value) > n_budget return(nil))
                        t_text = ycJson::Encode(g_value)
                        if(length(t_text) <= n_budget t_text nil)
                    )
                    (symbolp(g_value)
                        when(n_budget < 64 return(nil))
                        _WireSym(g_value)
                    )
                    (listp(g_value)
                        n_used = 2
                        foreach(g_item g_value
                            when(n_used + 2 >= n_budget return(nil))
                            s = _Wire(g_item t_session n_budget - n_used - 1)
                            unless(s return(nil))
                            l_parts = tconc(l_parts s)
                            n_used = n_used + length(s) + 1
                        )
                        lsprintf("[%s]" _Join(car(l_parts) ","))
                    )
                    (tablep(g_value) _NewRef(g_value t_session))
                    (t
                        when(n_budget < 256 return(nil))
                        _NewRef(g_value t_session)
                    )
                )
            )
        )
    )
)

