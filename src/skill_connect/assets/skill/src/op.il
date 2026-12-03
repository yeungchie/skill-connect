useNamespace("ycSkillConnect")


_ycSkillConnectObj = nil
_ycSkillConnectArgs = nil
_ycSkillConnectArgsTail = nil


procedure(_ArgsReset(l_values "l")  ; -> t
    ; 用 tconc 头重建本次 OP 的实参列表，并保留尾指针供后续 O(1) 追加。
    ;
    ; **参数**
    ;   l_values  (list) - 已转换的实参列表
    ;
    ; **返回**
    ;   (t) - 重建完成
    let((h_args)
        h_args = cons(nil nil)
        foreach(g_value l_values
            h_args = tconc(h_args g_value)
        )
        _ycSkillConnectArgsTail = h_args
        _ycSkillConnectArgs = car(h_args)
        t
    )
)


procedure(_ArgsAppend(g_value "g")  ; -> t
    ; 向本次 OP 的实参列表追加一个值。
    ;
    ; **参数**
    ;   g_value  (any) - 待追加值
    ;
    ; **返回**
    ;   (t) - 追加完成
    unless(_ycSkillConnectArgsTail
        _ArgsReset(_ycSkillConnectArgs)
    )
    _ycSkillConnectArgsTail = tconc(_ycSkillConnectArgsTail g_value)
    _ycSkillConnectArgs = car(_ycSkillConnectArgsTail)
    t
)


procedure(_Apply(g_target l_args "gl")  ; -> any
    ; 调用函数名、函数对象或 alias。
    ;
    ; alias 在 SKILL 里是宏绑定（`getd` 返回 `binary`），运行期 `apply` 会把
    ; `evalalias` 当普通函数执行并报 “too few arguments”。这里先把 alias 展开成
    ; `(函数名 (quote 实参) ...)` 再求值：实参已是值，加 quote 避免二次求值。
    ;
    ; **参数**
    ;   g_target  (any)  - 函数名、函数对象或 alias 符号
    ;   l_args    (list) - 实参列表
    ;
    ; **返回**
    ;   (any) - 调用结果
    let((g_fun)
        g_fun = if(symbolp(g_target) getd(g_target) nil)
        if(g_fun && fboundp('evalalias) && g_fun == getd('evalalias)
        then
            eval(
                cons(
                    g_target
                    mapcar(lambda((g_arg) list('quote g_arg)) l_args)
                )
            )
        else
            apply(g_target l_args)
        )
    )
)


procedure(_LogCode(
    t_request
    t_expr
    t_code
    t_source
    t_execution
    t_lookup
    t_op
    "tggttgt"
)  ; -> t
    ; 向 Agent 发送本次 OP 的可读表达式与真实执行代码。
    ;
    ; **参数**
    ;   t_request   (str) - 请求 ID
    ;   t_expr      (str) - 可读动作描述
    ;   t_code      (str|nil) - 真正 evalstring 的代码
    ;   t_source    (str) - client / generated
    ;   t_execution (str) - evalstring / direct
    ;   t_lookup    (str|nil) - call 的 funobj 查找表达式
    ;   t_op        (str) - OP 名称
    ;
    ; **返回**
    ;   (t) - 处理完成
    when(_ycSkillConnectLogCode
        let((g_tbl)
            g_tbl = makeTable("ycSkillConnectCode" nil)
            when(t_expr g_tbl["expr"] = t_expr)
            when(t_code g_tbl["code"] = t_code)
            when(t_source g_tbl["source"] = t_source)
            when(t_execution g_tbl["execution"] = t_execution)
            when(t_lookup g_tbl["lookup"] = t_lookup)
            when(t_op g_tbl["op"] = t_op)
            _SendLine(lsprintf("CODE %s %s" t_request ycJson::Encode(g_tbl)))
        )
    )
    t
)


procedure(_OpNameOk(t_name "t")  ; -> t | nil
    ; 判断属性/函数名是否可以安全嵌入生成代码。
    ;
    ; **参数**
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    pcreExecute(#.pcreCompile("^[A-Za-z_][A-Za-z0-9_]*$") t_name)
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


procedure(_OpNeedsName(t_op "t")  ; -> t | nil
    ; 判断该 OP 是否要求 name 字段是合法标识符。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 需要 name 时为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list(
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
            )
                tbl[t_name] = t
            )
        )
        tbl[t_op]
    )
)


procedure(_OpNeedsRef(t_op "t")  ; -> t | nil
    ; 判断该 OP 是否必须携带引用。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 需要引用时为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list(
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
            )
                tbl[t_name] = t
            )
        )
        if(tbl[t_op] nil t)
    )
)


procedure(_OpNeedsNamespace(t_op "t")  ; -> t | nil
    ; 判断该 OP 是否要求命名空间已经存在。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 需要命名空间时为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list(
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
            )
                tbl[t_name] = t
            )
        )
        tbl[t_op]
    )
)


procedure(_OpIsCompletion(t_op "t")  ; -> t | nil
    ; 判断该 OP 是否属于命名空间补全查询。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 是补全查询时为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list("list_functions" "list_variables")
                tbl[t_name] = t
            )
        )
        tbl[t_op]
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
            let((g_req t_session t_op t_name t_namespace t_symbol t_ref t_prop g_ref g_value g_error g_ok t_code t_expr t_lookup t_execution l_kw g_kwargs b_direct b_done l_call)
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
                    && _OpNeedsName(t_op)
                    && !_OpNameOk(t_name)
                    _SendErr(t_request "INVALID_NAME" "invalid attribute or function name" "error")
                    return(t)
                )
                when(ycDateTime::Current()->epoch() > atoi(t_deadline)
                    _SendErr(t_request "timeout" "deadline expired before execution" "timeout")
                    return(t)
                )
                when(_OpNeedsRef(t_op)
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
                when(t_namespace && _OpNeedsNamespace(t_op)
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
                when(t_namespace && _OpIsCompletion(t_op)
                    _SendErr(
                        t_request
                        "COMPLETION_UNAVAILABLE"
                        "namespace completion is not available"
                        "error"
                    )
                    return(t)
                )
                g_ok = errset({
                    _ArgsReset(_ToSkillList(_Field(g_req "args") t_session))
                    g_kwargs = _ToSkill(_Field(g_req "kwargs") t_session)
                    l_kw = _TableKeys(g_kwargs)
                    foreach(t_key l_kw
                        _ArgsAppend(g_kwargs[t_key])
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
                case(t_op
                    ("call"
                        b_direct = t
                        t_expr = lsprintf("_ycSkillConnectObj->%s(...)" t_name)
                        t_lookup = lsprintf("_ycSkillConnectObj->%s" t_name)
                        t_execution = "evalstring"
                    )
                    ("funcall"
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
                        b_direct = t
                        t_expr = "funcall(_ycSkillConnectObj ...)"
                        t_execution = "direct"
                    )
                    ("call_func"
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
                    ("list_functions"
                        b_direct = t
                    )
                    ("list_variables"
                        b_direct = t
                    )
                    ("attr_get"
                        t_code = lsprintf("_ycSkillConnectObj->%s" t_name)
                    )
                    ("attr_set"
                        _ArgsAppend(_ToSkill(_Field(g_req "value") t_session))
                        t_code = lsprintf("_ycSkillConnectObj->%s = nth(0 _ycSkillConnectArgs)" t_name)
                    )
                    ("db_get"
                        t_code = lsprintf("_ycSkillConnectObj~>%s" t_name)
                    )
                    ("db_set"
                        _ArgsAppend(_ToSkill(_Field(g_req "value") t_session))
                        t_code = lsprintf("_ycSkillConnectObj~>%s = nth(0 _ycSkillConnectArgs)" t_name)
                    )
                    ("attrs"
                        t_code = "_ycSkillConnectObj->?"
                    )
                    ("items"
                        t_code = "_ycSkillConnectObj->??"
                    )
                    ("get_var"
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
                    ("set_var"
                        _ArgsAppend(_ToSkill(_Field(g_req "value") t_session))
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
                    ("unset_var"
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
                    ("is_bound"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        b_direct = t
                    )
                    ("plist_get"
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
                    ("plist_set"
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
                    ("plist_del"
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
                    ("dpl_check"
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
                    ("dpl_get"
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
                    ("dpl_set"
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
                    ("dpl_del"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        remprop(g_value nth(0 _ycSkillConnectArgs))
                        g_value = t
                        b_done = t
                    )
                    ("dpl_has"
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
                    ("dpl_len"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = fix((length(g_value) - 1) / 2)
                        b_done = t
                    )
                    ("dpl_keys"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = _DplKeys(g_value)
                        b_done = t
                    )
                    ("dpl_items"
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
                    ("dpl_head"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        g_value = car(g_value)
                        b_done = t
                    )
                    ("dpl_list"
                        g_value = _DplValue(t_name t_namespace)
                        unless(g_value
                            _SendErr(t_request "DPL_FORMAT_ERROR" "variable is not a DPL" "error")
                            return(t)
                        )
                        b_done = t
                    )
                    ("table_get"
                        g_value = list(
                            _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            _TableValue(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                        )
                        b_done = t
                    )
                    ("table_set"
                        _ycSkillConnectObj[nth(0 _ycSkillConnectArgs)] = nth(1 _ycSkillConnectArgs)
                        g_value = t
                        b_done = t
                    )
                    ("table_del"
                        remove(nth(0 _ycSkillConnectArgs) _ycSkillConnectObj)
                        g_value = t
                        b_done = t
                    )
                    ("table_has"
                        g_value = if(
                            _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            t
                            nil
                        )
                        b_done = t
                    )
                    ("table_len"
                        g_value = length(_ycSkillConnectObj)
                        b_done = t
                    )
                    ("table_keys"
                        g_value = _TableKeys(_ycSkillConnectObj)
                        b_done = t
                    )
                    ("table_items"
                        g_value = mapcar(
                            lambda((g_key)
                                list(g_key _ycSkillConnectObj[g_key])
                            )
                            _TableKeys(_ycSkillConnectObj)
                        )
                        b_done = t
                    )
                    ("namespace_get"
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
                unless(t_expr
                    t_expr = if(t_code t_code lsprintf("%s %s" t_op if(t_name t_name "")))
                )
                unless(t_execution
                    t_execution = if(t_code "evalstring" "direct")
                )
                _LogCode(
                    t_request
                    t_expr
                    t_code
                    "generated"
                    t_execution
                    t_lookup
                    t_op
                )
                unless(b_done
                    if(b_direct
                    then
                        ycTry(
                            g_value = case(t_op
                                ("call"
                                    apply(
                                        evalstring(
                                            lsprintf("_ycSkillConnectObj->%s" t_name)
                                        )
                                        l_call
                                    )
                                )
                                ("funcall" _Apply(_ycSkillConnectObj l_call))
                                ("call_func" _Apply(t_symbol l_call))
                                ("get_var" symeval(t_symbol))
                                ("list_functions" listFunctions(t_name t))
                                ("is_bound" if(t_symbol boundp(t_symbol) nil))
                                ("namespace_get" if(findNamespace(t_name) t nil))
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
