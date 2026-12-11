"""Python client for driving Cadence Virtuoso SKILL over SSH."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .client import Client
    from .instance import Instance
    from .local_client import LocalClient
    from .remote_client import RemoteClient
    from .result import Result
    from .values import (
        DPL,
        NamespaceCollection,
        RemoteRef,
        SkillNamespace,
        SkillObject,
        SkillPlist,
        SkillTable,
        Symbol,
        list2dpl,
    )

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
    if name == "Client":
        from .client import Client

        return Client
    if name == "Instance":
        from .instance import Instance

        return Instance
    if name == "Result":
        from .result import Result

        return Result
    if name in {
        "DPL",
        "NamespaceCollection",
        "RemoteRef",
        "SkillNamespace",
        "SkillObject",
        "SkillPlist",
        "SkillTable",
        "Symbol",
        "list2dpl",
    }:
        from . import values

        return getattr(values, name)
    raise AttributeError(name)
