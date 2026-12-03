useNamespace("ycSkillConnect")

; 重新加载时保留旧 Agent 的句柄，避免同一 CIW 里留下无法管理的孤儿进程。
unless(boundp('_ycSkillConnectJob)
    _ycSkillConnectJob = nil
)
unless(boundp('_ycSkillConnectHello)
    _ycSkillConnectHello = nil
)
unless(boundp('_ycSkillConnectDefaultCode)
    _ycSkillConnectDefaultCode = nil
)
_ycSkillConnectScript = nil


procedure(_SendLine(t_line "t")  ; -> t
    ; 向 Agent 写一行控制消息。
    ;
    ; **参数**
    ;   t_line  (str) - 不含换行的控制行
    ;
    ; **返回**
    ;   (t) - 写入完成
    unless(_ycSkillConnectJob
        error("skill-connect: agent job is not running")
    )
    _ycSkillConnectJob->send("%s" t_line)
)


procedure(_AfterSpaces(t_line n_count "tx")  ; -> str
    ; 取第 n 个空格之后的原文，避免解析 JSON 内部的空格。
    ;
    ; **参数**
    ;   t_line   (str) - 控制行
    ;   n_count  (int) - 空格数
    ;
    ; **返回**
    ;   (str) - 剩余原文；不足 n 个空格时返回空串
    let((n_len n_pos n_seen t_char)
        n_len = length(t_line)
        n_pos = 1
        n_seen = 0
        while(n_pos <= n_len && n_seen < n_count
            t_char = substring(t_line n_pos 1)
            when(t_char == " "
                n_seen++
            )
            n_pos++
        )
        if(n_seen < n_count || n_len < n_pos
        then
            ""
        else
            substring(t_line n_pos n_len - n_pos + 1)
        )
    )
)


procedure(_OnHello(t_json "t")  ; -> t
    ; 处理 Agent 的 HELLO 并打印实例信息。
    ;
    ; **参数**
    ;   t_json  (str) - HELLO JSON
    ;
    ; **返回**
    ;   (t) - 处理完成
    let((g_hello)
        g_hello = errset(ycJson::Decode(t_json) nil)
        unless(g_hello && car(g_hello) && tablep(car(g_hello))
            error("skill-connect: cannot decode agent HELLO")
        )
        _ycSkillConnectHello = car(g_hello)
        ; 记住本 Virtuoso 的默认 code：首次由 Agent 随机生成，后续 Start 复用。
        when(_ycSkillConnectHello["code"]
            _ycSkillConnectDefaultCode = _ycSkillConnectHello["code"]
        )
        printf("[skill-connect] instance ready\n")
        printf("  code  : %s\n" _ycSkillConnectHello["instance"])
        printf("  label : %s\n" _ycSkillConnectHello["label"])
        printf("  pid   : %A\n" _ycSkillConnectHello["pid"])
        printf("  dir   : %s\n" _ycSkillConnectHello["workdir"])
        t
    )
)


procedure(_HandleLine(t_line "t")  ; -> t
    ; 分派 Agent 的一行控制消息。
    ;
    ; **参数**
    ;   t_line  (str) - 原始行（可含行尾换行）
    ;
    ; **返回**
    ;   (t) - 处理完成
    let((t_body l_parts t_kind t_request t_deadline)
        t_body = pcreReplace(pcreCompile("[\r\n]+$") t_line "" 0)
        l_parts = parseString(t_body " ")
        t_kind = car(l_parts)
        cond(
            (t_kind == "HELLO"
                _OnHello(_AfterSpaces(t_body 1))
            )
            (t_kind == "EXEC"
                t_request = nth(1 l_parts)
                t_deadline = nth(2 l_parts)
                _Exec(t_request t_deadline _AfterSpaces(t_body 3))
            )
            (t_kind == "OP"
                t_request = nth(1 l_parts)
                t_deadline = nth(2 l_parts)
                _Op(t_request t_deadline _AfterSpaces(t_body 3))
            )
            (t_kind == "PING"
                _SendLine(strcat("PONG " _AfterSpaces(t_body 1)))
            )
            (t_kind == "INLINE"
                _SetInline(nth(1 l_parts) nth(2 l_parts))
            )
            (t_kind == "XFER_NEXT"
                _XferNext(nth(1 l_parts) nth(2 l_parts))
            )
            (t_kind == "CANCEL_XFER"
                _DropXfer(_AfterSpaces(t_body 1))
            )
            (t_kind == "ARG_BEGIN"
                _ArgBegin(
                    nth(1 l_parts)
                    nth(2 l_parts)
                    nth(3 l_parts)
                    nth(4 l_parts)
                )
            )
            (t_kind == "ARG_CHUNK"
                _ArgChunk(
                    nth(1 l_parts)
                    nth(2 l_parts)
                    _AfterSpaces(t_body 4)
                    nth(3 l_parts)
                )
            )
            (t_kind == "ARG_END"
                _ArgEnd(nth(1 l_parts) nth(2 l_parts))
            )
            (t_kind == "RELEASE"
                _ReleaseRef(nth(1 l_parts) nth(2 l_parts))
            )
            (t_kind == "RELEASE_SESSION"
                _ReleaseSession(_AfterSpaces(t_body 1))
            )
            (t nil)
        )
        t
    )
)


procedure(_CiwPid()  ; -> str
    ; 取当前 Virtuoso 的 PID，作为 Agent 的父进程标记。
    ;
    ; **返回**
    ;   (str) - 十进制 PID；取不到时为 "0"
    let((pid_result)
        pid_result = errset(ipcGetPid() nil)
        if(pid_result && car(pid_result)
            sprintf(nil "%d" car(pid_result))
            "0"
        )
    )
)


procedure(_NewDefaultCode()  ; -> str
    ; 生成 8 位实例 code；字符集避开 I/O/0/1，降低人工抄写歧义。
    ;
    ; **返回**
    ;   (str) - 8 位 code
    let((alphabet code seed value)
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        code = ""
        seed = remainder(_Now() + atoi(_CiwPid()) 1000003)
        for(i 1 8
            value = car(errset(random() nil))
            unless(fixp(value) value = 0)
            when(value < 0 value = 0 - value)
            value = remainder(value + seed + i 32)
            code = strcat(code substring(alphabet value + 1 1))
        )
        code
    )
)


procedure(DefaultCode()  ; -> str
    ; 返回本 CIW 的默认实例 code；尚未生成时生成但不启动 Agent。
    ; 需要自定义时把它传给 Start(?code "...")，并会成为新的默认值。
    ;
    ; **返回**
    ;   (str) - 8 位实例 code
    unless(_ycSkillConnectDefaultCode
        _ycSkillConnectDefaultCode = _NewDefaultCode()
    )
    _ycSkillConnectDefaultCode
)


procedure(_Start(l_args "l")  ; -> AsyncJob
    ; 启动 Agent；已有活动任务时先终止旧 Agent。
    ;
    ; **参数**
    ;   l_args  (list) - 完整命令参数列表（sh、脚本路径及 Agent 参数）
    ;
    ; **返回**
    ;   (AsyncJob) - 已启动的 Agent 任务
    when(_ycSkillConnectJob && _ycSkillConnectJob->state() == 'active
        _ycSkillConnectJob->kill()
    )
    _ycSkillConnectJob = apply('ycSubProcess::CreateJob l_args)
    _ycSkillConnectJob->callback->stdoutLine = lambda((g_job g_line "gg")
        _HandleLine(g_line)
    )
    _ycSkillConnectJob->callback->stderrLine = lambda((g_job g_line "gg")
        printf("[skill-connect] agent: %s\n" g_line)
    )
    _ycSkillConnectJob->callback->post = lambda((g_job g_data "gg")
        _ycSkillConnectHello = nil
        printf("[skill-connect] agent exited\n")
    )
    _ycSkillConnectJob->start()
)


procedure(Start(\@key (script nil) (label nil) (code nil) (transport nil) (runtime nil) "ggggg")  ; -> AsyncJob
    ; 显式启动当前 CIW 的 Agent。
    ; 重复调用不会自动重启；需要换参数时先调用 Stop()。
    ;
    ; **参数**
    ;   ?script     (str|nil) - run-agent.sh 路径；默认取 SKILL_CONNECT_AGENT_SCRIPT 或安装目录
    ;   ?label      (str|nil) - 实例标签；默认 <cwd>#<ciw-pid>
    ;   ?code       (str|nil) - 实例 code；省略时用 DefaultCode() 的默认值
    ;   ?transport  (str|nil) - unix 或 tcp；默认 unix
    ;   ?runtime    (str|nil) - runtime 目录绝对路径；默认由 Agent 决定
    ;
    ; **返回**
    ;   (AsyncJob) - 已启动的 Agent 任务
    let((script_path bare args)
        when(_ycSkillConnectJob && _ycSkillConnectJob->state() == 'active
            error("ycSkillConnect::Start: agent is already running; call ycSkillConnect::Stop() first")
        )
        script_path = if(script script _ycSkillConnectScript)
        unless(script_path && script_path != "" && isFile(script_path)
            error("ycSkillConnect::Start: run-agent.sh not found at %A" script_path)
        )
        when(transport && !member(transport list("unix" "tcp"))
            error("ycSkillConnect::Start: transport must be \"unix\" or \"tcp\"")
        )
        when(code
            bare = pcreReplace(pcreCompile("-") code "" 0)
            unless(pcreMatchp("^[A-Za-z0-9]{4,16}$" bare)
                error("ycSkillConnect::Start: code must be 4-16 letters or digits (hyphens allowed)")
            )
            _ycSkillConnectDefaultCode = code
        )
        unless(code
            code = _ycSkillConnectDefaultCode
        )
        args = tconc(nil "sh")
        args = tconc(args script_path)
        args = tconc(args "--ciw-pid")
        args = tconc(args _CiwPid())
        when(transport
            args = tconc(args "--transport")
            args = tconc(args transport)
        )
        when(runtime
            args = tconc(args "--runtime-dir")
            args = tconc(args runtime)
        )
        when(label
            args = tconc(args "--label")
            args = tconc(args label)
        )
        when(code
            args = tconc(args "--code")
            args = tconc(args code)
        )
        _Start(car(args))
    )
)


procedure(Stop()  ; -> t
    ; 停止当前 CIW 的 Agent。
    ; 先请求 Agent 自行清理；1 秒内没退出才强制终止。
    ;
    ; **返回**
    ;   (t) - 停止完成；没有运行中的 Agent 时也返回 t
    when(_ycSkillConnectJob && _ycSkillConnectJob->state() == 'active
        errset(_SendLine("SHUTDOWN") nil)
        errset(_ycSkillConnectJob->wait(1) nil)
        when(_ycSkillConnectJob->state() == 'active
            _ycSkillConnectJob->kill()
        )
    )
    _ycSkillConnectJob = nil
    _ycSkillConnectHello = nil
    t
)


let((self_path script_dir script_path)
    script_path = getShellEnvVar("SKILL_CONNECT_AGENT_SCRIPT")
    unless(script_path && script_path != ""
        self_path = get_filename(piport)
        unless(pcreMatchp("/" self_path)
            self_path = strcat("./" self_path)
        )
        script_dir = pcreReplace(pcreCompile("(?<=/)[^/]+/*$") self_path "" 0)
        script_path = strcat(script_dir "../../run-agent.sh")
    )
    _ycSkillConnectScript = script_path
)
printf("[skill-connect] loaded; run ycSkillConnect::Start() to start the agent\n")

