useNamespace("ycSkillConnect")


_ycSkillConnectObj = nil
_ycSkillConnectArgs = nil


procedure(_OpNameOk(t_name "t")  ; -> t | nil
    ; 判断属性/函数名是否可以安全嵌入生成代码。
    ;
    ; **参数**
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    pcreMatchp("^[A-Za-z_][A-Za-z0-9_]*$" t_name)
)


procedure(_Field(g_table t_key "gt")  ; -> any
    ; 读取 JSON 对象字段；缺键的 Missing 哨兵折算为 nil。
    ;
    ; **参数**
    ;   g_table  (table) - JSON 解码结果
    ;   t_key    (str)   - 字段名
    ;
    ; **返回**
    ;   (any) - 字段值；缺键为 nil
    let((g_value)
        g_value = g_table[t_key]
        if(g_value == ycCodec:::Missing nil g_value)
    )
)


procedure(_CallArgs(g_args g_kw "gg")  ; -> str
    ; 生成调用参数代码；实参统一从 `_ycSkillConnectArgs` 按下标读取。
    ;
    ; **参数**
    ;   g_args  (list|nil) - 位置参数（只取长度）
    ;   g_kw    (list|nil) - 关键字名快照
    ;
    ; **返回**
    ;   (str) - 参数代码，空格分隔
    let((l_parts n_idx t_name)
        n_idx = 0
        foreach(g_ignored g_args
            l_parts = tconc(l_parts lsprintf("nth(%d _ycSkillConnectArgs)" n_idx))
            n_idx++
        )
        foreach(t_name g_kw
            l_parts = tconc(
                l_parts
                lsprintf("%s nth(%d _ycSkillConnectArgs)" t_name n_idx)
            )
            n_idx++
        )
        _Join(car(l_parts) " ")
    )
)


procedure(_Op(t_request t_deadline t_json "ttt")  ; -> t
    ; 执行一条结构化对象操作并回写结果。
    ;
    ; **参数**
    ;   t_request   (str) - 请求 ID
    ;   t_deadline  (str) - Unix 秒 deadline
    ;   t_json      (str) - OP JSON
    ;
    ; **返回**
    ;   (t) - 处理完成
    prog(nil
        return(
            let((g_req t_session t_op t_name t_namespace t_symbol t_ref t_prop g_ref g_value g_error g_ok t_code l_kw g_kwargs b_direct b_done l_call)
                g_req = errset(ycJson::Decode(t_json) nil)
                unless(g_req && car(g_req) && tablep(car(g_req))
                    _SendErr(t_request "PROTOCOL_ERROR" "cannot decode OP payload" "rejected")
                    return(t)
                )
                g_req = car(g_req)
                t_session = g_req["session"]
                t_op = g_req["op"]
                t_name = _Field(g_req "name")
                t_namespace = _Field(g_req "namespace")
                t_ref = _Field(g_req "ref")
                when(t_namespace
                    unless(stringp(t_namespace) && _OpNameOk(t_namespace)
                        _SendErr(
                            t_request
                            "INVALID_NAMESPACE"
                            "invalid namespace name"
                            "error"
                        )
                        return(t)
                    )
                )
                when(stringp(t_name) && t_name != ""
                    && member(t_op list(
                        "call"
                        "attr_get"
                        "attr_set"
                        "db_get"
                        "db_set"
                        "get_var"
                        "set_var"
                        "unset_var"
                        "is_bound"
                        "namespace_get"
                    ))
                    && !_OpNameOk(t_name)
                    _SendErr(t_request "INVALID_NAME" "invalid attribute or function name" "error")
                    return(t)
                )
                when(ycDateTime::Current()->epoch() > atoi(t_deadline)
                    _SendErr(t_request "timeout" "deadline expired before execution" "timeout")
                    return(t)
                )
                unless(member(t_op list(
                    "get_var"
                    "set_var"
                    "unset_var"
                    "is_bound"
                    "namespace_get"
                    "call_func"
                    "funcall"
                    "plist_get"
                    "plist_set"
                    "plist_del"
                    "dpl_check"
                    "dpl_get"
                    "dpl_set"
                    "dpl_del"
                    "dpl_has"
                    "dpl_len"
                    "dpl_keys"
                    "dpl_items"
                    "dpl_head"
                    "dpl_list"
                    "list_functions"
                    "list_variables"
                ))
                    unless(t_ref
                        _SendErr(t_request "PROTOCOL_ERROR" "OP requires a reference" "error")
                        return(t)
                    )
                    g_ref = _RefGet(t_ref t_session t)
                    unless(g_ref
                        _SendErr(t_request "REF_INVALID" "reference is invalid or expired" "error")
                        return(t)
                    )
                    _ycSkillConnectObj = cadr(g_ref)
                )
                when(t_namespace
                    && member(t_op list(
                        "call_func"
                        "get_var"
                        "set_var"
                        "unset_var"
                        "is_bound"
                        "plist_get"
                        "plist_set"
                        "plist_del"
                        "dpl_check"
                        "dpl_get"
                        "dpl_set"
                        "dpl_del"
                        "dpl_has"
                        "dpl_len"
                        "dpl_keys"
                        "dpl_items"
                        "dpl_head"
                        "dpl_list"
                    ))
                    unless(findNamespace(t_namespace)
                        _SendErr(
                            t_request
                            "NAMESPACE_NOT_FOUND"
                            "namespace is not defined"
                            "error"
                        )
                        return(t)
                    )
                )
                when(t_namespace
                    && member(t_op list("list_functions" "list_variables"))
                    _SendErr(
                        t_request
                        "COMPLETION_UNAVAILABLE"
                        "namespace completion is not available"
                        "error"
                    )
                    return(t)
                )
                g_ok = errset({
                    _ycSkillConnectArgs = _ToSkillList(_Field(g_req "args") t_session)
                    g_kwargs = _ToSkill(_Field(g_req "kwargs") t_session)
                    l_kw = _TableKeys(g_kwargs)
                    foreach(t_key l_kw
                        _ycSkillConnectArgs = append1(_ycSkillConnectArgs g_kwargs[t_key])
                    )
                    l_call = nil
                    foreach(g_item _ToSkillList(_Field(g_req "args") t_session)
                        l_call = tconc(l_call g_item)
                    )
                    foreach(t_key l_kw
                        l_call = tconc(l_call stringToSymbol(t_key))
                        l_call = tconc(l_call g_kwargs[t_key])
                    )
                } t)
                unless(g_ok
                    _SendErr(
                        t_request
                        "SKILL_EVAL_ERROR"
                        "cannot convert OP arguments"
                        "error"
                    )
                    _ArgCleanup()
                    return(t)
                )
                l_call = car(l_call)
                cond(
                    (t_op == "call"
                        t_code = lsprintf(
                            "_ycSkillConnectObj->%s(%s)"
                            t_name
                            _CallArgs(_Field(g_req "args") l_kw)
                        )
                    )
                    (t_op == "funcall"
                        if(t_ref
                        then
                            g_ref = _RefGet(t_ref t_session t)
                            unless(g_ref
                                _SendErr(
                                    t_request
                                    "REF_INVALID"
                                    "reference is invalid or expired"
                                    "error"
                                )
                                return(t)
                            )
                            _ycSkillConnectObj = cadr(g_ref)
                        else
                            _ycSkillConnectObj = _ToSkill(
                                _Field(g_req "value")
                                t_session
                            )
                        )
                        t_code = lsprintf(
                            "funcall(_ycSkillConnectObj %s)"
                            _CallArgs(_Field(g_req "args") l_kw)
                        )
                    )
                    (t_op == "call_func"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol
                            _SendErr(t_request "FUNCTION_NOT_FOUND" "function is not defined" "error")
                            return(t)
                        )
                        unless(fboundp(t_symbol)
                            _SendErr(t_request "FUNCTION_NOT_FOUND" "function is not defined" "error")
                            return(t)
                        )
                        b_direct = t
                    )
                    (t_op == "list_functions"
                        b_direct = t
                    )
                    (t_op == "list_variables"
                        b_direct = t
                    )
                    (t_op == "attr_get"
                        t_code = lsprintf("_ycSkillConnectObj->%s" t_name)
                    )
                    (t_op == "attr_set"
                        _ycSkillConnectArgs = append1(
                            _ycSkillConnectArgs
                            _ToSkill(_Field(g_req "value") t_session)
                        )
                        t_code = lsprintf("_ycSkillConnectObj->%s = nth(0 _ycSkillConnectArgs)" t_name)
                    )
                    (t_op == "db_get"
                        t_code = lsprintf("_ycSkillConnectObj~>%s" t_name)
                    )
                    (t_op == "db_set"
                        _ycSkillConnectArgs = append1(
                            _ycSkillConnectArgs
                            _ToSkill(_Field(g_req "value") t_session)
                        )
                        t_code = lsprintf("_ycSkillConnectObj~>%s = nth(0 _ycSkillConnectArgs)" t_name)
                    )
                    (t_op == "attrs"
                        t_code = "_ycSkillConnectObj->?"
                    )
                    (t_op == "items"
                        t_code = "_ycSkillConnectObj->??"
                    )
                    (t_op == "get_var"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol
                            _SendErr(t_request "UNBOUND_VARIABLE" "variable is not bound" "error")
                            return(t)
                        )
                        unless(boundp(t_symbol)
                            _SendErr(t_request "UNBOUND_VARIABLE" "variable is not bound" "error")
                            return(t)
                        )
                        b_direct = t
                    )
                    (t_op == "set_var"
                        _ycSkillConnectArgs = append1(
                            _ycSkillConnectArgs
                            _ToSkill(_Field(g_req "value") t_session)
                        )
                        t_code = if(
                            t_namespace
                            lsprintf(
                                "%s:::%s = nth(0 _ycSkillConnectArgs)"
                                t_namespace
                                t_name
                            )
                            lsprintf("%s = nth(0 _ycSkillConnectArgs)" t_name)
                        )
                    )
                    (t_op == "unset_var"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol
                            _SendErr(t_request "UNBOUND_VARIABLE" "variable is not bound" "error")
                            return(t)
                        )
                        eval(list('unbindVar t_symbol))
                        g_value = t
                        b_done = t
                    )
                    (t_op == "is_bound"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        b_direct = t
                    )
                    (t_op == "plist_get"
                        if(t_namespace
                        then
                            t_symbol = findSymbol(t_name ?namespace t_namespace)
                            if(t_symbol
                            then
                                _ycSkillConnectObj = t_symbol
                                t_code = "plist(_ycSkillConnectObj)"
                            else
                                t_code = "nil"
                            )
                        else
                            _ycSkillConnectObj = _ToSkill(_Field(g_req "value") t_session)
                            t_code = "plist(_ycSkillConnectObj)"
                        )
                    )
                    (t_op == "plist_set"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol
                            _SendErr(t_request "INVALID_NAME" "symbol is not defined" "error")
                            return(t)
                        )
                        t_prop = nth(0 _ycSkillConnectArgs)
                        when(stringp(t_prop) t_prop = stringToSymbol(t_prop))
                        putprop(
                            t_symbol
                            nth(1 _ycSkillConnectArgs)
                            t_prop
                        )
                        g_value = t
                        b_done = t
                    )
                    (t_op == "plist_del"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol
                            _SendErr(t_request "INVALID_NAME" "symbol is not defined" "error")
                            return(t)
                        )
                        t_prop = nth(0 _ycSkillConnectArgs)
                        when(stringp(t_prop) t_prop = stringToSymbol(t_prop))
                        remprop(t_symbol t_prop)
                        g_value = t
                        b_done = t
                    )
                    (t_op == "dpl_check"
                        unless(_DplExists(t_name t_namespace)
                            _SendErr(
                                t_request
                                "UNBOUND_VARIABLE"
                                "variable is not bound"
                                "error"
                            )
                            return(t)
                        )
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(
                                t_request
                                "DPL_FORMAT_ERROR"
                                "variable is not a DPL"
                                "error"
                            )
                            return(t)
                        )
                        g_value = t
                        b_done = t
                    )
                    (t_op == "dpl_get"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        t_prop = nth(0 _ycSkillConnectArgs)
                        g_value = if(
                            _DplHas(g_value t_prop)
                            list(
                                t
                                get(g_value t_prop)
                            )
                            nil
                        )
                        b_done = t
                    )
                    (t_op == "dpl_set"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        putprop(
                            g_value
                            nth(1 _ycSkillConnectArgs)
                            nth(0 _ycSkillConnectArgs)
                        )
                        g_value = t
                        b_done = t
                    )
                    (t_op == "dpl_del"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        remprop(g_value nth(0 _ycSkillConnectArgs))
                        g_value = t
                        b_done = t
                    )
                    (t_op == "dpl_has"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = if(
                            _DplHas(g_value nth(0 _ycSkillConnectArgs))
                            t
                            nil
                        )
                        b_done = t
                    )
                    (t_op == "dpl_len"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = fix((length(g_value) - 1) / 2)
                        b_done = t
                    )
                    (t_op == "dpl_keys"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = _DplKeys(g_value)
                        b_done = t
                    )
                    (t_op == "dpl_items"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = mapcar(
                            lambda((g_key) list(g_key get(g_value g_key)))
                            _DplKeys(g_value)
                        )
                        b_done = t
                    )
                    (t_op == "dpl_head"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = car(g_value)
                        b_done = t
                    )
                    (t_op == "dpl_list"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        b_done = t
                    )
                    (t_op == "table_get"
                        g_value = list(
                            _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            _TableValue(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                        )
                        b_done = t
                    )
                    (t_op == "table_set"
                        _ycSkillConnectObj[nth(0 _ycSkillConnectArgs)] = nth(1 _ycSkillConnectArgs)
                        g_value = t
                        b_done = t
                    )
                    (t_op == "table_del"
                        remove(nth(0 _ycSkillConnectArgs) _ycSkillConnectObj)
                        g_value = t
                        b_done = t
                    )
                    (t_op == "table_has"
                        g_value = if(
                            _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            t
                            nil
                        )
                        b_done = t
                    )
                    (t_op == "table_len"
                        g_value = length(_ycSkillConnectObj)
                        b_done = t
                    )
                    (t_op == "table_keys"
                        g_value = _TableKeys(_ycSkillConnectObj)
                        b_done = t
                    )
                    (t_op == "table_items"
                        g_value = mapcar(
                            lambda((g_key)
                                list(g_key _ycSkillConnectObj[g_key])
                            )
                            _TableKeys(_ycSkillConnectObj)
                        )
                        b_done = t
                    )
                    (t_op == "namespace_get"
                        b_direct = t
                    )
                    (t
                        _SendErr(
                            t_request
                            "PROTOCOL_ERROR"
                            lsprintf(
                                "unsupported OP: %A; reload or reinstall the server assets"
                                t_op
                            )
                            "error"
                        )
                        return(t)
                    )
                )
                unless(b_done
                    if(b_direct
                    then
                        ycTry(
                            g_value = cond(
                                (t_op == "call_func" apply(t_symbol l_call))
                                (t_op == "get_var" symeval(t_symbol))
                                (t_op == "list_functions" listFunctions(t_name t))
                                (t_op == "is_bound" if(t_symbol boundp(t_symbol) nil))
                                (t_op == "namespace_get" if(findNamespace(t_name) t nil))
                                (t listVariables(t_name))
                            )
                            ?except(g_exc)
                                g_error = g_exc
                        )
                    else
                        ycTry(
                            g_value = evalstring(t_code)
                            ?except(g_exc)
                                g_error = g_exc
                        )
                    )
                )
                if(g_error
                then
                    _SendErr(t_request "SKILL_EVAL_ERROR" g_error->message() "error")
                else
                    _Emit(t_request t_session g_value)
                )
                _ArgCleanup()
                t
            )
        )
    )
)
