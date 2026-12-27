"""Live value views returned by the protocol."""

from typing import Any

from ._common import MISSING, _skill_scalar_expr
from .dpl import DPL, DPLAccessor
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
    """Return a SKILL expression for a live reference or convertible scalar."""

    method = getattr(obj, "__skill_expr__", None)
    if callable(method):
        return method()
    scalar = _skill_scalar_expr(obj)
    if scalar is not None:
        return scalar
    raise TypeError(
        "skill_expr() expects a SKILL-convertible scalar or an object with "
        f"__skill_expr__(), got {type(obj).__name__}"
    )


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
