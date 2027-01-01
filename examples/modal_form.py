"""Run a blocking SKILL expression and handle an unexpected modal form via X11."""

import argparse

from skill_connect import Client
from skill_connect.errors import SkillConnectError


def _code_key(code):
    return code.replace("-", "").replace(" ", "").upper()


def run_skill(instance, code):
    return instance.exec(code)


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Run one SKILL expression in the background, wait for a modal window, "
            "perform one explicit X11 action, and collect the original result."
        )
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--code", help="Instance code")
    target.add_argument("--label", help="Instance label")
    parser.add_argument(
        "--skill",
        required=True,
        help="SKILL expression that may open a modal form",
    )
    parser.add_argument("--modal-timeout", type=float, default=10.0)
    parser.add_argument("--result-timeout", type=float, default=30.0)
    parser.add_argument("--screenshot", default=None, help="Save the modal content screenshot here")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--key", help="Send this keysym to the modal window, e.g. Return or Escape")
    action.add_argument("--close", action="store_true", help="Send WM_DELETE_WINDOW")
    action.add_argument(
        "--click",
        nargs=2,
        type=int,
        metavar=("PX", "PY"),
        help="Click screenshot pixel",
    )
    parser.add_argument("--modifiers", nargs="*", default=[], help="Modifiers for --key")
    return parser


def find_session(client, args):
    sessions = client.sessions
    if args.code is not None:
        matches = [item for item in sessions if item.code == _code_key(args.code)]
    else:
        matches = [item for item in sessions if item.label == args.label]
    if not matches:
        raise SystemExit(f"no live instance matched {args.code or args.label!r}")
    if len(matches) > 1:
        raise SystemExit("ambiguous label; pass --code instead")
    return matches[0]


def main():
    args = build_parser().parse_args()
    with Client.from_config() as client:
        session = find_session(client, args)
        with session.instance() as inst:
            job = client.submit(run_skill, inst, args.skill)
            with session.x11() as x11:
                dialog = x11.wait_modal(timeout=args.modal_timeout)
                if dialog is None:
                    print("modal: none")
                else:
                    print(
                        f"modal: id={dialog.window_id} title={dialog.title!r} "
                        f"protocols={dialog.protocols}"
                    )
                    shot = None
                    if args.screenshot is not None or args.click is not None:
                        shot = x11.screenshot(scope="content", window_id=dialog.window_id)
                        if args.screenshot is not None:
                            shot.save(args.screenshot)
                    if args.key is not None:
                        x11.key(dialog, args.key, modifiers=args.modifiers)
                    elif args.close:
                        x11.close_window(dialog)
                    else:
                        assert shot is not None and args.click is not None
                        shot.click(x11, args.click[0], args.click[1])
                    print(f"modal closed: {x11.wait_window_closed(dialog, timeout=5.0)}")
            if not job.wait(args.result_timeout):
                print(f"job still running: {job.job_id} {job.status().state}")
                return 2
            result = job.result()
            print(f"result: status={result.status} value={result.value!r}")
            if not result.ok:
                try:
                    result.raise_for_status()
                except SkillConnectError as exc:
                    print(f"error: {exc.code}: {exc}")
                return 1
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
