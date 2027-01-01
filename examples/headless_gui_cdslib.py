"""Launch headless_gui in an isolated cwd that includes the project cds.lib."""

import argparse
from pathlib import Path

from skill_connect import Client


def write_cds_lib_fixture(workdir, project_dir):
    source = Path(project_dir).expanduser().resolve() / "cds.lib"
    if not source.is_file():
        raise SystemExit(f"cds.lib not found: {source}")
    target = Path(workdir).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    (target / "cds.lib").write_text(f"INCLUDE {source}\n", encoding="utf-8")
    return target


def main():
    parser = argparse.ArgumentParser(
        description="Run headless_gui in an isolated cwd with a cds.lib include fixture."
    )
    parser.add_argument("project_dir", type=Path, help="Directory containing the project cds.lib")
    parser.add_argument("workdir", type=Path, help="Isolated working directory for the GUI CIW")
    parser.add_argument("--command", default="virtuoso", help="GUI startup command")
    parser.add_argument("--code", default=None)
    parser.add_argument("--label", default=None)
    parser.add_argument("--screen", default="1280x800x24")
    parser.add_argument("--window-manager", default=None)
    args = parser.parse_args()

    target = write_cds_lib_fixture(args.workdir, args.project_dir)
    with Client.from_config() as client, client.headless_gui(
        args.command,
        code=args.code,
        label=args.label,
        cwd=str(target),
        screen=args.screen,
        window_manager=args.window_manager,
    ) as inst:
        print(inst.code, inst.label, target)


if __name__ == "__main__":
    main()
