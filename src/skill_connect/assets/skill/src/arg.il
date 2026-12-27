useNamespace("ycSkillConnect")
unwindProtect(
    progn(


_ycSkillConnectUsedArgs = nil


procedure(_ToSkillList(g_values t_session "gt")  ; -> list
    ; 把线上参数列表转换为 SKILL 值列表。
    ;
    ; **参数**
    ;   g_values   (list|nil) - 线上值列表
    ;   t_session  (str)  - 会话 ID
    ;
    ; **返回**
    ;   (list) - SKILL 值列表
    mapcar(lambda((g_item) _ToSkill(g_item t_session)) g_values)
)


procedure(_ToSkillTable(g_pairs t_session "gt")  ; -> table
    ; 把线上键值对列表还原为 SKILL table。
    ;
    ; **参数**
    ;   g_pairs    (list) - `[[key, value], ...]`
    ;   t_session  (str)  - 会话 ID
    ;
    ; **返回**
    ;   (table) - 还原后的表
    let((g_table g_pair)
        ; 与 SKILL 的 makeTable(name) 一致：不设默认值，缺键返回 unbound，
        ; 由 _TableValue 映射为专用哨兵，客户端得到 Symbol("unbound")。
        g_table = makeTable("ycSkillConnectArgTable")
        foreach(g_pair g_pairs
            when(listp(g_pair) && length(g_pair) == 2
                g_table[_ToSkill(car(g_pair) t_session)] = _ToSkill(
                    cadr(g_pair)
                    t_session
                )
            )
        )
        g_table
    )
)


procedure(_FormTable(l_entries "l")  ; -> table
    ; 按 `(key value)` 对列表构造 table，供形式调用注入 Python dict / 本地 SkillTable。
    ;
    ; **参数**
    ;   l_entries  (list) - 每项为 `(key value)` 对的列表
    ;
    ; **返回**
    ;   (table) - 新建 table
    let((g_table)
        g_table = makeTable("ycSkillConnectFormTable")
        foreach(g_pair l_entries
            when(listp(g_pair) && length(g_pair) == 2
                g_table[car(g_pair)] = cadr(g_pair)
            )
        )
        g_table
    )
)
procedure(_ArgGet(t_id t_session "tt")  ; -> any
    ; 取一个已完成上传的大参数。
    ;
    ; **参数**
    ;   t_id       (str) - 参数 ID
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (any) - 还原后的 SKILL 值
    let((g_entry)
        g_entry = _ArgTemps[t_id]
        unless(g_entry
            error("ycSkillConnect::_ArgGet: unknown argument %s" t_id)
        )
        unless(g_entry["session"] == t_session
            error("ycSkillConnect::_ArgGet: argument belongs to another session")
        )
        unless(g_entry["done"]
            error("ycSkillConnect::_ArgGet: argument upload is not finished")
        )
        _ycSkillConnectUsedArgs = tconc(_ycSkillConnectUsedArgs t_id)
        case(g_entry["kind"]
            ("list" car(g_entry["items"]))
            ("string" g_entry["text"])
            (t g_entry["table"])
        )
    )
)


procedure(_ArgCleanup()  ; -> t
    ; 释放本次操作引用过的大参数。
    ;
    ; **返回**
    ;   (t) - 清理完成
    foreach(t_id car(_ycSkillConnectUsedArgs)
        remove(t_id _ArgTemps)
    )
    _ycSkillConnectUsedArgs = nil
    t
)


procedure(_ToSkill(g_value t_session "gt")  ; -> any
    ; 把线上 JSON 值还原为 SKILL 值。
    ;
    ; 解码表的缺键是 ycCodec::Missing（真值），所有可选字段都必须先与它比较；
    ; 否则会把普通的 `$arg` 占位符误判成 `$ref`。
    ;
    ; **参数**
    ;   g_value    (any) - 线上值
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (any) - SKILL 值
    let((t_tag t_ref t_loc t_arg g_ref)
        cond(
            (g_value == ycCodec:::Missing nil)
            (g_value == ycCodec:::Null nil)
            (g_value == ycCodec:::True t)
            (g_value == ycCodec:::False nil)
            (null(g_value) nil)
            (numberp(g_value) g_value)
            (stringp(g_value) g_value)
            ((g_value == t) t)
            (listp(g_value) _ToSkillList(g_value t_session))
            (_JsonMapP(g_value)
                t_tag = _Field(g_value "$t")
                case(t_tag
                    ("t" t)
                    ("false" nil)
                    ("sym" stringToSymbol(_Field(g_value "v")))
                    ("list" _ToSkillList(_Field(g_value "v") t_session))
                    ("table" _ToSkillTable(_Field(g_value "v") t_session))
                    ("b64"
                        error("ycSkillConnect::_ToSkill: base64 values are not supported yet")
                    )
                    (t
                        t_ref = _Field(g_value "$ref")
                        t_loc = _Field(g_value "$loc")
                        t_arg = _Field(g_value "$arg")
                        cond(
                            (t_ref
                                g_ref = _RefGet(t_ref t_session t)
                                unless(g_ref
                                    error("ycSkillConnect::_ToSkill: invalid or expired reference")
                                )
                                _RefValue(t_ref g_ref)
                            )
                            (t_loc
                                _ListLocationValue(t_loc t_session)
                            )
                            (t_arg
                                _ArgGet(t_arg t_session)
                            )
                            (t
                                let((g_table)
                                    g_table = makeTable("ycSkillConnectArgTable")
                                    foreach(g_key _JsonMapKeys(g_value)
                                        g_table[g_key] = _ToSkill(
                                            _JsonMapGet(g_value g_key)
                                            t_session
                                        )
                                    )
                                    g_table
                                )
                            )
                        )
                    )
                )
            )
            (t
                error("ycSkillConnect::_ToSkill: cannot convert %s" symbolToString(type(g_value)))
            )
        )
    )
)


procedure(_ArgBegin(t_id t_kind t_total t_session "tttt")  ; -> t
    ; 开始接收一个大参数。
    ;
    ; **参数**
    ;   t_id       (str) - 参数 ID
    ;   t_kind     (str) - list / string / table
    ;   t_total    (str) - 预计元素数；未知为 `-`
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 建立完成
    let((g_entry)
        _CleanArgs()
        when(_ArgCount(t_session) >= _ycSkillConnectArgLimit
            _ArgDropOldest(t_session)
        )
        g_entry = makeTable("ycSkillConnectArg" nil)
        g_entry["kind"] = t_kind
        g_entry["session"] = t_session
        g_entry["total"] = t_total
        g_entry["next"] = 0
        g_entry["done"] = nil
        g_entry["created"] = _Now()
        case(t_kind
            ("list"
                g_entry["items"] = nil
            )
            ("string"
                g_entry["text"] = ""
            )
            (t
                g_entry["table"] = makeTable("ycSkillConnectArgValue")
            )
        )
        _ArgTemps[t_id] = g_entry
        t
    )
)


procedure(_ArgChunk(t_id t_seq t_json \@optional t_session(nil) "tttt")  ; -> t
    ; 追加一块大参数数据。
    ;
    ; **参数**
    ;   t_id    (str) - 参数 ID
    ;   t_seq   (str) - 块序号
    ;   t_json     (str) - 数据 JSON
    ;   t_session  (str|nil) - 会话 ID；给出时校验归属
    ;
    ; **返回**
    ;   (t) - 追加完成
    prog(nil
        return(
            let((g_entry g_payload n_seq g_pair)
                g_entry = _ArgTemps[t_id]
                unless(g_entry
                    _SendLine(lsprintf(
                        "ARG_ERR %s {\"code\":\"ARG_NOT_FOUND\",\"message\":\"unknown argument\"}"
                        t_id
                    ))
                    return(t)
                )
                when(t_session && g_entry["session"] != t_session
                    _SendLine(lsprintf(
                        "ARG_ERR %s {\"code\":\"ARG_DENIED\",\"message\":\"argument belongs to another session\"}"
                        t_id
                    ))
                    return(t)
                )
                n_seq = atoi(t_seq)
                unless(n_seq == g_entry["next"]
                    _SendLine(lsprintf(
                        "ARG_ERR %s {\"code\":\"ARG_SEQUENCE\",\"message\":\"expected %d\"}"
                        t_id g_entry["next"]
                    ))
                    return(t)
                )
                g_payload = _JsonDecode(t_json)
                case(g_entry["kind"]
                    ("list"
                        foreach(g_item _Field(g_payload "items")
                            g_entry["items"] = tconc(
                                g_entry["items"]
                                _ToSkill(g_item g_entry["session"])
                            )
                        )
                    )
                    ("string"
                        g_entry["text"] = strcat(
                            g_entry["text"]
                            _Field(g_payload "text")
                        )
                    )
                    (t
                        foreach(g_pair _Field(g_payload "entries")
                            when(listp(g_pair) && length(g_pair) == 2
                                g_entry["table"][
                                    _ToSkill(car(g_pair) g_entry["session"])
                                ] = _ToSkill(
                                    cadr(g_pair)
                                    g_entry["session"]
                                )
                            )
                        )
                    )
                )
                g_entry["next"] = g_entry["next"] + 1
                _SendLine(lsprintf("ARG_ACK %s %s" t_id t_seq))
                t
            )
        )
    )
)


procedure(_ArgEnd(t_id \@optional t_session(nil) "tt")  ; -> t
    ; 标记大参数上传完成。
    ;
    ; **参数**
    ;   t_id       (str) - 参数 ID
    ;   t_session  (str|nil) - 会话 ID；给出时校验归属
    ;
    ; **返回**
    ;   (t) - 标记完成
    prog(nil
        return(
            let((g_entry)
                g_entry = _ArgTemps[t_id]
                unless(g_entry
                    _SendLine(lsprintf(
                        "ARG_ERR %s {\"code\":\"ARG_NOT_FOUND\",\"message\":\"unknown argument\"}"
                        t_id
                    ))
                    return(t)
                )
                when(t_session && g_entry["session"] != t_session
                    _SendLine(lsprintf(
                        "ARG_ERR %s {\"code\":\"ARG_DENIED\",\"message\":\"argument belongs to another session\"}"
                        t_id
                    ))
                    return(t)
                )
                g_entry["done"] = t
                _SendLine(lsprintf("ARG_ACK %s -1" t_id))
                t
            )
        )
    )
)
    )
    unuseNamespace("ycSkillConnect")
)

; END
