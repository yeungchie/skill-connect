useNamespace("ycSkillConnect")
unwindProtect(
    progn(


_ycSkillConnectSeq = 0
_ycSkillConnectInline = 262144
_ycSkillConnectChunk = 65536
_ycSkillConnectXferTTL = 300
_ycSkillConnectArgTTL = 300
_ycSkillConnectArgLimit = 8
_ycSkillConnectXfers = 0
_ycSkillConnectFalse = 'ycSkillConnectFalse
; 深度快照/深度分页内联嵌套列表的最大层数；到达上限回退 `$ref`。
_ycSkillConnectDeepInline = 32
; unbound 符号不能赋给变量（赋值即解绑），用独立哨兵承载“无默认值的缺键”。
_ycSkillConnectUnbound = makeTable("ycSkillConnectUnbound")
_ycSkillConnectListStore = nil
_ycSkillConnectErrRequest = nil
; 官方函数补全缓存跨 Agent 生命周期保留；Stop/_ReleaseAll 不清空。
_ycSkillConnectOfficialFunctions = nil
_ycSkillConnectOfficialFunctionPrefixes = nil
_ycSkillConnectOfficialFunctionsReady = nil

_DbRefs = makeTable("ycSkillConnectDbRefs" nil)
_PortRefs = makeTable("ycSkillConnectPortRefs" nil)
_WinRefs = makeTable("ycSkillConnectWinRefs" nil)
_TableRefs = makeTable("ycSkillConnectTableRefs" nil)
_ListRefs = makeTable("ycSkillConnectListRefs" nil)
_IterRefs = makeTable("ycSkillConnectIterRefs" nil)
_OtherRefs = makeTable("ycSkillConnectOtherRefs" nil)
_ListXfers = makeTable("ycSkillConnectListXfers" nil)
_StringXfers = makeTable("ycSkillConnectStringXfers" nil)
_TableXfers = makeTable("ycSkillConnectTableXfers" nil)
_ArgTemps = makeTable("ycSkillConnectArgTemps" nil)
_ycSkillConnectInlineBySession = makeTable("ycSkillConnectInlineBySession" nil)
_ycSkillConnectChunkBySession = makeTable("ycSkillConnectChunkBySession" nil)
_RefTableList = list(_DbRefs _PortRefs _WinRefs _TableRefs _ListRefs _IterRefs _OtherRefs)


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
    ;   t_value    (str) - 预算字节数；越界时收敛到 4 KiB..(4 MiB - 64 KiB)
    ;
    ; **返回**
    ;   (t) - 设置完成
    let((n_value)
        n_value = atoi(t_value)
        when(n_value < 4096 n_value = 4096)
        when(n_value > 4128768 n_value = 4128768)
        _ycSkillConnectInlineBySession[t_session] = n_value
        t
    )
)


procedure(_ChunkFor(t_session "t")  ; -> int
    ; 取一个会话的分块大小；未配置时用默认值。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 分块字节数
    let((n_value)
        n_value = _ycSkillConnectChunkBySession[t_session]
        if(numberp(n_value) n_value _ycSkillConnectChunk)
    )
)


procedure(_PageBudget(t_session "t")  ; -> int
    ; 取自动分页的字节预算；与会话内联预算保持余量。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (int) - 自动分页字节预算
    let((n_inline)
        n_inline = _InlineFor(t_session)
        max(16384 n_inline - 16384)
    )
)


procedure(_SetChunk(t_session t_value "tt")  ; -> t
    ; 设置一个会话的分块大小。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;   t_value    (str) - 分块字节数；越界时收敛到 4 KiB..512 KiB
    ;
    ; **返回**
    ;   (t) - 设置完成
    let((n_value)
        n_value = atoi(t_value)
        when(n_value < 4096 n_value = 4096)
        when(n_value > 524288 n_value = 524288)
        _ycSkillConnectChunkBySession[t_session] = n_value
        t
    )
)


procedure(_OfficialFunctionConfigPath()  ; -> str
    ; 返回服务端安装路径下的 config.toml 路径。
    ;
    ; **返回**
    ;   (str) - 配置文件路径
    let((t_path t_root)
        t_path = getShellEnvVar("SKILL_CONNECT_SERVER_TOML")
        if(stringp(t_path) && t_path != ""
        then
            ycPathLib::Path(t_path)->expandUser()->str()
        else
            t_root = getShellEnvVar("SKILL_CONNECT_TEST_SERVER_HOME")
            unless(stringp(t_root) && t_root != ""
                t_root = "~/.skill-connect"
            )
            ycPathLib::Path(t_root)->expandUser()->join(
                "server"
                "config.toml"
            )->str()
        )
    )
)


procedure(_OfficialFunctionPrefixes()  ; -> list | nil
    ; 读取 [server].function_cache_prefixes；缺省或非法时退回全量。
    ;
    ; **返回**
    ;   (list|nil) - 前缀白名单；nil 表示全量缓存
    prog(nil
        let((t_path g_parsed g_doc g_server g_raw l_prefixes)
            t_path = _OfficialFunctionConfigPath()
            unless(ycPathLib::Path(t_path)->isFile()
                return(nil)
            )
            g_parsed = errset(ycPathLib::Path(t_path)->readToml() nil)
            unless(g_parsed
                fprintf(
                    errport
                    "[skill-connect] cannot read %s; using all official functions\n"
                    t_path
                )
                return(nil)
            )
            g_doc = car(g_parsed)
            g_server = _Field(g_doc "server")
            unless(g_server && _JsonMapP(g_server)
                return(nil)
            )
            g_raw = _Field(g_server "function_cache_prefixes")
            when(null(g_raw)
                return(nil)
            )
            unless(listp(g_raw)
                fprintf(
                    errport
                    "[skill-connect] function_cache_prefixes must be a list of strings; using all official functions\n"
                )
                return(nil)
            )
            foreach(t_prefix g_raw
                unless(stringp(t_prefix) && t_prefix != ""
                    fprintf(
                        errport
                        "[skill-connect] function_cache_prefixes must be a list of non-empty strings; using all official functions\n"
                    )
                    return(nil)
                )
                l_prefixes = tconc(l_prefixes t_prefix)
            )
            return(car(l_prefixes))
        )
    )
)


procedure(_CleanOfficialFunctionName(g_value "g")  ; -> str | nil
    ; 将官方函数名转换为可点号访问的小写开头标识符字符串。
    ;
    ; **参数**
    ;   g_value  (any) - listFunctions 返回的元素
    ;
    ; **返回**
    ;   (str|nil) - 清洗后的名字；不合法时为 nil
    let((t_name)
        t_name = if(
            symbolp(g_value)
            symbolToString(g_value)
            if(stringp(g_value) g_value nil)
        )
        when(t_name && pcreExecute(#.pcreCompile("^[a-z]\\w*$") t_name)
            t_name
        )
    )
)


procedure(_OfficialFunctionPrefixMatches(t_name l_prefixes "tl")  ; -> t | nil
    ; 判断函数名是否命中配置的字面前缀白名单。
    ;
    ; **参数**
    ;   t_name       (str)      - 函数名
    ;   l_prefixes   (list|nil) - 前缀白名单；nil 表示全量
    ;
    ; **返回**
    ;   (t|nil) - 命中时为 t
    prog(nil
        when(null(l_prefixes)
            return(t)
        )
        foreach(t_prefix l_prefixes
            when(
                length(t_name) >= length(t_prefix)
                && substring(t_name 1 length(t_prefix)) == t_prefix
                return(t)
            )
        )
        nil
    )
)


procedure(_EnsureOfficialFunctionCache(\@optional b_force(nil) "g")  ; -> list | nil
    ; 建立或复用清洗后的官方函数补全缓存。
    ;
    ; **参数**
    ;   b_force  (t|nil) - t 时忽略已有缓存并重建
    ;
    ; **返回**
    ;   (list|nil) - 清洗后的官方函数名列表
    prog(nil
        let((l_prefixes l_parsed l_out g_items g_item t_name)
            l_prefixes = _OfficialFunctionPrefixes()
            when(
                _ycSkillConnectOfficialFunctionsReady
                && !b_force
                && equal(_ycSkillConnectOfficialFunctionPrefixes l_prefixes)
                return(_ycSkillConnectOfficialFunctions)
            )
            l_parsed = errset(listFunctions("^") nil)
            unless(l_parsed
                fprintf(
                    errport
                    "[skill-connect] cannot list official functions; using an empty completion cache\n"
                )
            )
            g_items = if(l_parsed car(l_parsed) nil)
            foreach(g_item g_items
                t_name = _CleanOfficialFunctionName(g_item)
                when(t_name && _OfficialFunctionPrefixMatches(t_name l_prefixes)
                    l_out = tconc(l_out t_name)
                )
            )
            _ycSkillConnectOfficialFunctions = car(l_out)
            _ycSkillConnectOfficialFunctionPrefixes = l_prefixes
            _ycSkillConnectOfficialFunctionsReady = t
            return(_ycSkillConnectOfficialFunctions)
        )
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
            (listp(g_value) "list")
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
        unless(g_entry g_entry = _ListRefs[t_id])
        unless(g_entry g_entry = _IterRefs[t_id])
        unless(g_entry g_entry = _OtherRefs[t_id])
        g_entry
    )
)


procedure(_RefTable(t_kind "t")  ; -> table
    ; 取引用类别对应的表。
    ;
    ; **参数**
    ;   t_kind  (str) - db / port / window / table / list / other
    ;
    ; **返回**
    ;   (table) - 引用表
    case(t_kind
        ("db" _DbRefs)
        ("port" _PortRefs)
        ("window" _WinRefs)
        ("table" _TableRefs)
        ("list" _ListRefs)
        ("iter" _IterRefs)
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


procedure(_ReleaseRef(t_id \@optional g_session(nil) "tg")  ; -> t
    ; 删除一个引用。
    ;
    ; **参数**
    ;   t_id       (str) - 引用 ID
    ;   g_session  (str|nil) - 会话 ID；给出时只允许删除该会话的引用
    ;
    ; **返回**
    ;   (t) - 删除完成
    let((g_entry)
        g_entry = _RefFind(t_id)
        when(g_entry && (!g_session || car(g_entry) == g_session)
            remove(t_id _DbRefs)
            remove(t_id _PortRefs)
            remove(t_id _WinRefs)
            remove(t_id _TableRefs)
            remove(t_id _ListRefs)
            remove(t_id _IterRefs)
            remove(t_id _OtherRefs)
        )
    )
    t
)


procedure(_ReleaseBatch(t_session t_ids "tt")  ; -> t
    ; 批量删除引用；客户端对象回收时按批下发，避免逐条消息。
    ;
    ; **参数**
    ;   t_session  (str) - 会话 ID
    ;   t_ids      (str) - 空格分隔的引用 ID
    ;
    ; **返回**
    ;   (t) - 处理完成
    foreach(t_id parseString(t_ids " ")
        when(t_id != "" _ReleaseRef(t_id t_session))
    )
    t
)


procedure(_NewRef(g_value t_session "gt")  ; -> str
    ; 登记不可序列化对象并返回 `$ref` 信封；repr 由客户端按需获取。
    ;
    ; **参数**
    ;   g_value    (any) - 目标对象
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - JSON `$ref` 片段
    let((t_kind t_id tbl l_a l_n t_a t_n b_a_ok b_live)
        t_kind = _RefKind(g_value)
        t_id = _NextId("r")
        tbl = _RefTable(t_kind)
        tbl[t_id] = list(t_session g_value _Now())
        l_a = errset(lsprintf("%A" g_value) nil)
        b_a_ok = if(l_a && stringp(car(l_a)) t nil)
        t_a = if(b_a_ok car(l_a) "")
        when(length(t_a) > 16384
            t_a = strcat(substring(t_a 1 16384) "<<< truncated >>>")
        )
        l_n = errset(lsprintf("%N" g_value) nil)
        t_n = if(l_n && stringp(car(l_n)) car(l_n) nil)
        b_live = if(!b_a_ok || t_n == nil || t_n != t_a t nil)
        lsprintf("{\"$ref\":%s,\"kind\":%s,\"type\":%s,\"repr\":%s,\"repr_live\":%s}"
            ycJson::Encode(t_id)
            ycJson::Encode(t_kind)
            ycJson::Encode(symbolToString(type(g_value)))
            ycJson::Encode(t_a)
            if(b_live "true" "false")
        )
    )
)


procedure(_NewListRef(g_value t_session "gt")  ; -> str
    ; 登记 list 槽位并返回 `$ref`；槽位持有 holder，结构修改可替换整个列表。
    ;
    ; **参数**
    ;   g_value    (any) - 目标列表
    ;   t_session  (str) - 会话 ID
    ;
    ; **返回**
    ;   (str) - JSON `$ref` 片段
    let((t_id)
        t_id = _NextId("r")
        _ListRefs[t_id] = list(t_session list(g_value) _Now())
        lsprintf("{\"$ref\":%s,\"kind\":\"list\",\"type\":\"list\",\"repr\":\"\",\"repr_live\":true}"
            ycJson::Encode(t_id)
        )
    )
)


procedure(_PreviewListText(g_list n_depth n_items n_strlen "lnnn")  ; -> str
    ; 逐元素构造列表字面量文本；整表交给 `%A` 会把函数名开头的列表美化成调用形式。
    ;
    ; **参数**
    ;   g_list   (list) - 目标列表
    ;   n_depth  (int)  - 剩余可展开层数
    ;   n_items  (int)  - 每层最多保留的元素数
    ;   n_strlen (int)  - 字符串最多保留的码点数
    ;
    ; **返回**
    ;   (str) - 形如 `(1 2 (3 4) ...)` 的字面量文本
    let((l_parts n_count t_text)
        n_count = 0
        while(g_list && n_count < n_items
            l_parts = tconc(
                l_parts
                _PreviewTextValue(car(g_list) n_depth - 1 n_items n_strlen)
            )
            g_list = cdr(g_list)
            n_count++
        )
        when(g_list l_parts = tconc(l_parts "..."))
        t_text = ""
        foreach(t_part car(l_parts)
            t_text = if(t_text == "" t_part strcat(t_text " " t_part))
        )
        strcat("(" t_text ")")
    )
)


procedure(_PreviewTableText(g_table n_depth n_items n_strlen "gnnn")  ; -> str
    ; 生成 table 前 n_items 个键值对的字面量文本，超出部分用 `...` 占位。
    ;
    ; table 的 printself 只有 `table:name`，因此必须自己遍历键值。
    ; **参数**
    ;   g_table  (table) - 目标表
    ;   n_depth  (int)   - 剩余可展开层数
    ;   n_items  (int)   - 最多枚举的键值对数
    ;   n_strlen (int)   - 字符串最多保留的码点数
    ;
    ; **返回**
    ;   (str) - 形如 `{a: 1, b: 2, ...}` 的映射文本
    let((l_parts n_count g_value t_text)
        n_count = 0
        prog(nil
            foreach(g_key g_table
                when(n_count >= n_items
                    l_parts = tconc(l_parts "...")
                    return(t)
                )
                g_value = g_table[g_key]
                l_parts = tconc(
                    l_parts
                    lsprintf(
                        "%s: %s"
                        _PreviewTextValue(g_key n_depth - 1 n_items n_strlen)
                        _PreviewTextValue(g_value n_depth - 1 n_items n_strlen)
                    )
                )
                n_count++
            )
        )
        t_text = ""
        foreach(t_part car(l_parts)
            t_text = if(t_text == "" t_part strcat(t_text ", " t_part))
        )
        strcat("{" t_text "}")
    )
)


procedure(_PreviewTextValue(g_value n_depth n_items n_strlen "gnnn")  ; -> str
    ; 递归生成单个值的 SKILL 字面量文本。
    ;
    ; **参数**
    ;   g_value  (any) - 原始值
    ;   n_depth  (int) - 剩余可展开层数
    ;   n_items  (int) - 每层最多保留的元素数
    ;   n_strlen (int) - 字符串最多保留的码点数
    ;
    ; **返回**
    ;   (str) - 截断后的字面量文本
    cond(
        (null(g_value) "nil")
        (listp(g_value)
            if(n_depth <= 0
                "..."
                _PreviewListText(g_value n_depth n_items n_strlen)
            )
        )
        (tablep(g_value)
            if(n_depth <= 0
                "..."
                _PreviewTableText(g_value n_depth n_items n_strlen)
            )
        )
        (stringp(g_value)
            if(
                n_strlen > 0 && length(g_value) > n_strlen
                let((t_head)
                    t_head = ycUtf8::Slice(g_value 1 n_strlen)
                    lsprintf("%A" if(t_head strcat(t_head "...") g_value))
                )
                lsprintf("%A" g_value)
            )
        )
        (t lsprintf("%A" g_value))
    )
)


procedure(_PreviewText(g_value "g")  ; -> str | nil
    ; 生成 repr 用的有界 SKILL 风格文本；失败时返回 nil。
    ;
    ; **参数**
    ;   g_value  (any) - list 或 table
    ;
    ; **返回**
    ;   (str|nil) - 字面量文本
    let((l_text t_text)
        cond(
            (tablep(g_value)
                l_text = errset(_PreviewTableText(g_value 2 5 120) nil)
            )
            (t
                l_text = errset(_PreviewTextValue(g_value 2 5 120) nil)
            )
        )
        when(l_text && stringp(car(l_text)) t_text = car(l_text))
        when(t_text
            when(
                ycUtf8::CharCount(t_text) > 2048
                t_text = strcat(ycUtf8::Slice(t_text 1 2048) "...")
            )
        )
        t_text
    )
)


procedure(_RefValue(t_id g_entry "tg")  ; -> any
    ; 取引用条目里的真实值；list 槽位解包 holder 的 car。
    ;
    ; **参数**
    ;   t_id     (str) - 引用 ID
    ;   g_entry  (list) - `_RefGet` 返回的条目
    ;
    ; **返回**
    ;   (any) - 引用值
    if(_ListRefs[t_id]
        car(cadr(g_entry))
        cadr(g_entry)
    )
)


procedure(RefValue(t_id "t")  ; -> any
    ; 按引用 ID 返回引用指向的 SKILL 值。
    ;
    ; **参数**
    ;   t_id  (str) - 引用 ID
    ;
    ; **返回**
    ;   (any) - 引用指向的 SKILL 值；无效引用时报错
    let((g_entry)
        g_entry = _RefGet(t_id nil t)
        unless(g_entry
            error("ycSkillConnect::RefValue: invalid or expired reference")
        )
        _RefValue(t_id g_entry)
    )
)


procedure(_RefGet(t_id g_session g_touch "tgg")  ; -> list | nil
    ; 查找引用；会话不匹配时返回 nil。
    ;
    ; **参数**
    ;   t_id       (str) - 引用 ID
    ;   g_session  (str|nil) - 会话 ID；nil 或空串表示不校验会话
    ;   g_touch    (any) - 非 nil 时刷新访问时间
    ;
    ; **返回**
    ;   (list|nil) - (session 对象 创建时间)
    let((g_entry)
        g_entry = _RefFind(t_id)
        when(g_entry
            when(g_session && g_session != "" && car(g_entry) != g_session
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
                (_ListRefs[t_id]
                    _ListRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_IterRefs[t_id]
                    _IterRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
                (_OtherRefs[t_id]
                    _OtherRefs[t_id] = list(car(g_entry) cadr(g_entry) _Now())
                )
            )
        )
        g_entry
    )
)


procedure(_ListLocationValue(g_loc t_session "gt")  ; -> list
    ; 按位置解析列表的当前值。
    ;
    ; **参数**
    ;   g_loc      (table) - 位置描述（variable / table / index）
    ;   t_session  (str)   - 会话 ID
    ;
    ; **返回**
    ;   (list) - 位置当前指向的列表
    let((t_kind t_namespace t_name t_ref t_key g_parent_loc t_symbol g_value g_ref g_key n_i g_parent)
        t_kind = _Field(g_loc "kind")
        t_namespace = _Field(g_loc "namespace")
        when(t_namespace == nil || t_namespace == "" t_namespace = "IL")
        t_name = _Field(g_loc "name")
        t_ref = _Field(g_loc "ref")
        t_key = _Field(g_loc "key")
        g_parent_loc = _Field(g_loc "parent")
        case(t_kind
            ("variable"
                unless(_OpVarNameOk(t_name)
                    error("ycSkillConnect::_ListLocationValue: invalid variable name")
                )
                when(t_namespace != "" && !_OpNamespaceNameOk(t_namespace)
                    error("ycSkillConnect::_ListLocationValue: invalid namespace")
                )
                t_symbol = if(
                    t_namespace != ""
                    findSymbol(t_name ?namespace t_namespace)
                    findSymbol(t_name)
                )
                unless(t_symbol && boundp(t_symbol)
                    error("ycSkillConnect::_ListLocationValue: variable is not bound")
                )
                g_value = symeval(t_symbol)
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: variable is not a list")
                )
                g_value
            )
            ("table"
                g_ref = _RefGet(t_ref t_session t)
                unless(g_ref
                    error("ycSkillConnect::_ListLocationValue: table reference is invalid")
                )
                g_value = _RefValue(t_ref g_ref)
                g_key = _ToSkill(t_key t_session)
                ; 缺失 key 按 table 默认值处理：默认值为 nil 时即空列表，
                ; 与 table_read 的读取语义保持一致；写入时会创建该 key。
                g_value = _TableValue(g_value g_key)
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: table value is not a list")
                )
                g_value
            )
            ("plist"
                t_symbol = if(
                    t_namespace != ""
                    findSymbol(t_name ?namespace t_namespace)
                    stringToSymbol(t_name)
                )
                unless(t_symbol
                    error("ycSkillConnect::_ListLocationValue: plist symbol is invalid")
                )
                ; 普通 plist 是 (key value ...)，`get` 对 list 参数按 DPL
                ; （跳过头元素）解释，会漏掉第一个键，因此用 symbol 形式取值。
                g_value = get(
                    t_symbol
                    _ToSkill(t_key t_session)
                )
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: plist value is not a list")
                )
                g_value
            )
            ("dpl"
                when(t_namespace == "" t_namespace = nil)
                g_value = _DplValue(t_name t_namespace)
                unless(g_value
                    error("ycSkillConnect::_ListLocationValue: DPL is invalid")
                )
                g_value = get(
                    g_value
                    _ToSkill(t_key t_session)
                )
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: DPL value is not a list")
                )
                g_value
            )
            ("attr"
                unless(_OpAttrNameOk(t_name)
                    error("ycSkillConnect::_ListLocationValue: invalid attribute name")
                )
                g_ref = _RefGet(t_ref t_session t)
                unless(g_ref
                    error("ycSkillConnect::_ListLocationValue: object reference is invalid")
                )
                _ycSkillConnectObj = _RefValue(t_ref g_ref)
                g_value = evalstring(
                    lsprintf(
                        "ycSkillConnect:::_ycSkillConnectObj->%s"
                        t_name
                    )
                )
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: attribute is not a list")
                )
                g_value
            )
            ("db"
                unless(_OpAttrNameOk(t_name)
                    error("ycSkillConnect::_ListLocationValue: invalid db attribute name")
                )
                g_ref = _RefGet(t_ref t_session t)
                unless(g_ref
                    error("ycSkillConnect::_ListLocationValue: object reference is invalid")
                )
                _ycSkillConnectObj = _RefValue(t_ref g_ref)
                g_value = evalstring(
                    lsprintf(
                        "ycSkillConnect:::_ycSkillConnectObj~>%s"
                        t_name
                    )
                )
                unless(listp(g_value)
                    error("ycSkillConnect::_ListLocationValue: db attribute is not a list")
                )
                g_value
            )
            ("index"
                if(g_parent_loc && _JsonMapP(g_parent_loc)
                then
                    g_parent = _ListLocationValue(g_parent_loc t_session)
                else
                    g_ref = _RefGet(t_ref t_session t)
                    unless(g_ref
                        error("ycSkillConnect::_ListLocationValue: list reference is invalid")
                    )
                    g_parent = _RefValue(t_ref g_ref)
                )
                unless(listp(g_parent)
                    error("ycSkillConnect::_ListLocationValue: parent is not a list")
                )
                n_i = _Field(g_loc "index")
                unless(numberp(n_i)
                    error("ycSkillConnect::_ListLocationValue: index is not a number")
                )
                n_i = fix(n_i)
                when(n_i < 0 n_i = length(g_parent) + n_i)
                unless(n_i >= 0 && n_i < length(g_parent)
                    error("INDEX_ERROR: index out of range")
                )
                nth(n_i g_parent)
            )
            (t
                error("ycSkillConnect::_ListLocationValue: unknown location kind")
            )
        )
    )
)


procedure(LocValue(t_json "t")  ; -> list
    ; 解析位置 JSON 并返回该位置当前的列表。
    ;
    ; **参数**
    ;   t_json  (str) - 位置描述 JSON
    ;
    ; **返回**
    ;   (list) - 位置当前指向的列表
    let((l_parsed)
        l_parsed = errset(_JsonDecode(t_json) nil)
        unless(l_parsed && car(l_parsed) && _JsonMapP(car(l_parsed))
            error("ycSkillConnect::LocValue: invalid location JSON")
        )
        ; 位置来自客户端同一活引用；表达式字符串不携带服务端会话 ID，解析时不校验会话。
        _ListLocationValue(car(l_parsed) "")
    )
)


procedure(_ListCell(g_list n_i "gx")  ; -> list
    ; 取 Python 风格下标对应的 cons 节点并检查范围。
    ;
    ; 非负下标直接用 nthcdr 定位，避免先调用 O(n) 的 length；负下标
    ; 仍需要 length 从尾部换算。返回的是 cons 节点本身，元素的 car
    ; 为 nil 时也不会和“越界/结束”混淆。
    ;
    ; **参数**
    ;   g_list  (list) - 目标列表
    ;   n_i     (int)  - 可能为负的索引
    ;
    ; **返回**
    ;   (list) - 目标 cons 节点
    let((g_cell)
        n_i = fix(n_i)
        when(n_i < 0 n_i = length(g_list) + n_i)
        unless(n_i >= 0
            error("INDEX_ERROR: index out of range")
        )
        g_cell = nthcdr(n_i g_list)
        unless(g_cell
            error("INDEX_ERROR: index out of range")
        )
        g_cell
    )
)


procedure(_ListIndex(g_list n_i "gx")  ; -> int
    ; 把 Python 风格索引规范化为 0 起下标并检查范围。
    ;
    ; **参数**
    ;   g_list  (list) - 目标列表
    ;   n_i     (int)  - 可能为负的索引
    ;
    ; **返回**
    ;   (int) - 规范化后的索引
    n_i = fix(n_i)
    when(n_i < 0 n_i = length(g_list) + n_i)
    unless(n_i >= 0 && nthcdr(n_i g_list)
        error("INDEX_ERROR: index out of range")
    )
    n_i
)


procedure(_SliceNormalize(g_list g_start g_stop g_step "gggg")  ; -> list
    ; 按 Python slice.indices(length) 语义归一化原始切片参数。
    ;
    ; **参数**
    ;   g_list   (list)      - 目标列表
    ;   g_start  (int|nil)   - 原始起点；nil 表示省略
    ;   g_stop   (int|nil)   - 原始终点；nil 表示省略
    ;   g_step   (int|nil)   - 原始步长；nil 表示 1
    ;
    ; **返回**
    ;   (list) - (start stop step) 的规范整数三元组
    let((n_len n_start n_stop n_step)
        n_len = length(g_list)
        when(null(g_step) g_step = 1)
        n_step = fix(g_step)
        when(n_step == 0
            error("VALUE_ERROR: slice step cannot be zero")
        )
        if(n_step > 0
        then
            if(null(g_start)
            then
                n_start = 0
            else
                n_start = fix(g_start)
                when(n_start < 0 n_start = n_len + n_start)
                when(n_start < 0 n_start = 0)
                when(n_start > n_len n_start = n_len)
            )
            if(null(g_stop)
            then
                n_stop = n_len
            else
                n_stop = fix(g_stop)
                when(n_stop < 0 n_stop = n_len + n_stop)
                when(n_stop < 0 n_stop = 0)
                when(n_stop > n_len n_stop = n_len)
            )
        else
            if(null(g_start)
            then
                n_start = n_len - 1
            else
                n_start = fix(g_start)
                when(n_start < 0 n_start = n_len + n_start)
                when(n_start < 0 n_start = -1)
                when(n_start >= n_len n_start = n_len - 1)
            )
            if(null(g_stop)
            then
                n_stop = -1
            else
                n_stop = fix(g_stop)
                when(n_stop < 0 n_stop = n_len + n_stop)
                when(n_stop < 0 n_stop = -1)
                when(n_stop >= n_len n_stop = n_len - 1)
            )
        )
        list(n_start n_stop n_step)
    )
)


procedure(_SliceRead(g_list g_start g_stop g_step "gggg")  ; -> list
    ; 为读切片选择归一化方式：正向且边界非负时可延迟计算 length。
    ;
    ; **参数**
    ;   g_list   (list)      - 目标列表
    ;   g_start  (int|nil)   - 原始起点；nil 表示省略
    ;   g_stop   (int|nil)   - 原始终点；nil 表示省略
    ;   g_step   (int|nil)   - 原始步长；nil 表示 1
    ;
    ; **返回**
    ;   (list) - (start stop step)，快速路径下 stop 可为 nil
    let((n_step)
        when(null(g_step) g_step = 1)
        n_step = fix(g_step)
        when(n_step == 0
            error("VALUE_ERROR: slice step cannot be zero")
        )
        if(n_step > 0
            && (null(g_start) || (numberp(g_start) && g_start >= 0))
            && (null(g_stop) || (numberp(g_stop) && g_stop >= 0))
        then
            list(
                if(null(g_start) 0 fix(g_start))
                if(null(g_stop) nil fix(g_stop))
                n_step
            )
        else
            _SliceNormalize(g_list g_start g_stop g_step)
        )
    )
)


procedure(_ListSlice(g_list g_start g_stop g_step "gggg")  ; -> list
    ; 按 Python 切片语义从 SKILL 列表生成结果。
    ;
    ; **参数**
    ;   g_list   (list)      - 目标列表
    ;   g_start  (int|nil)   - 原始起点；nil 表示省略
    ;   g_stop   (int|nil)   - 原始终点；nil 表示省略
    ;   g_step   (int|nil)   - 原始步长；nil 表示 1
    ;
    ; **返回**
    ;   (list) - 切片结果；空结果为 nil
    let((l_bounds n_start n_stop n_step n_pos n_abs g_rest n_step_i l_out)
        l_bounds = _SliceRead(g_list g_start g_stop g_step)
        n_start = car(l_bounds)
        n_stop = cadr(l_bounds)
        n_step = caddr(l_bounds)
        if(n_step > 0
        then
            g_rest = nthcdr(n_start g_list)
            n_pos = n_start
            while(g_rest && (null(n_stop) || n_pos < n_stop)
                l_out = tconc(l_out car(g_rest))
                n_step_i = 0
                while(g_rest && n_step_i < n_step
                    g_rest = cdr(g_rest)
                    n_step_i++
                )
                n_pos = n_pos + n_step
            )
            car(l_out)
        else
            n_abs = abs(n_step)
            g_rest = g_list
            n_pos = 0
            while(g_rest && n_pos <= n_start
                when(
                    n_pos > n_stop
                    && remainder(n_start - n_pos n_abs) == 0
                    l_out = tconc(l_out car(g_rest))
                )
                g_rest = cdr(g_rest)
                n_pos++
            )
            if(l_out reverse(car(l_out)) nil)
        )
    )
)


procedure(_ListTake(g_list n_limit "gx")  ; -> list
    ; 从列表头取出至多 n_limit 个元素，返回 (剩余尾指针 元素页)。
    ;
    ; **参数**
    ;   g_list   (list) - 当前迭代剩余链表
    ;   n_limit  (int)  - 本页最多取出的元素数
    ;
    ; **返回**
    ;   (list) - (剩余 cons 指针 / nil, 元素页列表 / nil)
    let((g_rest l_page)
        n_limit = fix(n_limit)
        when(n_limit < 0 n_limit = 0)
        g_rest = g_list
        while(g_rest && n_limit > 0
            l_page = tconc(l_page car(g_rest))
            g_rest = cdr(g_rest)
            n_limit--
        )
        list(g_rest car(l_page))
    )
)


procedure(_WireSize(g_value n_inline n_cap "gxx")  ; -> int
    ; 估算 `_Wire` 输出字节数；不创建任何引用，可用 n_cap 提前截断。
    ;
    ; **参数**
    ;   g_value    (any) - 待估算值
    ;   n_inline   (int) - 内联嵌套列表层数
    ;   n_cap      (int) - 上限；>0 时估算超过即返回 n_cap+1
    ;
    ; **返回**
    ;   (int) - 估算字节数
    let((n_size n_used n_left)
        cond(
            (null(g_value)
                if(n_inline > 0 2 96)
            )
            ((g_value == t) 12)
            ((g_value == _ycSkillConnectFalse) 17)
            ((g_value == _ycSkillConnectUnbound) 14)
            (numberp(g_value) 32)
            (stringp(g_value)
                length(ycJson::Encode(g_value))
            )
            (symbolp(g_value)
                length(symbolToString(g_value)) + 24
            )
            (listp(g_value)
                if(n_inline > 0
                then
                    prog(nil
                        return(
                            let((l_stop)
                                n_used = 2
                                foreach(g_item g_value
                                    n_left = if(n_cap > 0 max(1 n_cap - n_used) 0)
                                    n_used = n_used + _WireSize(g_item n_inline - 1 n_left) + 1
                                    when(n_cap > 0 && n_used > n_cap
                                        return(n_cap + 1)
                                    )
                                )
                                n_used
                            )
                        )
                    )
                else
                    96
                )
            )
            ((g_value == ycCodec::Null) 4)
            ((g_value == ycCodec::True) 12)
            ((g_value == ycCodec::False) 17)
            (t 96)
        )
    )
)


procedure(_ListTakeBudget(g_list n_limit n_budget n_inline "gxxx")  ; -> list
    ; 按条数上限与字节预算从游标取下一页，不消费未装入的项。
    ;
    ; **参数**
    ;   g_list     (list) - 当前迭代剩余链表
    ;   n_limit    (int)  - 本页最多装入元素数
    ;   n_budget   (int)  - 本页字节预算；<=0 表示不限字节
    ;   n_inline   (int)  - 估算时的嵌套内联层数
    ;
    ; **返回**
    ;   (list) - (剩余 cons 指针 / nil, 元素页列表 / nil, 是否还有更多 0/1)
    let((g_rest l_page n_used n_count n_size n_cap b_stop)
        n_limit = fix(n_limit)
        n_budget = fix(n_budget)
        n_inline = fix(n_inline)
        when(n_limit < 0 n_limit = 0)
        g_rest = g_list
        n_used = 2
        n_count = 0
        while(g_rest && !b_stop && n_count < n_limit
            if(n_budget > 0
            then
                n_cap = max(1 n_budget - n_used)
                n_size = _WireSize(car(g_rest) n_inline n_cap)
                if(n_count > 0 && n_used + n_size + 1 > n_budget
                then
                    b_stop = t
                else
                    l_page = tconc(l_page car(g_rest))
                    g_rest = cdr(g_rest)
                    n_count++
                    n_used = n_used + n_size + 1
                )
            else
                l_page = tconc(l_page car(g_rest))
                g_rest = cdr(g_rest)
                n_count++
            )
        )
        list(g_rest car(l_page) if(g_rest 1 0))
    )
)


procedure(_ListStore(g_loc g_ref t_session g_value "ggtg")  ; -> t
    ; 把新的列表值写回位置或槽位。
    ;
    ; **参数**
    ;   g_loc      (table|nil) - 位置描述；nil 时写回 `g_ref` 槽位
    ;   g_ref      (list|nil)  - `_RefGet` 返回的槽位条目
    ;   t_session  (str)       - 会话 ID
    ;   g_value    (any)       - 新值
    ;
    ; **返回**
    ;   (t) - 写入完成
    let((t_kind t_namespace t_name t_ref t_key g_parent_loc t_symbol g_table g_key n_i g_parent)
        if(!g_loc
        then
            when(g_ref setcar(cadr(g_ref) g_value))
            t
        else
            t_kind = _Field(g_loc "kind")
            t_namespace = _Field(g_loc "namespace")
            when(t_namespace == nil || t_namespace == "" t_namespace = "IL")
            t_name = _Field(g_loc "name")
            t_ref = _Field(g_loc "ref")
            t_key = _Field(g_loc "key")
            g_parent_loc = _Field(g_loc "parent")
            case(t_kind
                ("variable"
                    unless(_OpVarNameOk(t_name)
                        error("ycSkillConnect::_ListStore: invalid variable name")
                    )
                    when(t_namespace != "" && !_OpNamespaceNameOk(t_namespace)
                        error("ycSkillConnect::_ListStore: invalid namespace")
                    )
                    _ycSkillConnectListStore = g_value
                    evalstring(if(
                        t_namespace != ""
                        lsprintf(
                            "%s:::%s = ycSkillConnect:::_ycSkillConnectListStore"
                            t_namespace
                            t_name
                        )
                        lsprintf(
                            "%s = ycSkillConnect:::_ycSkillConnectListStore"
                            t_name
                        )
                    ))
                    t
                )
                ("table"
                    g_ref = _RefGet(t_ref t_session t)
                    unless(g_ref
                        error("ycSkillConnect::_ListStore: table reference is invalid")
                    )
                    g_table = _RefValue(t_ref g_ref)
                    g_key = _ToSkill(t_key t_session)
                    g_table[g_key] = g_value
                    t
                )
                ("plist"
                    t_symbol = if(
                        t_namespace != ""
                        findSymbol(t_name ?namespace t_namespace)
                        stringToSymbol(t_name)
                    )
                    unless(t_symbol
                        error("ycSkillConnect::_ListStore: plist symbol is invalid")
                    )
                    putprop(
                        t_symbol
                        g_value
                        _ToSkill(t_key t_session)
                    )
                    t
                )
                ("dpl"
                    when(t_namespace == "" t_namespace = nil)
                    g_table = _DplValue(t_name t_namespace)
                    unless(g_table
                        error("ycSkillConnect::_ListStore: DPL is invalid")
                    )
                    putprop(
                        g_table
                        g_value
                        _ToSkill(t_key t_session)
                    )
                    t
                )
                ("attr"
                    unless(_OpAttrNameOk(t_name)
                        error("ycSkillConnect::_ListStore: invalid attribute name")
                    )
                    g_ref = _RefGet(t_ref t_session t)
                    unless(g_ref
                        error("ycSkillConnect::_ListStore: object reference is invalid")
                    )
                    _ycSkillConnectObj = _RefValue(t_ref g_ref)
                    _ycSkillConnectListStore = g_value
                    evalstring(lsprintf(
                        "ycSkillConnect:::_ycSkillConnectObj->%s = ycSkillConnect:::_ycSkillConnectListStore"
                        t_name
                    ))
                    t
                )
                ("db"
                    unless(_OpAttrNameOk(t_name)
                        error("ycSkillConnect::_ListStore: invalid db attribute name")
                    )
                    g_ref = _RefGet(t_ref t_session t)
                    unless(g_ref
                        error("ycSkillConnect::_ListStore: object reference is invalid")
                    )
                    _ycSkillConnectObj = _RefValue(t_ref g_ref)
                    _ycSkillConnectListStore = g_value
                    evalstring(lsprintf(
                        "ycSkillConnect:::_ycSkillConnectObj~>%s = ycSkillConnect:::_ycSkillConnectListStore"
                        t_name
                    ))
                    t
                )
                ("index"
                    if(g_parent_loc && _JsonMapP(g_parent_loc)
                    then
                        g_parent = _ListLocationValue(g_parent_loc t_session)
                    else
                        g_ref = _RefGet(t_ref t_session t)
                        unless(g_ref
                            error("ycSkillConnect::_ListStore: list reference is invalid")
                        )
                        g_parent = _RefValue(t_ref g_ref)
                    )
                    n_i = fix(_Field(g_loc "index"))
                    when(n_i < 0 n_i = length(g_parent) + n_i)
                    unless(n_i >= 0 && n_i < length(g_parent)
                        error("INDEX_ERROR: index out of range")
                    )
                    setcar(nthcdr(n_i g_parent) g_value)
                    t
                )
                (t
                    error("ycSkillConnect::_ListStore: unknown location kind")
                )
            )
        )
    )
)


procedure(_ListReplace(g_list l_values "gl")  ; -> t
    ; 原地改写一条非空链表的元素，保留原头 cons 身份。
    ;
    ; **参数**
    ;   g_list    (list) - 非空的目标链表
    ;   l_values  (list) - 新的元素列表；不能为空
    ;
    ; **返回**
    ;   (t) - 改写完成
    unless(g_list && l_values
        error("ycSkillConnect::_ListReplace: empty result cannot replace a list in place")
    )
    let((g_cell g_prev l_rest)
        g_cell = g_list
        l_rest = l_values
        while(g_cell && l_rest
            setcar(g_cell car(l_rest))
            g_prev = g_cell
            g_cell = cdr(g_cell)
            l_rest = cdr(l_rest)
        )
        if(l_rest
        then
            while(l_rest
                setcdr(g_prev cons(car(l_rest) nil))
                g_prev = cdr(g_prev)
                l_rest = cdr(l_rest)
            )
        else
            setcdr(g_prev nil)
        )
        t
    )
)


procedure(_ListCommit(g_current g_new g_loc g_ref t_session "ggggt")  ; -> t
    ; 提交列表修改：非空链表原地改写，空链表只能写回槽位。
    ;
    ; **参数**
    ;   g_current  (list|nil) - 修改前的链表对象
    ;   g_new      (list|nil) - 修改后的值
    ;   g_loc      (table|nil) - 位置描述
    ;   g_ref      (list|nil)  - 引用槽位条目
    ;   t_session  (str)       - 会话 ID
    ;
    ; **返回**
    ;   (t) - 提交完成
    if(g_current
    then
        when(null(g_new)
            error("VALUE_ERROR: operation would empty the list; assign a new list instead")
        )
        _ListReplace(g_current g_new)
    else
        _ListStore(g_loc g_ref t_session g_new)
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


procedure(_NewXfer(t_kind g_value t_session \@optional n_inline(0) "tgtx")  ; -> str
    ; 为一个大数据建立传输游标。
    ;
    ; **参数**
    ;   t_kind     (str) - list / string / table
    ;   g_value    (any) - 待传输值
    ;   t_session  (str) - 会话 ID
    ;   n_inline   (int) - 内联嵌套列表的层数
    ;
    ; **返回**
    ;   (str) - 传输 ID
    let((t_id g_entry tbl)
        _CleanXfers()
        t_id = _NextId("t")
        g_entry = makeTable("ycSkillConnectXfer" nil)
        g_entry["kind"] = t_kind
        g_entry["session"] = t_session
        g_entry["seq"] = 0
        g_entry["created"] = _Now()
        g_entry["inline"] = n_inline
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


procedure(_TableKeySame(g_a g_b "gg")  ; -> t | nil
    ; 按 SKILL table 的 key 语义比较两个 key。
    ;
    ; **参数**
    ;   g_a  (any) - 第一个 key
    ;   g_b  (any) - 第二个 key
    ;
    ; **返回**
    ;   (t|nil) - 相同为 t
    cond(
        (and(fixp(g_a) fixp(g_b) g_a == g_b) t)
        (and(floatp(g_a) floatp(g_b) g_a == g_b) t)
        (and(numberp(g_a) numberp(g_b)) nil)
        (and(stringp(g_a) stringp(g_b) g_a == g_b) t)
        (and(listp(g_a) listp(g_b) equal(g_a g_b)) t)
        (eq(g_a g_b) t)
        (t nil)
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
            when(_TableKeySame(g_item g_key) b_found = t)
        )
        b_found
    )
)


procedure(_TableValue(g_table g_key "gg")  ; -> any
    ; 读取 table 的 key/default 值。
    ;
    ; **参数**
    ;   g_table  (table) - 目标表
    ;   g_key    (any)   - 待查 key
    ;
    ; **返回**
    ;   (any) - key 值或 table 默认值；无默认值且缺键时为 unbound 符号
    ;
    ; unbound 是 SKILL 的缺省哨兵，不能折成 nil，否则 Python 侧会把
    ; “无默认值”误读成“值是空列表”；它又无法存入变量，改用独立哨兵承载。
    let((g_result)
        g_result = errset(g_table[g_key] nil)
        when(g_result
            if(car(g_result) == 'unbound
                _ycSkillConnectUnbound
                car(g_result)
            )
        )
    )
)


procedure(_DplExists(t_name g_namespace "tg")  ; -> t | nil
    ; 判断 DPL 变量是否存在。
    ;
    ; **参数**
    ;   t_name       (str) - 变量名
    ;   g_namespace  (str|nil) - namespace；nil/空串表示默认 IL
    ;
    ; **返回**
    ;   (t|nil) - 变量已绑定为 t
    let((t_symbol)
        g_namespace = if(g_namespace && g_namespace != "" g_namespace "IL")
        t_symbol = findSymbol(t_name ?namespace g_namespace)
        t_symbol && boundp(t_symbol)
    )
)


procedure(_DplValue(t_name g_namespace "tg")  ; -> list | nil
    ; 读取 DPL 变量；不存在或不是 DPL 结构时返回 nil。
    ;
    ; **参数**
    ;   t_name       (str) - 变量名
    ;   g_namespace  (str|nil) - namespace；nil/空串表示默认 IL
    ;
    ; **返回**
    ;   (list|nil) - `(head key value ...)`；无效时为 nil
    let((t_symbol g_result g_value b_valid)
        g_namespace = if(g_namespace && g_namespace != "" g_namespace "IL")
        t_symbol = findSymbol(t_name ?namespace g_namespace)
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


procedure(_DplKey(g_key "g")  ; -> any
    ; 把 DPL 字符串 key 归一为 symbol；其他类型原样返回。
    ;
    ; **参数**
    ;   g_key  (any) - DPL 属性 key
    ;
    ; **返回**
    ;   (any) - symbol 或其他原值
    if(stringp(g_key) stringToSymbol(g_key) g_key)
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
        g_key = _DplKey(g_key)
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
    remove(t_id _ListXfers)
    remove(t_id _StringXfers)
    remove(t_id _TableXfers)
    t
)


procedure(_XferWire(g_value t_session \@optional n_inline(0) g_force(nil) "gtxg")  ; -> str
    ; 为大元素建立传输并返回 `$xfer` 占位符。
    ;
    ; **参数**
    ;   g_value    (any) - 大元素
    ;   t_session  (str) - 会话 ID
    ;   n_inline   (int) - 嵌套列表内联深度；>0 时大列表也走递归分块
    ;   g_force    (any) - 非 nil 时列表即使内联深度为 0 也走分块传输
    ;
    ; **返回**
    ;   (str) - JSON `$xfer` 片段
    let((t_kind t_id g_entry)
        t_kind = _ValueKind(g_value)
        if(t_kind == "list"
        then
            if(n_inline > 0 || g_force
            then
                t_id = _NewXfer("list" g_value t_session n_inline)
                g_entry = _XferFind(t_id)
                lsprintf("{\"$xfer\":%s,\"kind\":\"list\",\"total\":%d}"
                    ycJson::Encode(t_id)
                    cadr(g_entry)["total"]
                )
            else
                _NewListRef(g_value t_session)
            )
        else
            if(t_kind == "other"
            then
                _NewRef(g_value t_session)
            else
                t_id = _NewXfer(t_kind g_value t_session)
                g_entry = _XferFind(t_id)
                lsprintf("{\"$xfer\":%s,\"kind\":%s,\"total\":%d}"
                    ycJson::Encode(t_id)
                    ycJson::Encode(t_kind)
                    cadr(g_entry)["total"]
                )
            )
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
        n_budget = _ChunkFor(g_entry["session"])
        n_used = 2
        while(g_entry["rest"] && !b_stop && n_used < n_budget
            g_item = car(g_entry["rest"])
            s = _Wire(
                g_item
                g_entry["session"]
                n_budget - n_used - 1
                g_entry["inline"]
            )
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
                    s = _XferWire(
                        g_item
                        g_entry["session"]
                        if(g_entry["inline"] > 1 g_entry["inline"] - 1 0)
                        t
                    )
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
            n_len = min(_ChunkFor(g_entry["session"]) length(t_text) - n_pos + 1)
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
        n_budget = _ChunkFor(g_entry["session"])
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
            remove(t_id _ArgTemps)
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
            remove(t_id _ArgTemps)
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
        when(t_oldest remove(t_oldest _ArgTemps))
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
        foreach(t_id _ListRefs
            g_entry = _ListRefs[t_id]
            when(g_entry && car(g_entry) == t_session
                l_ids = tconc(l_ids t_id)
            )
        )
        foreach(t_id _IterRefs
            g_entry = _IterRefs[t_id]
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
        remove(t_session _ycSkillConnectInlineBySession)
        remove(t_session _ycSkillConnectChunkBySession)
        t
    )
)


procedure(_ReleaseAll()  ; -> t
    ; 清空所有会话的引用、传输、大参数，以及 Agent 缓存与暂存状态。
    ;
    ; Agent 退出后旧会话建立的引用都已失效；整体换新表而不是逐条删除，
    ; 避免大表遍历，也避免旧数据滞留到下一次 Start。
    ;
    ; **返回**
    ;   (t) - 清理完成
    _DbRefs = makeTable("ycSkillConnectDbRefs" nil)
    _PortRefs = makeTable("ycSkillConnectPortRefs" nil)
    _WinRefs = makeTable("ycSkillConnectWinRefs" nil)
    _TableRefs = makeTable("ycSkillConnectTableRefs" nil)
    _ListRefs = makeTable("ycSkillConnectListRefs" nil)
    _IterRefs = makeTable("ycSkillConnectIterRefs" nil)
    _OtherRefs = makeTable("ycSkillConnectOtherRefs" nil)
    _RefTableList = list(_DbRefs _PortRefs _WinRefs _TableRefs _ListRefs _IterRefs _OtherRefs)
    _ListXfers = makeTable("ycSkillConnectListXfers" nil)
    _StringXfers = makeTable("ycSkillConnectStringXfers" nil)
    _TableXfers = makeTable("ycSkillConnectTableXfers" nil)
    _ArgTemps = makeTable("ycSkillConnectArgTemps" nil)
    _ycSkillConnectInlineBySession = makeTable("ycSkillConnectInlineBySession" nil)
    _ycSkillConnectChunkBySession = makeTable("ycSkillConnectChunkBySession" nil)
    _ycSkillConnectXfers = 0
    _ycSkillConnectUsedArgs = nil
    _ycSkillConnectListStore = nil
    _ycSkillConnectErrRequest = nil
    ; 调用与状态查询的暂存变量也可能指向最后一次操作的对象，一并断开。
    _ycSkillConnectObj = nil
    _ycSkillConnectArgs = nil
    _ycSkillConnectArgsTail = nil
    _ycSkillConnectStatusId = nil
    _ycSkillConnectStatusReply = nil
    ; HELLO 缓存描述的是上一个 Agent，启动新 Agent 前必须失效。
    _ycSkillConnectHello = nil
    t
)
    )
    unuseNamespace("ycSkillConnect")
)

; END
