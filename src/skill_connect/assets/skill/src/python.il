useNamespace("ycSkillConnect")
unwindProtect(
    progn(


procedure(Executable()  ; -> str
    ; 返回服务端安装路径下的 run-python.sh。
    ;
    ; **返回**
    ;   (str) - run-python.sh 的绝对路径
    let((t_root t_path)
        t_root = getShellEnvVar("SKILL_CONNECT_TEST_SERVER_HOME")
        unless(stringp(t_root) && t_root != ""
            t_root = "~/.skill-connect"
        )
        t_path = ycPathLib::Path(t_root)->expandUser()->absolute()->join("server")->join("run-python.sh")->str()
        unless(ycPathLib::Path(t_path)->isFile()
            error(
                "ycSkillConnect::Executable: run-python.sh not found at %s; run skill-connect-server install"
                t_path
            )
        )
        t_path
    )
)


procedure(_RunPythonEnv()  ; -> str
    ; 为 RunPython/RunPythonCode 子进程准备当前实例的 env 命令前缀。
    ;
    ; **返回**
    ;   (str) - `env VAR=value ... ` 形式的前缀；无活动 Agent 时为空串
    let((t_env t_code t_label t_runtime)
        t_env = ""
        when(_ycSkillConnectHello
            t_code = _Field(_ycSkillConnectHello "code")
            t_label = _Field(_ycSkillConnectHello "label")
            t_runtime = _Field(_ycSkillConnectHello "runtime")
            when(stringp(t_code) && t_code != ""
                t_env = lsprintf(
                    " SKILL_CONNECT_CURRENT_CODE=%s"
                    ycPathLib::ShellQuote(t_code)
                )
            )
            when(stringp(t_label)
                t_env = strcat(
                    t_env
                    lsprintf(
                        " SKILL_CONNECT_CURRENT_LABEL=%s"
                        ycPathLib::ShellQuote(t_label)
                    )
                )
            )
            when(stringp(t_runtime) && t_runtime != ""
                t_env = strcat(
                    t_env
                    lsprintf(
                        " SKILL_CONNECT_RUNTIME_DIR=%s"
                        ycPathLib::ShellQuote(t_runtime)
                    )
                )
            )
        )
        if(t_env == "" "" lsprintf("env%s " t_env))
    )
)


procedure(RunPython(t_path "t")  ; -> AsyncJob
    ; 用服务端 run-python.sh 执行一个独立的 Python 文件任务。
    ;
    ; **参数**
    ;   t_path  (str) - Python 文件路径
    ;
    ; **返回**
    ;   (AsyncJob) - 已启动的异步任务
    unless(stringp(t_path) && t_path != ""
        error("ycSkillConnect::RunPython: path must be a non-empty string")
    )
    let((t_command g_job)
        t_command = lsprintf(
            "%s%s %s"
            _RunPythonEnv()
            ycPathLib::ShellQuote(Executable())
            ycPathLib::ShellQuote(_AbsPath(t_path))
        )
        g_job = ycSubProcess::CreateJob(t_command ?verbose t)->start()
        g_job
    )
)


procedure(RunPythonCode(t_code "t")  ; -> AsyncJob
    ; 通过 stdin heredoc 执行一段独立的 Python 代码任务。
    ;
    ; **参数**
    ;   t_code  (str) - Python 代码
    ;
    ; **返回**
    ;   (AsyncJob) - 已启动的异步任务
    unless(stringp(t_code)
        error("ycSkillConnect::RunPythonCode: code must be a string")
    )
    let((t_eof t_literal t_body t_command g_job)
        t_eof = lsprintf("EOF%d" ipcGetPid())
        while(index(t_code t_eof)
            t_eof = strcat(t_eof "X")
        )
        ; 先转成 Python 字符串字面量，heredoc 再 exec 解码后的代码。
        t_literal = ycString::Escape(t_code ?quote t)
        t_body = lsprintf("exec(%s)" t_literal)
        t_command = lsprintf(
            "%s%s - <<'%s'\n%s\n%s\n"
            _RunPythonEnv()
            ycPathLib::ShellQuote(Executable())
            t_eof
            t_body
            t_eof
        )
        g_job = ycSubProcess::CreateJob(t_command ?verbose t)->start()
        g_job
    )
)
    )
    unuseNamespace("ycSkillConnect")
)

; END
