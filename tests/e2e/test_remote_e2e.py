import contextlib
import json
import math
import posixpath
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from e2e.support import (
    E2EConfig,
    Harness,
    _skill_string,
    abort_client_transport,
)
from skill_connect import (
    Client,
    SkillForm,
    SkillList,
    SkillListIter,
    SkillObject,
    SkillTable,
    Symbol,
    protocol,
    skill_expr,
)
from skill_connect.errors import (
    ClientClosed,
    InstanceAlreadyActive,
    InstanceGone,
    InstanceNotFound,
    NamespaceNotFound,
    RefInvalid,
    SessionGone,
    SkillConnectError,
    SkillTimeout,
    TransportError,
    UnboundVariable,
    UncertainError,
)

pytestmark = pytest.mark.e2e


def _unique_code(prefix):
    return prefix + secrets.token_hex(3).upper()


def _session_for(client, code):
    normalized = code.replace("-", "").replace(" ", "").upper()
    for session in client.sessions:
        if session.code == normalized:
            return session
    return None


def _remote_glob(harness, pattern):
    result = harness.remote_python(
        "import glob, sys; print('\\n'.join(glob.glob(sys.argv[1], recursive=True)))",
        pattern,
        cwd=harness.config.remote_workdir,
        timeout=harness.config.request_timeout,
    )
    assert result.returncode == 0, result.stderr
    return [line for line in result.stdout.splitlines() if line.strip()]


def test_remote_isolated_server_paths(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    assert e2e_harness.config.server_home == e2e_harness.root
    assert e2e_harness.entrypoint == posixpath.join(e2e_harness.root, "server", "run-python.sh")
    with e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    ) as client:
        instance = client.instance(primary_agent.code)
        assert instance.exec("ycSkillConnect::Executable()").value == e2e_harness.entrypoint
        assert instance.exec(
            "ycSkillConnect::_OfficialFunctionConfigPath()"
        ).value == posixpath.join(e2e_harness.root, "server", "config.toml")

    real_root = e2e_harness.remote_python(
        "import os; print(os.path.join(os.path.expanduser('~'), '.skill-connect'))"
    ).stdout.strip()
    assert real_root != e2e_harness.root
    real_entry = posixpath.join(real_root, "server", "run-python.sh")
    probe = e2e_harness.remote_python(
        "import os, sys; p = sys.argv[1]; "
        "print(open(p, encoding='utf-8').read() if os.path.isfile(p) else '')",
        real_entry,
    )
    assert e2e_harness.root not in probe.stdout


def test_remote_client_and_instance_lifecycle(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    second_code = _unique_code("E2Q")
    second_display = second_code[:4] + "-" + second_code[4:]
    second_label = "e2e-second-" + second_code.lower()
    second_process = None
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        assert client.check_connection() is None
        assert client.check_connection() is None
        first_sessions = client.sessions
        assert isinstance(first_sessions, tuple)
        assert any(item.code == primary_agent.code for item in first_sessions)
        assert all(item.code != second_code for item in first_sessions)

        second_process = e2e_harness.start_agent(second_display, second_label)
        second_session = e2e_harness.wait_for_session(client, second_process)
        sessions = client.sessions
        codes = {item.code for item in sessions}
        assert {primary_agent.code, second_code} <= codes
        assert second_session.label == second_label

        first_session = _session_for(client, primary_agent.code)
        assert first_session is not None
        assert first_session.label == primary_agent.label
        assert first_session.agent_alive is True
        assert first_session.ciw_alive is True

        with first_session.instance() as instance:
            assert instance.code == primary_agent.code
            assert instance.label == primary_agent.label
            assert client.active_instances == (instance,)
            assert client.instance(primary_agent.code) is instance
            assert instance.namespace().instance is instance
            with pytest.raises(InstanceAlreadyActive):
                client.instance(second_code)

        assert client.active_instances == ()
        with pytest.raises(SessionGone):
            instance.exec("1")

        with client.instance(label=second_label) as rebound:
            assert rebound.code == second_code
            assert rebound.exec("40 + 2").value == 42
            assert client.active_instances == (rebound,)
        assert client.active_instances == ()
        with client.instance(second_display.lower()) as rebound_by_code:
            assert rebound_by_code.code == second_code
            assert rebound_by_code.exec("1 + 1").value == 2

        with pytest.raises(InstanceNotFound):
            client.instance("ZZZZ9999")
        with pytest.raises(TypeError):
            client.instance()
    finally:
        client.close()
        if second_process is not None:
            e2e_harness.terminate(second_process)

    with pytest.raises(ClientClosed):
        _ = client.sessions

    with e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    ) as context_client:
        assert context_client.check_connection() is None
        with pytest.raises(InstanceNotFound):
            context_client.instance("ZZZZ9999")


def test_remote_instance_exit_graceful_and_cleanup(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    code = _unique_code("E2X")
    label = "instance-exit-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        session = e2e_harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        assert instance.exec("1 + 2").value == 3

        assert instance.exit(timeout=e2e_config.request_timeout) is None
        assert instance._closed is True
        assert client.active_instances == ()
        assert client._closed is False
        with pytest.raises(SessionGone):
            instance.exec("1")
        assert instance.exit(timeout=e2e_config.request_timeout) is None

        e2e_harness.wait_for_code_gone(client, code, timeout=10.0)
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and e2e_harness.pid_alive(process.pid):
            time.sleep(0.1)
        assert not e2e_harness.pid_alive(process.pid)

        instance_json = f"{e2e_harness.runtime}/instances/{code}.json"
        socket_file = f"{e2e_harness.runtime}/sockets/{code}.sock"
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if not _remote_glob(e2e_harness, instance_json) and not _remote_glob(
                e2e_harness, socket_file
            ):
                break
            time.sleep(0.1)
        assert _remote_glob(e2e_harness, instance_json) == []
        assert _remote_glob(e2e_harness, socket_file) == []

        # 远程 Client 的 SSH/Bridge 不应随目标实例退出而失效。
        assert any(item.code == primary_agent.code for item in client.sessions)
        assert client.run(["sh", "-c", "printf alive"], text=True).stdout == "alive"
    finally:
        client.close()
        e2e_harness.terminate(process)


def test_remote_headless_starts_executes_and_exits(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    remote_client: Client,
):
    code = _unique_code("HD")
    label = "headless-" + code.lower()
    with remote_client.headless(
        e2e_config.ciw_command,
        code=code,
        label=label,
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
        startup_timeout=e2e_config.start_timeout,
    ) as instance:
        assert instance.code == code
        result = instance.exec("1 + 2", timeout=e2e_config.request_timeout)
        assert result.ok and result.value == 3
    assert _session_for(remote_client, code) is None


def test_remote_headless_start_failure_reports_log_tail(
    remote_client: Client,
):
    with pytest.raises(SkillConnectError) as excinfo:
        remote_client.headless(
            "printf 'headless-boom\\n' >&2; exit 7 # {script}",
            startup_timeout=10.0,
        )
    message = str(excinfo.value)
    assert "headless process exited before" in message
    assert "headless-boom" in message
    assert "log:" in message


def test_remote_headless_rejects_runtime_outside_bridge(
    e2e_harness: Harness,
    remote_client: Client,
):
    with pytest.raises(SkillConnectError, match="does not match bridge runtime"):
        remote_client.headless(
            "dbAccess -load {script}",
            runtime=e2e_harness.root + "-other-runtime",
        )


def test_remote_headless_start_timeout_terminates_process_group(
    e2e_harness: Harness,
    remote_client: Client,
):
    suffix = secrets.token_hex(3)
    pid_path = posixpath.join(e2e_harness.root, f"headless-timeout-{suffix}.pid")
    command = (
        "p1=$$; sleep 30 & p2=$!; "
        f'printf \'%s\\n%s\\n\' "$p1" "$p2" > {shlex.quote(pid_path)}; '
        'wait "$p2"; # {script}'
    )
    with pytest.raises(SkillTimeout, match="did not become ready"):
        remote_client.headless(command, startup_timeout=0.5)
    read = e2e_harness.control.run(["cat", pid_path], text=True, timeout=5.0)
    assert read.returncode == 0, read.stderr
    pids = [int(line) for line in read.stdout.splitlines() if line.strip()]
    assert len(pids) == 2
    for pid in pids:
        deadline = time.monotonic() + 5.0
        while e2e_harness.pid_alive(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not e2e_harness.pid_alive(pid)


def test_remote_headless_gui_starts_x11_and_cleans_up(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    remote_client: Client,
):
    if not e2e_config.gui_command:
        pytest.skip("SKILL_CONNECT_E2E_GUI_COMMAND is not configured")
    code = _unique_code("VG")
    label = "virtual-gui-" + code.lower()
    with remote_client.headless_gui(
        e2e_config.gui_command,
        code=code,
        label=label,
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
        startup_timeout=e2e_config.start_timeout,
        timeout=e2e_config.request_timeout,
    ) as instance:
        assert instance.code == code
        result = instance.exec("1 + 2", timeout=e2e_config.request_timeout)
        assert result.ok and result.value == 3
        with remote_client.x11(code=code) as x11:
            diagnosis = x11.diagnose(timeout=e2e_config.request_timeout)
            assert diagnosis.ciw_alive is True
            if diagnosis.x11_state != "ok":
                pytest.skip("server X11 side channel is unavailable: " + str(diagnosis.x11_error))
            assert diagnosis.display
            deadline = time.monotonic() + 10.0
            while not diagnosis.windows and time.monotonic() < deadline:
                time.sleep(0.1)
                diagnosis = x11.diagnose(timeout=e2e_config.request_timeout)
            assert diagnosis.windows, "virtual GUI window did not appear"
            shot = x11.screenshot(scope="window", timeout=e2e_config.request_timeout)
            assert shot.width > 0 and shot.height > 0
    assert _session_for(remote_client, code) is None


def test_remote_instance_exit_after_external_stop(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    code = _unique_code("E2Y")
    label = "instance-gone-exit-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        session = e2e_harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        e2e_harness.terminate(process, timeout=3.0)
        e2e_harness.wait_for_code_gone(client, code, timeout=10.0)
        with pytest.raises((InstanceGone, SessionGone)):
            instance.exit(timeout=2.0)
        assert client.active_instances == ()
    finally:
        client.close()
        e2e_harness.terminate(process)


def test_remote_instance_exit_timeout_keeps_instance(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    code = _unique_code("E2Z")
    label = "instance-exit-timeout-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client_a = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    client_b = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    outcome: dict[str, object] = {}
    try:
        session = e2e_harness.wait_for_session(client_a, process)
        instance_a = client_a.instance(session.code)
        instance_b = client_b.instance(session.code)

        def run_slow() -> None:
            try:
                outcome["result"] = instance_a.exec("sleep(3) 5", timeout=20.0)
            except BaseException as exc:  # pragma: no cover - diagnostic path
                outcome["error"] = exc

        worker = threading.Thread(target=run_slow, daemon=True)
        worker.start()
        deadline = time.monotonic() + 6.0
        busy = False
        while time.monotonic() < deadline:
            if instance_b.busy(timeout=1.0).state == "busy":
                busy = True
                break
            time.sleep(0.1)
        assert busy, "CIW request did not become busy"

        with pytest.raises(SkillTimeout, match="did not exit within"):
            instance_b.exit(timeout=0.2)
        assert not instance_b._closed
        assert instance_b in client_b.active_instances

        worker.join(timeout=10.0)
        assert not worker.is_alive()
        assert "error" not in outcome, outcome.get("error")
        result = outcome.get("result")
        assert getattr(result, "ok", False) is True
        assert getattr(result, "value", None) == 5

        # EXIT 在排队期间已过 deadline，执行时不会发送 exit()，实例应继续可用。
        assert instance_b.exec("2 + 2").value == 4
        assert instance_b.exit(timeout=e2e_config.request_timeout) is None
    finally:
        client_b.close()
        client_a.close()
        e2e_harness.terminate(process)


def test_local_client_instance_exit_isolates_target(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    first_code = _unique_code("E2L")
    second_code = _unique_code("E2M")
    first_label = "local-exit-1-" + first_code.lower()
    second_label = "local-exit-2-" + second_code.lower()
    first = e2e_harness.start_agent(first_code, first_label)
    second = None
    try:
        e2e_harness.wait_for_session(e2e_harness.control, first)
        second = e2e_harness.start_agent(second_code, second_label)
        e2e_harness.wait_for_session(e2e_harness.control, second)
        script = """
import sys
from skill_connect import Client

runtime, first_code, second_code = sys.argv[1:4]
timeout = float(sys.argv[4])
client = Client.local(runtime=runtime)
try:
    first = client.instance(first_code)
    second = client.instance(second_code)
    assert first.exec("1 + 1", timeout=timeout).value == 2
    assert second.exec("2 + 2", timeout=timeout).value == 4
    assert first.exit(timeout=timeout) is None
    assert client.active_instances == (second,)
    assert second.exec("3 + 3", timeout=timeout).value == 6
    assert second.exit(timeout=timeout) is None
    assert client.active_instances == ()
    assert first.exit(timeout=timeout) is None
    assert second.exit(timeout=timeout) is None
    print("LOCAL EXIT E2E PASS")
finally:
    client.close()
"""
        result = e2e_harness.remote_python_script(
            script,
            e2e_harness.runtime,
            first_code,
            second_code,
            str(e2e_config.request_timeout),
            cwd=e2e_config.remote_workdir,
            timeout=max(e2e_config.request_timeout * 2 + 20, 60),
        )
        stdout = result.stdout.decode("utf-8", "replace")
        stderr = result.stderr.decode("utf-8", "replace")
        assert result.returncode == 0, f"stdout:\n{stdout}\nstderr:\n{stderr}"
        assert "LOCAL EXIT E2E PASS" in stdout
        e2e_harness.wait_for_code_gone(e2e_harness.control, first_code, timeout=10.0)
        e2e_harness.wait_for_code_gone(e2e_harness.control, second_code, timeout=10.0)
        for process, code in ((first, first_code), (second, second_code)):
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and e2e_harness.pid_alive(process.pid):
                time.sleep(0.1)
            assert not e2e_harness.pid_alive(process.pid)
            assert _remote_glob(e2e_harness, f"{e2e_harness.runtime}/instances/{code}.json") == []
            assert _remote_glob(e2e_harness, f"{e2e_harness.runtime}/sockets/{code}.sock") == []
    finally:
        if second is not None:
            e2e_harness.terminate(second)
        e2e_harness.terminate(first)


def test_remote_exec_results_errors_timeout_and_query(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    instance = remote_client.instance(primary_agent.code)
    result = instance.exec("1 + 2", timeout=e2e_config.request_timeout)
    assert result.ok
    assert result.status == protocol.STATUS_OK
    assert result.value == 3
    assert result.request_id
    assert result.instance == primary_agent.code
    assert result.executed is True
    assert result.raise_for_status() is result

    assert instance.exec("t").value is True
    assert instance.exec("3.5").value == 3.5
    assert instance.exec('"text"').value == "text"
    assert instance.exec(skill_expr(True)).value is True
    assert not instance.exec(skill_expr(False)).value
    assert not instance.exec(skill_expr(None)).value
    assert instance.exec(skill_expr(42)).value == 42
    assert instance.exec(f"1 + {skill_expr(2.5)}").value == 3.5
    assert instance.exec(f"1 + {skill_expr(1e20)}").value == 1e20 + 1
    escaped_text = 'a"b\\c\n\t'
    assert instance.exec(skill_expr(escaped_text)).value == escaped_text
    symbol = instance.exec("'someSymbol").value
    assert isinstance(symbol, Symbol)
    assert str(symbol) == "someSymbol"
    assert str(instance.exec(skill_expr(Symbol("someSymbol"))).value) == "someSymbol"
    exotic_symbol = instance.exec(skill_expr(Symbol("a b"))).value
    assert isinstance(exotic_symbol, Symbol)
    assert str(exotic_symbol) == "a b"
    callable_symbol = instance.exec("'list").value
    assert callable(callable_symbol)
    assert callable_symbol(4, 5).to_list() == [4, 5]

    empty = instance.exec("nil").value
    assert isinstance(empty, SkillList)
    assert not empty
    assert not instance.exec("list()").value
    short_list = instance.exec("list(1 2 3)").value
    assert isinstance(short_list, SkillList)
    assert short_list.to_list() == [1, 2, 3]

    bad = instance.exec("undefinedE2EFunction()", timeout=e2e_config.request_timeout)
    assert not bad.ok
    assert bad.error is not None
    assert bad.error.code
    with pytest.raises(SkillConnectError):
        bad.raise_for_status()
    # 一次 SKILL 错误不应污染后续连接或实例状态。
    assert instance.exec("20 + 22", timeout=e2e_config.request_timeout).value == 42

    slow = instance.exec("sleep(3) 7", timeout=0.2)
    assert not slow.ok
    assert slow.status == protocol.STATUS_UNCERTAIN
    assert slow.request_id
    with pytest.raises(UncertainError):
        slow.raise_for_status()
    deadline = time.monotonic() + 8.0
    late = None
    while time.monotonic() < deadline:
        late = instance.query(slow.request_id)
        if late.ok:
            break
        assert late.status == protocol.STATUS_UNCERTAIN
        time.sleep(0.1)
    assert late is not None and late.ok
    assert late.value == 7
    assert instance.busy().state == "idle"


def test_remote_run_python_current_client(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    del e2e_config
    instance = remote_client.instance(primary_agent.code)
    script = (
        "from skill_connect import Client\n"
        "with Client.local() as client:\n"
        "    inst = client.current(lazy_init=True)\n"
        "    print('current=' + inst.code)\n"
    )
    result = instance.exec(
        f"let((g_job) g_job = ycSkillConnect::RunPythonCode({json.dumps(script)}) g_job->await())",
        timeout=30.0,
    )
    result.raise_for_status()
    assert f"current={primary_agent.code}" in result.value


def test_remote_namespaces_functions_and_completion(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    frame_log = []
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    client.trace = frame_log.append
    try:
        instance = client.instance(primary_agent.code)
        namespace = instance.namespace()
        assert namespace.name == "IL"
        assert namespace.func is namespace.function
        assert namespace.var is namespace.variable
        assert namespace.instance is instance
        assert instance.namespace() is namespace
        assert instance.namespace("") is namespace
        assert instance.namespace[None] is namespace

        names = [name for name in dir(namespace.func) if not name.startswith("_")]
        assert names
        assert all(re.fullmatch(r"[a-z][A-Za-z0-9_]*", name) for name in names)
        assert any(frame.get("op") == "official_functions" for frame in frame_log)
        if len(names) > 200:
            assert any(
                frame.get("type") in {protocol.RES_BEGIN, protocol.RES_CHUNK} for frame in frame_log
            )

        call = namespace.func["makeTable"]
        assert namespace.func.makeTable is call
        table = call("e2eNsTable", None)
        assert isinstance(table, SkillTable)
        namespace.var.e2eNsTable = table
        assert isinstance(namespace.var.e2eNsTable, SkillTable)
        del namespace.var.e2eNsTable

        value = namespace.func.list(1, "x", Symbol("y"))
        assert isinstance(value, SkillList)
        assert value.to_list() == [1, "x", Symbol("y")]

        instance.exec("procedure(e2eAdd(a b) a + b)").raise_for_status()
        assert namespace.func.e2eAdd(2, 3) == 5
        assert namespace.func["e2eAdd"] is namespace.func.e2eAdd
        function_object = instance.exec("getd('e2eAdd)").value
        assert isinstance(function_object, SkillObject)
        assert function_object(4, 5) == 9

        utf8 = instance.namespace("ycUtf8")
        assert utf8.name == "ycUtf8"
        assert instance.namespace.ycUtf8 is utf8
        assert instance.namespace["ycUtf8"] is utf8
        assert utf8.instance is instance
        assert utf8.func.CharCount("abc") == 3
        assert utf8.func["CharCount"] is utf8.func.CharCount
        assert skill_expr(namespace.func.e2eAdd) == "'e2eAdd"
        assert instance.exec(f"funcall({skill_expr(namespace.func.e2eAdd)} 4 5)").value == 9
        assert skill_expr(utf8.func.CharCount) == "'ycUtf8:::CharCount"

        with pytest.raises(ValueError, match="qualified name"):
            namespace.func["ycUtf8::CharCount"]
        with pytest.raises(ValueError, match="qualified name"):
            namespace.var["ycUtf8::someVariable"]
        with pytest.raises(ValueError, match="qualified name"):
            utf8.func["ycUtf8::CharCount"]

        with pytest.raises(NamespaceNotFound):
            instance.namespace("MissingE2ENamespace")
        assert instance.namespace._get("MissingE2ENamespace", None) is None
        assert "ycUtf8" in instance.namespace
        assert "MissingE2ENamespace" not in instance.namespace
    finally:
        client.close()


def test_remote_function_doc_cache(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
    remote_client: Client,
):
    if not e2e_config.doc_function:
        pytest.skip("set SKILL_CONNECT_E2E_DOC_FUNCTION to verify real cdsFinder docs")
    instance = remote_client.instance(primary_agent.code)
    namespace = (
        instance.namespace()
        if e2e_config.doc_namespace in {"", "IL"}
        else instance.namespace(e2e_config.doc_namespace)
    )
    frames = []
    remote_client.trace = frames.append
    call = namespace.func[e2e_config.doc_function]
    first = call.help()
    assert isinstance(first, str)
    assert first.strip()
    help_frames = [frame for frame in frames if frame.get("op") == "function_help"]
    assert len(help_frames) == 1

    same = namespace.func[e2e_config.doc_function]
    assert same is call
    assert same.help() == first
    assert same.__doc__ == first
    assert len([frame for frame in frames if frame.get("op") == "function_help"]) == 1


def test_remote_ipython_function_completion(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    completer_module = pytest.importorskip("IPython.core.completer")
    completer_class = completer_module.IPCompleter
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        instance = client.instance(primary_agent.code)
        namespace = instance.namespace()
        names = [name for name in dir(namespace.func) if not name.startswith("_")]
        assert names
        target = names[0]
        prefix = target[:3]
        for use_jedi in (False, True):
            try:
                completer = completer_class(
                    namespace={"ns": namespace},
                    global_namespace={},
                    use_jedi=use_jedi,
                )
            except Exception:
                if use_jedi:
                    continue
                raise
            completer.line_buffer = f"ns.function.{prefix}"
            matches = completer.attr_matches(f"ns.function.{prefix}")
            assert f"ns.function.{target}" in matches
    finally:
        client.close()


def test_remote_live_list_and_identity(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    del e2e_config
    instance = remote_client.instance(primary_agent.code)
    ns = instance.namespace()
    suffix = secrets.token_hex(3)
    a_name = "e2eA" + suffix
    b_name = "e2eB" + suffix
    c_name = "e2eC" + suffix
    d_name = "e2eD" + suffix
    names = [a_name, b_name, c_name, d_name]
    try:
        setattr(ns.var, a_name, [1, 2, 3])
        a = getattr(ns.var, a_name)
        assert isinstance(a, SkillList)
        assert not isinstance(a, list)
        assert a.to_list() == [1, 2, 3]
        assert repr(a) == "SkillList(1 2 3)"

        setattr(ns.var, b_name, a)
        b = getattr(ns.var, b_name)
        b.append(4)
        assert a.to_list() == [1, 2, 3, 4]
        assert instance.exec(f"eq({a_name} {b_name})").value is True

        setattr(
            ns.var,
            c_name,
            getattr(ns.var, a_name),
        )
        assert instance.exec(f"eq({a_name} {c_name})").value is True

        setattr(ns.var, d_name, [*getattr(ns.var, b_name)])
        assert not instance.exec(f"eq({a_name} {d_name})").value
        assert instance.exec(f"equal({a_name} {d_name})").value is True
        assert instance.exec(f"equal({skill_expr(a)} list(1 2 3 4))").value is True

        form_name = "e2eFormList" + suffix
        names.append(form_name)
        setattr(ns.var, form_name, [1, 2, 3])
        form_list = getattr(ns.var, form_name)
        mapped = ns.func.foreach(
            Symbol("mapcar"),
            x := SkillForm("x"),
            form_list,
            x + 1,
        )
        assert isinstance(mapped, SkillList)
        assert mapped.to_list() == [2, 3, 4]
        mapped_literal = ns.func.foreach(
            Symbol("mapcar"),
            x,
            [1, 2, 3],
            x + 1,
        )
        assert isinstance(mapped_literal, SkillList)
        assert mapped_literal.to_list() == [2, 3, 4]
        raw = ns.func.when(SkillForm("t"), ns.func.list.form(3, 4))
        assert isinstance(raw, SkillList)
        assert raw.to_list() == [3, 4]
        mapped_operator = ns.func.foreach(
            Symbol("mapcar"),
            x,
            [1, 2],
            (x + 1) * 2,
        )
        assert isinstance(mapped_operator, SkillList)
        assert mapped_operator.to_list() == [4, 6]
        selected = ns.func.when(
            SkillForm("1") + 1 >= 2,
            ns.func.list.form(5, 6),
        )
        assert isinstance(selected, SkillList)
        assert selected.to_list() == [5, 6]
        grouped = ns.func.when(SkillForm("t"), SkillForm("1 + 1", "3 + 3"))
        assert grouped == 6
        grouped_condition = ns.func.when(
            SkillForm("t"),
            SkillForm("1 + 1", "3 + 3") > 5,
        )
        assert grouped_condition is True

        nested_name = "e2eNested" + suffix
        names.append(nested_name)
        setattr(ns.var, nested_name, [1, [2, 3]])
        nested = getattr(ns.var, nested_name)
        nested_child = nested[1]
        assert isinstance(nested_child, SkillList)
        assert instance.exec(f"equal({skill_expr(nested_child)} list(2 3))").value is True

        items_name = "e2eItems" + suffix
        names.append(items_name)
        setattr(ns.var, items_name, [1, 2, 3, 4, 5])
        items = getattr(ns.var, items_name)
        assert len(items) == 5
        assert items[0] == 1
        assert items[-1] == 5
        items[1] = 22
        assert items[1] == 22
        assert isinstance(items[1:4], list)
        assert items[1:4] == [22, 3, 4]
        assert items.to_list() == [1, 22, 3, 4, 5]
        assert 22 in items
        assert items.index(22) == 1
        assert items.count(22) == 1

        items.append(6)
        items.extend([7, 8])
        items.insert(0, 0)
        assert items.to_list() == [0, 1, 22, 3, 4, 5, 6, 7, 8]
        assert items.pop() == 8
        items.remove(7)
        items.reverse()
        assert items.to_list() == [6, 5, 4, 3, 22, 1, 0]
        items.sort()
        assert items.to_list() == [0, 1, 3, 4, 5, 6, 22]
        items[1:3] = [30, 31]
        assert items.to_list() == [0, 30, 31, 4, 5, 6, 22]
        del items[1:3]
        assert items.to_list() == [0, 4, 5, 6, 22]

        iter_name = "e2eIter" + suffix
        names.append(iter_name)
        setattr(ns.var, iter_name, [1, 2, 3, 4, 5])
        live_iterable = getattr(ns.var, iter_name)
        iterator = SkillListIter(live_iterable, page_size=1)
        assert next(iterator) == 1
        live_iterable[1] = 22
        assert next(iterator) == 22
        iterator.close()  # type: ignore[attr-defined]
        assert list(live_iterable) == [1, 22, 3, 4, 5]
        assert list(SkillListIter(live_iterable, page_size=2)) == [1, 22, 3, 4, 5]

        nested_name = "e2eNested" + suffix
        names.append(nested_name)
        setattr(ns.var, nested_name, [1, [2, 3]])
        nested = getattr(ns.var, nested_name)
        shallow = nested.to_list()
        assert isinstance(shallow[1], SkillList)
        assert shallow[1].to_list() == [2, 3]
        assert nested.to_list(deep=True) == [1, [2, 3]]
        nested_shallow = list(nested)
        assert nested_shallow[0] == 1
        assert isinstance(nested_shallow[1], SkillList)
        assert nested_shallow[1].to_list() == [2, 3]
        assert list(SkillListIter(nested, deep=True)) == [1, [2, 3]]

        empty_name = "e2eEmpty" + suffix
        single_name = "e2eSingle" + suffix
        release_name = "e2eReleaseList" + suffix
        names.extend([empty_name, single_name, release_name])
        setattr(ns.var, empty_name, [])
        assert isinstance(getattr(ns.var, empty_name), SkillList)
        assert not getattr(ns.var, empty_name)
        setattr(ns.var, single_name, [42])
        single = getattr(ns.var, single_name)
        with pytest.raises(ValueError):
            single.pop()
        setattr(ns.var, release_name, [1, 2])
        releasable = getattr(ns.var, release_name)
        frames = []
        remote_client.trace = frames.append
        with releasable:
            assert releasable.to_list() == [1, 2]
        assert any(frame.get("type") == protocol.RELEASE_BATCH for frame in frames)
        # 释放的是临时引用，不是 SKILL 变量本身。
        assert getattr(ns.var, release_name).to_list() == [1, 2]
    finally:
        for name in names:
            with contextlib.suppress(KeyError, UnboundVariable):
                del ns.variable[name]


def test_remote_live_table(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    del e2e_config
    instance = remote_client.instance(primary_agent.code)
    ns = instance.namespace()
    suffix = secrets.token_hex(3)
    table_var = "e2eTable" + suffix
    local_var = "e2eLocalTable" + suffix
    release_var = "e2eReleaseTable" + suffix
    try:
        default_table = ns.func.makeTable("e2eDefault" + suffix, 77)
        setattr(ns.var, table_var, default_table)
        live = getattr(ns.var, table_var)
        assert isinstance(live, SkillTable)
        assert live["missing"] == 77
        assert live.missing == 77

        live.a = 1
        live["a"] = 2
        assert live.a == 1
        assert live["a"] == 2
        assert Symbol("a") in live
        assert "a" in live
        live["nested"] = [10, 20]
        nested = live["nested"]
        nested[1] = 99
        assert live["nested"].to_list() == [10, 99]
        assert instance.exec(f"tablep({skill_expr(live)})").value is True
        assert instance.exec(f"equal({skill_expr(live['nested'])} list(10 99))").value is True
        assert live._get("missing", "fallback") == 77
        entries = live._items()
        assert entries
        assert isinstance(live._keys(), list)

        del live[Symbol("a")]
        assert Symbol("a") not in live
        assert "a" in live
        del live["a"]
        assert "a" not in live
        with pytest.raises(KeyError):
            del live["missing"]

        unbound_table = ns.func.makeTable("e2eUnbound" + suffix)
        setattr(ns.var, table_var + "Unbound", unbound_table)
        unbound = getattr(ns.var, table_var + "Unbound")
        assert unbound["missing"] == Symbol("unbound")
        del ns.variable[table_var + "Unbound"]

        local = SkillTable([(Symbol("sym"), 1), ("str", 2)])
        setattr(ns.var, local_var, local)
        restored = getattr(ns.var, local_var)
        assert isinstance(restored, SkillTable)
        assert restored[Symbol("sym")] == 1
        assert restored["str"] == 2
        assert Symbol("sym") in restored
        assert "sym" not in restored

        releasable = ns.func.makeTable("e2eRelease" + suffix, None)
        setattr(ns.var, release_var, releasable)
        handle = getattr(ns.var, release_var)
        with handle:
            assert len(handle) == 0
        with pytest.raises(RefInvalid):
            len(handle)
    finally:
        for name in (table_var, table_var + "Unbound", local_var, release_var):
            with contextlib.suppress(KeyError, UnboundVariable):
                del ns.variable[name]


def test_remote_plist_dpl_and_object(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    del e2e_config
    instance = remote_client.instance(primary_agent.code)
    ns = instance.namespace()
    suffix = secrets.token_hex(3)
    plist_name = "e2ePlist" + suffix
    dpl_name = "e2eDpl" + suffix
    try:
        instance.exec(
            f"putprop('{plist_name} 10 'x) putprop('{plist_name} 20 'y)"
        ).raise_for_status()
        plist = ns.plist(Symbol(plist_name))
        assert ns.plist[plist_name].x == 10
        assert plist.x == 10
        assert plist["y"] == 20
        plist.x = 30
        plist["z"] = 40
        assert plist._to_dict() == {"x": 30, "y": 20, "z": 40}
        assert len(plist) == 3
        assert "missing" not in plist
        assert plist.missing == []
        assert instance.exec(f"get('{plist_name} 'x)").value == 30
        del plist.y
        assert "y" not in plist
        with pytest.raises(KeyError):
            del plist["missing"]

        instance.exec(f"{dpl_name} = list(nil 'x 10 'y 20)").raise_for_status()
        dpl = ns.dpl(dpl_name)
        assert dpl.x == 10
        assert dpl["y"] == 20
        assert len(dpl) == 2
        assert set(dpl._keys()) == {Symbol("x"), Symbol("y")}
        dpl.x = 15
        dpl.z = 30
        assert instance.exec(f"get({dpl_name} 'x)").value == 15
        assert dict(dpl._items()) == {
            Symbol("x"): 15,
            Symbol("y"): 20,
            Symbol("z"): 30,
        }
        del dpl.z
        assert Symbol("z") not in dpl
        assert dpl.z == []
        assert not dpl._to_list()[0]
        del ns.variable[dpl_name]

        point = instance.namespace.ycGeom.func.Point([3, 4])
        origin = instance.namespace.ycGeom.func.Point([0, 0])
        assert isinstance(point, SkillObject)
        assert point.x() == 3.0
        assert point.y() == 4.0
        assert point.distanceTo(origin) == 5.0
        translated = point.translate(1, 2)
        assert isinstance(translated, SkillObject)
        assert translated.toSkill().to_list() == [4.0, 6.0]
        assert instance.exec(f"eq({skill_expr(translated)} {skill_expr(translated)})").value is True
        assert point.__skill__.has("x")
        attribute_names = [str(item) for item in point.__skill__.attributes()]
        assert {"x", "y", "distanceTo"} <= set(attribute_names)
        bound_x = point.__skill__.get("x")
        assert isinstance(bound_x, SkillObject)
        assert bound_x() == 3.0
        assert isinstance(point.__skill__.printself(), str)
        assert point.__skill__.printself()
        assert "SkillObject" in repr(point)
        point.__skill__.release()
        with pytest.raises(RefInvalid):
            point.x()

        path = instance.namespace("ycPathLib").func.Path("a/b.txt")
        assert isinstance(path, SkillObject)
        assert path.name() == "b.txt"
        assert path.str() == "a/b.txt"
    finally:
        with contextlib.suppress(KeyError, UnboundVariable):
            del ns.variable[dpl_name]


def test_remote_form_runtime_member_mapping(
    e2e_config: E2EConfig,
    primary_agent,
    remote_client: Client,
):
    del e2e_config
    instance = remote_client.instance(primary_agent.code)
    ns = instance.namespace()
    suffix = secrets.token_hex(3)
    rows_name = "e2eFormRows" + suffix
    list_name = "e2eFormList" + suffix
    dpl_name = "e2eFormDpl" + suffix
    plist_name = "e2eFormPlist" + suffix
    obj_name = "e2eFormObj" + suffix
    try:
        setattr(
            ns.var,
            rows_name,
            [
                SkillTable(
                    [
                        (Symbol("name"), "first"),
                        ("label", "first-label"),
                        (
                            Symbol("child"),
                            SkillTable([(Symbol("value"), 1)]),
                        ),
                    ]
                ),
                SkillTable(
                    [
                        (Symbol("name"), "second"),
                        ("label", "second-label"),
                        (
                            Symbol("child"),
                            SkillTable([(Symbol("value"), 2)]),
                        ),
                    ]
                ),
            ],
        )
        rows = getattr(ns.var, rows_name)
        row = SkillForm("row")
        names_out = ns.func.foreach(Symbol("mapcar"), row, rows, row.name)
        assert isinstance(names_out, SkillList)
        assert names_out.to_list() == ["first", "second"]
        labels_out = ns.func.foreach(Symbol("mapcar"), row, rows, row["label"])
        assert isinstance(labels_out, SkillList)
        assert labels_out.to_list() == ["first-label", "second-label"]
        values_out = ns.func.foreach(
            Symbol("mapcar"),
            row,
            rows,
            row.child.value,
        )
        assert isinstance(values_out, SkillList)
        assert values_out.to_list() == [1, 2]

        setattr(ns.var, list_name, [10, 20, 30])
        items = SkillForm(list_name)
        assert ns.func.when(SkillForm("t"), items[1]) == 20
        assert ns.func.when(SkillForm("t"), items[-1]) == 30

        instance.exec(f"{dpl_name} = list(nil 'x 10 'y 20)").raise_for_status()
        dpl = SkillForm(dpl_name)
        assert ns.func.when(SkillForm("t"), dpl.x) == 10
        assert ns.func.when(SkillForm("t"), dpl["y"]) == 20

        instance.exec(
            f"putprop('{plist_name} 30 'x) putprop('{plist_name} 40 'y)"
        ).raise_for_status()
        plist = SkillForm("'" + plist_name)
        assert ns.func.when(SkillForm("t"), plist.x) == 30
        assert ns.func.when(SkillForm("t"), plist["y"]) == 40

        instance.exec(f'{obj_name} = ycPathLib::Path("a/b.txt")').raise_for_status()
        obj = SkillForm(obj_name)
        assert ns.func.when(SkillForm("t"), obj.name()) == "b.txt"
        assert ns.func.when(SkillForm("t"), obj["name"]()) == "b.txt"
        assert ns.func.when(SkillForm("t"), obj.str()) == "a/b.txt"

        assert ns.func.when(SkillForm("t"), SkillForm("7") & 2) == 2
        assert ns.func.when(SkillForm("t"), SkillForm("1") << 3) == 8
        assert ns.func.when(SkillForm("t"), ~SkillForm("1")) == -2
        assert ns.func.when(SkillForm("t"), SkillForm("-13") % 4) == 3
        assert ns.func.when(SkillForm("t"), SkillForm("13") % -4) == -3
        assert ns.func.when(SkillForm("t"), SkillForm("-13") % -4) == -1
        assert ns.func.when(SkillForm("t"), SkillForm("7.5") % 2) == 1.5
        assert ns.func.when(SkillForm("t"), SkillForm("-7.5") % 2) == 0.5
        assert ns.func.when(SkillForm("t"), SkillForm("-13") // 4) == -4
        assert ns.func.when(SkillForm("t"), SkillForm("13") // -4) == -4
        assert ns.func.when(SkillForm("t"), SkillForm("-13") // -4) == 3
        assert ns.func.when(SkillForm("t"), SkillForm("7.5") // 2) == 3.0
        assert ns.func.when(SkillForm("t"), SkillForm("-7.5") // 2) == -4.0
        assert ns.func.when(SkillForm("t"), +SkillForm("5")) == 5
        assert ns.func.when(SkillForm("t"), +SkillForm("-2.5")) == -2.5
        sliced = ns.func.when(SkillForm("t"), items[1:4])
        assert isinstance(sliced, SkillList)
        assert sliced.to_list() == [20, 30]
        reversed_items = ns.func.when(SkillForm("t"), items[::-1])
        assert isinstance(reversed_items, SkillList)
        assert reversed_items.to_list() == [30, 20, 10]
        empty_slice = ns.func.when(SkillForm("t"), items[10:20])
        assert isinstance(empty_slice, SkillList)
        assert empty_slice.to_list() == []
        assert ns.func.when(SkillForm("t"), SkillForm('"abcdef"')[1:5:2]) == "bd"
        assert ns.func.when(SkillForm("t"), SkillForm('"a b中"')[1:4]) == " b中"
        assert ns.func.when(SkillForm("t"), SkillForm('"a b中"')[::-1]) == "中b a"
        assert ns.func.when(SkillForm("t"), SkillForm('"abcdef"')[10:20]) == ""
        assert ns.func.when(SkillForm("t"), SkillForm("1") == 1) is True
        assert ns.func.when(SkillForm("t"), SkillForm("1") == 1.0) is True
        assert ns.func.when(SkillForm("t"), SkillForm("1") != 2) is True
        assert ns.func.when(SkillForm("t"), SkillForm('"a"') == "a") is True
        assert ns.func.when(SkillForm("t"), SkillForm("list(1 2)") == [1, 2]) is True
        assert ns.func.when(SkillForm("t"), abs(SkillForm("-3.5"))) == 3.5
        assert ns.func.when(SkillForm("t"), abs(SkillForm("1") + 2)) == 3
        assert ns.func.when(SkillForm("t"), math.floor(SkillForm("3.5"))) == 3
        assert ns.func.when(SkillForm("t"), math.ceil(SkillForm("3.5"))) == 4
        augmented = SkillForm("1")
        augmented += 2
        assert ns.func.when(SkillForm("t"), augmented) == 3
        augmented = SkillForm("7")
        augmented //= 2
        assert ns.func.when(SkillForm("t"), augmented) == 3
        assert ns.func.when(SkillForm("t"), SkillForm("1 + 2")) == 3
        assert ns.func.when(SkillForm("t"), SkillForm("1 + 1\n3 + 3")) == 6
        assert ns.func.when(SkillForm("t"), SkillForm("1 + 2 ; note")) == 3
        assert ns.func.when(SkillForm("t"), SkillForm("1 + 2 /* ; */")) == 3
    finally:
        for name in (rows_name, list_name, dpl_name, obj_name):
            with contextlib.suppress(KeyError, UnboundVariable):
                del ns.variable[name]


def test_remote_large_transfer_chunking(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    frames = []
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    client.trace = frames.append
    try:
        instance = client.instance(primary_agent.code)
        ns = instance.namespace()
        big_list = list(range(5000))
        frames.clear()
        ns.var.e2eBigList = big_list
        assert any(frame.get("type") == protocol.ARG_BEGIN for frame in frames)
        assert any(frame.get("type") == protocol.ARG_CHUNK for frame in frames)
        assert any(frame.get("type") == protocol.ARG_END for frame in frames)
        live_list = ns.var.e2eBigList
        assert live_list[4321] == 4321
        live_list[0] = 99
        assert live_list[0] == 99

        frames.clear()
        copied = live_list.to_list()
        assert copied == [99] + big_list[1:]
        assert any(frame.get("type") == protocol.RES_BEGIN for frame in frames)
        assert any(frame.get("type") == protocol.RES_CHUNK for frame in frames)

        frames.clear()
        big_text = "x" * 50000
        ns.var.e2eBigText = big_text
        assert any(frame.get("type") == protocol.ARG_BEGIN for frame in frames)
        assert any(frame.get("type") == protocol.ARG_CHUNK for frame in frames)
        assert any(frame.get("type") == protocol.ARG_END for frame in frames)
        frames.clear()
        assert ns.var.e2eBigText == big_text
        assert any(frame.get("type") == protocol.RES_BEGIN for frame in frames)
        assert any(frame.get("type") == protocol.RES_CHUNK for frame in frames)
        del ns.variable.e2eBigText
        del ns.variable.e2eBigList
    finally:
        client.close()


def test_remote_client_run(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    with e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    ) as client:
        result = client.run(["sh", "-c", "printf hello"], text=True)
        assert result.returncode == 0
        assert result.stdout == "hello"
        assert result.stderr == ""

        binary = client.run(
            [
                "sh",
                "-c",
                e2e_harness.python_shim(),
                "skill-connect-e2e",
                "-c",
                "import sys; sys.stdout.buffer.write(bytes((0, 1, 255)))",
            ]
        )
        assert binary.returncode == 0
        assert binary.stdout == b"\x00\x01\xff"

        echoed = client.run(
            ["sh", "-c", "cat"],
            input="中文",
            text=True,
            encoding="utf-8",
        )
        assert echoed.stdout == "中文"

        shell_result = client.run("printf shell-ok", shell=True, text=True)
        assert shell_result.stdout == "shell-ok"

        env_result = client.run(
            ["sh", "-c", 'printf "%s" "$E2E_VALUE"'],
            env={"E2E_VALUE": "env-ok"},
            text=True,
        )
        assert env_result.stdout == "env-ok"

        cwd_result = client.run(
            ["sh", "-c", 'test "$PWD" -ef "$1" && printf cwd-ok', "sh", e2e_config.remote_workdir],
            cwd=e2e_config.remote_workdir,
            text=True,
        )
        assert cwd_result.stdout == "cwd-ok"

        with pytest.raises(subprocess.CalledProcessError) as exc_info:
            client.run(["sh", "-c", "printf out; printf err >&2; exit 7"], check=True)
        assert exc_info.value.returncode == 7
        assert exc_info.value.stdout == b"out"
        assert exc_info.value.stderr == b"err"

        large = client.run(
            [
                "sh",
                "-c",
                "yes x | head -c 131072",
            ]
        )
        assert len(large.stdout) == 131072
        assert large.stdout == b"x\n" * 65536

        with pytest.raises(subprocess.TimeoutExpired) as timeout_info:
            client.run(["sleep", "5"], timeout=0.5)
        assert timeout_info.value.timeout == 0.5
        assert client.run(["printf", "after"], text=True).stdout == "after"


def test_remote_file_open_and_instance_workdir(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    suffix = secrets.token_hex(4)
    root_file = posixpath.join(e2e_harness.root, f"open-{suffix}.bin")
    text_file = posixpath.join(e2e_harness.root, f"open-{suffix}.txt")
    relative_name = f"skill-connect-open-{suffix}.txt"
    workdir_file = posixpath.join(e2e_config.remote_workdir, relative_name)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        payload = b"\x00\xffopen-e2e"
        with client.open(root_file, "wb") as handle:
            handle.write(payload)
        with client.open(root_file, "rb") as handle:
            assert handle.read() == payload

        with client.open(root_file, "w+b") as handle:
            handle.write(b"0123456789")
            handle.seek(3)
            assert handle.truncate(4) == 4
        with client.open(root_file, "rb") as handle:
            assert handle.read() == b"0123"

        with client.open(text_file, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("中文\n")
        with client.open(text_file, "r", encoding="utf-8") as handle:
            assert handle.read() == "中文\n"
        with pytest.raises(FileNotFoundError):
            client.open(root_file + ".missing", "rb")

        with client.instance(primary_agent.code) as instance:
            with instance.open(relative_name, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("instance-relative")
            with client.open(workdir_file, "r", encoding="utf-8") as handle:
                assert handle.read() == "instance-relative"
            with instance.open(text_file, "r", encoding="utf-8") as handle:
                assert handle.read() == "中文\n"
    finally:
        with contextlib.suppress(Exception):
            client.run(["rm", "-f", root_file, text_file, workdir_file])
        client.close()


def _write_cli_config(
    path: Path,
    config: E2EConfig,
    runtime: str,
    log_dir: str,
    code: str,
) -> None:
    lines = [
        "[current]",
        'profile = "default"',
        f"instance = {json.dumps(code)}",
        "",
        "[profiles.default]",
        'transport = "ssh"',
        f"host = {json.dumps(config.host)}",
        'auth = "key"',
    ]
    optional_strings = [
        ("user", config.user),
        ("key", config.key),
        ("remote_command", config.build_remote_command(runtime=runtime, log_dir=log_dir)),
    ]
    for key, value in optional_strings:
        if value is not None:
            lines.append(f"{key} = {json.dumps(value)}")
    if config.port is not None:
        lines.append(f"port = {config.port}")
    if config.ssh_options:
        lines.append(f"ssh_options = {json.dumps(list(config.ssh_options))}")
    if config.server_alive_interval is not None:
        lines.append(f"server_alive_interval = {config.server_alive_interval}")
    if config.server_alive_count_max is not None:
        lines.append(f"server_alive_count_max = {config.server_alive_count_max}")
    lines.append(f"inline = {config.inline}")
    lines.append(f"chunk = {config.chunk}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_remote_cli(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
    tmp_path: Path,
):
    if not e2e_config.cli_compatible:
        pytest.skip("CLI profiles do not represent password/known_hosts/host_key_policy")
    config_path = tmp_path / "skill-connect.toml"
    _write_cli_config(
        config_path,
        e2e_config,
        e2e_harness.runtime,
        e2e_harness.logs,
        primary_agent.code,
    )
    base = [
        sys.executable,
        "-m",
        "skill_connect",
        "--config",
        str(config_path),
    ]

    def run_cli(*args: str, check: bool = True):
        completed = subprocess.run(
            base + list(args),
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=e2e_config.request_timeout + 20,
        )
        if check:
            assert completed.returncode == 0, completed.stderr or completed.stdout
        return completed

    sessions = json.loads(run_cli("sessions", "--json").stdout)
    assert any(item["code"] == primary_agent.code for item in sessions)

    plain = run_cli("exec", "20 + 22")
    assert plain.stdout.strip() == "42"

    structured = json.loads(run_cli("exec", "--json", "1 + 2").stdout)
    assert structured["ok"] is True
    assert structured["value"] == 3

    verbose = run_cli("exec", "--verbose", "1 + 2")
    assert "ok: true" in verbose.stdout
    assert "value: 3" in verbose.stdout

    busy = json.loads(run_cli("busy", "--json").stdout)
    assert busy["state"] == "idle"

    run_result = run_cli("run", "--text", "sh", "-c", "printf cli-run")
    assert run_result.stdout == "cli-run"

    failed = run_cli("exec", "error('cli-e2e')", check=False)
    assert failed.returncode == 1
    assert failed.stderr.strip()


def test_remote_start_stop_restart(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    first_code = _unique_code("E2S")
    second_code = _unique_code("E2T")
    first_label = "stop-start-1-" + first_code.lower()
    second_label = "stop-start-2-" + second_code.lower()
    script = (
        "\n".join(
            [
                f"load({_skill_string(e2e_harness.skill_oo_path)})",
                e2e_harness.server_load_line(),
                (
                    f"ycSkillConnect::Start(?code {_skill_string(first_code)} "
                    f"?label {_skill_string(first_label)} "
                    f"?runtime {_skill_string(e2e_harness.runtime)} "
                    f"?logDir {_skill_string(e2e_harness.logs)})"
                ),
                f"ycSkillConnect::Serve(?timeout {e2e_config.stop_start_window:g})",
                "ycSkillConnect::Stop()",
                (
                    f"ycSkillConnect::Start(?code {_skill_string(second_code)} "
                    f"?label {_skill_string(second_label)} "
                    f"?runtime {_skill_string(e2e_harness.runtime)} "
                    f"?logDir {_skill_string(e2e_harness.logs)})"
                ),
                "ycSkillConnect::Serve(?timeout 120)",
            ]
        )
        + "\n"
    )
    process = e2e_harness.start_script(
        script,
        code=first_code,
        label=first_label,
    )
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        first_session = e2e_harness.wait_for_session(client, process)
        with first_session.instance() as instance:
            assert instance.exec("1 + 1").value == 2

        deadline = time.monotonic() + e2e_config.start_timeout + e2e_config.stop_start_window
        second_session = None
        while time.monotonic() < deadline:
            sessions = {item.code: item for item in client.sessions}
            if first_code not in sessions and second_code in sessions:
                second_session = sessions[second_code]
                break
            time.sleep(0.2)
        assert second_session is not None, e2e_harness.log_tail(process)
        assert second_session.label == second_label
        with client.instance(second_code) as instance:
            assert instance.exec("2 + 3").value == 5
    finally:
        client.close()
        e2e_harness.terminate(process)


def test_remote_stop_cleans_runtime_files(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    code = _unique_code("E2Q")
    label = "stop-cleanup-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        session = e2e_harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        assert instance.exec("1 + 1").value == 2
        try:
            result = instance.exec("ycSkillConnect::Stop()", timeout=5.0)
            assert not result.ok or result.value is not False
        except (InstanceGone, SessionGone):
            pass

        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and e2e_harness.pid_alive(process.pid):
            time.sleep(0.05)
        assert not e2e_harness.pid_alive(process.pid)

        instance_json = f"{e2e_harness.runtime}/instances/{code}.json"
        socket_file = f"{e2e_harness.runtime}/sockets/{code}.sock"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _remote_glob(e2e_harness, instance_json) and not _remote_glob(
                e2e_harness, socket_file
            ):
                break
            time.sleep(0.05)
        assert _remote_glob(e2e_harness, instance_json) == []
        assert _remote_glob(e2e_harness, socket_file) == []
    finally:
        client.close()
        e2e_harness.terminate(process)


def test_remote_immediate_stop_and_exit_cleans_runtime_files(
    e2e_harness: Harness,
):
    code = _unique_code("E2R")
    label = "stop-exit-cleanup-" + code.lower()
    script = (
        "\n".join(
            [
                f"load({_skill_string(e2e_harness.skill_oo_path)})",
                e2e_harness.server_load_line(),
                (
                    f"ycSkillConnect::Start(?code {_skill_string(code)} "
                    f"?label {_skill_string(label)} "
                    f"?runtime {_skill_string(e2e_harness.runtime)} "
                    f"?logDir {_skill_string(e2e_harness.logs)})"
                ),
                "ycSkillConnect::Stop()",
                "exit()",
            ]
        )
        + "\n"
    )
    process = e2e_harness.start_script(script, code=code, label=label)
    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and e2e_harness.pid_alive(process.pid):
            time.sleep(0.05)
        assert not e2e_harness.pid_alive(process.pid), e2e_harness.log_tail(process)

        instance_json = f"{e2e_harness.runtime}/instances/{code}.json"
        socket_file = f"{e2e_harness.runtime}/sockets/{code}.sock"
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if not _remote_glob(e2e_harness, instance_json) and not _remote_glob(
                e2e_harness, socket_file
            ):
                break
            time.sleep(0.05)
        assert _remote_glob(e2e_harness, instance_json) == []
        assert _remote_glob(e2e_harness, socket_file) == []
    finally:
        e2e_harness.terminate(process)


def test_remote_server_config_fallback(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    suffix = secrets.token_hex(3)
    base = e2e_harness.root + "/config-" + suffix
    runtime = base + "/runtime"
    logs = base + "/logs"
    e2e_harness.mkdirs(base, runtime, logs)
    toml_path = base + "/config.toml"
    toml = (
        "\n".join(
            [
                "[server]",
                f"runtime_dir = {json.dumps(runtime)}",
                f"log_dir = {json.dumps(logs)}",
                'log_level = "debug"',
                "log_code = false",
            ]
        )
        + "\n"
    )
    e2e_harness.write_text(toml_path, toml)

    code = _unique_code("E2C")
    label = "config-fallback-" + code.lower()
    remove = [
        "SKILL_CONNECT_RUNTIME_DIR",
        "SKILL_CONNECT_LOG_DIR",
        "SKILL_CONNECT_LOG_LEVEL",
        "SKILL_CONNECT_LOG_MAX_BYTES",
        "SKILL_CONNECT_LOG_CODE",
    ]
    process = e2e_harness.start_agent(
        code,
        label,
        config_fallback=True,
        env={"SKILL_CONNECT_SERVER_TOML": toml_path},
        env_remove=remove,
    )
    client = e2e_config.make_client(env={"SKILL_CONNECT_SERVER_TOML": toml_path})
    try:
        session = e2e_harness.wait_for_session(client, process)
        assert session.code == code
        instance = client.instance(session.code)
        status = instance.exec("ycSkillConnect::Status()").value
        assert isinstance(status, SkillTable)
        assert status["runtime"] == runtime
        assert status["logLevel"] == "debug"
        assert not status["logCode"]
        assert str(status["logDir"]).startswith(logs + "/")
        assert str(status["logFile"]).startswith(logs + "/")
        agent_logs = _remote_glob(e2e_harness, logs + "/**/agent-*.jsonl")
        assert agent_logs
        bridge_logs = _remote_glob(e2e_harness, logs + "/**/bridge-*.jsonl")
        assert bridge_logs
    finally:
        client.close()
        e2e_harness.terminate(process)


def test_remote_instance_gone_returns_promptly(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    code = _unique_code("E2G")
    label = "instance-gone-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    probe_client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    replacement = None
    try:
        session = e2e_harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        probe_instance = probe_client.instance(session.code)
        outcome = {}

        def run_slow():
            try:
                outcome["result"] = instance.exec("sleep(10) 5", timeout=20.0)
            except BaseException as exc:  # pragma: no cover - diagnostic path
                outcome["error"] = exc

        worker = threading.Thread(target=run_slow, daemon=True)
        worker.start()
        deadline = time.monotonic() + 6.0
        busy = False
        while time.monotonic() < deadline:
            if probe_instance.busy(timeout=1.0).state == "busy":
                busy = True
                break
            time.sleep(0.1)
        assert busy, "CIW request did not become busy"

        killed_at = time.monotonic()
        e2e_harness.terminate(process, force=True, timeout=2.0)
        worker.join(timeout=6.0)
        elapsed = time.monotonic() - killed_at
        assert not worker.is_alive()
        assert "error" not in outcome, outcome.get("error")
        result = outcome["result"]
        assert not result.ok
        assert result.error is not None
        assert result.error.code == "INSTANCE_GONE"
        assert elapsed < 5.0
        with pytest.raises(InstanceGone):
            result.raise_for_status()

        e2e_harness.wait_for_code_gone(client, code, timeout=6.0)
        replacement = e2e_harness.start_agent(code, label)
        e2e_harness.wait_for_session(client, replacement)
        with client.instance(code) as rebound:
            assert rebound.exec("6 * 7").value == 42
    finally:
        probe_client.close()
        client.close()
        if replacement is not None:
            e2e_harness.terminate(replacement)
        e2e_harness.terminate(process)


def test_remote_transport_disconnect_is_prompt(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
):
    code = _unique_code("E2D")
    label = "disconnect-" + code.lower()
    process = e2e_harness.start_agent(code, label)
    client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    probe_client = e2e_config.make_client(
        runtime=e2e_harness.runtime,
        log_dir=e2e_harness.logs,
    )
    try:
        session = e2e_harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        probe_instance = probe_client.instance(session.code)
        outcome = {}

        def run_slow():
            try:
                outcome["result"] = instance.exec("sleep(4) 1", timeout=15.0)
            except BaseException as exc:
                outcome["exception"] = exc

        worker = threading.Thread(target=run_slow, daemon=True)
        worker.start()
        deadline = time.monotonic() + 6.0
        busy = False
        while time.monotonic() < deadline:
            if probe_instance.busy(timeout=1.0).state == "busy":
                busy = True
                break
            time.sleep(0.1)
        assert busy

        dropped_at = time.monotonic()
        abort_client_transport(client)
        worker.join(timeout=5.0)
        elapsed = time.monotonic() - dropped_at
        assert not worker.is_alive()
        assert "exception" in outcome
        assert isinstance(outcome["exception"], (SessionGone, TransportError))
        assert elapsed < 2.5
        with pytest.raises(ClientClosed):
            _ = client.sessions

        # 断开的只是旧 Client；同一 Agent 仍可通过新 Client 被发现。
        fresh = e2e_config.make_client(
            runtime=e2e_harness.runtime,
            log_dir=e2e_harness.logs,
        )
        try:
            assert any(item.code == code for item in fresh.sessions)
        finally:
            fresh.close()
    finally:
        probe_client.close()
        client.close()
        e2e_harness.terminate(process)


def test_remote_local_transport_runner(
    e2e_config: E2EConfig,
    e2e_harness: Harness,
    primary_agent,
):
    runner_path = Path(__file__).with_name("local_runner.py")
    script = runner_path.read_text(encoding="utf-8")
    result = e2e_harness.remote_python_script(
        script,
        e2e_harness.runtime,
        primary_agent.code,
        primary_agent.label,
        str(e2e_config.inline),
        str(e2e_config.chunk),
        str(e2e_config.start_timeout),
        e2e_config.ciw_command,
        cwd=e2e_config.remote_workdir,
        timeout=max(e2e_config.request_timeout + 20, 60),
    )
    stdout = result.stdout.decode("utf-8", "replace")
    stderr = result.stderr.decode("utf-8", "replace")
    assert result.returncode == 0, f"stdout:\n{stdout}\nstderr:\n{stderr}"
    assert "LOCAL E2E PASS" in stdout
