; SKILL-side acceptance: run-python launcher and Python AsyncJobs.
unless(findNamespace("ycNamespace") && findSymbol("AssertFunction" ?namespace "ycNamespace")
    error("test_python_run: skill-oo is not loaded; load skill-oo/load.il first")
)

let((t_dir)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_dir->parent()->parent()->join("src" "skill_connect" "assets" "skill" "load.il")->load()
)

let((t_dir t_old_home t_prefix t_exe t_script g_job t_out t_eof t_code t_old_cache t_status)
    t_dir = ycPathLib::CurrentFile()->expandUser()->absolute()->parent()
    t_old_home = getShellEnvVar("HOME")
    t_prefix = t_dir->join("fixtures" "python_run")
    unwindProtect(
        progn(
            setShellEnvVar("HOME" t_prefix->str())

            t_exe = ycSkillConnect::Executable()
            unless(
                ycPathLib::Path(t_exe)->isFile()
                && t_exe == t_prefix->join(".skill-connect" "server" "run-python.sh")->str()
                error("test_python_run: Executable() returned %A" t_exe)
            )

            t_script = t_prefix->join("probe.py")->str()
            g_job = ycSkillConnect::RunPython(t_script)
            unless(classp(g_job 'ycSubProcess::AsyncJob)
                error("test_python_run: RunPython did not return AsyncJob")
            )
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "runpython-ok")
                error("test_python_run: RunPython output was %A" t_out)
            )

            g_job = ycSkillConnect::RunPythonCode("print('code-ok')")
            unless(classp(g_job 'ycSubProcess::AsyncJob)
                error("test_python_run: RunPythonCode did not return AsyncJob")
            )
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "code-ok")
                error("test_python_run: RunPythonCode output was %A" t_out)
            )

            ; 带引号的 heredoc 不得展开 shell 变量或执行反引号。
            g_job = ycSkillConnect::RunPythonCode(
                "print('dollar=$HOME tick=`echo no`')"
            )
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "dollar=$HOME")
                && index(t_out "tick=`echo no`")
                error("test_python_run: heredoc expanded shell syntax: %A" t_out)
            )

            g_job = ycSkillConnect::RunPythonCode(
                "print(\"quote-ok \\\\ slash-ok\")"
            )
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "quote-ok \\ slash-ok")
                error("test_python_run: escaped literal failed: %A" t_out)
            )

            ; 指纹冲突时定界符自动加长，代码里的裸标识符仍能正常执行。
            t_eof = lsprintf("EOF%d" ipcGetPid())
            t_code = lsprintf(
                "globals()['%s'] = None\n%s\nprint('after-delimiter')\n"
                t_eof
                t_eof
            )
            g_job = ycSkillConnect::RunPythonCode(t_code)
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "after-delimiter")
                error("test_python_run: delimiter collision failed: %A" t_out)
            )

            ; 每次调用独立进程，不保留 Python 状态。
            g_job = ycSkillConnect::RunPythonCode("value = 1")
            g_job->await()
            unless(g_job->returncode() == 0
                error("test_python_run: state setup failed")
            )
            g_job = ycSkillConnect::RunPythonCode("print('value' in globals())")
            t_out = g_job->await()
            unless(
                g_job->returncode() == 0
                && index(t_out "False")
                error("test_python_run: state leaked between calls: %A" t_out)
            )

            ; Start() 直接通过 run-python.sh -m skill_connect.agent 启动 Agent。
            setShellEnvVar("HOME" t_dir->join("fixtures" "fake_agent")->str())
            t_old_cache = getd('ycSkillConnect::_EnsureOfficialFunctionCache)
            putd('ycSkillConnect::_EnsureOfficialFunctionCache lambda(() nil))
            unwindProtect(
                progn(
                    g_job = ycSkillConnect::Start()
                    ipcSleepMilli(200)
                    t_status = ycSkillConnect::Status()
                    unless(
                        t_status["state"] == "active"
                        && t_status["code"] == "FAKE1234"
                        error("test_python_run: Start() did not launch fake agent: %A" t_status)
                    )
                    g_job = ycSkillConnect::RunPythonCode(
                        "import os; print('current=' + os.environ.get('SKILL_CONNECT_CURRENT_CODE', '') + ',' + os.environ.get('SKILL_CONNECT_CURRENT_LABEL', '') + ',' + os.environ.get('SKILL_CONNECT_RUNTIME_DIR', ''))"
                    )
                    t_out = g_job->await()
                    unless(
                        g_job->returncode() == 0
                        && index(t_out "current=FAKE1234,fake label,/fake-runtime")
                        error("test_python_run: RunPythonCode current env missing: %A" t_out)
                    )
                    ycSkillConnect::Stop()
                )
                if(
                    t_old_cache
                    then putd('ycSkillConnect::_EnsureOfficialFunctionCache t_old_cache)
                    else putd('ycSkillConnect::_EnsureOfficialFunctionCache nil)
                )
            )
        )
        if(
            t_old_home
            then setShellEnvVar("HOME" t_old_home)
            else unsetShellEnvVar("HOME")
        )
    )
)
printf("PYTHON RUN ACCEPTANCE PASS\n")

; END
