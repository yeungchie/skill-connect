; SKILL-side acceptance: OP name validation and DPL string keys.
;
; Load skill-oo first, then load this file in the target CIW:
;   load(".../tests/skill/test_ops.il")
; Success output: OPS ACCEPTANCE PASS
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_ops: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)


_OpsLast = nil

procedure(_OpsHelpProbe(n_value "n")  ; -> int
    ; 用于确认 help 对用户 procedure 返回空文档。
    ;
    ; **参数**
    ;   n_value  (int) - 原样返回的整数
    ;
    ; **返回**
    ;   (int) - 与输入相同
    n_value
)

let((g_send g_target_ref)
    unwindProtect(
        progn(
    g_send = getd('ycSkillConnect::_SendLine)
    putd(
        'ycSkillConnect::_SendLine
        lambda((t_line "t")
            when(pcreMatchp("^(RES_|ERR )" t_line) _OpsLast = t_line)
            t
        )
    )

    let((g_ref) g_ref = ycSkillConnect::_JsonDecode(ycSkillConnect::_NewRef(list(1 2 3) "s_ops")) g_target_ref = ycSkillConnect::_Field(g_ref "$ref"))

    let((g_send_op g_reply_code g_reply_value)
        g_send_op = lambda((t_json)
            _OpsLast = nil
            ycSkillConnect::_Op("r_ops" "2147483647" t_json)
            ycSkillConnect::_JsonDecode(pcreReplace(#.pcreCompile("^(RES_[A-Z]+|ERR) \\S+ ") _OpsLast "" 0))
        )
        g_reply_code = lambda((g_response)
            let((g_error) g_error = ycSkillConnect::_Field(g_response "error") if(g_error ycSkillConnect::_Field(g_error "code") nil))
        )
        g_reply_value = lambda((g_response)
            if(ycSkillConnect::_Field(g_response "status") == "ok" ycSkillConnect::_Field(g_response "value") nil)
        )

        ; 合法属性名：? 与 ! 必须通过名称校验，后续执行失败不应变成 INVALID_NAME。
        let((g_response)
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"call\",\"name\":\"isFoo?\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_target_ref
                )
            )
            when(funcall(g_reply_code g_response) == "INVALID_NAME"
                error("ops: isFoo? must pass name validation")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"call\",\"name\":\"foo!\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_target_ref
                )
            )
            when(funcall(g_reply_code g_response) == "INVALID_NAME"
                error("ops: foo! must pass name validation")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"call\",\"name\":\"*global*\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_target_ref
                )
            )
            unless(funcall(g_reply_code g_response) == "INVALID_NAME"
                error("ops: *global* must fail as an attribute name")
            )
        )

        ; 变量名允许 *global*：名称校验通过后应进入变量查找。
        let((g_response)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"get_var\",\"name\":\"*global*\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response) == "INVALID_NAME"
                error("ops: *global* must be valid as a variable name")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"namespace_get\",\"name\":\"bad-name\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "INVALID_NAME"
                error("ops: bad-name must fail as a namespace name")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"get_var\",\"name\":\"x\",\"namespace\":\"bad-name\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "INVALID_NAMESPACE"
                error("ops: bad-name must fail as a namespace field")
            )
        )

        ; DPL 字符串 key：存在时应取到值，缺失时应返回 found=nil。
        _DplProbe = list(nil 'x 1)
        let((g_response g_pair)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"dpl_get\",\"name\":\"_DplProbe\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_pair = funcall(g_reply_value g_response)
            unless(ycSkillConnect::_Field(car(g_pair) "$t") == "t" && cadr(g_pair) == 1
                error("ops: dpl_get string key")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"dpl_get\",\"name\":\"_DplProbe\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_pair = funcall(g_reply_value g_response)
            when(ycSkillConnect::_Field(car(g_pair) "$t") == "t"
                error("ops: dpl_get missing key")
            )
        )

        ; 删除类 OP 返回是否实际删除，并保持真实 SKILL 语义。
        let((l_table g_table_ref g_response g_value)
            l_table = makeTable("ops-delete" "fallback")
            l_table["x"] = 7
            g_table_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_del\",\"ref\":\"%s\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "t"
                    && l_table["x"] == "fallback"
                error("ops: table_del existing key")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_del\",\"ref\":\"%s\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "false"
                error("ops: table_del missing key")
            )
        )

        let((g_response g_value)
            _DplDelProbe = list(nil 'x 1 'y 2)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"dpl_del\",\"name\":\"_DplDelProbe\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "t"
                    && equal(_DplDelProbe list(nil 'y 2))
                error("ops: dpl_del existing key")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"dpl_del\",\"name\":\"_DplDelProbe\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "false"
                error("ops: dpl_del missing key")
            )
        )

        let((g_response g_value)
            _PlistDelProbe = 0
            putprop('_PlistDelProbe 1 'x)
            putprop('_PlistDelProbe nil 'y)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"plist_del\",\"name\":\"_PlistDelProbe\",\"namespace\":\"IL\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "t"
                    && !member('x plist('_PlistDelProbe))
                error("ops: plist_del existing key")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"plist_del\",\"name\":\"_PlistDelProbe\",\"namespace\":\"IL\",\"args\":[\"y\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "t"
                    && null(plist('_PlistDelProbe))
                error("ops: plist_del nil value property")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"plist_del\",\"name\":\"_PlistDelProbe\",\"namespace\":\"IL\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "false"
                error("ops: plist_del missing key")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"plist_del\",\"name\":\"_PlistDelMissingProbe\",\"namespace\":\"IL\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "false"
                error("ops: plist_del missing symbol")
            )
        )

        let((g_response g_value)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"unset_var\",\"name\":\"_UnsetProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "UNBOUND_VARIABLE"
                error("ops: unset_var unbound variable")
            )
            _UnsetProbe = 5
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"unset_var\",\"name\":\"_UnsetProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                !funcall(g_reply_code g_response)
                    && ycSkillConnect::_Field(g_value "$t") == "t"
                    && !boundp('_UnsetProbe)
                error("ops: unset_var bound variable")
            )
        )

        ; 默认命名空间 IL 必须能直接用于变量读写。
        let((g_response)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"set_var\",\"name\":\"_IlNsProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":5}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: IL set_var failed")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"get_var\",\"name\":\"_IlNsProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_value g_response) == 5
                error("ops: IL get_var returned the wrong value")
            )
        )

        ; 属性读写与属性位置上的列表原地操作必须在全局上下文可用。
        let((g_obj g_obj_ref g_response l_obj_list)
            g_obj = ycGeom::Point(list(1 2))
            g_obj_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(g_obj "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"attr_set\",\"name\":\"_data\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":7}"
                    g_obj_ref
                )
            )
            when(funcall(g_reply_code g_response)
                error("ops: attr_set failed")
            )
            unless(g_obj->_data == 7
                error("ops: attr_set did not update the object")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"attr_get\",\"name\":\"_data\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_obj_ref
                )
            )
            unless(funcall(g_reply_value g_response) == 7
                error("ops: attr_get returned the wrong value")
            )

            g_obj->_data = list(1 2 3)
            l_obj_list = g_obj->_data
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"list_append\",\"loc\":{\"kind\":\"attr\",\"ref\":\"%s\",\"name\":\"_data\"},\"args\":[9],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_obj_ref
                )
            )
            when(funcall(g_reply_code g_response)
                error("ops: attr list_append failed")
            )
            unless(equal(g_obj->_data list(1 2 3 9))
                error("ops: attr list_append produced the wrong values")
            )
            unless(eq(g_obj->_data l_obj_list)
                error("ops: attr list_append broke the list identity")
            )
        )

        ; live table 读取：[] 直接返回 table 的默认值，不做存在性检查。
        let((l_table g_table_ref g_response)
            l_table = makeTable("ops" "fallback")
            l_table["x"] = 7
            g_table_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_read\",\"ref\":\"%s\",\"args\":[\"x\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            unless(funcall(g_reply_value g_response) == 7
                error("ops: table_read hit")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_read\",\"ref\":\"%s\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            unless(funcall(g_reply_value g_response) == "fallback"
                error("ops: table_read default")
            )
        )

        ; 无默认值的 table 缺键返回 unbound 符号，不能被折算成 nil。
        let((l_table g_table_ref g_response g_value)
            l_table = makeTable("ops-unbound")
            g_table_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_read\",\"ref\":\"%s\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                ycSkillConnect::_JsonMapP(g_value)
                    && ycSkillConnect::_Field(g_value "$t") == "unbound"
                error("ops: table_read without default must keep unbound")
            )
        )

        ; Python 侧 dict / SkillTable 字面量还原出来的 table 不设默认值。
        let((g_table)
            g_table = ycSkillConnect::_ToSkillTable(nil "s_ops")
            unless(
                ycSkillConnect::_TableValue(g_table "missing")
                    == ycSkillConnect::_ycSkillConnectUnbound
                error("ops: Python-created table must have no default")
            )
        )

        ; repr 预览：列表按 SKILL 字面量输出，超过上限用 ... 占位。
        let((l_list g_ref g_response g_value)
            l_list = list(1 2 list(3 4) list(5 6) 7 8)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_list "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "(1 2 (3 4) (5 6) 7 ...)"
                error("ops: preview must truncate long lists")
            )
        )

        ; repr 预览：table 需要遍历键值，不能只打印 table:name。
        let((l_table g_ref g_response g_value)
            l_table = makeTable("ops-preview" nil)
            l_table['a] = list(1 2)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "{a: (1 2)}"
                error("ops: preview must walk table entries")
            )
        )

        ; repr 预览：空 table 输出空映射，不落成 nil。
        let((l_table g_ref g_response g_value)
            l_table = makeTable("ops-preview-empty" nil)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "{}"
                error("ops: preview must render empty table as {}")
            )
        )

        ; repr 预览：嵌套空 table 同样按映射文本递归输出。
        let((l_table g_ref g_response g_value)
            l_table = makeTable("ops-preview-nested-empty" nil)
            l_table['a] = makeTable("ops-preview-inner" nil)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "{a: {}}"
                error("ops: preview must recursively render nested empty tables")
            )
        )

        ; repr 预览：超长字符串按码点截断，避免把整段数据传回客户端。
        let((l_list g_ref g_response g_value t_expect t_long)
            t_long = ""
            for(i 1 200 t_long = strcat(t_long "x"))
            l_list = list(t_long)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_list "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            t_expect = lsprintf("(\"%s...\")" substring(t_long 1 120))
            unless(g_value == t_expect
                error("ops: preview must truncate long strings")
            )
        )

        ; repr 预览：函数名开头的列表必须保持列表字面量，嵌套层也不能被 `%A` 美化成调用形式。
        let((l_list g_ref g_response g_value)
            l_list = list(list('getVersion) list('getVersion 'foo) list('plus 1 2))
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_list "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "((getVersion) (getVersion foo) (plus 1 2))"
                error("ops: preview must keep nested list literal")
            )
        )

        ; repr 预览：table 的符号键/值对按映射文本输出。
        let((l_table g_ref g_response g_value)
            l_table = makeTable("ops-preview-sym" nil)
            l_table['getVersion] = 1
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "{getVersion: 1}"
                error("ops: preview must render table as mapping text")
            )
        )

        ; repr 预览：字符串按码点判断长度，不超过上限的非 ASCII 字符串不应被误截断。
        let((l_list g_ref g_response g_value t_text t_expect)
            t_text = ""
            for(i 1 60 t_text = strcat(t_text "中"))
            l_list = list(t_text)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_list "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            t_expect = lsprintf("(\"%s\")" t_text)
            unless(g_value == t_expect
                error("ops: preview must truncate strings by code point")
            )
        )

        ; repr 预览：总文本长度以 2048 码点为上限。
        let((l_inner l_big g_ref g_response g_value t_text)
            t_text = ""
            for(i 1 120 t_text = strcat(t_text "a"))
            l_inner = list(t_text t_text t_text t_text t_text)
            l_big = list(l_inner l_inner l_inner l_inner l_inner)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_big "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                stringp(g_value)
                    && ycUtf8::CharCount(g_value) <= 2048
                    && index(g_value "...") != nil
                error("ops: preview must cap total length at 2048 code points")
            )
        )

        ; repr 预览：链表 cdr 成环时提前以占位符结束。
        let((l_list g_ref g_response g_value)
            l_list = list(1 2 3)
            rplacd(cdr(cdr(l_list)) l_list)
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewListRef(l_list "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "(1 2 3 ...)"
                error("ops: preview must stop on list spine cycle")
            )
        )

        ; repr 预览：table 自引用时提前以占位符结束。
        let((l_table g_ref g_response g_value)
            l_table = makeTable("ops-preview-cycle" nil)
            l_table['self] = l_table
            g_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"preview\",\"ref\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_ref
                )
            )
            g_value = funcall(g_reply_value g_response)
            unless(g_value == "{self: ...}"
                error("ops: preview must stop on table cycle")
            )
        )

        ; 缺失 key 按 table 默认值参与列表位置解析；默认 nil 即空列表，
        ; 读取长度应为 0，写入时应创建该 key。
        let((l_table g_table_ref g_missing g_response)
            l_table = makeTable("ops" nil)
            g_table_ref = ycSkillConnect::_Field(
                ycSkillConnect::_JsonDecode(
                    ycSkillConnect::_NewRef(l_table "s_ops")
                )
                "$ref"
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"table_read\",\"ref\":\"%s\",\"args\":[\"missing\"],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            g_missing = funcall(g_reply_value g_response)
            unless(
                ycSkillConnect::_JsonMapP(g_missing)
                    && ycSkillConnect::_Field(g_missing "$ref")
                error("ops: missing table value must be a list reference")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"list_len\",\"loc\":{\"kind\":\"table\",\"ref\":\"%s\",\"key\":\"missing\"},\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            unless(funcall(g_reply_value g_response) == 0
                error("ops: missing table value must resolve as an empty list")
            )
            g_response = funcall(
                g_send_op
                lsprintf(
                    "{\"session\":\"s_ops\",\"op\":\"list_append\",\"loc\":{\"kind\":\"table\",\"ref\":\"%s\",\"key\":\"missing\"},\"args\":[9],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_table_ref
                )
            )
            when(funcall(g_reply_code g_response)
                error("ops: missing table list_append failed")
            )
            unless(equal(l_table["missing"] list(9))
                error("ops: missing table list_append did not create the key")
            )
        )

        ; function_help：内置 API 返回文档；缺失、用户过程与 yc* 函数返回空串；
        ; 命名空间内缺失的函数不能回退到同名全局 API。
        let((g_response g_value)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"dbOpenCellViewByType\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help builtin failed")
            )
            g_value = funcall(g_reply_value g_response)
            unless(stringp(g_value) && length(g_value) > 0
                error("ops: function_help builtin must return docs")
            )
            when(
                pcreMatchp(
                    "Loading skillDev\\.cxt|Consulting cdsFinder database"
                    g_value
                )
                error("ops: function_help must not include the cdsFinder warmup banner")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"_OpsNoSuchHelpProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help missing failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_help missing must return empty text")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"_OpsHelpProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help user failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_help user procedure must return empty text")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"dbOpenCellViewByType\",\"namespace\":\"ycGeom\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help namespace failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_help must not fall back to global API")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"Point\",\"namespace\":\"ycGeom\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help ycGeom failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_help must ignore ycGeom functions")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"Start\",\"namespace\":\"ycSkillConnect\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_help ycSkillConnect failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_help must ignore ycSkillConnect functions")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_help\",\"name\":\"Point\",\"namespace\":\"ycNoSuchHelpNs\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "NAMESPACE_NOT_FOUND"
                error("ops: function_help missing namespace must report NAMESPACE_NOT_FOUND")
            )
        )

        ; function_describe：返回捕获的描述文本；首次调用不得混入 cdsFinder 提示；
        ; 缺失符号返回空串，命名空间内缺失不能回退到同名全局 API。
        let((g_response g_value)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"append\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_describe builtin failed")
            )
            g_value = funcall(g_reply_value g_response)
            unless(
                stringp(g_value)
                && pcreMatchp("Symbol append has a function definition\\." g_value)
                && pcreMatchp(
                    "Its argument list is \\(g_general g_general \"gg\"\\)"
                    g_value
                )
                error("ops: function_describe builtin must return captured description")
            )
            when(
                pcreMatchp("Loading skillDev\\.cxt" g_value)
                error("ops: function_describe must not include the cdsFinder warmup banner")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"_OpsHelpProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_describe user failed")
            )
            unless(
                pcreMatchp(
                    "Symbol _OpsHelpProbe has a function definition\\."
                    funcall(g_reply_value g_response)
                )
                error("ops: function_describe user must return captured description")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"_OpsNoSuchProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_describe missing failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_describe missing must return empty text")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"Start\",\"namespace\":\"ycSkillConnect\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_describe namespace failed")
            )
            unless(
                pcreMatchp(
                    "Symbol ycSkillConnect::Start has a function definition\\."
                    funcall(g_reply_value g_response)
                )
                error("ops: function_describe namespace function must be described")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"append\",\"namespace\":\"ycSkillConnect\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            when(funcall(g_reply_code g_response)
                error("ops: function_describe namespace missing failed")
            )
            unless(funcall(g_reply_value g_response) == ""
                error("ops: function_describe must not fall back to global API")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_describe\",\"name\":\"append\",\"namespace\":\"ycNoSuchMetaNs\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "NAMESPACE_NOT_FOUND"
                error(
                    "ops: function_describe missing namespace must report NAMESPACE_NOT_FOUND"
                )
            )
        )

        ; function_arglist：返回值列表走强制值传输；缺失函数报 FUNCTION_NOT_FOUND；
        ; 命名空间内缺失的符号不能回退到全局同名 API。
        let((g_orig g_response)
            g_orig = getd('ycSkillConnect::_SendLine)
            unwindProtect(
                progn(
                    putd(
                        'ycSkillConnect::_SendLine
                        lambda((t_line "t")
                            when(pcreMatchp("^XFER_BEGIN r_arg " t_line) _OpsLast = t_line)
                            t
                        )
                    )
                    _OpsLast = nil
                    ycSkillConnect::_Op(
                        "r_arg"
                        "2147483647"
                        "{\"session\":\"s_ops\",\"op\":\"function_arglist\",\"name\":\"rexMatchp\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    )
                    unless(
                        _OpsLast
                        && pcreMatchp("^XFER_BEGIN r_arg [^ ]+ list 3$" _OpsLast)
                        error(
                            "ops: function_arglist builtin must transfer a three-item value list"
                        )
                    )
                )
                putd('ycSkillConnect::_SendLine g_orig)
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_arglist\",\"name\":\"append\",\"namespace\":\"ycSkillConnect\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "FUNCTION_NOT_FOUND"
                error("ops: function_arglist must not fall back to global API")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_arglist\",\"name\":\"_OpsNoSuchArgProbe\",\"namespace\":\"IL\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "FUNCTION_NOT_FOUND"
                error("ops: function_arglist missing IL function must report FUNCTION_NOT_FOUND")
            )

            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"function_arglist\",\"name\":\"append\",\"namespace\":\"ycNoSuchMetaNs\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "NAMESPACE_NOT_FOUND"
                error(
                    "ops: function_arglist missing namespace must report NAMESPACE_NOT_FOUND"
                )
            )
        )

        ; call_form：通过 evalstring 执行宏/语法形式，保持结构化错误返回。
        let((g_response)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"length(foreach(mapcar x list(1 2 3) plus(x 1)))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 3
                error("ops: call_form must execute macro form")
            )
            _FormProbeList = list(1 2 3)
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"length(foreach(mapcar x IL:::_FormProbeList plus(x 1)))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 3
                error("ops: call_form must resolve live variable expressions")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((tbl) tbl = ycSkillConnect::FormTable(list(list('a 1) list('b 2))) tbl['a])\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: call_form must construct tables from form data")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((tbl) tbl = ycSkillConnect::FormTable(list()) if(tablep(tbl) 1 0))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: call_form must construct empty tables")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((tbl) tbl = ycSkillConnect::FormTable(list(list('a list(1 2)) list('b ycSkillConnect::FormTable(list(list('c 3)))))) if(listp(tbl['a]) && car(tbl['a]) == 1 && cadr(tbl['a]) == 2 && tablep(tbl['b]) && tbl['b]['c] == 3 1 0))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: call_form must construct nested tables and lists")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((tbl) tbl = ycSkillConnect::FormTable(list(list('a 1) list('b 2))) if(ycSkillConnect::FormGetAttr(tbl 'b) == 2 && ycSkillConnect::FormGetItem(tbl 'b) == 2 1 0))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormGetAttr/FormGetItem must read table members")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"if(ycSkillConnect::FormGetItem(list(10 20 30) 1) == 20 && ycSkillConnect::FormGetItem(list(10 20 30) -1) == 30 1 0)\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormGetItem must read list indexes")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((dpl) dpl = list(nil 'a 3) if(ycSkillConnect::FormGetAttr(dpl 'a) == 3 && ycSkillConnect::FormGetItem(dpl 'a) == 3 1 0))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormGetAttr/FormGetItem must read DPL members")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"let((sym) sym = 'probeFormGetSym putprop(sym 4 'a) if(ycSkillConnect::FormGetAttr(sym 'a) == 4 1 0))\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormGetAttr must read symbol plist members")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"if(ycSkillConnect::FormUnaryPlus(-5) == -5 && ycSkillConnect::FormModulo(-13 4) == 3 && ycSkillConnect::FormModulo(13 -4) == -3 && floatp(ycSkillConnect::FormModulo(-7.5 2)) && ycSkillConnect::FormModulo(-7.5 2) == 0.5 && ycSkillConnect::FormFloorDiv(-13 4) == -4 && ycSkillConnect::FormFloorDiv(13 -4) == -4 && ycSkillConnect::FormFloorDiv(-13 -4) == 3 && floatp(ycSkillConnect::FormFloorDiv(7.5 2)) && ycSkillConnect::FormFloorDiv(7.5 2) == 3.0 1 0)\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormUnaryPlus/FormModulo/FormFloorDiv must follow Python semantics")
            )
            _FormProbeList = list(0 1 2 3 4 5)
            _FormProbeString = "a b中"
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"if(equal(ycSkillConnect::FormGetSlice(IL:::_FormProbeList 1 4 nil) list(1 2 3)) && equal(ycSkillConnect::FormGetSlice(IL:::_FormProbeList nil nil -1) list(5 4 3 2 1 0)) && equal(ycSkillConnect::FormGetSlice(IL:::_FormProbeList 10 20 nil) nil) && ycSkillConnect::FormGetSlice(IL:::_FormProbeString 1 4 nil) == \\\" b中\\\" && ycSkillConnect::FormGetSlice(IL:::_FormProbeString nil nil -1) == \\\"中b a\\\" && ycSkillConnect::FormGetSlice(IL:::_FormProbeString 10 20 nil) == \\\"\\\" 1 0)\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(
                !funcall(g_reply_code g_response)
                    && funcall(g_reply_value g_response) == 1
                error("ops: FormGetSlice must slice lists and UTF-8 strings")
            )
            g_response = funcall(
                g_send_op
                "{\"session\":\"s_ops\",\"op\":\"call_form\",\"form\":\"\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
            )
            unless(funcall(g_reply_code g_response) == "INVALID_FORM"
                error("ops: call_form empty form must report INVALID_FORM")
            )
        )

        ; official_functions 不携带 ref，不得被引用校验拒绝。
        let((g_orig g_send)
            g_orig = getd('ycSkillConnect::_EnsureOfficialFunctionCache)
            g_send = getd('ycSkillConnect::_SendLine)
            unwindProtect(
                progn(
                    putd(
                        'ycSkillConnect::_EnsureOfficialFunctionCache
                        lambda(() list("dbCreateRect"))
                    )
                    putd(
                        'ycSkillConnect::_SendLine
                        lambda((t_line "t")
                            _OpsLast = t_line
                            t
                        )
                    )
                    ycSkillConnect::_Op(
                        "r_ops"
                        "2147483647"
                        "{\"session\":\"s_ops\",\"op\":\"official_functions\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    )
                    unless(_OpsLast && pcreMatchp("^XFER_BEGIN r_ops " _OpsLast)
                        error("ops: official_functions must not require a reference")
                    )
                )
                progn(
                    putd('ycSkillConnect::_EnsureOfficialFunctionCache g_orig)
                    putd('ycSkillConnect::_SendLine g_send)
                )
            )
        )
    )

    ycSkillConnect::_ReleaseSession("s_ops")
        )
        progn(
            putd('ycSkillConnect::_SendLine g_send)
            when(boundp('_DplProbe) eval(list('unbindVar '_DplProbe)))
            when(boundp('_DplDelProbe) eval(list('unbindVar '_DplDelProbe)))
            when(boundp('_PlistDelProbe) eval(list('unbindVar '_PlistDelProbe)))
            when(boundp('_UnsetProbe) eval(list('unbindVar '_UnsetProbe)))
            when(boundp('_IlNsProbe) eval(list('unbindVar '_IlNsProbe)))
            when(boundp('_FormProbeList) eval(list('unbindVar '_FormProbeList)))
            when(boundp('_FormProbeString) eval(list('unbindVar '_FormProbeString)))
            when(boundp('_OpsLast) eval(list('unbindVar '_OpsLast)))
        )
    )
)

printf("OPS ACCEPTANCE PASS\n")

; END
