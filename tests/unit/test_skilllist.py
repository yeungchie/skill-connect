import gc
from typing import Any

import pytest

from skill_connect.errors import ListIndexError, ListValueError
from skill_connect.values import ListLocation, SkillList, SkillObject, SkillTable, Symbol, WireRef


class FakeInstance:
    """在 Python 里模拟服务端 list OP，便于验证客户端的语义。"""

    def __init__(self) -> None:
        self.lists: dict[str, list[Any]] = {}
        self.next_id = 0
        self.calls: list[dict[str, Any]] = []
        self.released: list[tuple[str, bool]] = []
        self.previews: dict[str, str] = {}
        self.fail_preview = False

    def make(self, values: tuple[Any, ...] = ()) -> SkillList:
        self.next_id += 1
        ref_id = f"r{self.next_id}"
        self.lists[ref_id] = list(values)
        return SkillList(self, ref_id=ref_id)

    def _release(self, ref_id: str, *, flush: bool = False) -> None:
        self.released.append((ref_id, flush))
        self.lists.pop(ref_id, None)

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
        timeout: float = 30.0,
        response_timeout: float | None = None,
    ) -> Any:
        self.calls.append({"op": op, "ref": ref, "loc": loc, "args": list(args)})
        items = self.lists.setdefault(ref, [])
        if op == "preview":
            if self.fail_preview:
                raise RuntimeError("preview failed")
            return self.previews.get(ref, "nil")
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
            del items[args[0]]
            return True
        if op == "list_slice":
            # 服务端按位置逐个判断，越界自动截断；负步长时 stop=-1 的含义
            # 也与 Python 字面量切片不同，因此这里逐元素模拟。
            start, stop, step = args
            selected = []
            for index, item in enumerate(items):
                if step > 0:
                    hit = start <= index < stop and (index - start) % step == 0
                else:
                    hit = stop < index <= start and (start - index) % -step == 0
                if hit:
                    selected.append(item)
            if step < 0:
                selected.reverse()
            return selected
        if op == "list_setslice":
            start, stop, step, values = args
            if step != 1 and len(values) != len(range(start, stop, step)):
                raise ListValueError("VALUE_ERROR: extended slice length mismatch")
            if step == 1:
                items[start:stop] = list(values)
            else:
                for index, item in zip(range(start, stop, step), values, strict=True):
                    items[index] = item
            return True
        if op == "list_delslice":
            for index in sorted(range(args[0], args[1], args[2]), reverse=True):
                del items[index]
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
            try:
                return items.index(args[2], args[0], args[1])
            except ValueError:
                return -1
        if op == "list_count":
            return items.count(args[0])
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
    assert values.copy() == [1, 2, 3, 4]
    assert list(values) == [1, 2, 3, 4]
    assert isinstance(values.copy(), list)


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


def test_repr_empty_list_shows_python_empty() -> None:
    fake = FakeInstance()
    assert repr(fake.make(())) == "SkillList([])"


def test_repr_falls_back_when_preview_fails() -> None:
    fake = FakeInstance()
    value = fake.make((1,))
    fake.fail_preview = True
    assert repr(value) == "SkillList(<unavailable>)"
