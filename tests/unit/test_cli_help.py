from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator

import pytest

from skill_connect import cli, server
from skill_connect.agent import core as agent_core
from skill_connect.bridge import core as bridge_core


def _walk_parsers(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for child in action.choices.values():
                yield from _walk_parsers(child)


@pytest.mark.parametrize(
    "factory",
    [
        cli.build_parser,
        server.build_parser,
        agent_core.build_parser,
        bridge_core.build_parser,
    ],
    ids=["client", "server", "agent", "bridge"],
)
def test_all_cli_arguments_have_help(
    factory: Callable[[], argparse.ArgumentParser],
) -> None:
    for parser in _walk_parsers(factory()):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for choice in action._choices_actions:
                    assert choice.help, f"{parser.prog}: subcommand {choice.dest} has no help"
                continue
            assert action.help, f"{parser.prog}: argument {action.dest} has no help"
