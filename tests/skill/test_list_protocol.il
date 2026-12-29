; SKILL-side acceptance: deep copy and budget-paged cursor protocol ops.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_list_protocol: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

_ListProtoLast = nil

let((g_send g_session)
    unwindProtect(
        progn(
    g_send = getd('ycSkillConnect::_SendLine)
    putd(
        'ycSkillConnect::_SendLine
        lambda((t_line "t")
            _ListProtoLast = t_line
            t
        )
    )
    g_session = "s_list_proto"

    let((g_set_var g_xfer_id g_xfer_bytes g_begin g_page)
        g_set_var = lambda((t_name t_json "tt")
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                lsprintf("r_set_%s" t_name)
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"set_var\",\"name\":\"%s\",\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]},\"value\":%s}"
                    g_session
                    t_name
                    t_json
                )
            )
            unless(pcreMatchp("^RES_DATA " _ListProtoLast)
                error("test_list_protocol: set_var failed")
            )
        )
        g_xfer_id = lambda((g_dummy "g")
            pcreReplace(
                pcreCompile(" .*$")
                pcreReplace(
                    pcreCompile("^XFER_BEGIN [^ ]+ ")
                    _ListProtoLast
                    ""
                    0
                )
                ""
                0
            )
        )
        g_xfer_bytes = lambda((g_dummy "g")
            unless(pcreMatchp("^XFER_DATA " _ListProtoLast)
                error("test_list_protocol: expected XFER_DATA, got %s" _ListProtoLast)
            )
            ycJson::Decode(
                pcreReplace(
                    pcreCompile("^XFER_DATA [^ ]+ [0-9]+ ")
                    _ListProtoLast
                    ""
                    0
                )
            )
        )
        g_begin = lambda((t_name "t")
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_begin_probe"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_begin\",\"loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"%s\"},\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_name
                )
            )
            ycSkillConnect::_Field(
                ycJson::Decode(
                    pcreReplace(pcreCompile("^RES_DATA [^ ]+ ") _ListProtoLast "" 0)
                )
                "value"
            )
        )
        g_page = lambda((t_iter t_op "tt")
            let((t_xfer)
                _ListProtoLast = nil
                ycSkillConnect::_Op(
                    "r_page_probe"
                    "2147483647"
                    lsprintf(
                        "{\"session\":\"%s\",\"op\":\"%s\",\"ref\":\"%s\",\"args\":[64,8192],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                        g_session
                        t_op
                        t_iter
                    )
                )
                unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                    error("test_list_protocol: page probe did not start a transfer")
                )
                t_xfer = funcall(g_xfer_id nil)
                ycSkillConnect::_XferNext(t_xfer g_session)
                ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
            )
        )

        ; list_deep_copy: nested list elements arrive inline as arrays.
        funcall(g_set_var "_ListProtoNested" "[1,[2,3]]")
        _ListProtoLast = nil
        ycSkillConnect::_Op(
            "r_list_deep_copy"
            "2147483647"
            lsprintf(
                "{\"session\":\"%s\",\"op\":\"list_deep_copy\",\"loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_ListProtoNested\"},\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                g_session
            )
        )
        unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
            error("test_list_protocol: list_deep_copy did not start a transfer")
        )
        let((t_xfer t_items)
            t_xfer = funcall(g_xfer_id nil)
            ycSkillConnect::_XferNext(t_xfer g_session)
            unless(pcreMatchp("^XFER_DATA " _ListProtoLast)
                error("test_list_protocol: list_deep_copy did not produce data")
            )
            t_items = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
            unless(equal(t_items list(1 list(2 3)))
                error("test_list_protocol: list_deep_copy nested page mismatch")
            )
            ycSkillConnect::_XferNext(t_xfer g_session)
            unless(pcreMatchp("^XFER_END " _ListProtoLast)
                error("test_list_protocol: list_deep_copy transfer did not end")
            )
        )

        ; Public expression helpers resolve current references and locations.
        let((t_ref_json t_ref t_loc)
            t_ref_json = ycSkillConnect::_NewListRef(_ListProtoNested g_session)
            t_ref = ycSkillConnect::_Field(ycJson::Decode(t_ref_json) "$ref")
            unless(equal(
                ycSkillConnect::RefValue(t_ref)
                list(1 list(2 3))
            )
                error("test_list_protocol: RefValue returned wrong value")
            )
            t_loc = "{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_ListProtoNested\"}"
            unless(equal(
                ycSkillConnect::LocValue(t_loc)
                list(1 list(2 3))
            )
                error("test_list_protocol: LocValue returned wrong value")
            )
            funcall(g_set_var "_ListProtoNested" "[4,5]")
            unless(equal(
                ycSkillConnect::LocValue(t_loc)
                list(4 5)
            )
                error("test_list_protocol: LocValue must resolve current slot")
            )
            let((t_table t_table_ref t_table_loc t_expected)
                t_expected = list(7 list(8 9))
                t_table = makeTable("ListProtoLocTable" nil)
                t_table["nested"] = t_expected
                t_table_ref = ycSkillConnect::_Field(
                    ycJson::Decode(
                        ycSkillConnect::_NewRef(t_table g_session)
                    )
                    "$ref"
                )
                t_table_loc = lsprintf(
                    "{\"kind\":\"table\",\"ref\":\"%s\",\"key\":\"nested\"}"
                    t_table_ref
                )
                unless(equal(
                    ycSkillConnect::LocValue(t_table_loc)
                    t_expected
                )
                    error("test_list_protocol: LocValue table location mismatch")
                )
            )
        )

        ; Nested transfers must not evict a still-active parent cursor.
        let((l_ids)
            l_ids = tconc(l_ids ycSkillConnect::_NewXfer("list" list(1 2) g_session))
            for(n_i 0 8
                l_ids = tconc(l_ids ycSkillConnect::_NewXfer("list" list(1 2) g_session))
            )
            foreach(t_id car(l_ids)
                unless(ycSkillConnect::_XferFind(t_id)
                    error("test_list_protocol: active transfer was evicted: %s" t_id)
                )
            )
            foreach(t_id car(l_ids)
                ycSkillConnect::_DropXfer(t_id)
            )
        )

        ; A wide shallow page must stay a transferred list, not degrade to a live ref.
        let((t_item l_wide)
            t_item = ""
            for(n_i 0 99 t_item = strcat(t_item "x"))
            for(n_i 0 63 l_wide = tconc(l_wide t_item))
            funcall(g_set_var "_ListProtoWide" ycJson::Encode(car(l_wide)))
        )
        ycSkillConnect::_SetChunk(g_session "4096")
        _ListProtoLast = nil
        ycSkillConnect::_Op(
            "r_wide_begin"
            "2147483647"
            lsprintf(
                "{\"session\":\"%s\",\"op\":\"list_iter_begin\",\"loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_ListProtoWide\"},\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                g_session
            )
        )
        let((t_iter)
            t_iter = ycSkillConnect::_Field(
                ycJson::Decode(
                    pcreReplace(pcreCompile("^RES_DATA [^ ]+ ") _ListProtoLast "" 0)
                )
                "value"
            )
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_wide_page"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_next_page\",\"ref\":\"%s\",\"args\":[64,8192],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_iter
                )
            )
            unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                error("test_list_protocol: wide page did not start a transfer")
            )
            let((t_xfer t_page t_child n_seen b_done)
                t_xfer = funcall(g_xfer_id nil)
                ycSkillConnect::_XferNext(t_xfer g_session)
                t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
                when(listp(car(t_page))
                    error("test_list_protocol: wide page stayed inline (%d items)" length(car(t_page)))
                )
                unless(ycSkillConnect::_Field(car(t_page) "$xfer")
                    error("test_list_protocol: wide page degraded to a ref")
                )
                t_child = ycSkillConnect::_Field(car(t_page) "$xfer")
                _ListProtoLast = nil
                ycSkillConnect::_XferNext(t_xfer g_session)
                unless(pcreMatchp("^XFER_END " _ListProtoLast)
                    error("test_list_protocol: wide page parent did not end")
                )
                n_seen = 0
                while(!b_done
                    _ListProtoLast = nil
                    ycSkillConnect::_XferNext(t_child g_session)
                    cond(
                        (pcreMatchp("^XFER_DATA " _ListProtoLast)
                            n_seen = n_seen + length(
                                ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
                            )
                        )
                        (pcreMatchp("^XFER_END " _ListProtoLast)
                            b_done = t
                        )
                        (t
                            error("test_list_protocol: wide page child failed: %s" _ListProtoLast)
                        )
                    )
                )
                unless(n_seen == 64
                    error("test_list_protocol: wide page child item count %d" n_seen)
                )
            )
        )
        ycSkillConnect::_SetChunk(g_session "65536")

        ; Auto-page depth: shallow keeps nested lists as refs, deep inlines them.
        funcall(g_set_var "_ListProtoNested" "[1,[2,3]]")
        let((t_iter t_items g_nested)
            t_iter = funcall(g_begin "_ListProtoNested")
            t_items = funcall(g_page t_iter "list_iter_next_page")
            unless(cadr(t_items) == 0 && length(car(t_items)) == 2
                error("test_list_protocol: shallow page wrapper mismatch")
            )
            g_nested = cadr(car(t_items))
            unless(ycSkillConnect::_Field(g_nested "$ref")
                error("test_list_protocol: shallow page must keep nested list refs")
            )
            t_iter = funcall(g_begin "_ListProtoNested")
            t_items = funcall(g_page t_iter "list_iter_next_page_deep")
            unless(equal(t_items list(list(1 list(2 3)) 0))
                error("test_list_protocol: deep page must inline nested lists")
            )
        )

        ; Fixed-page cursor returns [page, more] and inlines nested lists only in deep mode.
        funcall(g_set_var "_ListProtoFixed" "[1,2,3]")
        let((t_iter t_xfer t_page g_nested)
            t_iter = funcall(g_begin "_ListProtoFixed")
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_fixed_1"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_next\",\"ref\":\"%s\",\"args\":[2],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_iter
                )
            )
            unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                error("test_list_protocol: fixed list_iter_next did not start a transfer")
            )
            t_xfer = funcall(g_xfer_id nil)
            ycSkillConnect::_XferNext(t_xfer g_session)
            t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
            unless(equal(t_page list(list(1 2) 1))
                error("test_list_protocol: fixed first page must be [[1,2],1]")
            )
            ycSkillConnect::_XferNext(t_xfer g_session)
            unless(pcreMatchp("^XFER_END " _ListProtoLast)
                error("test_list_protocol: fixed first transfer did not end")
            )
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_fixed_2"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_next\",\"ref\":\"%s\",\"args\":[2],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_iter
                )
            )
            unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                error("test_list_protocol: fixed list_iter_next second page failed")
            )
            t_xfer = funcall(g_xfer_id nil)
            ycSkillConnect::_XferNext(t_xfer g_session)
            t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
            unless(equal(t_page list(list(3) 0))
                error("test_list_protocol: fixed last page must be [[3],0]")
            )
            ycSkillConnect::_XferNext(t_xfer g_session)
            unless(pcreMatchp("^XFER_END " _ListProtoLast)
                error("test_list_protocol: fixed last transfer did not end")
            )

            t_iter = funcall(g_begin "_ListProtoNested")
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_fixed_deep"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_next_deep\",\"ref\":\"%s\",\"args\":[2],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_iter
                )
            )
            unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                error("test_list_protocol: fixed list_iter_next_deep did not start a transfer")
            )
            t_xfer = funcall(g_xfer_id nil)
            ycSkillConnect::_XferNext(t_xfer g_session)
            t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
            unless(equal(t_page list(list(1 list(2 3)) 0))
                error("test_list_protocol: fixed deep page must inline nested lists")
            )
            ycSkillConnect::_XferNext(t_xfer g_session)
            unless(pcreMatchp("^XFER_END " _ListProtoLast)
                error("test_list_protocol: fixed deep transfer did not end")
            )
        )

        ; list_iter_next_page: budget stops before the next item without consuming it.
        funcall(g_set_var "_ListProtoPage" "[0,1,2,3,4]")
        _ListProtoLast = nil
        ycSkillConnect::_Op(
            "r_page_begin"
            "2147483647"
            lsprintf(
                "{\"session\":\"%s\",\"op\":\"list_iter_begin\",\"loc\":{\"kind\":\"variable\",\"namespace\":\"\",\"name\":\"_ListProtoPage\"},\"args\":[],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                g_session
            )
        )
        unless(pcreMatchp("^RES_DATA " _ListProtoLast)
            error("test_list_protocol: list_iter_begin failed")
        )
        let((t_iter)
            t_iter = ycSkillConnect::_Field(
                ycJson::Decode(
                    pcreReplace(pcreCompile("^RES_DATA [^ ]+ ") _ListProtoLast "" 0)
                )
                "value"
            )
            _ListProtoLast = nil
            ycSkillConnect::_Op(
                "r_page_1"
                "2147483647"
                lsprintf(
                    "{\"session\":\"%s\",\"op\":\"list_iter_next_page\",\"ref\":\"%s\",\"args\":[10,40],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                    g_session
                    t_iter
                )
            )
            unless(pcreMatchp("^XFER_BEGIN " _ListProtoLast)
                error("test_list_protocol: list_iter_next_page did not start a transfer")
            )
            let((t_xfer t_page)
                t_xfer = funcall(g_xfer_id nil)
                ycSkillConnect::_XferNext(t_xfer g_session)
                unless(pcreMatchp("^XFER_DATA " _ListProtoLast)
                    error("test_list_protocol: page transfer has no data")
                )
                t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
                unless(equal(t_page list(list(0) 1))
                    error("test_list_protocol: budget page must be [0] and more=1")
                )
                ycSkillConnect::_XferNext(t_xfer g_session)
                unless(pcreMatchp("^XFER_END " _ListProtoLast)
                    error("test_list_protocol: page transfer did not end")
                )
                _ListProtoLast = nil
                ycSkillConnect::_Op(
                    "r_page_2"
                    "2147483647"
                    lsprintf(
                        "{\"session\":\"%s\",\"op\":\"list_iter_next_page\",\"ref\":\"%s\",\"args\":[10,0],\"kwargs\":{\"$t\":\"table\",\"v\":[]}}"
                        g_session
                        t_iter
                    )
                )
                t_xfer = funcall(g_xfer_id nil)
                ycSkillConnect::_XferNext(t_xfer g_session)
                t_page = ycSkillConnect::_Field(funcall(g_xfer_bytes nil) "items")
                unless(equal(t_page list(list(1 2 3 4) 0))
                    error("test_list_protocol: second page mismatch")
                )
                ycSkillConnect::_XferNext(t_xfer g_session)
            )
        )
    )
    ycSkillConnect::_ReleaseSession(g_session)
        )
        putd('ycSkillConnect::_SendLine g_send)
    )
)

printf("LIST PROTOCOL ACCEPTANCE PASS\n")

; END
