"""Launch headless_gui in an isolated cwd that includes the project cds.lib."""

import argparse
import posixpath

from skill_connect import Client


def write_cds_lib_fixture(client, workdir, project_dir):
    if not project_dir.startswith("/") or not workdir.startswith("/"):
        raise SystemExit("pass absolute server-side paths for project_dir and workdir")
    project = project_dir.rstrip("/") or "/"
    target = workdir.rstrip("/") or "/"
    source = posixpath.join(project, "cds.lib")
    fixture = posixpath.join(target, "cds.lib")
    try:
        with client.open(source, "rb"):
            pass
    except OSError as exc:
        raise SystemExit(f"cannot read project cds.lib on the server: {source}: {exc}") from exc
    client.run(["mkdir", "-p", target], check=True)
    with client.open(fixture, "w", encoding="utf-8") as handle:
        handle.write(f"INCLUDE {source}\n")
    return target


def main():
    parser = argparse.ArgumentParser(
        description="Run headless_gui in an isolated cwd with a cds.lib include fixture."
    )
    parser.add_argument(
        "project_dir",
        help="Server-side directory containing the project cds.lib",
    )
    parser.add_argument("workdir", help="Server-side isolated working directory for the GUI CIW")
    parser.add_argument("--command", default="virtuoso", help="GUI startup command")
    parser.add_argument("--code", default=None)
    parser.add_argument("--label", default=None)
    parser.add_argument("--screen", default="1280x800x24")
    parser.add_argument("--window-manager", default=None)
    args = parser.parse_args()

    with Client.from_config() as client:
        target = write_cds_lib_fixture(client, args.workdir, args.project_dir)
        with client.headless_gui(
            args.command,
            cwd=target,
            code=args.code,
            label=args.label,
            screen=args.screen,
            window_manager=args.window_manager,
        ) as inst:
            print(inst.code, inst.label, target)


if __name__ == "__main__":
    main()
