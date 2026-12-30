"""包入口的惰性导出与交互补全可见性。"""

import pytest

import skill_connect


def test_dir_lists_lazy_exports() -> None:
    # REPL 补全依赖 dir()，惰性导出的名字也必须出现。
    names = dir(skill_connect)
    assert "Client" in names
    assert "SkillListIter" in names
    assert "SkillForm" in names
    assert "SkillTable" in names
    assert all(name in names for name in skill_connect.__all__)


def test_lazy_export_is_cached_after_first_access() -> None:
    value = skill_connect.Symbol
    assert vars(skill_connect)["Symbol"] is value


def test_version_is_a_module_attribute_not_star_export() -> None:
    assert isinstance(skill_connect.__version__, str)
    assert skill_connect.__version__
    assert "__version__" not in skill_connect.__all__


def test_function_call_is_exported_from_package_and_values() -> None:
    from skill_connect.values import FunctionCall as ValuesFunctionCall
    from skill_connect.values import SkillForm as ValuesSkillForm

    assert skill_connect.FunctionCall is ValuesFunctionCall
    assert skill_connect.SkillForm is ValuesSkillForm


def test_result_types_and_errors_are_exported_from_package() -> None:
    import skill_connect.client.result as result
    import skill_connect.errors as errors

    error_names = [
        name
        for name, value in vars(errors).items()
        if isinstance(value, type)
        and issubclass(value, Exception)
        and value.__module__ == errors.__name__
    ]
    assert error_names
    for name in error_names:
        assert name in skill_connect.__all__
        assert getattr(skill_connect, name) is getattr(errors, name)

    for name in ("ErrorInfo", "SessionInfo", "BusyStatus", "Result"):
        assert name in skill_connect.__all__
        assert getattr(skill_connect, name) is getattr(result, name)


def test_unknown_attribute_raises() -> None:
    with pytest.raises(AttributeError):
        _ = skill_connect.NoSuchExport
