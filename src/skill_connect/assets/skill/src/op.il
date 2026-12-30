useNamespace("ycSkillConnect")
unwindProtect(
    progn(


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
    g_expr
    g_code
    t_source
    t_execution
    g_lookup
    t_op
    "tggttgt"
)  ; -> t
    ; 缓存本次 OP 的可读表达式与真实执行代码，随下一条响应合并发送。
    ;
    ; **参数**
    ;   t_request   (str) - 请求 ID
    ;   g_expr      (str) - 可读动作描述
    ;   g_code      (str|nil) - 真正 evalstring 的代码
    ;   t_source    (str) - client / generated
    ;   t_execution (str) - evalstring / direct
    ;   g_lookup    (str|nil) - call 的 funobj 查找表达式
    ;   t_op        (str) - OP 名称
    ;
    ; **返回**
    ;   (t) - 处理完成
    when(_ycSkillConnectLogCode
        let((g_tbl)
            g_tbl = makeTable("ycSkillConnectCode" nil)
            when(g_expr g_tbl["expr"] = g_expr)
            when(g_code g_tbl["code"] = g_code)
            when(t_source g_tbl["source"] = t_source)
            when(t_execution g_tbl["execution"] = t_execution)
            when(g_lookup g_tbl["lookup"] = g_lookup)
            when(t_op g_tbl["op"] = t_op)
            _ycSkillConnectPendingLine = lsprintf(
                "CODE %s %s"
                t_request
                ycJson::Encode(g_tbl)
            )
        )
    )
    t
)


procedure(_OpNamespaceNameOk(t_name "t")  ; -> t | nil
    ; 判断 namespace 名是否为保守标识符。
    ;
    ; **参数**
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    pcreExecute(#.pcreCompile("^[A-Za-z_][A-Za-z0-9_]*$") t_name)
)


procedure(_OpVarNameOk(t_name "t")  ; -> t | nil
    ; 判断变量/函数名是否可以安全使用；允许常见 SKILL 字符。
    ;
    ; **参数**
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    pcreExecute(#.pcreCompile("^[A-Za-z_*?!][A-Za-z0-9_*?!]*$") t_name)
)


procedure(_OpAttrNameOk(t_name "t")  ; -> t | nil
    ; 判断属性/方法名是否可以安全嵌入 `->name`。
    ;
    ; **参数**
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    pcreExecute(#.pcreCompile("^[A-Za-z_?][A-Za-z0-9_?!]*$") t_name)
)


procedure(_OpNameAllowed(t_op t_name "tt")  ; -> t | nil
    ; 按 OP 类型选择名称验证器。
    ;
    ; **参数**
    ;   t_op    (str) - OP 名称
    ;   t_name  (str) - 名称
    ;
    ; **返回**
    ;   (t|nil) - 合法为 t
    case(t_op
        ("namespace_get" _OpNamespaceNameOk(t_name))
        (("get_var" "set_var" "unset_var" "is_bound") _OpVarNameOk(t_name))
        (t _OpAttrNameOk(t_name))
    )
)


procedure(_Field(g_table t_key "gt")  ; -> any
    ; 读取 JSON 对象字段；缺键的 Missing 哨兵折算为 nil。
    ;
    ; **参数**
    ;   g_table  (table|Dict) - JSON 解码结果
    ;   t_key    (str)   - 字段名
    ;
    ; **返回**
    ;   (any) - 字段值；缺键为 nil
    let((g_value)
        g_value = _JsonMapGet(g_table t_key)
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
                "call_form"
                "function_help"
                "function_describe"
                "function_arglist"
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
                "official_functions"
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
                "function_help"
                "function_describe"
                "function_arglist"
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


procedure(_OpIsList(t_op "t")  ; -> t | nil
    ; 判断该 OP 是否属于列表操作（允许 ref 或 loc）。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 列表操作为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list(
                "list_len"
                "list_get"
                "list_set"
                "list_del"
                "list_remove"
                "list_slice"
                "list_deep_copy"
                "list_setslice"
                "list_delslice"
                "list_append"
                "list_extend"
                "list_insert"
                "list_pop"
                "list_clear"
                "list_contains"
                "list_index"
                "list_count"
                "list_reverse"
                "list_iter_begin"
                "preview"
            )
                tbl[t_name] = t
            )
        )
        tbl[t_op]
    )
)


procedure(_OpForceValue(t_op "t")  ; -> t | nil
    ; 判断该 OP 的列表结果是否必须走值传输而不是 `$ref`。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (t|nil) - 需要强制值传输时为 t
    let((tbl)
        tbl = #.makeTable("" nil)
        unless(tbl~>?
            foreach(t_name list(
                "list_slice"
                "list_iter_next"
                "list_iter_next_deep"
                "list_iter_next_page"
                "list_iter_next_page_deep"
                "list_deep_copy"
                "table_keys"
                "table_items"
                "attrs"
                "items"
                "official_functions"
                "function_arglist"
                "dpl_get"
                "dpl_keys"
                "dpl_items"
                "dpl_list"
                "plist_get"
            )
                tbl[t_name] = t
            )
        )
        tbl[t_op]
    )
)


procedure(_OpInlineDepth(t_op "t")  ; -> int
    ; 返回分块传输时需要内联的嵌套列表层数。
    ;
    ; **参数**
    ;   t_op  (str) - OP 名称
    ;
    ; **返回**
    ;   (int) - 嵌套列表内联层数
    case(t_op
        ("list_iter_next" 1)
        ("list_iter_next_page" 1)
        ("list_deep_copy" _ycSkillConnectDeepInline)
        ("list_iter_next_deep" _ycSkillConnectDeepInline + 1)
        ("list_iter_next_page_deep" _ycSkillConnectDeepInline + 1)
        (t
            let((tbl)
                tbl = #.makeTable("" nil)
                unless(tbl~>?
                    foreach(t_name list(
                        "table_items"
                        "attrs"
                        "items"
                        "dpl_items"
                    )
                        tbl[t_name] = 1
                    )
                )
                if(tbl[t_op] tbl[t_op] 0)
            )
        )
    )
)


procedure(_PairWire(g_found g_value t_session "ggt")  ; -> str
    ; 把 [found, value] 二元组编码为 JSON；value 是列表时返回 `$ref`。
    ;
    ; **参数**
    ;   g_found    (any) - 存在标志
    ;   g_value    (any) - 值
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - JSON 数组文本
    let((t_value)
        t_value = _Wire(g_value t_session _ChunkFor(t_session) 0)
        unless(t_value
            t_value = _XferWire(g_value t_session)
        )
        lsprintf("[%s,%s]"
            if(g_found "{\"$t\":\"t\"}" "{\"$t\":\"false\"}")
            t_value
        )
    )
)


procedure(_WarmHelp()  ; -> t
    ; 预热 help/cdsFinder；首次加载提示由调用方丢弃，避免混入捕获文本。
    ;
    ; **返回**
    ;   (t) - 预热完成
    unless(fboundp('help)
        errset(
            ycWith(w ycIO::ToString()
                let((poport)
                    poport = w->port()
                    funcall('help 'help)
                )
            )
            nil
        )
    )
    t
)


procedure(_FunctionSymbol(t_name t_namespace "tt")  ; -> sym | nil
    ; 按命名空间解析函数符号；IL/全局作用域允许尚未登记的官方函数名。
    ;
    ; **参数**
    ;   t_name      (str) - 函数名
    ;   t_namespace (str) - 命名空间；IL/全局作用域允许按名字构造符号
    ;
    ; **返回**
    ;   (sym|nil) - 解析到的符号；非 IL 命名空间缺失时为 nil
    let((t_symbol)
        t_symbol = if(
            t_namespace
            findSymbol(t_name ?namespace t_namespace)
            stringToSymbol(t_name)
        )
        when(
            !t_symbol
            && (t_namespace == nil || t_namespace == "IL")
            t_symbol = stringToSymbol(t_name)
        )
        t_symbol
    )
)


procedure(_Op(t_request t_deadline t_json "ttt")  ; -> t
    ; 执行一条结构化对象操作并回写结果。
    ;
    ; **参数**
    ;   t_request   (str) - 请求 ID
    ;   t_deadline  (str) - Unix 秒 deadline；0 表示不限时
    ;   t_json      (str) - OP JSON
    ;
    ; **返回**
    ;   (t) - 处理完成
    prog(nil
        return(
            let((g_req t_session t_op t_name t_namespace t_symbol t_ref t_loc t_prop g_ref g_value g_error g_ok t_code t_expr t_lookup t_execution l_kw g_kwargs b_direct b_done b_wire b_list_op b_force_value b_inline_depth l_call)
                _ycSkillConnectErrRequest = nil
                g_req = errset(_JsonDecode(t_json) nil)
                unless(g_req && car(g_req) && _JsonMapP(car(g_req))
                    _SendErr(t_request "PROTOCOL_ERROR" "cannot decode OP payload" "rejected")
                    return(t)
                )
                g_req = car(g_req)
                t_session = _Field(g_req "session")
                t_op = _Field(g_req "op")
                t_name = _Field(g_req "name")
                t_namespace = _Field(g_req "namespace")
                when(t_namespace == "" t_namespace = nil)
                t_ref = _Field(g_req "ref")
                t_loc = _Field(g_req "loc")
                b_list_op = _OpIsList(t_op)
                b_force_value = _OpForceValue(t_op)
                b_inline_depth = _OpInlineDepth(t_op)
                when(t_namespace
                    unless(stringp(t_namespace) && _OpNamespaceNameOk(t_namespace)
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
                    && !_OpNameAllowed(t_op t_name)
                    _SendErr(t_request "INVALID_NAME" "invalid attribute or function name" "error")
                    return(t)
                )
                when(atoi(t_deadline) > 0 && ycDateTime::Current()->epoch() > atoi(t_deadline)
                    _SendErr(t_request "timeout" "deadline expired before execution" "timeout")
                    return(t)
                )
                when(_OpNeedsRef(t_op)
                    if(b_list_op && t_loc && _JsonMapP(t_loc)
                    then
                        g_value = errset(_ListLocationValue(t_loc t_session) nil)
                        unless(g_value
                            _SendErr(
                                t_request
                                "LIST_TARGET_INVALID"
                                "list location is invalid or no longer a list"
                                "error"
                            )
                            return(t)
                        )
                        _ycSkillConnectObj = car(g_value)
                    else
                        unless(t_ref
                            _SendErr(t_request "PROTOCOL_ERROR" "OP requires a reference" "error")
                            return(t)
                        )
                        g_ref = _RefGet(t_ref t_session t)
                        unless(g_ref
                            _SendErr(t_request "REF_INVALID" "reference is invalid or expired" "error")
                            return(t)
                        )
                        _ycSkillConnectObj = _RefValue(t_ref g_ref)
                    )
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
                ycTry(
                case(t_op
                    ("call"
                        b_direct = t
                        t_expr = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj->%s(...)"
                            t_name
                        )
                        t_lookup = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj->%s"
                            t_name
                        )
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
                            _ycSkillConnectObj = _RefValue(t_ref g_ref)
                        else
                            _ycSkillConnectObj = _ToSkill(
                                _Field(g_req "value")
                                t_session
                            )
                        )
                        b_direct = t
                        t_expr = "funcall(ycSkillConnect:::_ycSkillConnectObj ...)"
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
                    ("call_form"
                        t_code = _Field(g_req "form")
                        unless(
                            stringp(t_code) && t_code != ""
                            _SendErr(
                                t_request
                                "INVALID_FORM"
                                "form must be a non-empty string"
                                "error"
                            )
                            return(t)
                        )
                    )
                    ("function_help"
                        let((l_help_result t_help_text)
                            t_symbol = _FunctionSymbol(t_name t_namespace)
                            when(t_symbol
                                _WarmHelp()
                                l_help_result = errset(
                                    ycWith(w ycIO::ToString()
                                        let((poport)
                                            poport = w->port()
                                            funcall('help t_symbol)
                                        )
                                        t_help_text = w->text()
                                    )
                                    nil
                                )
                                unless(l_help_result
                                    _SendErr(
                                        t_request
                                        "HELP_UNAVAILABLE"
                                        "help is not available in this session"
                                        "error"
                                    )
                                    return(t)
                                )
                            )
                            g_value = if(stringp(t_help_text) t_help_text "")
                            b_done = t
                        )
                    )
                    ("function_describe"
                        let((l_describe_result t_describe_text)
                            t_symbol = _FunctionSymbol(t_name t_namespace)
                            when(t_symbol
                                _WarmHelp()
                                l_describe_result = errset(
                                    ycWith(w ycIO::ToString()
                                        let((poport)
                                            poport = w->port()
                                            muffleWarnings(funcall('describe t_symbol))
                                        )
                                        t_describe_text = w->text()
                                    )
                                    nil
                                )
                                unless(l_describe_result
                                    _SendErr(
                                        t_request
                                        "DESCRIBE_UNAVAILABLE"
                                        "describe is not available in this session"
                                        "error"
                                    )
                                    return(t)
                                )
                            )
                            g_value = if(stringp(t_describe_text) t_describe_text "")
                            b_done = t
                        )
                    )
                    ("function_arglist"
                        let((l_arglist_result)
                            t_symbol = _FunctionSymbol(t_name t_namespace)
                            unless(t_symbol
                                _SendErr(
                                    t_request
                                    "FUNCTION_NOT_FOUND"
                                    "function is not defined"
                                    "error"
                                )
                                return(t)
                            )
                            l_arglist_result = errset(
                                muffleWarnings(funcall('arglist t_symbol))
                                nil
                            )
                            unless(l_arglist_result
                                _SendErr(
                                    t_request
                                    "ARGLIST_UNAVAILABLE"
                                    "arglist is not available in this session"
                                    "error"
                                )
                                return(t)
                            )
                            g_value = car(l_arglist_result)
                            unless(listp(g_value)
                                _SendErr(
                                    t_request
                                    "FUNCTION_NOT_FOUND"
                                    "function is not defined"
                                    "error"
                                )
                                return(t)
                            )
                            b_done = t
                        )
                    )
                    ("attr_get"
                        t_code = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj->%s"
                            t_name
                        )
                    )
                    ("attr_set"
                        _ArgsAppend(_ToSkill(_Field(g_req "value") t_session))
                        t_code = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj->%s = nth(0 ycSkillConnect:::_ycSkillConnectArgs)"
                            t_name
                        )
                    )
                    ("db_get"
                        t_code = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj~>%s"
                            t_name
                        )
                    )
                    ("db_set"
                        _ArgsAppend(_ToSkill(_Field(g_req "value") t_session))
                        t_code = lsprintf(
                            "ycSkillConnect:::_ycSkillConnectObj~>%s = nth(0 ycSkillConnect:::_ycSkillConnectArgs)"
                            t_name
                        )
                    )
                    ("attrs"
                        t_code = "ycSkillConnect:::_ycSkillConnectObj->?"
                    )
                    ("items"
                        t_code = "ycSkillConnect:::_ycSkillConnectObj->??"
                    )
                    ("preview"
                        g_value = _PreviewText(_ycSkillConnectObj)
                        unless(g_value
                            _SendErr(
                                t_request
                                "PREVIEW_FAILED"
                                "cannot render preview"
                                "error"
                            )
                            return(t)
                        )
                        b_done = t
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
                                "%s:::%s = nth(0 ycSkillConnect:::_ycSkillConnectArgs)"
                                t_namespace
                                t_name
                            )
                            lsprintf(
                                "%s = nth(0 ycSkillConnect:::_ycSkillConnectArgs)"
                                t_name
                            )
                        )
                    )
                    ("unset_var"
                        t_symbol = if(
                            t_namespace
                            findSymbol(t_name ?namespace t_namespace)
                            stringToSymbol(t_name)
                        )
                        unless(t_symbol && boundp(t_symbol)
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
                                t_code = "plist(ycSkillConnect:::_ycSkillConnectObj)"
                            else
                                t_code = "nil"
                            )
                        else
                            _ycSkillConnectObj = _ToSkill(_Field(g_req "value") t_session)
                            t_code = "plist(ycSkillConnect:::_ycSkillConnectObj)"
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
                        t_prop = _DplKey(nth(0 _ycSkillConnectArgs))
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
                        if(t_symbol
                        then
                            t_prop = _DplKey(nth(0 _ycSkillConnectArgs))
                            when(stringp(t_prop) t_prop = stringToSymbol(t_prop))
                            let((l_props b_found n_i)
                                l_props = plist(t_symbol)
                                when(l_props
                                    for(n_i 0 length(l_props) - 1
                                        when(
                                            remainder(n_i 2) == 0
                                            && nth(n_i l_props) == t_prop
                                            b_found = t
                                        )
                                    )
                                )
                                when(b_found remprop(t_symbol t_prop))
                                g_value = if(b_found t _ycSkillConnectFalse)
                            )
                        else
                            g_value = _ycSkillConnectFalse
                        )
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
                        t_prop = _DplKey(nth(0 _ycSkillConnectArgs))
                        let((b_found)
                            b_found = _DplHas(g_value t_prop)
                            g_value = _PairWire(
                                if(b_found t nil)
                                if(b_found get(g_value t_prop) nil)
                                t_session
                            )
                            b_wire = t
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
                            _DplKey(nth(0 _ycSkillConnectArgs))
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
                        t_prop = _DplKey(nth(0 _ycSkillConnectArgs))
                        let((b_found)
                            b_found = _DplHas(g_value t_prop)
                            when(b_found remprop(g_value t_prop))
                            g_value = if(b_found t _ycSkillConnectFalse)
                        )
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
                            _ycSkillConnectFalse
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
                        g_value = _PairWire(
                            if(
                                _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                                t
                                _ycSkillConnectFalse
                            )
                            _TableValue(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            t_session
                        )
                        b_wire = t
                        b_done = t
                    )
                    ("table_read"
                        g_value = _TableValue(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                        b_done = t
                    )
                    ("table_set"
                        _ycSkillConnectObj[nth(0 _ycSkillConnectArgs)] = nth(1 _ycSkillConnectArgs)
                        g_value = t
                        b_done = t
                    )
                    ("table_del"
                        let((b_found)
                            b_found = _TableHas(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                            )
                            when(b_found
                                remove(nth(0 _ycSkillConnectArgs) _ycSkillConnectObj)
                            )
                            g_value = if(b_found t _ycSkillConnectFalse)
                        )
                        b_done = t
                    )
                    ("table_has"
                        g_value = if(
                            _TableHas(_ycSkillConnectObj nth(0 _ycSkillConnectArgs))
                            t
                            _ycSkillConnectFalse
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
                    ("list_len"
                        g_value = length(_ycSkillConnectObj)
                        b_done = t
                    )
                    ("list_get"
                        g_value = car(
                            _ListCell(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                            )
                        )
                        b_done = t
                    )
                    ("list_set"
                        setcar(
                            _ListCell(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                            )
                            nth(1 _ycSkillConnectArgs)
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_del"
                        let((n_i n_pos l_new)
                            n_i = _ListIndex(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                            )
                            n_pos = 0
                            foreach(g_item _ycSkillConnectObj
                                unless(n_pos == n_i
                                    l_new = tconc(l_new g_item)
                                )
                                n_pos++
                            )
                            _ListCommit(
                                _ycSkillConnectObj
                                car(l_new)
                                t_loc
                                g_ref
                                t_session
                            )
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_remove"
                        let((n_pos n_found l_new g_target)
                            g_target = nth(0 _ycSkillConnectArgs)
                            n_pos = 0
                            n_found = -1
                            foreach(g_item _ycSkillConnectObj
                                if(n_found < 0 && equal(g_item g_target)
                                then
                                    n_found = n_pos
                                else
                                    l_new = tconc(l_new g_item)
                                )
                                n_pos++
                            )
                            unless(n_found < 0
                                _ListCommit(
                                    _ycSkillConnectObj
                                    car(l_new)
                                    t_loc
                                    g_ref
                                    t_session
                                )
                            )
                            g_value = n_found
                        )
                        b_done = t
                    )
                    ("list_slice"
                        g_value = _ListSlice(
                            _ycSkillConnectObj
                            nth(0 _ycSkillConnectArgs)
                            nth(1 _ycSkillConnectArgs)
                            nth(2 _ycSkillConnectArgs)
                        )
                        b_done = t
                    )
                    ("list_deep_copy"
                        g_value = _ycSkillConnectObj
                        b_done = t
                    )
                    ("list_delslice"
                        let((l_bounds n_start n_stop n_step n_pos n_abs l_new)
                            l_bounds = _SliceNormalize(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                                nth(1 _ycSkillConnectArgs)
                                nth(2 _ycSkillConnectArgs)
                            )
                            n_start = car(l_bounds)
                            n_stop = cadr(l_bounds)
                            n_step = caddr(l_bounds)
                            n_abs = abs(n_step)
                            n_pos = 0
                            foreach(g_item _ycSkillConnectObj
                                unless(
                                    if(n_step > 0
                                    then
                                        n_pos >= n_start
                                        && n_pos < n_stop
                                        && remainder(n_pos - n_start n_step) == 0
                                    else
                                        n_pos <= n_start
                                        && n_pos > n_stop
                                        && remainder(n_start - n_pos n_abs) == 0
                                    )
                                    l_new = tconc(l_new g_item)
                                )
                                n_pos++
                            )
                            _ListCommit(
                                _ycSkillConnectObj
                                car(l_new)
                                t_loc
                                g_ref
                                t_session
                            )
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_setslice"
                        let((l_bounds n_start n_stop n_step n_pos n_abs l_new l_src l_before l_after)
                            l_bounds = _SliceNormalize(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                                nth(1 _ycSkillConnectArgs)
                                nth(2 _ycSkillConnectArgs)
                            )
                            n_start = car(l_bounds)
                            n_stop = cadr(l_bounds)
                            n_step = caddr(l_bounds)
                            l_src = _ToSkill(nth(3 _ycSkillConnectArgs) t_session)
                            unless(listp(l_src)
                                error("ycSkillConnect::_Op: slice value is not a list")
                            )
                            ; Python 的 s[start:stop] 当 start > stop 时等价于在 start 处插入，
                            ; 不能把 start..stop 之间的元素同时算进 before 和 after。
                            when(n_step == 1 && n_start > n_stop n_stop = n_start)
                            if(n_step > 0 && n_step == 1
                            then
                                n_pos = 0
                                foreach(g_item _ycSkillConnectObj
                                    if(n_pos < n_start
                                    then
                                        l_before = tconc(l_before g_item)
                                    else
                                        when(n_pos >= n_stop l_after = tconc(l_after g_item))
                                    )
                                    n_pos++
                                )
                                l_new = l_before
                                foreach(g_item l_src l_new = tconc(l_new g_item))
                                foreach(g_item car(l_after) l_new = tconc(l_new g_item))
                            else
                                n_abs = abs(n_step)
                                unless(
                                    length(l_src) == if(
                                        n_step > 0
                                        max(0, fix((n_stop - n_start + n_step - 1) / n_step))
                                        max(0, fix((n_start - n_stop + n_abs - 1) / n_abs))
                                    )
                                    error("VALUE_ERROR: extended slice length mismatch")
                                )
                                ; 赋值顺序是 start、start+step…；负步长时低位对应
                                ; 源列表末尾，先反转源列表即可按正序位置消费。
                                when(n_step < 0 l_src = reverse(l_src))
                                n_pos = 0
                                foreach(g_item _ycSkillConnectObj
                                    when(
                                        if(n_step > 0
                                        then
                                            n_pos >= n_start
                                            && n_pos < n_stop
                                            && remainder(n_pos - n_start n_step) == 0
                                        else
                                            n_pos <= n_start
                                            && n_pos > n_stop
                                            && remainder(n_start - n_pos n_abs) == 0
                                        )
                                        g_item = car(l_src)
                                        l_src = cdr(l_src)
                                    )
                                    l_new = tconc(l_new g_item)
                                    n_pos++
                                )
                            )
                            _ListCommit(
                                _ycSkillConnectObj
                                car(l_new)
                                t_loc
                                g_ref
                                t_session
                            )
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_append"
                        _ListStore(
                            t_loc
                            g_ref
                            t_session
                            nconc(_ycSkillConnectObj list(nth(0 _ycSkillConnectArgs)))
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_extend"
                        let((g_source)
                            g_source = _ToSkill(nth(0 _ycSkillConnectArgs) t_session)
                            unless(listp(g_source)
                                error("ycSkillConnect::_Op: extend value is not a list")
                            )
                            _ListStore(
                                t_loc
                                g_ref
                                t_session
                                nconc(_ycSkillConnectObj copy(g_source))
                            )
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_insert"
                        let((n_i n_len n_pos l_new g_value2)
                            n_i = fix(nth(0 _ycSkillConnectArgs))
                            g_value2 = nth(1 _ycSkillConnectArgs)
                            n_len = length(_ycSkillConnectObj)
                            when(n_i < 0 n_i = n_len + n_i)
                            when(n_i < 0 n_i = 0)
                            when(n_i > n_len n_i = n_len)
                            n_pos = 0
                            foreach(g_item _ycSkillConnectObj
                                when(n_pos == n_i l_new = tconc(l_new g_value2))
                                l_new = tconc(l_new g_item)
                                n_pos++
                            )
                            when(n_i >= n_pos l_new = tconc(l_new g_value2))
                            _ListCommit(
                                _ycSkillConnectObj
                                car(l_new)
                                t_loc
                                g_ref
                                t_session
                            )
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_pop"
                        let((n_i n_pos g_item l_new)
                            n_i = _ListIndex(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                            )
                            n_pos = 0
                            foreach(g_item2 _ycSkillConnectObj
                                if(n_pos == n_i
                                then
                                    g_item = g_item2
                                else
                                    l_new = tconc(l_new g_item2)
                                )
                                n_pos++
                            )
                            _ListCommit(
                                _ycSkillConnectObj
                                car(l_new)
                                t_loc
                                g_ref
                                t_session
                            )
                            g_value = g_item
                        )
                        b_done = t
                    )
                    ("list_clear"
                        _ListCommit(
                            _ycSkillConnectObj
                            nil
                            t_loc
                            g_ref
                            t_session
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_reverse"
                        _ListCommit(
                            _ycSkillConnectObj
                            reverse(_ycSkillConnectObj)
                            t_loc
                            g_ref
                            t_session
                        )
                        g_value = t
                        b_done = t
                    )
                    ("list_contains"
                        g_value = if(
                            member(nth(0 _ycSkillConnectArgs) _ycSkillConnectObj)
                            t
                            _ycSkillConnectFalse
                        )
                        b_done = t
                    )
                    ("list_index"
                        let((l_bounds n_start n_stop n_pos n_found g_target g_rest)
                            l_bounds = _SliceRead(
                                _ycSkillConnectObj
                                nth(0 _ycSkillConnectArgs)
                                nth(1 _ycSkillConnectArgs)
                                1
                            )
                            n_start = car(l_bounds)
                            n_stop = cadr(l_bounds)
                            g_target = nth(2 _ycSkillConnectArgs)
                            g_rest = nthcdr(n_start _ycSkillConnectObj)
                            n_pos = n_start
                            while(
                                g_rest
                                && !numberp(n_found)
                                && (null(n_stop) || n_pos < n_stop)
                                when(equal(car(g_rest) g_target) n_found = n_pos)
                                g_rest = cdr(g_rest)
                                n_pos++
                            )
                            g_value = if(numberp(n_found) n_found -1)
                        )
                        b_done = t
                    )
                    ("list_iter_begin"
                        let((t_id)
                            t_id = _NextId("i")
                            _IterRefs[t_id] = list(
                                t_session
                                _ycSkillConnectObj
                                _Now()
                            )
                            g_value = t_id
                        )
                        b_done = t
                    )
                    ("list_iter_next"
                        unless(_IterRefs[t_ref]
                            _SendErr(
                                t_request
                                "REF_INVALID"
                                "reference is not a list iterator"
                                "error"
                            )
                            return(t)
                        )
                        let((n_limit l_taken)
                            n_limit = fix(nth(0 _ycSkillConnectArgs))
                            l_taken = _ListTake(_ycSkillConnectObj n_limit)
                            _IterRefs[t_ref] = list(
                                car(g_ref)
                                car(l_taken)
                                _Now()
                            )
                            g_value = list(
                                cadr(l_taken)
                                if(car(l_taken) 1 0)
                            )
                        )
                        b_done = t
                    )
                    ("list_iter_next_deep"
                        unless(_IterRefs[t_ref]
                            _SendErr(
                                t_request
                                "REF_INVALID"
                                "reference is not a list iterator"
                                "error"
                            )
                            return(t)
                        )
                        let((n_limit l_taken)
                            n_limit = fix(nth(0 _ycSkillConnectArgs))
                            l_taken = _ListTake(_ycSkillConnectObj n_limit)
                            _IterRefs[t_ref] = list(
                                car(g_ref)
                                car(l_taken)
                                _Now()
                            )
                            g_value = list(
                                cadr(l_taken)
                                if(car(l_taken) 1 0)
                            )
                        )
                        b_done = t
                    )
                    ("list_iter_next_page"
                        unless(_IterRefs[t_ref]
                            _SendErr(
                                t_request
                                "REF_INVALID"
                                "reference is not a list iterator"
                                "error"
                            )
                            return(t)
                        )
                        let((n_limit n_budget l_taken)
                            n_limit = fix(nth(0 _ycSkillConnectArgs))
                            n_budget = nth(1 _ycSkillConnectArgs)
                            if(numberp(n_budget)
                            then
                                n_budget = fix(n_budget)
                                when(n_budget <= 0 n_budget = _PageBudget(t_session))
                            else
                                n_budget = _PageBudget(t_session)
                            )
                            l_taken = _ListTakeBudget(
                                _ycSkillConnectObj
                                n_limit
                                n_budget
                                0
                            )
                            _IterRefs[t_ref] = list(
                                car(g_ref)
                                car(l_taken)
                                _Now()
                            )
                            g_value = list(cadr(l_taken) caddr(l_taken))
                        )
                        b_done = t
                    )
                    ("list_iter_next_page_deep"
                        unless(_IterRefs[t_ref]
                            _SendErr(
                                t_request
                                "REF_INVALID"
                                "reference is not a list iterator"
                                "error"
                            )
                            return(t)
                        )
                        let((n_limit n_budget l_taken)
                            n_limit = fix(nth(0 _ycSkillConnectArgs))
                            n_budget = nth(1 _ycSkillConnectArgs)
                            if(numberp(n_budget)
                            then
                                n_budget = fix(n_budget)
                                when(n_budget <= 0 n_budget = _PageBudget(t_session))
                            else
                                n_budget = _PageBudget(t_session)
                            )
                            l_taken = _ListTakeBudget(
                                _ycSkillConnectObj
                                n_limit
                                n_budget
                                _ycSkillConnectDeepInline
                            )
                            _IterRefs[t_ref] = list(
                                car(g_ref)
                                car(l_taken)
                                _Now()
                            )
                            g_value = list(cadr(l_taken) caddr(l_taken))
                        )
                        b_done = t
                    )
                    ("list_count"
                        let((n_count)
                            n_count = 0
                            foreach(g_item _ycSkillConnectObj
                                when(equal(g_item nth(0 _ycSkillConnectArgs)) n_count++)
                            )
                            g_value = n_count
                        )
                        b_done = t
                    )
                    ("namespace_get"
                        b_direct = t
                    )
                    ("official_functions"
                        g_value = _EnsureOfficialFunctionCache()
                        b_done = t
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
                ?except(g_exc)
                    g_error = g_exc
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
                unless(b_done || g_error
                    if(b_direct
                    then
                        ycTry(
                            g_value = case(t_op
                                ("call"
                                    apply(
                                        evalstring(
                                            lsprintf(
                                                "ycSkillConnect:::_ycSkillConnectObj->%s"
                                                t_name
                                            )
                                        )
                                        l_call
                                    )
                                )
                                ("funcall" _Apply(_ycSkillConnectObj l_call))
                                ("call_func" _Apply(t_symbol l_call))
                                ("get_var" symeval(t_symbol))
                                ("is_bound" if(t_symbol boundp(t_symbol) _ycSkillConnectFalse))
                                ("namespace_get" if(findNamespace(t_name) t _ycSkillConnectFalse))
                                (t nil)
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
                    let((t_message)
                        t_message = g_error->message()
                        ; ycTry 以 lambda 包裹本体：分支中 _SendErr 后的 return(t) 会以
                        ; 原生错误回到这里。只有本请求已发送过错误响应时才跳过补发，
                        ; 避免误吞用户代码抛出的同类错误。
                        unless(_ycSkillConnectErrRequest == t_request
                            cond(
                                (pcreExecute(#.pcreCompile("^INDEX_ERROR:") t_message)
                                    _SendErr(t_request "INDEX_ERROR" t_message "error")
                                )
                                (pcreExecute(#.pcreCompile("^VALUE_ERROR:") t_message)
                                    _SendErr(t_request "VALUE_ERROR" t_message "error")
                                )
                                (t
                                    _SendErr(t_request "SKILL_EVAL_ERROR" t_message "error")
                                )
                            )
                        )
                    )
                else
                    ; b_wire 表示 g_value 已是完整 JSON 文本（如 [found, value] 二元组），
                    ; 不能再交给 _Emit 二次编码。
                    if(b_wire
                    then
                        _SendData(t_request g_value)
                    else
                        _Emit(t_request t_session g_value b_force_value b_inline_depth)
                    )
                )
                _ArgCleanup()
                t
            )
        )
    )
)
    )
    unuseNamespace("ycSkillConnect")
)

; END
