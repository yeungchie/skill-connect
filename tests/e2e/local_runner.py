"""Standalone local-transport acceptance runner.

This file is sent to the server through the installed run-python launcher. It
uses only the runtime Python package and the public client API; pytest and the
repository checkout are not required on the server.
"""

import json
import os
import subprocess
import sys

from skill_connect import (
    Client,
    SkillListIter,
    SkillTable,
    Symbol,
)


def main():
    runtime, code, label = sys.argv[1:4]
    inline = int(sys.argv[4]) if len(sys.argv) > 4 else 4096
    chunk = int(sys.argv[5]) if len(sys.argv) > 5 else 8192
    headless_timeout = float(sys.argv[6]) if len(sys.argv) > 6 else 60.0
    ciw_command = sys.argv[7] if len(sys.argv) > 7 else ""
    client = Client.local(runtime=runtime, inline=inline, chunk=chunk)
    cleanup = []
    try:
        assert client.check_connection() is None
        sessions = client.sessions
        matched = next((item for item in sessions if item.code == code), None)
        assert matched is not None, [item.code for item in sessions]
        assert matched.label == label

        with matched.instance() as instance:
            assert instance.code == code
            assert instance.label == label
            assert client.active_instances == (instance,)
            result = instance.exec("1 + 2", timeout=10.0)
            assert result.ok and result.value == 3
            failed = instance.exec("error('local-e2e')", timeout=10.0)
            assert not failed.ok and failed.error is not None

            namespace = instance.namespace()
            assert namespace.name == "IL"
            assert namespace.instance is instance
            names = [name for name in dir(namespace.func) if not name.startswith("_")]
            assert names

            a_name = "localA" + code
            b_name = "localB" + code
            d_name = "localD" + code
            items_name = "localItems" + code
            cleanup.extend([a_name, b_name, d_name, items_name])
            setattr(namespace.var, a_name, [1, 2, 3])
            setattr(namespace.var, b_name, getattr(namespace.var, a_name))
            b = getattr(namespace.var, b_name)
            b.append(4)
            assert instance.exec(f"eq({a_name} {b_name})").value is True
            setattr(namespace.var, d_name, [*getattr(namespace.var, b_name)])
            assert not instance.exec(f"eq({a_name} {d_name})").value

            setattr(namespace.var, items_name, [1, 2, 3, 4, 5])
            items = getattr(namespace.var, items_name)
            iterator = SkillListIter(items, page_size=1)
            assert next(iterator) == 1
            items[1] = 22
            assert next(iterator) == 22
            iterator.close()  # type: ignore[attr-defined]
            assert list(items) == [1, 22, 3, 4, 5]
            assert list(SkillListIter(items, page_size=2)) == [1, 22, 3, 4, 5]

            table_var = "localTable" + code
            cleanup.append(table_var)
            table = namespace.func.makeTable("local-table-" + code, 77)
            setattr(namespace.var, table_var, table)
            live_table = getattr(namespace.var, table_var)
            assert isinstance(live_table, SkillTable)
            assert live_table["missing"] == 77
            live_table["items"] = [10, 20]
            live_table["items"][1] = 99
            assert live_table["items"].to_list() == [10, 99]

            local_table = SkillTable([(Symbol("s"), 1), ("str", 2)])
            local_table_var = "localLiteral" + code
            cleanup.append(local_table_var)
            setattr(namespace.var, local_table_var, local_table)
            restored = getattr(namespace.var, local_table_var)
            assert restored[Symbol("s")] == 1
            assert restored["str"] == 2

            plist_name = "localPlist" + code
            instance.exec(
                f"putprop('{plist_name} 10 'x) putprop('{plist_name} 20 'y)"
            ).raise_for_status()
            plist = namespace.plist(Symbol(plist_name))
            assert plist.x == 10 and plist["y"] == 20
            plist.x = 30
            assert instance.exec(f"get('{plist_name} 'x)").value == 30

            dpl_var = "localDpl" + code
            cleanup.append(dpl_var)
            instance.exec(f"{dpl_var} = list(nil 'x 10 'y 20)").raise_for_status()
            dpl = namespace.dpl(dpl_var)
            assert dpl.x == 10 and dpl["y"] == 20
            dpl.x = 15
            assert instance.exec(f"get({dpl_var} 'x)").value == 15

            point = instance.namespace.ycGeom.func.Point([3, 4])
            assert point.x() == 3.0
            assert point.y() == 4.0
            assert point.distanceTo(instance.namespace.ycGeom.func.Point([0, 0])) == 5.0
            assert point.__skill__.has("x")
            path = instance.namespace("ycPathLib").func.Path("a/b.txt")
            assert path.name() == "b.txt"

            big_list = list(range(5000))
            big_text = "x" * 50000
            big_list_var = "localBigList" + code
            big_text_var = "localBigText" + code
            cleanup.extend([big_list_var, big_text_var])
            setattr(namespace.var, big_list_var, big_list)
            assert getattr(namespace.var, big_list_var).to_list() == big_list
            setattr(namespace.var, big_text_var, big_text)
            assert getattr(namespace.var, big_text_var) == big_text

            for name in cleanup:
                del namespace.variable[name]

        assert client.active_instances == ()
        run_result = client.run(["sh", "-c", "printf local-run"], text=True)
        assert run_result.returncode == 0
        assert run_result.stdout == "local-run"

        env = os.environ.copy()
        env["SKILL_CONNECT_RUNTIME_DIR"] = runtime
        cli_sessions = subprocess.run(
            [sys.executable, "-m", "skill_connect", "sessions", "--local", "--json"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert cli_sessions.returncode == 0, cli_sessions.stderr
        assert any(item["code"] == code for item in json.loads(cli_sessions.stdout))
        cli_exec = subprocess.run(
            [
                sys.executable,
                "-m",
                "skill_connect",
                "exec",
                "--local",
                "--code",
                code,
                "20 + 22",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert cli_exec.returncode == 0, cli_exec.stderr
        assert cli_exec.stdout.strip() == "42"

        if ciw_command:
            headless_code = "HL" + code[-6:]
            with client.headless(
                ciw_command,
                code=headless_code,
                label="local-headless-" + headless_code.lower(),
                runtime=runtime,
                startup_timeout=headless_timeout,
            ) as headless:
                result = headless.exec("1 + 2", timeout=10.0)
                assert result.ok and result.value == 3
            assert all(item.code != headless_code for item in client.sessions)
    finally:
        client.close()

    print("LOCAL E2E PASS")


if __name__ == "__main__":
    main()
