"""Live value views returned by the protocol."""

from ._common import MISSING
from .dpl import DPL, DPLAccessor
from .list import ListLocation, SkillList, SkillListIter
from .namespace import (
    FunctionNamespace,
    NamespaceCollection,
    SkillNamespace,
    VariableNamespace,
)
from .object import SkillObject
from .plist import PlistNamespace, SkillPlist
from .table import SkillTable
from .wire import BoundSymbol, Opaque, Symbol, WireRef, XferRef, key_identity

RemoteRef = SkillObject

__all__ = [
    "MISSING",
    "BoundSymbol",
    "DPL",
    "DPLAccessor",
    "FunctionNamespace",
    "ListLocation",
    "NamespaceCollection",
    "Opaque",
    "PlistNamespace",
    "RemoteRef",
    "SkillList",
    "SkillListIter",
    "SkillNamespace",
    "SkillObject",
    "SkillPlist",
    "SkillTable",
    "Symbol",
    "VariableNamespace",
    "WireRef",
    "XferRef",
    "key_identity",
]
