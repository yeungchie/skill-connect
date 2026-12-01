"""Python client for driving Cadence Virtuoso SKILL over SSH."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .client import (
        DPL,
        Client,
        Instance,
        NamespaceCollection,
        RemoteRef,
        Result,
        SkillNamespace,
        SkillObject,
        SkillPlist,
        SkillTable,
        Symbol,
        list2dpl,
    )

__version__ = "0.1.0"
PROTOCOL_VERSION = 1

__all__ = [
    "__version__",
    "PROTOCOL_VERSION",
    "Client",
    "DPL",
    "Instance",
    "NamespaceCollection",
    "RemoteRef",
    "Result",
    "SkillNamespace",
    "SkillObject",
    "SkillPlist",
    "SkillTable",
    "Symbol",
    "list2dpl",
]


def __getattr__(name: str) -> Any:
    if name in {
        "Client",
        "DPL",
        "Instance",
        "NamespaceCollection",
        "RemoteRef",
        "Result",
        "SkillNamespace",
        "SkillObject",
        "SkillPlist",
        "SkillTable",
        "Symbol",
        "list2dpl",
    }:
        from . import client

        return getattr(client, name)
    raise AttributeError(name)
