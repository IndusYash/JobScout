"""Central tool registry."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from framework.tools.contracts import ExecutionMode, ToolSpec

ToolHandler = Callable[[BaseModel], Awaitable[BaseModel | dict[str, Any]]]


@dataclass(frozen=True)
class RegisteredTool:
    """Pairs a ToolSpec with its async execution handler."""

    spec: ToolSpec
    handler: ToolHandler


class ToolRegistry:
    """Stores and queries registered tools by ID or execution mode."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        """Register a tool specification and its async handler."""
        if spec.tool_id in self._tools:
            raise ValueError(f"Tool already registered: {spec.tool_id}")
        self._tools[spec.tool_id] = RegisteredTool(spec=spec, handler=handler)

    def get(self, tool_id: str) -> RegisteredTool:
        """Retrieve a registered tool or raise KeyError."""
        if tool_id not in self._tools:
            raise KeyError(f"Tool not registered: {tool_id}")
        return self._tools[tool_id]

    def list_tools(self) -> list[ToolSpec]:
        """List all registered tool specifications."""
        return [entry.spec for entry in self._tools.values()]

    def find_by_mode(self, mode: ExecutionMode) -> list[ToolSpec]:
        """Return tools matching a given execution mode."""
        return [entry.spec for entry in self._tools.values() if entry.spec.execution_mode == mode]
