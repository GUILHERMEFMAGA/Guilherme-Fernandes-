"""Tools that act on the computer."""
from __future__ import annotations

from core.tools import ToolRegistry


def build_registry() -> ToolRegistry:
    from hands import apps, files, system, web, windows
    from hands import input as input_tools

    registry = ToolRegistry()
    for module in (apps, windows, input_tools, files, web, system):
        for tool in module.tools():
            registry.register(tool)
    return registry
