"""包入口的惰性导出与交互补全可见性。"""

import pytest

import skill_connect


def test_dir_lists_lazy_exports() -> None:
    # REPL 补全依赖 dir()，惰性导出的名字也必须出现。
    names = dir(skill_connect)
    assert "Client" in names
    assert "SkillListIter" in names
    assert "SkillTable" in names
    assert all(name in names for name in skill_connect.__all__)


def test_lazy_export_is_cached_after_first_access() -> None:
    value = skill_connect.Symbol
    assert vars(skill_connect)["Symbol"] is value


def test_unknown_attribute_raises() -> None:
    with pytest.raises(AttributeError):
        _ = skill_connect.NoSuchExport
