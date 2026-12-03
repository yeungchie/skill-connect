useNamespace("ycSkillConnect")


_ycSkillConnectSeq = 0
_ycSkillConnectInline = 262144
_ycSkillConnectChunk = 65536
_ycSkillConnectRefTTL = 1800
_ycSkillConnectXferTTL = 300
_ycSkillConnectArgTTL = 300
_ycSkillConnectRefLimit = 1024
_ycSkillConnectXferLimit = 8
_ycSkillConnectArgLimit = 8
_ycSkillConnectXfers = 0

_DbRefs = makeTable("ycSkillConnectDbRefs" nil)
_PortRefs = makeTable("ycSkillConnectPortRefs" nil)
_WinRefs = makeTable("ycSkillConnectWinRefs" nil)
_TableRefs = makeTable("ycSkillConnectTableRefs" nil)
_OtherRefs = makeTable("ycSkillConnectOtherRefs" nil)
_ListXfers = makeTable("ycSkillConnectListXfers" nil)
_StringXfers = makeTable("ycSkillConnectStringXfers" nil)
_TableXfers = makeTable("ycSkillConnectTableXfers" nil)
_ArgTemps = makeTable("ycSkillConnectArgTemps" nil)
_ycSkillConnectInlineBySession = makeTable("ycSkillConnectInlineBySession" nil)
_RefTableList = list(_DbRefs _PortRefs _WinRefs _TableRefs _OtherRefs)


procedure(_Now()  ; -> int
    ; 取当前 Unix 秒。
    ;
    ; **返回**
    ;   (int) - Unix 秒
    ycDateTime::Current()->epoch()
)


procedure(_InlineFor(t_session "t")  ; -> int
    ; 取一个会话的内联预算；未配置时用默认值。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 内联预算（字节）
    let((n_value)
        n_value = _ycSkillConnectInlineBySession[t_session]
        if(numberp(n_value) n_value _ycSkillConnectInline)
    )
)


procedure(_SetInline(t_session t_value "tt")  ; -> t
    ; 设置一个会话的内联预算。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;   t_value    (str) - 预算字节数；越界时收敛到 4 KiB..4 MiB
    ;
    ; **返回**
    ;   (t) - 设置完成
    let((n_value)
        n_value = atoi(t_value)
        when(n_value < 4096 n_value = 4096)
        when(n_value > 4194304 n_value = 4194304)
        _ycSkillConnectInlineBySession[t_session] = n_value
        t
    )
)


procedure(_NextId(t_prefix "t")  ; -> str
    ; 生成带时间戳的递增 ID。
    ;
    ; **参数**
    ;   t_prefix  (str) - ID 前缀（`r` / `t` / `a`）
    ;
    ; **返回**
    ;   (str) - 形如 `r_1700000000_12`
    _ycSkillConnectSeq++
    lsprintf("%s_%d_%d" t_prefix _Now() _ycSkillConnectSeq)
)


procedure(_RefKind(g_value "g")  ; -> str
    ; 按对象类型选择引用表。
    ;
    ; **参数**
    ;   g_value  (any) - 不可序列化对象
    ;
    ; **返回**
    ;   (str) - db / port / window / other
    let((t_type)
        t_type = symbolToString(type(g_value))
        cond(
            (pcreExecute(#.pcreCompile("^db") t_type) "db")
            (pcreExecute(#.pcreCompile("Port$") t_type) "port")
            (pcreExecute(#.pcreCompile("Window$") t_type) "window")
            (tablep(g_value) "table")
            (t "other")
        )
    )
)


procedure(_RefFind(t_id "t")  ; -> list | nil
    ; 在分类引用表里查找条目；不做 TTL 与会话校验。
    ;
    ; **参数**
    ;   t_id  (str) - 引用 ID
    ;
    ; **返回**
    ;   (list|nil) - (session 对象 创建时间)
    let((g_entry)
        unless(g_entry g_entry = _DbRefs[t_id])
        unless(g_entry g_entry = _PortRefs[t_id])
        unless(g_entry g_entry = _WinRefs[t_id])
        unless(g_entry g_entry = _TableRefs[t_id])
        unless(g_entry g_entry = _OtherRefs[t_id])
        g_entry
    )
)


procedure(_RefTable(t_kind "t")  ; -> table
    ; 取引用类别对应的表。
    ;
    ; **参数**
    ;   t_kind  (str) - db / port / window / other
    ;
    ; **返回**
    ;   (table) - 引用表
    case(t_kind
        ("db" _DbRefs)
        ("port" _PortRefs)
        ("window" _WinRefs)
        ("table" _TableRefs)
        (t _OtherRefs)
    )
)


procedure(_XferTable(t_kind "t")  ; -> table
    ; 取传输类别对应的表。
    ;
    ; **参数**
    ;   t_kind  (str) - list / string / table
    ;
    ; **返回**
    ;   (table) - 传输表
    case(t_kind
        ("list" _ListXfers)
        ("string" _StringXfers)
        (t _TableXfers)
    )
)


procedure(_TableCount(g_table "g")  ; -> int
    ; 统计 table 的条目数。
    ;
    ; **参数**
    ;   g_table  (table) - 目标表
    ;
    ; **返回**
    ;   (int) - 条目数
    length(g_table)
)


procedure(_CleanRefs()  ; -> t
    ; 按 TTL 清理过期引用；创建新引用时顺带调用。
    ;
    ; **返回**
    ;   (t) - 清理完成
    let((n_cutoff l_ids g_entry)
        n_cutoff = _Now() - _ycSkillConnectRefTTL
        foreach(g_tbl _RefTableList
            foreach(t_id g_tbl
                g_entry = g_tbl[t_id]
                when(g_entry && caddr(g_entry) < n_cutoff
                    l_ids = tconc(l_ids t_id)
                )
            )
        )
        foreach(t_id car(l_ids)
            _ReleaseRef(t_id)
        )
        t
    )
)


procedure(_ReleaseRef(t_id \@optional t_session(nil) "tg")  ; -> t
    ; 删除一个引用。
    ;
    ; **参数**
    ;   t_id       (str) - 引用 ID
    ;   t_session  (str|nil) - 会话 ID；给出时只允许删除该会话的引用
    ;
    ; **返回**
    ;   (t) - 删除完成
    let((g_entry)
        g_entry = _RefFind(t_id)
        when(g_entry && (!t_session || car(g_entry) == t_session)
            _DbRefs[t_id] = nil
            _PortRefs[t_id] = nil
            _WinRefs[t_id] = nil
            _TableRefs[t_id] = nil
            _OtherRefs[t_id] = nil
        )
    )
    t
)


procedure(_RefCount(t_session "t")  ; -> int
    ; 统计一个会话的引用数。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 引用数
    let((n_count g_entry)
        n_count = 0
        foreach(g_tbl _RefTableList
            foreach(t_id g_tbl
                g_entry = g_tbl[t_id]
                when(g_entry && car(g_entry) == t_session n_count++)
            )
        )
        n_count
    )
)


procedure(_RefDropOldest(t_session "t")  ; -> t
    ; 删除一个会话最早创建的引用。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 处理完成
    let((t_oldest n_oldest g_entry)
        foreach(g_tbl _RefTableList
            foreach(t_id g_tbl
                g_entry = g_tbl[t_id]
                when(g_entry && car(g_entry) == t_session
                    when(!t_oldest || caddr(g_entry) < n_oldest
                        t_oldest = t_id
                        n_oldest = caddr(g_entry)
                    )
                )
            )
        )
        when(t_oldest _ReleaseRef(t_oldest))
        t
    )
)


procedure(_NewRef(g_value t_session "gt")  ; -> str
    ; 登记不可序列化对象并返回 `$ref` 信封。
    ;
    ; 同时比较 `%A` 与本对象的 `%N` 旧式表示：两者相同时说明当前生效的
    ; printself 没有提供额外信息，客户端可长期使用 repr 快照，不再逐次实时取。
    ;
    ; **参数**
    ;   g_value    (any) - 目标对象
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - JSON `$ref` 片段
    let((t_kind t_id tbl t_repr t_plain b_live)
        _CleanRefs()
        when(_RefCount(t_session) >= _ycSkillConnectRefLimit
            _RefDropOldest(t_session)
        )
        t_kind = _RefKind(g_value)
        t_id = _NextId("r")
        tbl = _RefTable(t_kind)
        tbl[t_id] = list(t_session g_value _Now())
        t_repr = sprintf(nil "%A" g_value)
        t_plain = errset(sprintf(nil "%N" g_value) nil)
        b_live = if(t_plain && car(t_plain) == t_repr nil t)
        lsprintf("{\"$ref\":%s,\"kind\":%s,\"type\":%s,\"repr\":%s,\"repr_live\":%s}"
            ycJson::Encode(t_id)
            ycJson::Encode(t_kind)
            ycJson::Encode(symbolToString(type(g_value)))
            ycJson::Encode(t_repr)
            if(b_live "true" "false")
        )
    )
)


procedure(_RefGet(t_id t_session g_touch "tgg")  ; -> list | nil
    ; 查找引用；会话不匹配或已过期时返回 nil。
    ;
    ; **参数**
    ;   t_id       (str) - 引用 ID
    ;   t_session  (str|nil) - 会话 ID；nil 表示不校验会话
    ;   g_touch    (any) - 非 nil 时刷新访问时间
    ;
    ; **返回**
    ;   (list|nil) - (session 对象 创建时间)
    let((g_entry)
        g_entry = _RefFind(t_id)
        when(g_entry
            when(t_session && car(g_entry) != t_session
                g_entry = nil
            )
            when(g_entry && caddr(g_entry) < _Now() - _ycSkillConnectRefTTL
                _ReleaseRef(t_id)
                g_entry = nil
            )
        )
        when(g_entry && g_touch
            cond(
                (_DbRefs[t_id]
                    _DbRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_PortRefs[t_id]
                    _PortRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_WinRefs[t_id]
                    _WinRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_TableRefs[t_id]
                    _TableRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_OtherRefs[t_id]
                    _OtherRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
            )
        )
        g_entry
    )
)


procedure(_ValueKind(g_value "g")  ; -> str
    ; 判断可分块传输的顶层类型。
    ;
    ; **参数**
    ;   g_value  (any) - 待判断值
    ;
    ; **返回**
    ;   (str) - list / string / table / other
    cond(
        (stringp(g_value) "string")
        (listp(g_value) "list")
        (tablep(g_value) "table")
        (t "other")
    )
)


procedure(_CleanXfers()  ; -> t
    ; 清理过期的传输游标。
    ;
    ; **返回**
    ;   (t) - 清理完成
    let((n_cutoff l_ids g_entry)
        n_cutoff = _Now() - _ycSkillConnectXferTTL
        foreach(t_id _ListXfers
            g_entry = _ListXfers[t_id]
            when(g_entry && g_entry["created"] < n_cutoff
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _StringXfers
            g_entry = _StringXfers[t_id]
            when(g_entry && g_entry["created"] < n_cutoff
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _TableXfers
            g_entry = _TableXfers[t_id]
            when(g_entry && g_entry["created"] < n_cutoff
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id car(l_ids)
            _DropXfer(t_id)
        )
        t
    )
)


procedure(_XferCount(t_session "t")  ; -> int
    ; 统计一个会话的传输游标数。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 游标数
    let((n_count g_entry)
        n_count = 0
        foreach(t_id _ListXfers
            g_entry = _ListXfers[t_id]
            when(g_entry && g_entry["session"] == t_session n_count++)
        )
        foreach(t_id _StringXfers
            g_entry = _StringXfers[t_id]
            when(g_entry && g_entry["session"] == t_session n_count++)
        )
        foreach(t_id _TableXfers
            g_entry = _TableXfers[t_id]
            when(g_entry && g_entry["session"] == t_session n_count++)
        )
        n_count
    )
)


procedure(_XferDropOldest(t_session "t")  ; -> t
    ; 删除一个会话最早创建的传输游标。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 处理完成
    let((t_oldest n_oldest g_entry)
        foreach(t_id _ListXfers
            g_entry = _ListXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                when(!t_oldest || g_entry["created"] < n_oldest
                    t_oldest = t_id
                    n_oldest = g_entry["created"]
                )
            )
        )
        foreach(t_id _StringXfers
            g_entry = _StringXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                when(!t_oldest || g_entry["created"] < n_oldest
                    t_oldest = t_id
                    n_oldest = g_entry["created"]
                )
            )
        )
        foreach(t_id _TableXfers
            g_entry = _TableXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                when(!t_oldest || g_entry["created"] < n_oldest
                    t_oldest = t_id
                    n_oldest = g_entry["created"]
                )
            )
        )
        when(t_oldest _DropXfer(t_oldest))
        t
    )
)


procedure(_NewXfer(t_kind g_value t_session "tgt")  ; -> str
    ; 为一个大数据建立传输游标。
    ;
    ; **参数**
    ;   t_kind     (str) - list / string / table
    ;   g_value    (any) - 待传输值
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - 传输 ID
    let((t_id g_entry tbl)
        _CleanXfers()
        when(_XferCount(t_session) >= _ycSkillConnectXferLimit
            _XferDropOldest(t_session)
        )
        t_id = _NextId("t")
        g_entry = makeTable("ycSkillConnectXfer" nil)
        g_entry["kind"] = t_kind
        g_entry["session"] = t_session
        g_entry["seq"] = 0
        g_entry["created"] = _Now()
        case(t_kind
            ("list"
                g_entry["rest"] = g_value
                g_entry["total"] = length(g_value)
            )
            ("string"
                g_entry["text"] = g_value
                g_entry["pos"] = 1
                g_entry["total"] = length(g_value)
            )
            (t
                g_entry["rest"] = _TableKeys(g_value)
                g_entry["source"] = g_value
                g_entry["total"] = _TableCount(g_value)
            )
        )
        tbl = _XferTable(t_kind)
        tbl[t_id] = g_entry
        _ycSkillConnectXfers++
        t_id
    )
)


procedure(_TableKeys(g_table "g")  ; -> list
    ; 快照 table 的 key 顺序。
    ;
    ; **参数**
    ;   g_table  (table) - 目标表
    ;
    ; **返回**
    ;   (list) - key 列表
    let((l_keys)
        foreach(g_key g_table
            l_keys = tconc(l_keys g_key)
        )
        car(l_keys)
    )
)


procedure(_TableHas(g_table g_key "gg")  ; -> t | nil
    ; 判断 table 是否含有指定 key。
    ;
    ; **参数**
    ;   g_table  (table) - 目标表
    ;   g_key    (any)   - 待查 key
    ;
    ; **返回**
    ;   (t|nil) - 存在为 t
    let((b_found)
        foreach(g_item g_table
            when(g_item == g_key b_found = t)
        )
        b_found
    )
)


procedure(_TableValue(g_table g_key "gg")  ; -> any
    ; 读取 table 的 key/default 值；无默认值且缺键时返回 nil。
    ;
    ; **参数**
    ;   g_table  (table) - 目标表
    ;   g_key    (any)   - 待查 key
    ;
    ; **返回**
    ;   (any) - key 值或 table 默认值；无默认值时 nil
    let((g_result)
        g_result = errset(g_table[g_key] nil)
        when(g_result
            if(car(errset(car(g_result) == 'unbound nil))
                nil
                car(g_result)
            )
        )
    )
)


procedure(_DplExists(t_name t_namespace "tg")  ; -> t | nil
    ; 判断 DPL 变量是否存在。
    ;
    ; **参数**
    ;   t_name       (str) - 变量名
    ;   t_namespace  (str|nil) - namespace；nil/空串表示全局
    ;
    ; **返回**
    ;   (t|nil) - 变量已绑定为 t
    let((t_symbol)
        t_symbol = if(
            t_namespace
            findSymbol(t_name ?namespace t_namespace)
            stringToSymbol(t_name)
        )
        t_symbol && boundp(t_symbol)
    )
)


procedure(_DplValue(t_name t_namespace "tg")  ; -> list | nil
    ; 读取 DPL 变量；不存在或不是 DPL 结构时返回 nil。
    ;
    ; **参数**
    ;   t_name       (str) - 变量名
    ;   t_namespace  (str|nil) - namespace；nil/空串表示全局
    ;
    ; **返回**
    ;   (list|nil) - `(head key value ...)`；无效时为 nil
    let((t_symbol g_result g_value b_valid)
        t_symbol = if(
            t_namespace
            findSymbol(t_name ?namespace t_namespace)
            stringToSymbol(t_name)
        )
        when(t_symbol && boundp(t_symbol)
            g_result = errset(symeval(t_symbol) nil)
            when(
                g_result
                && car(g_result)
                && listp(car(g_result))
                && remainder(length(car(g_result)) 2) == 1
                g_value = car(g_result)
                b_valid = t
                for(n_i 1 length(g_value) - 1
                    when(remainder(n_i 2) == 1
                        unless(symbolp(nth(n_i g_value)) b_valid = nil)
                    )
                )
                when(b_valid g_value)
            )
        )
    )
)


procedure(_DplHas(g_list g_key "gg")  ; -> t | nil
    ; 判断 DPL 是否含有指定 key。
    ;
    ; **参数**
    ;   g_list  (list) - DPL
    ;   g_key   (any)  - 待查 key
    ;
    ; **返回**
    ;   (t|nil) - 存在为 t
    let((b_found)
        when(stringp(g_key) g_key = stringToSymbol(g_key))
        for(n_i 1 length(g_list) - 1
            when(remainder(n_i 2) == 1
                when(nth(n_i g_list) == g_key b_found = t)
            )
        )
        b_found
    )
)


procedure(_DplKeys(g_list "g")  ; -> list
    ; 取 DPL 的 key 列表。
    ;
    ; **参数**
    ;   g_list  (list) - DPL
    ;
    ; **返回**
    ;   (list) - key 列表
    let((l_keys)
        for(n_i 1 length(g_list) - 1
            when(remainder(n_i 2) == 1
                l_keys = tconc(l_keys nth(n_i g_list))
            )
        )
        car(l_keys)
    )
)


procedure(_XferFind(t_id "t")  ; -> list | nil
    ; 查找传输游标。
    ;
    ; **参数**
    ;   t_id  (str) - 传输 ID
    ;
    ; **返回**
    ;   (list|nil) - (kind 游标)
    let((g_entry t_kind)
        unless(g_entry
            g_entry = _ListXfers[t_id]
            when(g_entry
                t_kind = "list"
            )
        )
        unless(g_entry
            g_entry = _StringXfers[t_id]
            when(g_entry
                t_kind = "string"
            )
        )
        unless(g_entry
            g_entry = _TableXfers[t_id]
            when(g_entry
                t_kind = "table"
            )
        )
        if(g_entry
        then
            list(t_kind g_entry)
        else
            nil
        )
    )
)


procedure(_DropXfer(t_id "t")  ; -> t
    ; 删除一个传输游标。
    ;
    ; **参数**
    ;   t_id  (str) - 传输 ID
    ;
    ; **返回**
    ;   (t) - 删除完成
    when(_ListXfers[t_id] || _StringXfers[t_id] || _TableXfers[t_id]
        _ycSkillConnectXfers--
    )
    _ListXfers[t_id] = nil
    _StringXfers[t_id] = nil
    _TableXfers[t_id] = nil
    t
)


procedure(_XferWire(g_value t_session "gt")  ; -> str
    ; 为大元素建立传输并返回 `$xfer` 占位符。
    ;
    ; **参数**
    ;   g_value    (any) - 大元素
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - JSON `$xfer` 片段
    let((t_kind t_id g_entry)
        t_kind = _ValueKind(g_value)
        when(t_kind == "other"
            return(_NewRef(g_value t_session))
        )
        t_id = _NewXfer(t_kind g_value t_session)
        g_entry = _XferFind(t_id)
        lsprintf("{\"$xfer\":%s,\"kind\":%s,\"total\":%d}"
            ycJson::Encode(t_id)
            ycJson::Encode(t_kind)
            cadr(g_entry)["total"]
        )
    )
)


procedure(_ListChunk(g_entry "g")  ; -> str | nil
    ; 生成下一个 list 分块。
    ;
    ; **参数**
    ;   g_entry  (table) - 传输游标
    ;
    ; **返回**
    ;   (str|nil) - 分块 JSON；已无数据为 nil
    let((l_items n_used n_budget b_stop g_item s)
        n_budget = _ycSkillConnectChunk
        n_used = 2
        while(g_entry["rest"] && !b_stop && n_used < n_budget
            g_item = car(g_entry["rest"])
            s = _Wire(g_item g_entry["session"] n_budget - n_used - 1)
            if(s
            then
                if(n_used > 2 && n_used + length(s) + 1 > n_budget
                then
                    b_stop = t
                else
                    l_items = tconc(l_items s)
                    g_entry["rest"] = cdr(g_entry["rest"])
                    n_used = n_used + length(s) + 1
                )
            else
                if(n_used > 2
                then
                    b_stop = t
                else
                    s = _XferWire(g_item g_entry["session"])
                    l_items = tconc(l_items s)
                    g_entry["rest"] = cdr(g_entry["rest"])
                    n_used = n_used + length(s) + 1
                )
            )
        )
        when(l_items
            lsprintf("{\"seq\":%d,\"items\":[%s]}"
                g_entry["seq"]
                buildString(car(l_items) ",")
            )
        )
    )
)


procedure(_Utf8Continuation(t_text n_pos "tx")  ; -> t | nil
    ; 判断一个字节是否为 UTF-8 continuation byte。
    ;
    ; **参数**
    ;   t_text  (str) - 原始字符串
    ;   n_pos   (int) - 字节位置（1 起）
    ;
    ; **返回**
    ;   (t|nil) - 128..191 为 t
    let((n_byte)
        n_byte = charToInt(getchar(t_text n_pos))
        n_byte >= 128 && n_byte < 192
    )
)


procedure(_StringChunk(g_entry "g")  ; -> str | nil
    ; 生成下一个 string 分块，按 UTF-8 字节边界切分。
    ;
    ; **参数**
    ;   g_entry  (table) - 传输游标
    ;
    ; **返回**
    ;   (str|nil) - 分块 JSON；已无数据为 nil
    let((t_text n_pos n_len n_start n_next)
        t_text = g_entry["text"]
        n_pos = g_entry["pos"]
        unless(n_pos > length(t_text)
            n_len = min(_ycSkillConnectChunk length(t_text) - n_pos + 1)
            n_start = n_pos + n_len - 1
            while(n_start > n_pos
                && _Utf8Continuation(t_text n_start)
                n_start--
            )
            if(n_start == n_pos
            then
                n_next = n_pos + 1
                while(n_next <= length(t_text)
                    && _Utf8Continuation(t_text n_next)
                    n_next++
                )
                n_len = n_next - n_pos
            else
                n_len = n_start - n_pos
            )
            t_text = substring(t_text n_pos n_len)
            g_entry["pos"] = g_entry["pos"] + n_len
            lsprintf("{\"seq\":%d,\"text\":%s}"
                g_entry["seq"]
                ycJson::Encode(t_text)
            )
        )
    )
)


procedure(_TableChunk(g_entry "g")  ; -> str | nil
    ; 生成下一个 table 分块。
    ;
    ; **参数**
    ;   g_entry  (table) - 传输游标
    ;
    ; **返回**
    ;   (str|nil) - 分块 JSON；已无数据为 nil
    let((l_items n_used n_budget b_stop g_key s t_key)
        n_budget = _ycSkillConnectChunk
        n_used = 2
        while(g_entry["rest"] && !b_stop && n_used < n_budget
            g_key = car(g_entry["rest"])
            t_key = _Wire(g_key g_entry["session"] 8192)
            unless(t_key
                error("ycSkillConnect::_TableChunk: table key is too large")
            )
            s = _Wire(
                g_entry["source"][g_key]
                g_entry["session"]
                n_budget - n_used - 1
            )
            if(s
            then
                if(n_used > 2 && n_used + length(t_key) + length(s) + 3 > n_budget
                then
                    b_stop = t
                else
                    l_items = tconc(l_items lsprintf("[%s,%s]" t_key s))
                    g_entry["rest"] = cdr(g_entry["rest"])
                    n_used = n_used + length(t_key) + length(s) + 3
                )
            else
                if(n_used > 2
                then
                    b_stop = t
                else
                    s = _XferWire(g_entry["source"][g_key] g_entry["session"])
                    l_items = tconc(l_items lsprintf("[%s,%s]" t_key s))
                    g_entry["rest"] = cdr(g_entry["rest"])
                    n_used = n_used + length(t_key) + length(s) + 3
                )
            )
        )
        when(l_items
            lsprintf("{\"seq\":%d,\"entries\":[%s]}"
                g_entry["seq"]
                buildString(car(l_items) ",")
            )
        )
    )
)


procedure(_XferNext(t_id \@optional t_session(nil) "tt")  ; -> t
    ; 生产并回写一个分块；没有更多数据时回写结束行。
    ;
    ; **参数**
    ;   t_id       (str) - 传输 ID
    ;   t_session  (str|nil) - 会话 ID；给出时校验归属
    ;
    ; **返回**
    ;   (t) - 处理完成
    prog(nil
        return(
            let((g_found t_kind g_entry t_chunk)
                g_found = _XferFind(t_id)
                unless(g_found
                    _SendLine(lsprintf(
                        "XFER_ERR %s {\"code\":\"XFER_NOT_FOUND\",\"message\":\"unknown transfer\"}"
                        t_id
                    ))
                    return(t)
                )
                t_kind = car(g_found)
                g_entry = cadr(g_found)
                when(t_session && g_entry["session"] != t_session
                    _SendLine(lsprintf(
                        "XFER_ERR %s {\"code\":\"XFER_DENIED\",\"message\":\"transfer belongs to another session\"}"
                        t_id
                    ))
                    return(t)
                )
                t_chunk = case(t_kind
                    ("list" _ListChunk(g_entry))
                    ("string" _StringChunk(g_entry))
                    (t _TableChunk(g_entry))
                )
                if(t_chunk
                then
                    _SendLine(lsprintf("XFER_DATA %s %d %s"
                        t_id g_entry["seq"] t_chunk
                    ))
                    g_entry["seq"] = g_entry["seq"] + 1
                else
                    _SendLine(strcat("XFER_END " t_id))
                    _DropXfer(t_id)
                )
                t
            )
        )
    )
)


procedure(_ReleaseXfers(t_session "t")  ; -> t
    ; 释放一个会话的全部传输游标。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 释放完成
    let((g_entry l_ids)
        foreach(t_id _ListXfers
            g_entry = _ListXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _StringXfers
            g_entry = _StringXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _TableXfers
            g_entry = _TableXfers[t_id]
            when(g_entry && g_entry["session"] == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id car(l_ids)
            _DropXfer(t_id)
        )
        t
    )
)


procedure(_ReleaseArgs(t_session "t")  ; -> t
    ; 释放一个会话的大参数临时值。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 释放完成
    let((g_entry l_ids)
        foreach(t_id _ArgTemps
            g_entry = _ArgTemps[t_id]
            when(g_entry && g_entry["session"] == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id car(l_ids)
            _ArgTemps[t_id] = nil
        )
        t
    )
)


procedure(_CleanArgs()  ; -> t
    ; 清理过期的大参数临时值。
    ;
    ; **返回**
    ;   (t) - 清理完成
    let((n_cutoff l_ids g_entry)
        n_cutoff = _Now() - _ycSkillConnectArgTTL
        foreach(t_id _ArgTemps
            g_entry = _ArgTemps[t_id]
            when(g_entry && g_entry["created"] < n_cutoff
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id car(l_ids)
            _ArgTemps[t_id] = nil
        )
        t
    )
)


procedure(_ArgCount(t_session "t")  ; -> int
    ; 统计一个会话的大参数数。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 大参数数
    let((n_count g_entry)
        n_count = 0
        foreach(t_id _ArgTemps
            g_entry = _ArgTemps[t_id]
            when(g_entry && g_entry["session"] == t_session n_count++)
        )
        n_count
    )
)


procedure(_ArgDropOldest(t_session "t")  ; -> t
    ; 删除一个会话最早创建的大参数。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 处理完成
    let((t_oldest n_oldest g_entry)
        foreach(t_id _ArgTemps
            g_entry = _ArgTemps[t_id]
            when(g_entry && g_entry["session"] == t_session
                when(!t_oldest || g_entry["created"] < n_oldest
                    t_oldest = t_id
                    n_oldest = g_entry["created"]
                )
            )
        )
        when(t_oldest _ArgTemps[t_oldest] = nil)
        t
    )
)


procedure(_ReleaseSession(t_session "t")  ; -> t
    ; 释放一个会话的全部引用、传输与大参数。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (t) - 释放完成
    let((g_entry l_ids)
        foreach(t_id _DbRefs
            g_entry = _DbRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _PortRefs
            g_entry = _PortRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _WinRefs
            g_entry = _WinRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _TableRefs
            g_entry = _TableRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _OtherRefs
            g_entry = _OtherRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id car(l_ids)
            _ReleaseRef(t_id)
        )
        _ReleaseXfers(t_session)
        _ReleaseArgs(t_session)
        _ycSkillConnectInlineBySession[t_session] = nil
        t
    )
)
