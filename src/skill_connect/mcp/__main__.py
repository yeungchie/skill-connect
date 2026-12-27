"""Entry point for ``python -m skill_connect.mcp``."""

from __future__ import annotations

from .server import main

if __name__ == "__main__":
    raise SystemExit(main())
