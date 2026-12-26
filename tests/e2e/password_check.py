"""Interactive password-transport acceptance check.

Run this separately from the public-key e2e suite. The password is read with
getpass (or from the current process environment when explicitly exported) and
is never written to disk or printed.
"""

import argparse
import getpass
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from support import E2EConfigError, Harness, load_config  # noqa: E402

from skill_connect.errors import SkillConnectError  # noqa: E402


def main():
    parser = argparse.ArgumentParser(
        description="Test skill-connect over Paramiko SSH password authentication."
    )
    parser.add_argument("--host", default=None, help="Override SKILL_CONNECT_E2E_HOST")
    parser.add_argument("--user", default=None, help="Override SKILL_CONNECT_E2E_USER")
    parser.add_argument("--port", default=None, type=int, help="Override SKILL_CONNECT_E2E_PORT")
    parser.add_argument("--key", default=None, help="Override SKILL_CONNECT_E2E_KEY")
    args = parser.parse_args()

    try:
        config = load_config(
            overrides={
                "SKILL_CONNECT_E2E_HOST": args.host,
                "SKILL_CONNECT_E2E_USER": args.user,
                "SKILL_CONNECT_E2E_PORT": str(args.port) if args.port is not None else None,
                "SKILL_CONNECT_E2E_KEY": args.key,
            }
        )
    except E2EConfigError as exc:
        print(f"password_check: {exc}", file=sys.stderr)
        return 2

    password = os.environ.get("SKILL_CONNECT_E2E_PASSWORD")
    if not password:
        password = getpass.getpass("SSH password: ")
    if not password:
        print("password_check: password is empty", file=sys.stderr)
        return 2
    config = config.with_password(password)

    harness = None
    client = None
    process = None
    try:
        harness = Harness.create(config)
        code = "E2W" + os.urandom(3).hex().upper()
        label = "password-e2e-" + code.lower()
        process = harness.start_agent(code, label)
        client = harness.config.make_client(runtime=harness.runtime, log_dir=harness.logs)
        session = harness.wait_for_session(client, process)
        instance = client.instance(session.code)
        assert instance.exec("1 + 2", timeout=config.request_timeout).value == 3

        namespace = instance.namespace()
        namespace.variable.e2ePasswordValue = [1, 2, 3]
        assert namespace.variable.e2ePasswordValue.to_list() == [1, 2, 3]
        namespace.variable.e2ePasswordValue.append(4)
        assert namespace.variable.e2ePasswordValue.to_list() == [1, 2, 3, 4]
        del namespace.variable.e2ePasswordValue

        table = namespace.func.makeTable("password-e2e-table", 77)
        namespace.variable.e2ePasswordTable = table
        live = namespace.variable.e2ePasswordTable
        assert live["missing"] == 77
        live.value = 9
        assert live.value == 9
        del namespace.variable.e2ePasswordTable

        point = instance.namespace.ycGeom.func.Point([3, 4])
        assert point.distanceTo(instance.namespace.ycGeom.func.Point([0, 0])) == 5.0
        assert client.run(["sh", "-c", "printf password-run"], text=True).stdout == "password-run"
        print("PASSWORD E2E PASS")
        return 0
    except (E2EConfigError, SkillConnectError, AssertionError) as exc:
        print(f"password_check: {exc}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
        if harness is not None:
            if process is not None:
                harness.terminate(process)
            harness.close()


if __name__ == "__main__":
    raise SystemExit(main())
