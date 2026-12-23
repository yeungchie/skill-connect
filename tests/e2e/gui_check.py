"""Interactive GUI-only acceptance check.

Load skill-connect in an existing GUI Virtuoso CIW, call
``ycSkillConnect::Start()``, then run this script with the resulting code or
label. It exercises operations that headless dbAccess cannot provide.
"""

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from support import E2EConfigError, load_config  # noqa: E402

from skill_connect import SkillList, SkillObject, Symbol  # noqa: E402
from skill_connect.errors import SkillConnectError  # noqa: E402


def _ask_target(args):
    if args.code and args.label:
        raise E2EConfigError("pass either --code or --label, not both")
    if args.code:
        return args.code, None
    if args.label:
        return None, args.label
    answer = input("Instance code (leave empty to enter a label): ").strip()
    if answer:
        return answer, None
    label = input("Instance label: ").strip()
    if not label:
        raise E2EConfigError("a code or label is required")
    return None, label


def _cellview_property(cellview, name):
    return getattr(cellview.__db__, name)


def _opened_cellview(namespace, opened):
    if isinstance(opened, SkillList):
        try:
            candidate = namespace.func.get(opened, Symbol("cellView"))
        except SkillConnectError:
            candidate = None
        if isinstance(candidate, SkillObject):
            return candidate
    try:
        candidate = opened.cellView
    except (AttributeError, SkillConnectError):
        candidate = None
    if isinstance(candidate, SkillObject):
        return candidate
    return namespace.func.geGetEditCellView()


def main():
    parser = argparse.ArgumentParser(description="GUI-only skill-connect acceptance check.")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--code", default=None, help="Running instance code")
    target.add_argument("--label", default=None, help="Running instance label")
    parser.add_argument(
        "--runtime",
        default=None,
        help="Custom Agent runtime directory; omit to use server config.toml",
    )
    parser.add_argument("--lib", default=None, help="Scratch library for the cellview test")
    parser.add_argument("--cell", default=None, help="Scratch cell for the cellview test")
    parser.add_argument("--view", default=None, help="View name for the cellview test")
    parser.add_argument("--layer", default=None, help="Layer name for dbCreateRect")
    parser.add_argument("--purpose", default=None, help="Purpose name for dbCreateRect")
    parser.add_argument(
        "--window-property",
        default=None,
        help="Window DB property to read and write back via ~>",
    )
    args = parser.parse_args()

    try:
        config = load_config(require_workdir=False, require_ciw=False)
        code, label = _ask_target(args)
    except E2EConfigError as exc:
        print(f"gui_check: {exc}", file=sys.stderr)
        return 2

    client = config.make_client(runtime=args.runtime)
    try:
        instance = client.instance(code) if code is not None else client.instance(label=label)
        namespace = instance.namespace()

        cellview = namespace.func.geGetEditCellView()
        if not cellview:
            print("gui_check: open a GUI cellview before running this check", file=sys.stderr)
            return 1
        print(
            "current cellview:",
            _cellview_property(cellview, "libName"),
            _cellview_property(cellview, "cellName"),
            _cellview_property(cellview, "viewName"),
        )

        if args.lib and args.cell:
            view = args.view or _cellview_property(cellview, "viewName")
            opened = namespace.func.geOpen(
                lib=args.lib,
                cell=args.cell,
                view=view,
                viewType="maskLayout",
                mode="a",
            )
            opened = _opened_cellview(namespace, opened)
            print(
                "geOpen:",
                _cellview_property(opened, "libName"),
                _cellview_property(opened, "cellName"),
                _cellview_property(opened, "viewName"),
            )
            if args.layer and args.purpose:
                rect = namespace.func.dbCreateRect(
                    opened,
                    [args.layer, args.purpose],
                    [[0, 0], [1, 1]],
                )
                namespace.func.dbDeleteObject(rect)
                print("dbCreateRect/dbDeleteObject: PASS")
            else:
                print("dbCreateRect/dbDeleteObject: SKIP (pass --layer and --purpose)")
        else:
            print("geOpen/dbCreateRect: SKIP (pass --lib and --cell)")

        window = namespace.func.hiGetCurrentWindow()
        if window:
            print("current window:", window.__skill__.printself())
            if args.window_property:
                before = getattr(window.__db__, args.window_property)
                setattr(window.__db__, args.window_property, before)
                after = getattr(window.__db__, args.window_property)
                if bool(after) != bool(before):
                    raise AssertionError(
                        f"window property {args.window_property!r} did not round-trip"
                    )
                print("window ~> write: PASS")
            else:
                print("window ~> write: SKIP (pass --window-property)")
        else:
            print("window ~> write: SKIP (no current window)")

        print("busy:", instance.busy())
        print("GUI E2E PASS")
        return 0
    except (E2EConfigError, SkillConnectError, AssertionError) as exc:
        print(f"gui_check: {exc}", file=sys.stderr)
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
