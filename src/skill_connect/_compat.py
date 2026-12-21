"""Python 3.8 compatibility helpers."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Sequence


class _BooleanOptionalAction(argparse.Action):
    """argparse.BooleanOptionalAction 的 Python 3.8 等价实现。"""

    def __init__(
        self,
        option_strings: Sequence[str],
        dest: str,
        default: Any = None,
        type: Any = None,
        choices: Any = None,
        required: bool = False,
        help: str | None = None,
        metavar: str | None = None,
    ) -> None:
        options: list[str] = []
        for option_string in option_strings:
            options.append(option_string)
            if option_string.startswith("--"):
                options.append("--no-" + option_string[2:])
        if help is not None and default is not None and default is not argparse.SUPPRESS:
            help += " (default: %(default)s)"
        super().__init__(
            option_strings=options,
            dest=dest,
            nargs=0,
            default=default,
            type=type,
            choices=choices,
            required=required,
            help=help,
            metavar=metavar,
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: Any,
        option_string: str | None = None,
    ) -> None:
        if option_string is not None and option_string in self.option_strings:
            setattr(namespace, self.dest, not option_string.startswith("--no-"))

    def format_usage(self) -> str:
        return " | ".join(self.option_strings)


BooleanOptionalAction = getattr(argparse, "BooleanOptionalAction", _BooleanOptionalAction)


def write_text_lf(path: Path, text: str) -> None:
    """Write UTF-8 text with LF line endings."""

    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
