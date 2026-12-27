"""Live value views returned by the protocol."""

from typing import Any

from ._common import MISSING, _skill_value_expr
from .dpl import DPL, DPLAccessor
from .form import SkillForm
from .list import ListLocation, SkillList, SkillListIter
from .namespace import (
    FunctionCall,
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


def skill_expr(obj: Any) -> str:
    """Return a SKILL expression for any value supported by the bridge."""

    return _skill_value_expr(obj)


__all__ = [
    "MISSING",
    "BoundSymbol",
    "DPL",
    "DPLAccessor",
    "FunctionCall",
    "FunctionNamespace",
    "ListLocation",
    "NamespaceCollection",
    "Opaque",
    "PlistNamespace",
    "RemoteRef",
    "SkillList",
    "SkillListIter",
    "SkillForm",
    "SkillNamespace",
    "SkillObject",
    "SkillPlist",
    "SkillTable",
    "Symbol",
    "VariableNamespace",
    "WireRef",
    "XferRef",
    "key_identity",
    "skill_expr",
]
