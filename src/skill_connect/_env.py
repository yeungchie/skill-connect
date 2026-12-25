"""Internal environment markers shared by client, server and tests."""

from __future__ import annotations

import os
from pathlib import Path

# 仅用于 E2E/测试隔离安装根目录；默认安装仍固定使用 ~/.skill-connect。
TEST_SERVER_HOME_ENV = "SKILL_CONNECT_TEST_SERVER_HOME"


def test_server_home() -> Path | None:
    override = os.environ.get(TEST_SERVER_HOME_ENV)
    if not override:
        return None
    return Path(override).expanduser()
