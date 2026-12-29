"""Built-in plugin metadata and saved enablement for the local console."""
from __future__ import annotations

from pathlib import Path
import os
import threading
from typing import Any

from ..settings import read_json, state_dir, write_json
from .config import get_token_policy

HUB_PLUGIN_ID = "mcp_hub"
HUB_PLUGIN_KEY = "mcp_hub"
HUB_ACTIONS = {"mcp_hub_search", "mcp_hub_call"}
MULTI_ENGINE_ACTIONS = {"agent_consult", "agent_delegate", "agent_job_status", "agent_job_cancel"}
LEGACY_READ_TOOLS_SUPERSEDED_BY_INSPECT: frozenset[str] = frozenset({
    "read_lines",
    "read_project_files",
    "search_files",
})
_TOGGLES_LOCK = threading.Lock()

BUILTIN_PLUGIN_META: dict[str, dict[str, Any]] = {
    HUB_PLUGIN_ID: {
        "actions": HUB_ACTIONS,
        "name": "本地 MCP 聚合",
        "description": "扫描并聚合本机 stdio MCP 服务（Playwright、Chrome DevTools、Context7 等）到当前连接",
        "permissionKey": HUB_PLUGIN_KEY,
        "risk": "normal",
    },
    "builtin_project_inspect": {
        "actions": {"project_inspect", "project_scout"},
        "name": "复合项目探针",
        "description": "1 步同时完成目录列举、文件名搜索、正文检索（最多 6 条，优先 ripgrep）与批量按行号读代码，大幅减少多轮对话步数。",
        "permissionKey": "read",
        "permissionLabel": "复用基础「读取」权限",
        "builtinCore": True,
        "risk": "normal",
    },
    "builtin_parse_doc": {
        "actions": {"parse_doc", "inspect_visual", "browser_list_tabs", "browser_read_tab"},
        "name": "本地文档、视觉精读与网页直读",
        "description": "直接抽取本地 .docx / .xlsx / .pptx / .pdf 中的文字与 Markdown 表格，支持 DirectML GPU / CPU RapidOCR、inspect_visual 轻量多模态看图（300 DPI 局部裁剪）以及 browser_list_tabs / browser_read_tab 只读本地 Chrome 任意已开网页（自动屏蔽登录/支付等敏感页）。",
        "permissionKey": "read",
        "permissionLabel": "复用基础「读取」权限",
        "builtinCore": True,
        "risk": "normal",
    },
    "builtin_multi_engine": {
        "actions": MULTI_ENGINE_ACTIONS,
        "name": "多模型协作",
        "description": "通过本机 Codex / AGY CLI 与网页协作引擎实现只读协同、代码委派、写盘互斥、改前快照联动与摘要回传。",
        "permissionKey": "write / command",
        "permissionLabel": "复用基础「读取 / 写入 / 命令」权限",
        "builtinCore": True,
        "risk": "high",
    },
}

BUILTIN_PLUGIN_TOOL_MAP: dict[str, tuple[str, set[str]]] = {
    plugin_id: (meta["name"], set(meta["actions"]))
    for plugin_id, meta in BUILTIN_PLUGIN_META.items()
}


def list_builtin_plugins() -> list[dict[str, Any]]:
    return [
        {"id": plugin_id, **{key: value for key, value in meta.items() if key != "actions"}}
        for plugin_id, meta in BUILTIN_PLUGIN_META.items()
    ]


def _builtin_toggles_path(directory: Path | None) -> Path:
    base = (directory if directory is not None else state_dir()).resolve()
    return base / "builtin_plugins.json"


def get_disabled_builtin_plugins(directory: Path | None = None) -> set[str]:
    data = read_json(_builtin_toggles_path(directory), {})
    raw = data.get("disabled") if isinstance(data, dict) else []
    if not isinstance(raw, list):
        return set()
    return {str(x) for x in raw if str(x) in BUILTIN_PLUGIN_TOOL_MAP}


def set_builtin_plugin_enabled(directory: Path | None, plugin_id: str, enabled: bool) -> list[str]:
    pid = str(plugin_id or "").strip()
    if pid not in BUILTIN_PLUGIN_TOOL_MAP:
        raise ValueError(f"Unknown built-in plugin: {pid!r}")
    with _TOGGLES_LOCK:
        disabled = get_disabled_builtin_plugins(directory)
        if enabled:
            disabled.discard(pid)
        else:
            disabled.add(pid)
        ordered = sorted(disabled)
        path = _builtin_toggles_path(directory)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {"disabled": ordered})
        return ordered


def get_hidden_legacy_tools(
    directory: Path | None = None,
    *,
    available_tool_names: set[str] | None = None,
) -> set[str]:
    """Return legacy read tools to hide from MCP tools/list when project_inspect is active.

    Keeps call_tool backward-compatible and automatically restores legacy tools if
    builtin_project_inspect is disabled or unavailable.
    """
    from .effective_policy import effective_scout_modes

    hidden = set()
    if available_tool_names is None or "project_scout" in available_tool_names:
        ready, read, audit = effective_scout_modes(directory or state_dir())
        if not ready or read == audit == "off":
            hidden.add("project_scout")
    if os.environ.get("GEMINI_BRIDGE_EXPOSE_LEGACY_READ_TOOLS", "").strip().lower() in ("1", "true", "yes"):
        return hidden
    inspect_active = ("project_inspect" in available_tool_names if available_tool_names is not None
                      else "builtin_project_inspect" not in get_disabled_builtin_plugins(directory))
    if inspect_active:
        hidden.update(LEGACY_READ_TOOLS_SUPERSEDED_BY_INSPECT)
    return hidden


def get_builtin_plugin_settings(directory: Path, *, include_catalog: bool = False) -> dict[str, Any]:
    disabled = sorted(get_disabled_builtin_plugins(directory))
    result = {"disabled": disabled, "disabled_builtin_plugins": disabled}
    if include_catalog:
        result.update(plugins=list_builtin_plugins(), token_policy=get_token_policy(directory))
    return result
