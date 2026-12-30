"""Optional MCP adapter for skill-connect (AI Agent tool interface)."""

from __future__ import annotations

from .convert import DEFAULT_LIMITS, PreviewLimits, fit_structured, json_safe, truncate_text
from .runtime import JobEntry, JobLimitExceeded, JobNotFound, McpRuntime
from .server import (
    INSTRUCTIONS,
    PROTOCOL_VERSION,
    SERVER_INFO,
    SUPPORTED_VERSIONS,
    McpServer,
    main,
)
from .tools import Toolbox, ToolReply, tool_definitions

__all__ = [
    "DEFAULT_LIMITS",
    "INSTRUCTIONS",
    "PROTOCOL_VERSION",
    "PreviewLimits",
    "SERVER_INFO",
    "SUPPORTED_VERSIONS",
    "JobEntry",
    "JobLimitExceeded",
    "JobNotFound",
    "McpRuntime",
    "McpServer",
    "ToolReply",
    "Toolbox",
    "fit_structured",
    "json_safe",
    "main",
    "tool_definitions",
    "truncate_text",
]
