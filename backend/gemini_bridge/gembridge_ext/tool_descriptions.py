"""Render connection-specific MCP descriptions without touching registered tools."""
from copy import copy
from pathlib import Path

from .effective_policy import effective_scout_modes


def render_tool_descriptions(tools, state_dir: Path | None):
    rendered = [copy(tool) for tool in tools]
    for tool in rendered:
        if tool.name != "project_scout":
            continue
        from .project_scout import MAX_SCOUT_CONCURRENCY

        suffix = ""
        if MAX_SCOUT_CONCURRENCY > 0:
            suffix = f"默认并发上限为 {MAX_SCOUT_CONCURRENCY}，超出截断，数量见 dropped_questions。"
        _, read, audit = effective_scout_modes(state_dir)
        if read == "off" and audit != "off":
            suffix += "当前仅用于写后复核。"
        if suffix:
            tool.description = (tool.description or "") + suffix
    return rendered
