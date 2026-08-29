from tools.tool_base import Tool
from core.exceptions import ToolNotFoundError


class ToolRegistry:
    """Central registry mapping tool names to Tool instances."""

    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool):
        if not tool.name:
            raise ValueError(f"Tool {type(tool).__name__} has no name set.")
        self._tools[tool.name] = tool

    def get_tool(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def get_tools(self) -> list[Tool]:
        return list(self._tools.values())

    def get_tool_descriptions(self) -> list[dict]:
        return [
            {"name": t.name, "description": t.description, "parameters": t.parameters}
            for t in self._tools.values()
        ]

    def list_tools(self) -> list[str]:
        return list(self._tools.keys())

    def validate_tool(self, name: str) -> bool:
        return name in self._tools
