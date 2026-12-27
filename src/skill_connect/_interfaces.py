"""Internal structural interfaces used to avoid import cycles."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol


class InstanceLike(Protocol):
    """The part of ``Instance`` that object and table views actually use."""

    def _op(
        self,
        op: str,
        *,
        name: str = "",
        ref: str = "",
        loc: dict[str, Any] | None = None,
        namespace: str = "",
        args: Sequence[Any] = (),
        kwargs: dict[str, Any] | None = None,
        form: str | None = None,
        value: Any = None,
        queue: bool = True,
        timeout: float | None = None,
        response_timeout: float | None = None,
    ) -> Any: ...

    def _release(self, ref_id: str, *, flush: bool = False) -> None: ...
