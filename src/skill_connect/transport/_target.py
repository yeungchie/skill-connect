"""SSH destination 的基础安全校验。"""

from ..errors import TransportError


def validate_destination(value: str, *, field: str = "destination") -> str:
    """拒绝会被 OpenSSH 当作选项或参数分隔的控制字符。"""

    if not value:
        raise TransportError(f"{field} must not be empty")
    if value.startswith("-"):
        raise TransportError(f"{field} must not start with '-': {value!r}")
    for char in value:
        if char.isspace() or ord(char) < 32 or ord(char) == 127:
            raise TransportError(f"{field} contains whitespace/control characters: {value!r}")
    return value
