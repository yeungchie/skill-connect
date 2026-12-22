useNamespace("ycSkillConnect")
unwindProtect(
    progn(

; CurrentFile 只在加载期间可用；在文件最前面取一次，供默认脚本路径推断。
_ycSkillConnectFile = ycPathLib::CurrentFile()->absolute()

; 重新加载时保留旧 Agent 的句柄，避免同一 CIW 里留下无法管理的孤儿进程。
unless(boundp('_ycSkillConnectJob)
    _ycSkillConnectJob = nil
)
unless(boundp('_ycSkillConnectHello)
    _ycSkillConnectHello = nil
)
unless(boundp('_ycSkillConnectLogCode)
    _ycSkillConnectLogCode = nil
)
unless(boundp('_ycSkillConnectStatusId)
    _ycSkillConnectStatusId = nil
)
unless(boundp('_ycSkillConnectStatusReply)
    _ycSkillConnectStatusReply = nil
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


procedure(_JsonBool(g_value "g")  ; -> t | nil
    ; 把 JSON 解码的布尔/空值哨兵折算为 SKILL 的 t/nil。
    ;
    ; **参数**
    ;   g_value  (any) - JSON 解码值
    ;
    ; **返回**
    ;   (t|nil) - 折算结果
    cond(
        (g_value == ycCodec:::True t)
        (g_value == ycCodec:::False nil)
        (g_value == ycCodec:::Null nil)
        (t g_value)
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
        g_hello = errset(_JsonDecode(t_json) nil)
        unless(g_hello && car(g_hello) && _JsonMapP(car(g_hello))
            error("skill-connect: cannot decode agent HELLO")
        )
        _ycSkillConnectHello = car(g_hello)
        _ycSkillConnectLogCode = _JsonBool(if(
            _Field(_ycSkillConnectHello "log_code") == nil
            nil
            _Field(_ycSkillConnectHello "log_code")
        ))
        printf("[skill-connect] instance ready\n")
        printf("  code  : %s\n" _Field(_ycSkillConnectHello "instance"))
        printf("  label : %s\n" _Field(_ycSkillConnectHello "label"))
        printf("  pid   : %A\n" _Field(_ycSkillConnectHello "pid"))
        printf("  dir   : %s\n" _Field(_ycSkillConnectHello "workdir"))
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
        t_body = pcreReplace(#.pcreCompile("[\r\n]+$") t_line "" 0)
        l_parts = parseString(t_body " ")
        t_kind = car(l_parts)
        case(t_kind
            ("HELLO"
                _OnHello(_AfterSpaces(t_body 1))
            )
            ("EXEC"
                t_request = nth(1 l_parts)
                t_deadline = nth(2 l_parts)
                _Exec(t_request t_deadline _AfterSpaces(t_body 3))
            )
            ("OP"
                t_request = nth(1 l_parts)
                t_deadline = nth(2 l_parts)
                _Op(t_request t_deadline _AfterSpaces(t_body 3))
            )
            ("PING"
                _SendLine(strcat("PONG " _AfterSpaces(t_body 1)))
            )
            ("INLINE"
                _SetInline(nth(1 l_parts) nth(2 l_parts))
            )
            ("CHUNK"
                _SetChunk(nth(1 l_parts) nth(2 l_parts))
            )
            ("XFER_NEXT"
                _XferNext(nth(1 l_parts) nth(2 l_parts))
            )
            ("CANCEL_XFER"
                _DropXfer(_AfterSpaces(t_body 1))
            )
            ("ARG_BEGIN"
                _ArgBegin(
                    nth(1 l_parts)
                    nth(2 l_parts)
                    nth(3 l_parts)
                    nth(4 l_parts)
                )
            )
            ("ARG_CHUNK"
                _ArgChunk(
                    nth(1 l_parts)
                    nth(2 l_parts)
                    _AfterSpaces(t_body 4)
                    nth(3 l_parts)
                )
            )
            ("ARG_END"
                _ArgEnd(nth(1 l_parts) nth(2 l_parts))
            )
            ("RELEASE"
                _ReleaseRef(nth(1 l_parts) nth(2 l_parts))
            )
            ("RELEASE_BATCH"
                _ReleaseBatch(nth(1 l_parts) _AfterSpaces(t_body 2))
            )
            ("RELEASE_SESSION"
                _ReleaseSession(_AfterSpaces(t_body 1))
            )
            ("STATUS_RESULT"
                _ycSkillConnectStatusId = nth(1 l_parts)
                _ycSkillConnectStatusReply = car(errset(
                    _JsonDecode(_AfterSpaces(t_body 2))
                    nil
                ))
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


procedure(_AbsPath(t_path "t")  ; -> str
    ; 展开用户目录并转为绝对路径。
    ;
    ; **参数**
    ;   t_path  (str) - 用户提供的脚本、runtime 或日志路径
    ;
    ; **返回**
    ;   (str) - 可直接传给 subprocess 的绝对路径
    ; absolute 而不是 resolve：保留用户给出的符号链接路径（例如
    ; ~/.skill-connect/server/bash/run-agent.sh 需要让脚本自己看到这一层链接）。
    ycPathLib::Path(t_path)->expandUser()->absolute()->str()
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
    ; 先摘掉旧句柄：CreateJob 失败时保持“无 Agent”，而不是指向已死的任务。
    _ycSkillConnectJob = nil
    ; 新 Agent 启动前不可能有活会话，遗留引用都来自已退出的 Agent。
    _ReleaseAll()
    _ycSkillConnectJob = apply('ycSubProcess::CreateJob l_args)
    ; Agent 只经行回调处理协议，关闭原始输出保留避免 Stream 随运行持续累积内存。
    _ycSkillConnectJob->retainOutput = nil
    _ycSkillConnectJob->callback->stdoutLine = lambda((g_job g_line "gg")
        ; 旧 Agent 的迟到行不能进入新 Agent 的协议状态。
        when(eq(g_job _ycSkillConnectJob)
            _HandleLine(g_line)
        )
    )
    _ycSkillConnectJob->callback->stderrLine = lambda((g_job g_line "gg")
        when(eq(g_job _ycSkillConnectJob)
            fprintf(errport "[skill-connect] agent: %s"
                if(pcreExecute(#.pcreCompile("\\n\\z") g_line)
                    g_line
                    strcat(g_line "\n")
                )
            )
        )
    )
    _ycSkillConnectJob->callback->post = lambda((g_job g_data "gg")
        ; 只有当前 Agent 退出才清空：被 Stop/新 Start 接管的旧任务回调不能碰新会话。
        when(eq(g_job _ycSkillConnectJob)
            _ycSkillConnectJob = nil
            _ReleaseAll()
            printf("[skill-connect] agent exited\n")
        )
    )
    _ycSkillConnectJob->start()
)


procedure(Start(\@key (script nil) (label nil) (code nil) (transport nil) (runtime nil) (logDir nil) (logLevel nil) (logMaxBytes nil) (logCode t) "ggggggggg")  ; -> AsyncJob
    ; 显式启动当前 CIW 的 Agent。
    ; 重复调用不会自动重启；需要换参数时先调用 Stop()。
    ;
    ; **参数**
    ;   ?script     (str|nil) - run-agent.sh 路径；默认取 SKILL_CONNECT_AGENT_SCRIPT 或源码目录
    ;   ?label      (str|nil) - 实例标签；默认 <cwd>#<ciw-pid>
    ;   ?code       (str|nil) - 实例 code；省略时由 Agent 生成并随 HELLO 返回
    ;   ?transport  (str|nil) - 只接受 unix；默认 unix
    ;   ?runtime    (str|nil) - runtime 目录；相对路径按当前工作目录解析，默认由 Agent 决定
    ;   ?logDir      (str|nil) - 日志根目录；相对路径按当前工作目录解析，默认 ~/.skill-connect/logs
    ;   ?logLevel    (str|nil) - debug / info / warning / error；默认 info
    ;   ?logMaxBytes (int|nil) - 单段日志上限；Agent 默认 50 MiB
    ;   ?logCode     (t|nil) - 是否记录所有 SKILL 代码正文；默认 t
    ;
    ; **返回**
    ;   (AsyncJob) - 已启动的 Agent 任务
    let((script_path bare args)
        when(_ycSkillConnectJob && _ycSkillConnectJob->state() == 'active
            error("ycSkillConnect::Start: agent is already running; call ycSkillConnect::Stop() first")
        )
        script_path = if(script script _ycSkillConnectScript)
        ; 多参数 subprocess 会给 "~" 加引号导致 shell 不展开，必须提前转成绝对路径。
        when(script_path && script_path != ""
            script_path = _AbsPath(script_path)
        )
        unless(script_path && script_path != "" && ycPathLib::Path(script_path)->isFile()
            error(
                "ycSkillConnect::Start: run-agent.sh not found at %A; run skill-connect-server install or set SKILL_CONNECT_AGENT_SCRIPT"
                script_path
            )
        )
        when(transport && transport != "unix"
            error("ycSkillConnect::Start: transport must be \"unix\"")
        )
        when(code
            bare = pcreReplace(#.pcreCompile("-") code "" 0)
            unless(pcreExecute(#.pcreCompile("^[A-Za-z0-9]{4,16}$") bare)
                error("ycSkillConnect::Start: code must be 4-16 letters or digits (hyphens allowed)")
            )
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
            args = tconc(args _AbsPath(runtime))
        )
        when(label
            args = tconc(args "--label")
            args = tconc(args label)
        )
        when(logDir
            args = tconc(args "--log-dir")
            args = tconc(args _AbsPath(logDir))
        )
        when(logLevel
            args = tconc(args "--log-level")
            args = tconc(args logLevel)
        )
        when(logMaxBytes
            args = tconc(args "--log-max-bytes")
            args = tconc(args sprintf(nil "%d" logMaxBytes))
        )
        unless(logCode
            args = tconc(args "--no-log-code")
        )
        when(code
            args = tconc(args "--code")
            args = tconc(args code)
        )
        _EnsureOfficialFunctionCache()
        _Start(car(args))
    )
)


procedure(Serve(\@key (interval 1) (timeout nil) "ng")  ; -> t
    ; 在无头解释器中持续泵 Agent 的 IPC 回调。
    ;
    ; **参数**
    ;   ?interval  (num) - 单次等待秒数；小于 1 时按 1 秒处理
    ;   ?timeout   (num|nil) - 总服务上限（秒）；nil 表示一直服务到 Agent 退出
    ;
    ; **返回**
    ;   (t) - 服务循环结束
    let((n_interval n_end)
        n_interval = fix(if(numberp(interval) interval 1))
        when(n_interval < 1
            n_interval = 1
        )
        when(numberp(timeout)
            n_end = ycDateTime::Current()->epoch() + timeout
        )
        while(_ycSkillConnectJob
            && _ycSkillConnectJob->state() == 'active
            && (!n_end || ycDateTime::Current()->epoch() < n_end)
            ; wait 是实际的 IPC 泵；失败时短暂 sleep，避免忙等。
            when(!errset(_ycSkillConnectJob->wait(n_interval) nil)
                errset(_ycSkillConnectJob->sleep(n_interval) nil)
            )
        )
        t
    )
)


procedure(Stop()  ; -> t
    ; 停止当前 CIW 的 Agent。
    ; 先请求 Agent 自行清理；1 秒内没退出才强制终止。
    ;
    ; **返回**
    ;   (t) - 停止完成；没有运行中的 Agent 时也返回 t
    let((job)
        ; 先存局部引用：wait 期间可能泵到 post 回调，把全局 job 置空。
        job = _ycSkillConnectJob
        when(job && job->state() == 'active
            errset(_SendLine("SHUTDOWN") nil)
            errset(job->wait(1) nil)
            when(job->state() == 'active
                job->kill()
            )
        )
        when(eq(job _ycSkillConnectJob)
            _ycSkillConnectJob = nil
        )
        _ReleaseAll()
    )
    t
)


procedure(Status(\@key (live nil) "g")  ; -> table
    ; 返回当前实例状态；默认只读 HELLO 缓存。
    ;
    ; **参数**
    ;   ?live  (t|nil) - 向 Agent 发 200 ms 超时的实时状态请求
    ;
    ; **返回**
    ;   (table) - 状态字段表
    let((tbl t_id count ready t_state)
        tbl = makeTable("ycSkillConnectStatus" nil)
        t_state = if(
            _ycSkillConnectHello
            "active"
            if(_ycSkillConnectJob "allocated" "stopped")
        )
        tbl["state"] = t_state
        when(_ycSkillConnectHello
            tbl["code"] = _Field(_ycSkillConnectHello "code")
            tbl["display"] = _Field(_ycSkillConnectHello "instance")
            tbl["label"] = _Field(_ycSkillConnectHello "label")
            tbl["pid"] = _Field(_ycSkillConnectHello "pid")
            tbl["ciwPid"] = _Field(_ycSkillConnectHello "ciw_pid")
            tbl["workdir"] = _Field(_ycSkillConnectHello "workdir")
            tbl["transport"] = _Field(_ycSkillConnectHello "transport")
            tbl["runtime"] = _Field(_ycSkillConnectHello "runtime")
            tbl["logDir"] = _Field(_ycSkillConnectHello "log_dir")
            tbl["logFile"] = _Field(_ycSkillConnectHello "log_file")
            tbl["logLevel"] = _Field(_ycSkillConnectHello "log_level")
            tbl["logCode"] = _JsonBool(_Field(_ycSkillConnectHello "log_code"))
            tbl["version"] = _Field(_ycSkillConnectHello "version")
            tbl["protocol"] = _Field(_ycSkillConnectHello "protocol")
            tbl["startedAt"] = _Field(_ycSkillConnectHello "started_at")
        )
        when(live
            t_id = _NextId("st")
            _ycSkillConnectStatusId = t_id
            _ycSkillConnectStatusReply = nil
            errset(_SendLine(lsprintf("STATUS %s" t_id)) nil)
            count = 0
            while(!_ycSkillConnectStatusReply && count < 20
                ipcSleepMilli(10)
                count++
            )
            ready = _ycSkillConnectStatusReply && _ycSkillConnectStatusId == t_id
            if(ready
            then
                tbl["live"] = t
                tbl["queueDepth"] = _Field(_ycSkillConnectStatusReply "queueDepth")
                tbl["runningRequest"] = _JsonBool(
                    _Field(_ycSkillConnectStatusReply "runningRequest")
                )
                when(_Field(_ycSkillConnectStatusReply "state")
                    tbl["state"] = _Field(_ycSkillConnectStatusReply "state")
                )
            else
                tbl["live"] = nil
                tbl["liveError"] = "timeout"
            )
        )
        tbl
    )
)


procedure(LogDir()  ; -> str
    ; 返回本次运行的日志目录；日志不可用时为空串。
    ;
    ; **返回**
    ;   (str) - 日志目录
    let((t_dir)
        t_dir = if(_ycSkillConnectHello _Field(_ycSkillConnectHello "log_dir") nil)
        if(t_dir t_dir "")
    )
)


procedure(LogFile()  ; -> str
    ; 返回本次运行当前正在写的日志分段；日志不可用时为空串。
    ;
    ; **返回**
    ;   (str) - 日志文件
    let((t_file)
        t_file = if(_ycSkillConnectHello _Field(_ycSkillConnectHello "log_file") nil)
        if(t_file t_file "")
    )
)


let((script_path)
    script_path = getShellEnvVar("SKILL_CONNECT_AGENT_SCRIPT")
    if(script_path && script_path != ""
    then
        script_path = _AbsPath(script_path)
    else
        ; src/bootstrap.il -> src -> skill -> assets，默认脚本位于 bash/run-agent.sh。
        script_path = _ycSkillConnectFile->parent()->parent()->parent()->join("bash")->join("run-agent.sh")->str()
    )
    _ycSkillConnectScript = script_path
)
printf("[skill-connect] loaded; run ycSkillConnect::Start() to start the agent\n")
    )
    unuseNamespace("ycSkillConnect")
)

; END

