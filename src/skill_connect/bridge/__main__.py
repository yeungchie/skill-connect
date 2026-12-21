import sys


def _run() -> int:
    try:
        from .core import main
    except ModuleNotFoundError as exc:
        if exc.name != "tomli":
            raise
        print(exc, file=sys.stderr)
        return 2
    return main()


if __name__ == "__main__":
    raise SystemExit(_run())
