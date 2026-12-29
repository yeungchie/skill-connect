from __future__ import annotations

import gc
from typing import Any

import pytest

from skill_connect.errors import ListIndexError, ListValueError
from skill_connect.values import (
    ListLocation,
    SkillList,
    SkillListIter,
    SkillObject,
    SkillTable,
    Symbol,
    WireRef,
    skill_expr,
)


class FakeInstance:
    """在 Python 里模拟服务端 list OP，便于验证客户端的语义。"""

    def __init__(self) -> None:
        self.lists: dict[str, list[Any]] = {}
        self.iters: dict[str, tuple[list[Any], int]] = {}
        self.auto_page_size = 100
        self.next_id = 0
        self.next_iter = 0
        self.calls: list[dict[str, Any]] = []
        self.released: list[tuple[str, bool]] = []
        self.previews: dict[str, str] = {}
        self.fail_preview = False

    def make(self, values: tuple[Any, ...] = ()) -> SkillList:
        self.next_id += 1
        ref_id = f"r{self.next_id}"
        self.lists[ref_id] = list(values)
        return SkillList(self, ref_id=ref_id)

    def _deep_value(self, value: Any) -> Any:
        if isinstance(value, SkillList):
            return self._deep_value(self.lists[value._ref_id])
        if isinstance(value, (list, tuple)):
            return [self._deep_value(item) for item in value]
        return value

    def _release(self, ref_id: str, *, flush: bool = False) -> None:
        self.released.append((ref_id, flush))
        self.lists.pop(ref_id, None)
        self.iters.pop(ref_id, None)

    def _op(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float | None = None,
        response_timeout: float | None = None,
    ) -> Any:
        self.calls.append({"op": op, "ref": ref, "loc": loc, "args": list(args)})
        if op == "preview":
            if self.fail_preview:
                raise RuntimeError("preview failed")
            return self.previews.get(ref, "nil")
        if op == "list_iter_begin":
            items = self.lists.setdefault(ref, [])
            self.next_iter += 1
            iter_id = f"i{self.next_iter}"
            self.iters[iter_id] = (items, 0)
            return iter_id
        if op in ("list_iter_next", "list_iter_next_deep"):
            items, position = self.iters[ref]
            limit = int(args[0])
            page = items[position : position + limit]
            position += len(page)
            self.iters[ref] = (items, position)
            more = 1 if position < len(items) else 0
            if op == "list_iter_next_deep":
                page = self._deep_value(page)
            return [page, more]
        if op == "list_iter_next_page" or op == "list_iter_next_page_deep":
            items, position = self.iters[ref]
            limit = int(args[0])
            count = min(limit, self.auto_page_size)
            page = items[position : position + count]
            position += len(page)
            self.iters[ref] = (items, position)
            if op == "list_iter_next_page_deep":
                page = self._deep_value(page)
            return [page, 1 if position < len(items) else 0]
        items = self.lists.setdefault(ref, [])
        if op == "list_deep_copy":
            return self._deep_value(items)
        if op == "list_len":
            return len(items)
        if op == "list_get":
            try:
                return items[args[0]]
            except IndexError as exc:
                raise ListIndexError("INDEX_ERROR: index out of range") from exc
        if op == "list_set":
            try:
                items[args[0]] = args[1]
            except IndexError as exc:
                raise ListIndexError("INDEX_ERROR: index out of range") from exc
            return True
        if op == "list_del":
            try:
                _ = items[args[0]]
            except IndexError as exc:
                raise ListIndexError("INDEX_ERROR: index out of range") from exc
            if len(items) > 0 and len(items) == 1:
                raise ListValueError("VALUE_ERROR: operation would empty the list")
            del items[args[0]]
            return True
        if op == "list_slice":
            start, stop, step = args
            return items[slice(start, stop, step)]
        if op == "list_setslice":
            start, stop, step, values = args
            if step == 1:
                start_i, stop_i, _ = slice(start, stop, 1).indices(len(items))
                final_len = len(items) - max(0, stop_i - start_i) + len(values)
                if items and final_len == 0:
                    raise ListValueError("VALUE_ERROR: operation would empty the list")
                items[start:stop] = list(values)
            else:
                try:
                    items[start:stop:step] = list(values)
                except ValueError as exc:
                    raise ListValueError("VALUE_ERROR: extended slice length mismatch") from exc
            return True
        if op == "list_delslice":
            start, stop, step = args
            removed = len(range(*slice(start, stop, step).indices(len(items))))
            if items and removed == len(items):
                raise ListValueError("VALUE_ERROR: operation would empty the list")
            del items[slice(start, stop, step)]
            return True
        if op == "list_append":
            items.append(args[0])
            return True
        if op == "list_extend":
            items.extend(args[0])
            return True
        if op == "list_insert":
            items.insert(args[0], args[1])
            return True
        if op == "list_pop":
            try:
                _ = items[args[0]]
            except IndexError as exc:
                raise ListIndexError("INDEX_ERROR: index out of range") from exc
            if len(items) == 1:
                raise ListValueError("VALUE_ERROR: operation would empty the list")
            return items.pop(args[0])
        if op == "list_clear":
            items.clear()
            return True
        if op == "list_reverse":
            items.reverse()
            return True
        if op == "list_contains":
            return args[0] in items
        if op == "list_index":
            start, stop, value = args
            try:
                if stop is None:
                    return items.index(value, start)
                return items.index(value, start, stop)
            except ValueError:
                return -1
        if op == "list_count":
            return items.count(args[0])
        if op == "list_remove":
            try:
                position = items.index(args[0])
            except ValueError:
                return -1
            if len(items) == 1:
                raise ListValueError("VALUE_ERROR: operation would empty the list")
            del items[position]
            return position
        raise AssertionError(f"unexpected op {op}")


def test_read_operations() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2, 3, 4))

    assert len(values) == 4
    assert bool(values) is True
    assert values[0] == 1
    assert values[-1] == 4
    assert values[1:3] == [2, 3]
    assert values[::-1] == [4, 3, 2, 1]
    assert [item for item in values] == [1, 2, 3, 4]
    assert list(reversed(values)) == [4, 3, 2, 1]
    assert 3 in values
    assert values.index(3) == 2
    assert values.count(2) == 1
    assert values.to_list() == [1, 2, 3, 4]
    assert list(values) == [1, 2, 3, 4]
    assert isinstance(values.to_list(), list)


def test_negative_index_nested_list_location_is_normalized() -> None:
    fake = FakeInstance()
    nested = fake.make((1, 2))
    outer = fake.make((0, nested))

    assert outer[-1] is nested
    assert nested._location == ListLocation.at_index(outer, 1)


def test_to_list_shallow_and_deep() -> None:
    fake = FakeInstance()
    nested = fake.make((1, 2))
    outer = fake.make((0, nested))
    fake.calls.clear()

    shallow = outer.to_list()
    assert isinstance(shallow, list)
    assert shallow[0] == 0
    assert shallow[1] is nested
    assert _call_ops(fake) == ["list_slice"]
    assert fake.calls[0]["args"] == [None, None, 1]

    fake.calls.clear()
    deep = outer.to_list(deep=True)
    assert deep == [0, [1, 2]]
    assert isinstance(deep[1], list)
    assert not isinstance(deep[1], SkillList)
    assert _call_ops(fake) == ["list_deep_copy"]

    with pytest.raises(TypeError):
        outer.to_list(deep=1)
    with pytest.raises(AttributeError):
        outer.copy()

    empty = fake.make(())
    assert empty.to_list(deep=True) == []

    marker = object()
    nested_empty = fake.make(())
    container = fake.make((nested_empty, marker))
    deep_container = container.to_list(deep=True)
    assert deep_container == [[], marker]
    assert isinstance(deep_container[0], list)
    assert deep_container[1] is marker


def test_skill_expr_for_live_list() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))
    assert skill_expr(values) == 'ycSkillConnect::RefValue("r1")'

    variable = SkillList(fake, ref_id="r2")._set_location(ListLocation.variable("IL", "items"))
    assert skill_expr(variable) == "IL:::items"
    other_ns = SkillList(fake, ref_id="r3")._set_location(ListLocation.variable("ycGeom", "_items"))
    assert skill_expr(other_ns) == "ycGeom:::_items"
    unusual = SkillList(fake, ref_id="r5")._set_location(ListLocation.variable("IL", "?items"))
    assert skill_expr(unusual) == (
        'ycSkillConnect::LocValue("{\\"kind\\":\\"variable\\",'
        '\\"namespace\\":\\"IL\\",\\"name\\":\\"?items\\"}")'
    )

    located = SkillList(fake, ref_id="r4")._set_location(ListLocation.table("r_t", 'a"b'))
    assert skill_expr(located) == (
        'ycSkillConnect::LocValue("{\\"kind\\":\\"table\\",\\"ref\\":\\"r_t\\",'
        '\\"key\\":\\"a\\\\\\"b\\"}")'
    )

    with pytest.raises(ValueError):
        skill_expr(SkillList(fake))


def test_skill_list_iter_auto_uses_budget_pages_and_more_flag() -> None:
    fake = FakeInstance()
    fake.auto_page_size = 2
    values = fake.make((1, 2, 3, 4, 5))
    fake.calls.clear()

    assert list(values) == [1, 2, 3, 4, 5]
    ops = _call_ops(fake)
    begin = ops.index("list_iter_begin")
    assert all(op == "list_len" for op in ops[:begin])
    assert ops[begin:] == [
        "list_iter_begin",
        "list_iter_next_page",
        "list_iter_next_page",
        "list_iter_next_page",
    ]
    assert fake.calls[begin + 1]["args"][0] == 64
    assert fake.calls[begin + 2]["args"][1] == 0


def test_skill_list_iter_deep_converts_nested_lists_only_when_requested() -> None:
    fake = FakeInstance()
    nested = fake.make((1, 2))
    outer = fake.make((0, nested))

    shallow = list(SkillListIter(outer))
    assert shallow[0] == 0
    assert isinstance(shallow[1], SkillList)
    assert shallow[1] is nested
    assert "list_iter_next_page_deep" not in _call_ops(fake)

    fake.calls.clear()
    deep = list(SkillListIter(outer, deep=True))
    assert deep == [0, [1, 2]]
    assert isinstance(deep[1], list)
    assert not isinstance(deep[1], SkillList)
    assert "list_iter_next_page_deep" in _call_ops(fake)

    fake.calls.clear()
    fixed_deep = list(SkillListIter(outer, 1, deep=True))
    assert fixed_deep == [0, [1, 2]]
    assert _call_ops(fake)[0:2] == ["list_iter_begin", "list_iter_next_deep"]


def test_write_operations_mutate_remote() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2, 3))

    values[0] = 10
    values[1:2] = [20, 21]
    assert fake.lists["r1"] == [10, 20, 21, 3]

    del values[0]
    del values[1:2]
    assert fake.lists["r1"] == [20, 3]

    values.append(4)
    values.extend([5, 6])
    values.insert(0, 0)
    assert fake.lists["r1"] == [0, 20, 3, 4, 5, 6]
    assert values.pop() == 6
    values.remove(20)
    values.reverse()
    assert fake.lists["r1"] == [5, 4, 3, 0]
    values.sort()
    assert fake.lists["r1"] == [0, 3, 4, 5]


def test_structural_mutations_share_remote_object() -> None:
    fake = FakeInstance()
    first = fake.make((3, 1, 2))
    second = SkillList(fake, ref_id="r1")

    first.sort()
    assert second == [1, 2, 3]

    first.reverse()
    assert second == [3, 2, 1]

    first[0:2] = [9]
    assert second == [9, 1]

    first.insert(0, 8)
    assert second == [8, 9, 1]

    assert first.pop() == 1
    assert second == [8, 9]

    first.remove(9)
    assert second == [8]


def test_mutations_that_would_empty_a_list_are_rejected() -> None:
    fake = FakeInstance()
    values = fake.make((1,))

    assert not hasattr(values, "clear")
    with pytest.raises(ValueError):
        del values[0]
    with pytest.raises(ValueError):
        values.pop()
    with pytest.raises(ValueError):
        values.remove(1)
    with pytest.raises(ValueError):
        values[0:1] = []
    with pytest.raises(ValueError):
        del values[0:1]
    with pytest.raises(ValueError):
        values *= 0
    assert fake.lists["r1"] == [1]

    # 空表本来就是 nil，没有头 cons 需要保护；这些操作仍是合法的空操作。
    values[0:0] = []
    values *= 1
    assert fake.lists["r1"] == [1]


def test_derived_operations_return_native_lists() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))

    assert values + [3] == [1, 2, 3]
    assert [0] + values == [0, 1, 2]
    assert values * 2 == [1, 2, 1, 2]
    assert 2 * values == [1, 2, 1, 2]
    assert isinstance(values + [3], list)

    values += [3]
    values *= 2
    assert isinstance(values, SkillList)
    assert fake.lists["r1"] == [1, 2, 3, 1, 2, 3]


def test_negative_step_slices() -> None:
    fake = FakeInstance()
    values = fake.make((0, 1, 2, 3, 4))

    assert values[::-1] == [4, 3, 2, 1, 0]
    values[::-2] = [10, 20, 30]
    assert fake.lists["r1"] == [30, 1, 20, 3, 10]
    del values[1::2]
    assert fake.lists["r1"] == [30, 20, 10]


def test_equality_and_no_hash() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))

    assert values == [1, 2]
    assert values != [1, 3]
    assert values == fake.make((1, 2))
    with pytest.raises(TypeError):
        hash(values)


def test_index_and_slice_errors_are_python_errors() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2, 3))

    with pytest.raises(IndexError):
        _ = values[10]
    with pytest.raises(IndexError):
        _ = values[-10]
    with pytest.raises(ValueError):
        values[::2] = [1]
    assert values.pop() == 3
    assert values.pop() == 2
    with pytest.raises(ValueError):
        values.pop()

    empty = fake.make(())
    with pytest.raises(IndexError):
        empty.pop()


def test_locations_are_sent_for_variables_tables_and_indices() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))
    values._set_location(ListLocation.variable("", "lv"))
    values.append(3)
    assert fake.calls[-1]["loc"] == {
        "kind": "variable",
        "namespace": "IL",
        "name": "lv",
    }

    table_value = SkillList(
        fake,
        ref_id="r9",
        location=ListLocation.table("t1", "a"),
    )
    table_value.append(1)
    assert fake.calls[-1]["loc"] == {
        "kind": "table",
        "ref": "t1",
        "key": "a",
    }

    index = ListLocation.at_index(values, 1)
    assert index.to_wire() == {
        "kind": "index",
        "index": 1,
        "parent": {"kind": "variable", "namespace": "IL", "name": "lv"},
    }

    plist = ListLocation.plist("", "pp", Symbol("items"))
    assert plist.to_wire() == {
        "kind": "plist",
        "namespace": "IL",
        "name": "pp",
        "key": {"$t": "sym", "v": "items"},
    }
    dpl = ListLocation.dpl("ycGeom", "dv", Symbol("items"))
    assert dpl.to_wire() == {
        "kind": "dpl",
        "namespace": "ycGeom",
        "name": "dv",
        "key": {"$t": "sym", "v": "items"},
    }
    assert ListLocation.attr("r7", "parts").to_wire() == {
        "kind": "attr",
        "ref": "r7",
        "name": "parts",
    }
    assert ListLocation.attr("r7", "lpp", db=True).to_wire() == {
        "kind": "db",
        "ref": "r7",
        "name": "lpp",
    }


def test_table_items_bind_list_locations() -> None:
    fake = FakeInstance()
    fake.calls.clear()
    fake._op = lambda op, **kwargs: [
        [  # type: ignore[method-assign]
            "a",
            SkillList(fake, ref_id="r7"),
        ]
    ]
    table = SkillTable(instance=fake, ref_id="t1")
    items = table._items()
    value = items[0][1]

    assert isinstance(value, SkillList)
    assert isinstance(value._location, ListLocation)
    assert value._location.to_wire() == {"kind": "table", "ref": "t1", "key": "a"}


def test_explicit_release_flushes() -> None:
    fake = FakeInstance()
    values = fake.make((1,))

    values.release()

    assert fake.released == [("r1", True)]
    assert values._finalizer is None


def test_finalizers_release_after_gc() -> None:
    fake = FakeInstance()
    values = fake.make((1,))
    del values
    gc.collect()
    assert fake.released == [("r1", False)]

    table = SkillTable(instance=fake, ref_id="t1")
    del table
    gc.collect()
    assert ("t1", False) in fake.released

    obj = SkillObject(fake, WireRef(ref_id="o1"))
    del obj
    gc.collect()
    assert ("o1", False) in fake.released


def test_repr_uses_server_preview() -> None:
    fake = FakeInstance()
    value = fake.make((1, 2))
    fake.previews["r1"] = "((1 2) (3 4))"
    assert repr(value) == "SkillList((1 2) (3 4))"


def test_repr_empty_list_uses_canonical_form() -> None:
    fake = FakeInstance()
    assert repr(fake.make(())) == "SkillList()"


def test_repr_falls_back_when_preview_fails() -> None:
    fake = FakeInstance()
    value = fake.make((1,))
    fake.fail_preview = True
    assert repr(value) == "SkillList(<unavailable>)"


def _call_ops(fake: FakeInstance) -> list[str]:
    return [call["op"] for call in fake.calls]


def test_single_index_skips_list_len() -> None:
    fake = FakeInstance()
    values = fake.make((0, 1, 2, 3))

    fake.calls.clear()
    assert values[2] == 2
    assert values[-1] == 3
    assert _call_ops(fake) == ["list_get", "list_get"]
    assert fake.calls[0]["args"] == [2]
    assert fake.calls[1]["args"] == [-1]

    fake.calls.clear()
    values[1] = 9
    assert _call_ops(fake) == ["list_set"]
    assert fake.calls[0]["args"] == [1, 9]


def test_slices_send_raw_bounds_and_skip_list_len() -> None:
    fake = FakeInstance()
    values = fake.make((0, 1, 2, 3))

    fake.calls.clear()
    assert values[1:3] == [1, 2]
    assert values[::-1] == [3, 2, 1, 0]
    assert fake.calls[0]["args"] == [1, 3, 1]
    assert fake.calls[1]["args"] == [None, None, -1]
    assert _call_ops(fake) == ["list_slice", "list_slice"]

    fake.calls.clear()
    values[1:3] = [8, 9]
    assert _call_ops(fake) == ["list_setslice"]
    assert fake.calls[0]["args"] == [1, 3, 1, [8, 9]]

    fake.calls.clear()
    del values[1:3]
    assert _call_ops(fake) == ["list_delslice"]
    assert fake.calls[0]["args"] == [1, 3, 1]


def test_index_remove_insert_and_pop_are_single_ops() -> None:
    fake = FakeInstance()
    fake.lists["r1"] = [0, 1, 2, 3]
    values = SkillList(fake, ref_id="r1")

    fake.calls.clear()
    assert values.index(2, -3, -1) == 2
    assert _call_ops(fake) == ["list_index"]
    assert fake.calls[0]["args"] == [-3, -1, 2]

    fake.calls.clear()
    values.insert(-2, 8)
    assert _call_ops(fake) == ["list_insert"]
    assert fake.calls[0]["args"] == [-2, 8]

    fake.calls.clear()
    assert values.pop(1) == 1
    assert _call_ops(fake) == ["list_pop"]
    assert fake.calls[0]["args"] == [1]

    fake.calls.clear()
    values.remove(8)
    assert _call_ops(fake) == ["list_remove"]
    assert fake.calls[0]["args"] == [8]


def test_copy_and_sort_use_bulk_slice_requests() -> None:
    fake = FakeInstance()
    values = fake.make((3, 1, 2))

    fake.calls.clear()
    assert values.to_list() == [3, 1, 2]
    assert _call_ops(fake) == ["list_slice"]
    assert fake.calls[0]["args"] == [None, None, 1]

    fake.calls.clear()
    values.sort()
    assert _call_ops(fake) == ["list_slice", "list_setslice"]
    assert fake.calls[-1]["args"] == [None, None, 1, [1, 2, 3]]
    assert fake.lists["r1"] == [1, 2, 3]


def test_iterator_defaults_to_auto_pages_and_releases_early() -> None:
    fake = FakeInstance()
    values = fake.make(tuple(range(300)))

    fake.calls.clear()
    iterator = iter(values)
    assert fake.calls == []
    assert next(iterator) == 0
    assert _call_ops(fake) == ["list_iter_begin", "list_iter_next_page"]
    assert len(fake.iters) == 1

    iterator.close()  # type: ignore[attr-defined]
    assert fake.iters == {}
    assert any(ref == "i1" and flush for ref, flush in fake.released)


def test_skill_list_iter_custom_page_size() -> None:
    fake = FakeInstance()
    values = fake.make(tuple(range(300)))

    fake.calls.clear()
    assert list(SkillListIter(values, 256)) == list(range(300))
    assert _call_ops(fake) == ["list_iter_begin", "list_iter_next", "list_iter_next"]
    assert [call["args"] for call in fake.calls[1:]] == [[256], [256]]


def test_skill_list_iter_fixed_page_exact_multiple_stops_without_empty_probe() -> None:
    fake = FakeInstance()
    values = fake.make(tuple(range(256)))

    fake.calls.clear()
    assert list(SkillListIter(values, 256)) == list(range(256))
    assert _call_ops(fake) == ["list_iter_begin", "list_iter_next"]


def test_iterator_live_visibility_depends_on_page_size() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2, 3, 4, 5))
    iterator = SkillListIter(values, 1)
    assert next(iterator) == 1
    values[1] = 22
    assert next(iterator) == 22
    iterator.close()  # type: ignore[attr-defined]

    fake = FakeInstance()
    values = fake.make((1, 2, 3, 4, 5))
    iterator = SkillListIter(values, 2)
    assert next(iterator) == 1
    values[1] = 22
    assert next(iterator) == 2
    assert next(iterator) == 3
    iterator.close()  # type: ignore[attr-defined]


def test_builtin_list_uses_auto_pages() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2, 3))
    fake.calls.clear()
    assert list(values) == [1, 2, 3]
    ops = _call_ops(fake)
    begin = ops.index("list_iter_begin")
    assert all(op == "list_len" for op in ops[:begin])
    assert ops[begin:] == [
        "list_iter_begin",
        "list_iter_next_page",
    ]


def test_skill_list_iter_validates_arguments() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))
    with pytest.raises(ValueError):
        SkillListIter(values, 0)
    with pytest.raises(TypeError):
        SkillListIter(values, 1.5)
    with pytest.raises(TypeError):
        SkillListIter([1, 2], 1)
    with pytest.raises(TypeError):
        SkillListIter(values, deep=1)


def test_invalid_index_and_slice_are_rejected_before_remote_call() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))
    fake.calls.clear()

    with pytest.raises(TypeError):
        _ = values[1.5]
    with pytest.raises(TypeError):
        _ = values["a"]
    with pytest.raises(ValueError):
        _ = values[::0]
    with pytest.raises(TypeError):
        _ = values["a":]
    assert fake.calls == []


def test_equality_short_circuits_identity_and_copies_in_one_request() -> None:
    fake = FakeInstance()
    values = fake.make((1, 2))
    other = fake.make((1, 2))

    fake.calls.clear()
    assert values == values
    assert fake.calls == []

    fake.calls.clear()
    assert values == other
    assert _call_ops(fake) == ["list_slice", "list_slice"]
