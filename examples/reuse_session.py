"""Reuse an existing Virtuoso session, or start one headless_gui instance and reuse it."""

import argparse

from skill_connect import Client


def _code_key(code):
    return code.replace("-", "").replace(" ", "").upper()


def build_parser():
    parser = argparse.ArgumentParser(
        description="Run SKILL expressions against an existing session without restarting Virtuoso."
    )
    parser.add_argument(
        "expressions",
        nargs="*",
        default=["1 + 2"],
        help="SKILL expressions to run",
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--code", help="Existing instance code")
    target.add_argument("--label", help="Existing instance label")
    parser.add_argument(
        "--start-gui",
        action="store_true",
        help="Start one headless_gui instance when no existing session matches",
    )
    parser.add_argument("--gui-command", default="virtuoso")
    parser.add_argument("--window-manager", default=None)
    parser.add_argument("--screen", default="1280x800x24")
    return parser


def select_session(client, args):
    sessions = client.sessions
    if args.code is not None:
        matches = [item for item in sessions if item.code == _code_key(args.code)]
    elif args.label is not None:
        matches = [item for item in sessions if item.label == args.label]
    elif len(sessions) == 1:
        matches = list(sessions)
    elif not sessions:
        matches = []
    else:
        raise SystemExit("multiple sessions are running; pass --code or --label")
    if len(matches) > 1:
        raise SystemExit("ambiguous label; pass --code instead")
    return matches[0] if matches else None


def run_all(instance, expressions):
    for expression in expressions:
        result = instance.exec(expression)
        print(f"{expression!r} -> {result.status} {result.value!r}")
        if not result.ok:
            result.raise_for_status()


def main():
    args = build_parser().parse_args()
    with Client.from_config() as client:
        session = select_session(client, args)
        if session is not None:
            print(f"reusing session {session.code} ({session.origin})")
            with session.instance() as inst:
                run_all(inst, args.expressions)
            return 0
        if not args.start_gui:
            raise SystemExit("no live session matched; pass --start-gui to start one")
        print("starting one headless_gui instance for this run")
        with client.headless_gui(
            args.gui_command,
            screen=args.screen,
            window_manager=args.window_manager,
        ) as inst:
            print(f"reusing session {inst.code} for {len(args.expressions)} expression(s)")
            run_all(inst, args.expressions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
