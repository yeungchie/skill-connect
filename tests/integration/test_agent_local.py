import contextlib
import json
import math
import threading
import time

import pytest

from skill_connect import __version__
from skill_connect.client import Client
from skill_connect.errors import SessionGone, SkillConnectError, SkillEvalError, SkillTimeout
from skill_connect.values import SkillForm, SkillList, SkillListIter, SkillTable, Symbol


def test_exec_roundtrip_over_local_transport(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        assert client.client_version == __version__
        assert client.bridge_version is None
        sessions = client.sessions
        assert [item.code for item in sessions] == ["ABCD2345"]
        assert sessions[0].agent_version == __version__
        assert sessions[0].origin == "manual"
        inst = client.instance("ABCD-2345")
        assert inst.agent_version == __version__
        result = inst.exec("1 + 2", timeout=5.0)
        assert result.ok
        assert result.value == 3
        assert result.executed is True
        assert ciw.hello is not None
        assert ciw.hello["instance"] == "ABCD-2345"

        sym = inst.exec("sym")
        assert sym.ok
        assert repr(sym.value) == "Symbol('a')"

        bad = inst.exec("boom")
        assert not bad.ok
        assert bad.error is not None
        assert bad.error.code == "SKILL_EVAL_ERROR"
        with pytest.raises(SkillEvalError):
            bad.raise_for_status()
    finally:
        client.close()


def test_local_sessions_warn_on_agent_version_skew(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        assert agent._instance_file is not None
        data = json.loads(agent._instance_file.read_text(encoding="utf-8"))
        data["agent_version"] = "0.0.9"
        agent._instance_file.write_text(json.dumps(data), encoding="utf-8")
        with pytest.warns(RuntimeWarning, match="version skew") as recorded:
            sessions = client.sessions
        assert sessions[0].agent_version == "0.0.9"
        message = str(recorded[0].message)
        assert f"client={__version__}" in message
        assert "bridge=n/a" in message
        assert "agent=0.0.9" in message
        assert "instance=ABCD-2345" in message
        assert "differs from client: agent" in message
    finally:
        client.close()


def test_local_close_clears_agent_version_cache(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        instance = client.instance("ABCD2345", lazy_init=False)
        assert client._agent_versions["ABCD2345"] == __version__
        instance.close()
        assert "ABCD2345" not in client._agent_versions
    finally:
        client.close()


def test_exec_default_has_no_deadline(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    results = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(instance.exec("hang"))
        except BaseException as exc:  # noqa: BLE001 - test thread reports the real failure
            errors.append(exc)

    try:
        instance = client.instance("ABCD2345", lazy_init=False)
        assert ciw.op_deadlines[-1] == "0"
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        wait_until = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < wait_until:
            time.sleep(0.01)
        assert ciw.pending
        assert ciw.exec_deadlines[-1] == "0"
        ciw.respond_late(next(iter(ciw.pending)), 42)
        worker.join(2.0)
        assert not worker.is_alive()
        assert not errors
        assert results and results[0].ok and results[0].value == 42
    finally:
        client.close()


def test_submit_job_resumes_after_blocked_exec_with_live_list(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        ciw.live_lists = True
        inst = client.instance("ABCD2345")
        ns = inst.namespace()

        def script():
            first = inst.exec("hang")
            ns.var.items = [1, 2, 3]
            return first.value, ns.var.items

        job = client.submit(script)
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        assert job.wait(0) is False
        assert job.status().state == "running"

        request_id = next(iter(ciw.pending))
        ciw.respond_late(request_id, 42)
        value, live = job.result(timeout=2.0)
        assert value == 42
        assert isinstance(live, SkillList)
        assert list(live) == [1, 2, 3]
        assert live[0] == 1
        assert job.status().state == "finished"
        job.close()
    finally:
        client.close()


def test_client_close_fails_running_job(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        job = client.submit(lambda: inst.exec("hang"))
        deadline = time.monotonic() + 2.0
        while not ciw.pending and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ciw.pending
        assert job.status().state == "running"

        client.close()
        assert job.wait(2.0) is True
        with pytest.raises(SessionGone):
            job.result()
        status = job.status()
        assert status.state == "failed"
        assert status.error_type == "SessionGone"
        assert status.error_code == "SESSION_GONE"
    finally:
        client.close()


def test_agent_shutdown_cleans_runtime(stack) -> None:
    agent, ciw = stack
    assert agent._instance_file.exists()

    ciw._send("SHUTDOWN")

    assert agent.stopping.wait(2.0)
    deadline = time.monotonic() + 2.0
    while agent._instance_file.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not agent._instance_file.exists()


def test_hello_forwards_inline_budget(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime, inline=8192, chunk=32768)
    try:
        assert client.instance("ABCD2345").exec("1 + 2").value == 3
        line = next(line for line in ciw.lines if line.startswith("INLINE "))
        parts = line.split(" ")
        assert len(parts) == 3
        assert parts[1].startswith("s_")
        assert parts[2] == "8192"
        chunk_line = next(line for line in ciw.lines if line.startswith("CHUNK "))
        chunk_parts = chunk_line.split(" ")
        assert len(chunk_parts) == 3
        assert chunk_parts[1].startswith("s_")
        assert chunk_parts[2] == "32768"
    finally:
        client.close()


def test_instance_creation_fetches_official_functions_once(stack) -> None:
    agent, ciw = stack
    ciw.official_functions = ["dbCreateRect", "Bad?", "_hidden", "dbCreateRect"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        function_dir = dir(inst.namespace().func)
        assert "dbCreateRect" in function_dir
        assert "Bad?" not in function_dir
        assert "_hidden" not in function_dir
        assert inst._official_functions == ("dbCreateRect",)
        assert "dbCreateRect" not in dir(inst.namespace("ycGeom").func)

        fetched = sum('"op":"official_functions"' in line for line in ciw.lines)
        assert fetched == 1
        assert client.instance("ABCD2345") is inst
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
    finally:
        client.close()


def test_search_functions_uses_cached_official_functions(stack) -> None:
    agent, ciw = stack
    ciw.official_functions = ["dbCreateRect", "Bad?", "_hidden", "dbCreateRect", "geOpen"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        namespace = inst.namespace()

        assert namespace.search_functions("db") == (namespace.func.dbCreateRect,)
        assert namespace.search_functions("Create") == (namespace.func.dbCreateRect,)
        assert namespace.search_functions("^db.*Rect$") == (namespace.func.dbCreateRect,)
        assert namespace.search_functions() == (
            namespace.func.dbCreateRect,
            namespace.func.geOpen,
        )
        assert namespace.search_functions("missing") == ()
        assert namespace.search_functions("dbCreateRect")[0] is namespace.func.dbCreateRect
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1

        with pytest.raises(ValueError):
            inst.namespace("ycGeom").search_functions()
        with pytest.raises(TypeError):
            namespace.search_functions(None)
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
    finally:
        client.close()


def test_default_lazy_init_defers_until_completion(stack) -> None:
    agent, ciw = stack
    ciw.official_functions = ["dbCreateRect", "Bad?", "_hidden", "dbCreateRect"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst._official_functions is None
        assert not any('"op":"official_functions"' in line for line in ciw.lines)

        lazy_via_session = client.sessions[0].instance()
        assert lazy_via_session is inst
        assert not any('"op":"official_functions"' in line for line in ciw.lines)

        function_dir = dir(inst.namespace().func)
        assert "dbCreateRect" in function_dir
        assert "Bad?" not in function_dir
        assert "_hidden" not in function_dir
        assert inst.namespace().search_functions("db") == (inst.namespace().func.dbCreateRect,)
        assert inst._official_functions == ("dbCreateRect",)
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
    finally:
        client.close()


def test_existing_lazy_instance_can_be_initialized_explicitly(stack) -> None:
    agent, ciw = stack
    ciw.official_functions = ["dbCreateRect"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst._official_functions is None
        assert not any('"op":"official_functions"' in line for line in ciw.lines)

        assert client.instance("ABCD2345", lazy_init=False) is inst
        assert inst._official_functions == ("dbCreateRect",)
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
    finally:
        client.close()


def test_explicit_eager_init_warms_instance(stack) -> None:
    agent, ciw = stack
    ciw.official_functions = ["dbCreateRect"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345", lazy_init=False)
        assert inst._official_functions == ("dbCreateRect",)
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
        assert client.sessions[0].instance(lazy_init=False) is inst
        assert sum('"op":"official_functions"' in line for line in ciw.lines) == 1
    finally:
        client.close()


def test_lazy_init_default_still_validates_bool(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        with pytest.raises(TypeError, match="lazy_init must be a boolean"):
            client.instance("ABCD2345", lazy_init=1)
    finally:
        client.close()


def test_busy_reports_idle(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        status = inst.busy()
        assert status.state == "idle"
    finally:
        client.close()


def test_function_doc_roundtrip_and_cache(stack) -> None:
    agent, ciw = stack
    ciw.help_docs["dbCreateRect"] = "Draws a rectangle."
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        call = inst.namespace().func.dbCreateRect
        assert call.help() == "Draws a rectangle."
        assert call.__doc__ == "Draws a rectangle."
        assert inst.namespace().func["dbCreateRect"] is call
        assert call.__doc__ == "Draws a rectangle."

        assert len(ciw.help_requests) == 1
        request = ciw.help_requests[0]
        assert request["op"] == "function_help"
        assert request["name"] == "dbCreateRect"
        assert request["namespace"] == "IL"
    finally:
        client.close()


def test_function_describe_and_arglist_roundtrip(stack) -> None:
    agent, ciw = stack
    ciw.describe_docs["dbCreateRect"] = (
        "Symbol dbCreateRect has a function definition.\n"
        'Its argument list is (g_general g_general "gg")\n'
    )
    ciw.arglists["dbCreateRect"] = [Symbol("t_string"), Symbol("S_stringSymbol"), "tS"]
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        call = inst.namespace().func.dbCreateRect

        assert call.describe() == (
            "Symbol dbCreateRect has a function definition.\n"
            'Its argument list is (g_general g_general "gg")'
        )
        arglist_result = call.arglist()
        assert arglist_result == (Symbol("t_string"), Symbol("S_stringSymbol"), "tS")
        assert isinstance(arglist_result, tuple)

        describe_request = ciw.describe_requests[0]
        assert describe_request["op"] == "function_describe"
        assert describe_request["name"] == "dbCreateRect"
        assert describe_request["namespace"] == "IL"

        arglist_request = ciw.arglist_requests[0]
        assert arglist_request["op"] == "function_arglist"
        assert arglist_request["name"] == "dbCreateRect"
        assert arglist_request["namespace"] == "IL"
    finally:
        client.close()


def test_macro_form_roundtrip_over_local_transport(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        ciw.live_lists = True
        inst = client.instance("ABCD2345")
        ns = inst.namespace()
        ns.var.items = [1, 2, 3]

        result = ns.func.foreach(
            Symbol("mapcar"),
            x := SkillForm("x"),
            ns.var.items,
            x + 1,
        )
        assert result == "foreach(mapcar x IL:::items x + 1)"
        assert ciw.form_requests[-1]["op"] == "call_form"
        assert ciw.form_requests[-1]["form"] == result

        literal = ns.func.foreach(
            Symbol("mapcar"),
            x,
            [1, 2, 3],
            x + 1,
        )
        assert literal == "foreach(mapcar x list(1 2 3) x + 1)"
        assert ciw.form_requests[-1]["form"] == literal

        condition = SkillForm("1") + 1 >= 2
        selected = ns.func.when(condition, ns.func.list.form(5, 6))
        assert selected == "when(1 + 1 >= 2 list(5 6))"

        grouped = ns.func.when(SkillForm("t"), SkillForm("1 + 1", "3 + 3"))
        assert grouped == "when(t {1 + 1 3 + 3})"

        table_row = SkillForm("row")
        mapped_table = ns.func.foreach(
            Symbol("mapcar"),
            table_row,
            ns.var.items,
            table_row.name,
        )
        assert mapped_table == (
            "foreach(mapcar row IL:::items ycSkillConnect::FormGetAttr(row 'name))"
        )
        assert ciw.form_requests[-1]["form"] == mapped_table

        object_item = SkillForm("item")
        assert ns.func.when(SkillForm("t"), object_item.name) == (
            "when(t ycSkillConnect::FormGetAttr(item 'name))"
        )
        assert ns.func.when(SkillForm("t"), object_item.method(1)) == (
            "when(t funcall(ycSkillConnect::FormGetAttr(item 'method) 1))"
        )
        assert ns.func.when(SkillForm("t"), object_item["name"]) == (
            'when(t ycSkillConnect::FormGetItem(item "name"))'
        )
        assert ns.func.when(SkillForm("t"), SkillForm("13") % 4) == (
            "when(t ycSkillConnect::FormModulo(13 4))"
        )
        assert ns.func.when(SkillForm("t"), SkillForm("13") // 4) == (
            "when(t ycSkillConnect::FormFloorDiv(13 4))"
        )
        assert ns.func.when(SkillForm("t"), +SkillForm("5")) == (
            "when(t ycSkillConnect::FormUnaryPlus(5))"
        )
        assert ns.func.when(SkillForm("t"), SkillForm("x")[1:3]) == (
            "when(t ycSkillConnect::FormGetSlice(x 1 3 nil))"
        )
        assert ns.func.when(SkillForm("t"), SkillForm("1") == 1) == "when(t 1 == 1)"
        assert ns.func.when(SkillForm("t"), SkillForm("1") != 2) == "when(t 1 != 2)"
        assert ns.func.when(SkillForm("t"), abs(SkillForm("x"))) == "when(t abs(x))"
        assert ns.func.when(SkillForm("t"), math.floor(SkillForm("x"))) == ("when(t floor(x))")
        assert ns.func.when(SkillForm("t"), math.ceil(SkillForm("x"))) == ("when(t ceiling(x))")
        assert ns.func.when(SkillForm("t"), SkillForm("1 + 1\n3 + 3")) == ("when(t {1 + 1\n3 + 3})")
    finally:
        client.close()


def test_large_argument_upload_and_variable_roundtrip(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        big_list = list(range(80000))
        assert inst._op("set_var", name="bigList", value=big_list) is True
        assert inst._op("get_var", name="bigList") == big_list

        big_text = "x" * 300000
        assert inst._op("set_var", name="bigText", value=big_text) is True
        assert inst._op("get_var", name="bigText") == big_text
    finally:
        client.close()


def test_list_assignment_keeps_remote_identity(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        ns = inst.namespace()
        # 让 FakeCiw 像真实 SKILL 一样把 list 变量返回成引用。
        ciw.live_lists = True

        ns.var.a = [1, 2, 3]
        ns.var.b = ns.var.a
        assert inst.exec("eq(a b)").value is True

        b = ns.var.b
        ns.var.c = b
        assert inst.exec("eq(a c)").value is True

        ns.var.d = [*b]
        # SKILL 的 nil 在客户端映射为 []，这里只断言 eq 的结果不为真。
        assert not inst.exec("eq(a d)").value
    finally:
        client.close()


def test_live_list_cursor_iteration_over_agent(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        ns = inst.namespace()
        ciw.live_lists = True

        ns.var.big = list(range(600))
        big = ns.var.big
        assert isinstance(big, SkillList)
        assert list(SkillListIter(big, 256)) == list(range(600))
        assert sum('"op":"list_iter_begin"' in line for line in ciw.lines) == 1
        assert sum('"op":"list_iter_next"' in line for line in ciw.lines) >= 3

        ciw.lines.clear()
        ns.var.exact = list(range(512))
        exact = ns.var.exact
        assert list(SkillListIter(exact, 256)) == list(range(512))
        assert sum('"op":"list_iter_begin"' in line for line in ciw.lines) == 1
        assert sum('"op":"list_iter_next"' in line for line in ciw.lines) == 2

        ciw.lines.clear()
        ns.var.small = [1, 2, 3]
        small = ns.var.small
        iterator = iter(small)
        assert next(iterator) == 1
        assert sum('"op":"list_iter_next_page"' in line for line in ciw.lines) == 1
        assert '"args":[64,8192]' in next(
            line for line in ciw.lines if '"op":"list_iter_next_page"' in line
        )
        iterator.close()  # type: ignore[attr-defined]

        ciw.lines.clear()
        ns.var.empty = []
        empty = ns.var.empty
        assert isinstance(empty, SkillList)
        assert list(empty) == []
        assert sum('"op":"list_iter_begin"' in line for line in ciw.lines) == 1
        assert sum('"op":"list_iter_next_page"' in line for line in ciw.lines) == 1

        ciw.lines.clear()
        iterator = iter(big)
        assert next(iterator) == 0
        assert sum('"op":"list_iter_next_page"' in line for line in ciw.lines) == 1
        iterator.close()  # type: ignore[attr-defined]
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            releases = [
                line
                for line in ciw.lines
                if line.startswith(("RELEASE ", "RELEASE_BATCH ")) and " i" in line
            ]
            if releases:
                break
            time.sleep(0.02)
        else:
            raise AssertionError("closing a list iterator did not release its cursor")
    finally:
        client.close()


def test_deep_copy_over_agent_returns_native_nested_lists(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        ns = inst.namespace()
        ciw.live_lists = True

        ns.var.nested = [1, [2, 3]]
        nested = ns.var.nested
        assert isinstance(nested, SkillList)

        shallow = nested.to_list()
        assert isinstance(shallow[1], SkillList)
        assert shallow[1].to_list() == [2, 3]

        ciw.auto_page_size = 1
        shallow_iter = list(nested)
        assert isinstance(shallow_iter[1], SkillList)

        deep_iter = list(SkillListIter(nested, deep=True))
        assert deep_iter == [1, [2, 3]]
        assert isinstance(deep_iter[1], list)
        assert not isinstance(deep_iter[1], SkillList)

        assert nested.to_list(deep=True) == [1, [2, 3]]
        assert any('"op":"list_deep_copy"' in line for line in ciw.lines)
    finally:
        client.close()


def test_upload_and_release_lines_carry_session(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst._op("set_var", name="bigList", value=list(range(80000))) is True
        inst._release("r_test", flush=True)

        begin = next(line for line in ciw.lines if line.startswith("ARG_BEGIN "))
        assert len(begin.split(" ")) == 5
        assert begin.split(" ")[4].startswith("s_")

        chunks = [line for line in ciw.lines if line.startswith("ARG_CHUNK ")]
        assert chunks
        for line in chunks:
            parts = line.split(" ")
            assert len(parts) == 5
            assert parts[2].isdigit()
            assert parts[3].startswith("s_")

        end = next(line for line in ciw.lines if line.startswith("ARG_END "))
        assert len(end.split(" ")) == 3
        assert end.split(" ")[2].startswith("s_")

        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            release = [line for line in ciw.lines if line.startswith("RELEASE_BATCH ")]
            if release:
                assert release[0] == "RELEASE_BATCH " + begin.split(" ")[4] + " r_test"
                return
            time.sleep(0.02)
        raise AssertionError("RELEASE_BATCH was not sent with its session id")
    finally:
        client.close()


def test_nested_large_argument_roundtrip(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        nested = [
            "small",
            "x" * 300000,
            [1, 2, {"blob": "y" * 200000}],
        ]
        assert inst._op("set_var", name="nested", value=nested) is True
        loaded = inst._op("get_var", name="nested")
        assert loaded[:2] == nested[:2]
        assert loaded[2][:2] == [1, 2]
        assert isinstance(loaded[2][2], SkillTable)
        assert loaded[2][2]["blob"] == "y" * 200000

        table = {"blob": "z" * 300000, "count": 1}
        assert inst._op("set_var", name="tableArg", value=table) is True
        loaded_table = inst._op("get_var", name="tableArg")
        assert loaded_table["blob"] == table["blob"]
        assert loaded_table["count"] == 1

        starts = [line for line in ciw.lines if line.startswith("ARG_BEGIN ")]
        assert len(starts) >= 3
    finally:
        client.close()


def test_chunked_result_and_query_receipt(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        result = inst.exec("chunked", timeout=5.0)
        assert result.ok
        assert result.value == [1, 2, 3, 4]
        assert result.chunked is True
        assert result.request_id is not None

        pulls = [line for line in ciw.lines if line.startswith("XFER_NEXT ")]
        assert len(pulls) == 3
        for line in pulls:
            parts = line.split(" ")
            assert len(parts) == 3
            assert parts[2].startswith("s_")

        queried = inst.query(result.request_id)
        assert queried.ok
        assert queried.value is None
        assert queried.chunked is True
    finally:
        client.close()


def test_result_timing_fields_inline_and_chunked(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        ciw.slow_delay = 0.2
        inline = inst.exec("slow", timeout=5.0)
        assert inline.ok
        assert inline.exec_ms >= 150
        assert inline.transfer_ms >= 0
        assert inline.duration_ms == (inline.queue_ms + inline.exec_ms + inline.transfer_ms)

        ciw.chunk_delay = 0.08
        chunked = inst.exec("chunked", timeout=5.0)
        assert chunked.ok
        assert chunked.chunked is True
        # 两个数据块加一次结束确认，每步 80ms。
        assert chunked.transfer_ms >= 150
        assert chunked.duration_ms == (chunked.queue_ms + chunked.exec_ms + chunked.transfer_ms)
    finally:
        client.close()


def test_result_queue_ms_reflects_waiting(stack) -> None:
    agent, ciw = stack
    first = Client.local(runtime=agent.runtime)
    second = Client.local(runtime=agent.runtime)
    results = []
    try:
        first_inst = first.instance("ABCD2345")
        second_inst = second.instance("ABCD2345")
        ciw.slow_delay = 0.25
        worker = threading.Thread(
            target=lambda: results.append(first_inst.exec("slow", timeout=5.0)),
        )
        worker.start()
        deadline = time.monotonic() + 2.0
        while agent.running is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert agent.running is not None

        queued = second_inst.exec("1 + 2", timeout=5.0)
        worker.join(timeout=5.0)

        assert results and results[0].ok
        assert queued.ok
        assert queued.queue_ms >= 150
        assert queued.duration_ms == (queued.queue_ms + queued.exec_ms + queued.transfer_ms)
    finally:
        first.close()
        second.close()


def test_namespace_call_over_local_transport(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst.namespace.ycGeom.function.list(1, 2, 3) == [1, 2, 3]
    finally:
        client.close()


def test_queue_busy_and_queue_false(stack) -> None:
    agent, ciw = stack
    client_a = Client.local(runtime=agent.runtime)
    client_b = Client.local(runtime=agent.runtime)
    try:
        inst_a = client_a.instance("ABCD2345")
        inst_b = client_b.instance("ABCD2345")
        ciw.slow_delay = 0.6
        results = []
        worker = threading.Thread(
            target=lambda: results.append(inst_a.exec("slow", timeout=5.0)),
        )
        worker.start()
        deadline = time.monotonic() + 2.0
        while agent.running is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert agent.running is not None
        assert inst_b.busy(timeout=0.2).state == "busy"

        rejected = inst_b.exec("1 + 2", timeout=1.0, queue=False)
        assert rejected.status == "busy"
        assert agent.jobs.qsize() == 0

        queued = inst_b.exec("1 + 2", timeout=5.0)
        assert queued.ok
        assert queued.value == 3

        worker.join(5.0)
        assert results and results[0].ok
    finally:
        client_a.close()
        client_b.close()


def test_disconnect_cancels_queued_job(stack) -> None:
    agent, ciw = stack
    client_a = Client.local(runtime=agent.runtime)
    client_b = Client.local(runtime=agent.runtime)
    try:
        inst_a = client_a.instance("ABCD2345")
        inst_b = client_b.instance("ABCD2345")
        ciw.slow_delay = 0.6
        results = []
        worker = threading.Thread(
            target=lambda: results.append(inst_a.exec("slow", timeout=5.0)),
        )
        worker.start()
        deadline = time.monotonic() + 2.0
        while agent.running is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert agent.running is not None

        queued = []

        def run_queued() -> None:
            with contextlib.suppress(SkillConnectError):
                queued.append(inst_b.exec("5 + 6", timeout=5.0))

        queued_thread = threading.Thread(target=run_queued)
        queued_thread.start()
        deadline = time.monotonic() + 2.0
        while agent.jobs.qsize() == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert agent.jobs.qsize() == 1
        client_b.close()

        worker.join(5.0)
        queued_thread.join(5.0)
        assert results and results[0].ok
        assert not any("5 + 6" in line for line in ciw.lines if line.startswith("EXEC "))
    finally:
        client_a.close()
        client_b.close()


def test_uncertain_result_can_be_queried_later(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345", timeout=0.2)
        result = inst.exec("hang")
        assert result.status == "uncertain"
        assert result.request_id is not None

        ciw.respond_late(result.request_id, 42)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            queried = inst.query(result.request_id)
            if queried.ok and queried.value == 42:
                return
            time.sleep(0.05)
        raise AssertionError("late result was not stored as a receipt")
    finally:
        client.close()


def test_wait_receipt_polls_until_late_result(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345", timeout=0.2)
        result = inst.exec("hang")
        assert result.status == "uncertain"
        assert result.request_id is not None
        exec_lines = sum(line.startswith("EXEC ") for line in ciw.lines)

        def respond_late() -> None:
            time.sleep(0.25)
            ciw.respond_late(result.request_id, 42)

        responder = threading.Thread(target=respond_late, daemon=True)
        responder.start()
        receipt = inst.wait_receipt(result.request_id, timeout=3.0, interval=0.05)
        responder.join(timeout=1.0)
        assert receipt.ok
        assert receipt.value == 42
        assert sum(line.startswith("EXEC ") for line in ciw.lines) == exec_lines
    finally:
        client.close()


def test_wait_receipt_times_out_without_replay(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        with pytest.raises(SkillTimeout) as excinfo:
            inst.wait_receipt("r_missing", timeout=0.2, interval=0.05)
        assert excinfo.value.request_id == "r_missing"
        assert not any(line.startswith("EXEC ") for line in ciw.lines)
    finally:
        client.close()


def test_wait_receipt_validates_arguments(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        with pytest.raises(TypeError):
            inst.wait_receipt(None)
        with pytest.raises(ValueError):
            inst.wait_receipt("")
        with pytest.raises(TypeError):
            inst.wait_receipt("r_1", timeout=None)
        with pytest.raises(ValueError):
            inst.wait_receipt("r_1", timeout=0)
        with pytest.raises(TypeError):
            inst.wait_receipt("r_1", interval=True)
        with pytest.raises(ValueError):
            inst.wait_receipt("r_1", interval=0)
    finally:
        client.close()


def test_agent_close_surfaces_session_gone(stack) -> None:
    agent, _ = stack
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345", lazy_init=False)
        agent._cleanup()
        assert inst._transport_obj is not None
        inst._transport_obj.close()
        time.sleep(0.1)
        with pytest.raises(SkillConnectError):
            inst.exec("1 + 2", timeout=1.0)
    finally:
        client.close()


def test_client_close_releases_session(stack) -> None:
    agent, ciw = stack
    client = Client.local(runtime=agent.runtime)
    try:
        client.instance("ABCD2345").exec("1 + 2")
    finally:
        client.close()
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if any(line.startswith("RELEASE_SESSION ") for line in ciw.lines):
            return
        time.sleep(0.02)
    raise AssertionError("RELEASE_SESSION was not sent on client close")


def test_instance_exit_graceful_local(stack, monkeypatch) -> None:
    agent, _ = stack
    # FakeCiw 与被测 Agent 同进程，无法等待真实 CIW PID 消失；这里直接模拟已退出。
    monkeypatch.setattr("skill_connect.client.instance.process_alive", lambda pid: False)
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst.exit(timeout=2.0) is None
        assert inst._closed is True
        assert client.active_instances == ()
        assert client._closed is False
        assert agent.stopping.wait(2.0)
        assert not agent._instance_file.exists()
        assert inst.exit(timeout=2.0) is None
    finally:
        client.close()


def test_agent_stays_alive_until_ciw_closes_after_exit_go(stack, monkeypatch) -> None:
    agent, ciw = stack
    ciw.exit_delay = 0.4
    monkeypatch.setattr("skill_connect.client.instance.process_alive", lambda pid: False)
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        assert inst.exit(timeout=2.0) is None
        # EXIT_GO 已发出但 CIW 尚未消失：Agent 保持服务，供退出超时期间侧路诊断。
        assert not agent.stopping.is_set()
        assert agent.stopping.wait(2.0)
    finally:
        client.close()


def test_ciw_watch_does_not_lose_wakeup_during_poll(stack, monkeypatch) -> None:
    agent, _ = stack
    calls = []
    second_call = threading.Event()
    original = agent._clean_transfers

    def clean_transfers() -> None:
        calls.append(time.monotonic())
        original()
        if len(calls) == 1:
            agent._watch_wake.set()
        elif len(calls) >= 2:
            second_call.set()

    monkeypatch.setattr(agent, "_clean_transfers", clean_transfers)
    agent._watch_wake.set()
    assert second_call.wait(1.0)


def test_instance_exit_timeout_keeps_instance_usable(stack) -> None:
    agent, ciw = stack
    ciw.ignore_exit = True
    client = Client.local(runtime=agent.runtime)
    try:
        inst = client.instance("ABCD2345")
        with pytest.raises(SkillTimeout, match="did not exit"):
            inst.exit(timeout=0.2)
        assert inst._closed is False
        assert client.active_instances == (inst,)
        assert not agent.stopping.is_set()
        assert inst.exec("1 + 1").value == 2
    finally:
        client.close()
