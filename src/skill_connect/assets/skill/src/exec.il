useNamespace("ycSkillConnect")
unwindProtect(
    progn(


procedure(_SendData(t_request t_wire "tt")  ; -> t
    ; 回写内联成功结果。
    ;
    ; **参数**
    ;   t_request  (str) - 请求 ID
    ;   t_wire     (str) - 已编码的 JSON 值
    ;
    ; **返回**
    ;   (t) - 写入完成
    _SendLine(lsprintf("RES_DATA %s {\"status\":\"ok\",\"value\":%s}"
        t_request t_wire
    ))
)


procedure(_SendErr(t_request t_code t_message t_status "tttt")  ; -> t
    ; 回写错误结果。
    ;
    ; **参数**
    ;   t_request  (str) - 请求 ID
    ;   t_code     (str) - 稳定错误码
    ;   t_message  (str) - 可读消息
    ;   t_status   (str) - error / timeout / rejected
    ;
    ; **返回**
    ;   (t) - 写入完成
    _SendLine(lsprintf(
        "ERR %s {\"status\":%s,\"error\":{\"code\":%s,\"message\":%s,\"repr\":%s}}"
        t_request
        ycJson::Encode(t_status)
        ycJson::Encode(t_code)
        ycJson::Encode(t_message)
        ycJson::Encode(t_message)
    ))
    _ycSkillConnectErrRequest = t_request
)


procedure(_Emit(t_request t_session g_value \@optional g_force(nil) n_inline(0) "ttggx")  ; -> t
    ; 回写执行结果：小值内联，大值建立分块传输。
    ;
    ; **参数**
    ;   t_request  (str) - 请求 ID
    ;   t_session  (str) - 会话 ID
    ;   g_value    (any) - 执行结果
    ;   g_force    (any) - 非 nil 时列表强制走分块传输，不返回 `$ref`
    ;   n_inline   (int) - 分块时内联嵌套列表的层数
    ;
    ; **返回**
    ;   (t) - 回写完成
    let((t_wire t_kind t_id g_found)
        t_kind = _ValueKind(g_value)
        if(g_force && t_kind == "list"
        then
            t_id = _NewXfer("list" g_value t_session n_inline)
            g_found = _XferFind(t_id)
            _SendLine(lsprintf("XFER_BEGIN %s %s %s %d"
                t_request
                t_id
                t_kind
                cadr(g_found)["total"]
            ))
        else
            t_wire = _Wire(g_value t_session _InlineFor(t_session))
            if(t_wire
            then
                _SendData(t_request t_wire)
            else
                if(t_kind == "other"
                then
                    _SendData(t_request _NewRef(g_value t_session))
                else
                    t_id = _NewXfer(t_kind g_value t_session n_inline)
                    g_found = _XferFind(t_id)
                    _SendLine(lsprintf("XFER_BEGIN %s %s %s %d"
                        t_request
                        t_id
                        t_kind
                        cadr(g_found)["total"]
                    ))
                )
            )
        )
        t
    )
)
procedure(_Exec(t_request t_deadline t_json "ttt")  ; -> t
    ; 执行一条 EXEC 请求并回写结果。
    ;
    ; **参数**
    ;   t_request   (str) - 请求 ID
    ;   t_deadline  (str) - Unix 秒 deadline；0 表示不限时
    ;   t_json      (str) - EXEC JSON
    ;
    ; **返回**
    ;   (t) - 处理完成
    prog(nil
        return(
            let((g_req t_session t_code g_value g_error)
                g_req = errset(_JsonDecode(t_json) nil)
                unless(g_req && car(g_req) && _JsonMapP(car(g_req))
                    _SendErr(t_request "PROTOCOL_ERROR" "cannot decode EXEC payload" "rejected")
                    return(t)
                )
                g_req = car(g_req)
                t_session = _Field(g_req "session")
                t_code = _Field(g_req "code")
                when(_Field(g_req "wrap")
                    t_code = lsprintf("progn(\n%s\n)" t_code)
                )
                when(atoi(t_deadline) > 0 && ycDateTime::Current()->epoch() > atoi(t_deadline)
                    _SendErr(t_request "timeout" "deadline expired before execution" "timeout")
                    return(t)
                )
                ycTry(
                    g_value = evalstring(t_code)
                    ?except(g_exc)
                        g_error = g_exc
                )
                if(g_error
                then
                    _SendErr(
                        t_request
                        "SKILL_EVAL_ERROR"
                        g_error->message()
                        "error"
                    )
                else
                    _Emit(t_request t_session g_value)
                )
                t
            )
        )
    )
)
    )
    unuseNamespace("ycSkillConnect")
)

; END

