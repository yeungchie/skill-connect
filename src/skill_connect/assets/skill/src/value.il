useNamespace("ycSkillConnect")
unwindProtect(
    progn(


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
procedure(_Wire(g_value t_session n_budget \@optional n_inline(0) "gtnx")  ; -> str | nil
    ; 在字节预算内把 SKILL 值编码为线上 JSON 片段。
    ;
    ; 预算用尽时返回 nil，调用方据此决定是否改走分块传输；不可表示的对象
    ; 登记到分类引用表并返回 `$ref` 信封。
    ;
    ; **参数**
    ;   g_value    (any) - 待编码值
    ;   t_session  (str) - 会话 ID
    ;   n_budget   (int) - 本次编码允许的字节数
    ;   n_inline   (int) - 内联嵌套列表的层数；0 表示列表一律返回 `$ref`
    ;
    ; **返回**
    ;   (str|nil) - JSON 片段；超出预算为 nil
    prog(nil
        return(
            let((t_text l_parts n_used s)
                cond(
                    (null(g_value)
                        if(n_inline > 0 "[]" _NewListRef(g_value t_session))
                    )
                    ((g_value == t) "{\"$t\":\"t\"}")
                    ((g_value == _ycSkillConnectFalse) "{\"$t\":\"false\"}")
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
                        let((t_out)
                            t_out = if(n_inline > 0
                                then
                                    n_used = 2
                                    foreach(g_item g_value
                                        when(n_used + 2 >= n_budget return(nil))
                                        s = _Wire(
                                            g_item
                                            t_session
                                            (n_budget - n_used - 1)
                                            (n_inline - 1)
                                        )
                                        unless(s
                                            ; 单个元素超预算时保留外层结构，用占位符递归取回。
                                            s = _XferWire(g_item t_session)
                                        )
                                        l_parts = tconc(l_parts s)
                                        n_used = n_used + length(s) + 1
                                    )
                                    lsprintf("[%s]" buildString(car(l_parts) ","))
                                else
                                    _NewListRef(g_value t_session)
                            )
                            t_out
                        )
                    )
                    ((g_value == ycCodec::Null) "null")
                    ((g_value == ycCodec::True) "{\"$t\":\"t\"}")
                    ((g_value == ycCodec::False) "{\"$t\":\"false\"}")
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
    )
    unuseNamespace("ycSkillConnect")
)

; END

