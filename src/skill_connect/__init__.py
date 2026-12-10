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
    from .local_client import LocalClient
    from .remote_client import RemoteClient

__version__ = "0.1.0"
PROTOCOL_VERSION = 2

__all__ = [
    "__version__",
    "PROTOCOL_VERSION",
    "Client",
    "LocalClient",
    "RemoteClient",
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
    if name == "LocalClient":
        from .local_client import LocalClient

        return LocalClient
    if name == "RemoteClient":
        from .remote_client import RemoteClient

        return RemoteClient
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
