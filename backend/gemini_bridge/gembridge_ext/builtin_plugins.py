"""Built-in plugin metadata and saved enablement for the local console."""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

from ..settings import read_json, state_dir, write_json
from .config import get_token_policy

HUB_PLUGIN_ID = "mcp_hub"
HUB_PLUGIN_KEY = "mcp_hub"
HUB_ACTIONS = {"mcp_hub_search", "mcp_hub_call"}
MULTI_ENGINE_ACTIONS = {"agent_consult", "agent_delegate", "agent_job_status", "agent_job_cancel"}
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
        "actions": {"project_inspect"},
        "name": "复合项目探针 (project_inspect)",
        "description": "1 步同时完成目录列举、文件名搜索、正文检索（最多 6 条，优先 ripgrep）与批量按行号读代码，大幅减少多轮对话步数。",
        "permissionKey": "read",
        "permissionLabel": "复用基础「读取」权限",
        "builtinCore": True,
        "risk": "normal",
    },
    "builtin_project_pipeline": {
        "actions": {"project_pipeline"},
        "name": "原子编辑流水线 (project_pipeline)",
        "description": "1 步完成多文件内存预检原子编辑与有界命令验证（单条 ≤25s 防 60s 断连）；落盘前自动写入时光机 Checkpoint 快照并上报任务时间线。",
        "permissionKey": "write / command",
        "permissionLabel": "复用基础「写入 / 命令」权限",
        "builtinCore": True,
        "risk": "high",
    },
    "builtin_parse_doc": {
        "actions": {"parse_doc"},
        "name": "本地办公文档直读 (parse_doc)",
        "description": "直接抽取本地 .docx / .xlsx / .pptx / .pdf 中的文字与 Markdown 表格（免手动上传，自动屏蔽 Bridge 凭据目录；少量含图表或扫描件 PDF 建议直接拖入对话窗口）。",
        "permissionKey": "read",
        "permissionLabel": "复用基础「读取」权限",
        "builtinCore": True,
        "risk": "normal",
    },
    "builtin_web_audit": {
        "actions": {"web_audit"},
        "name": "本地前端自检 (web_audit)",
        "description": "零 Playwright 依赖，复用本机 Chrome / Edge 无头 CDP 检测 localhost / 127.0.0.1 页面的白屏、Console 报错、失败网络请求、裂图与横向溢出元素。",
        "permissionKey": "read",
        "permissionLabel": "复用基础「读取」权限",
        "builtinCore": True,
        "risk": "normal",
    },
    "builtin_multi_engine": {
        "actions": MULTI_ENGINE_ACTIONS,
        "name": "多模型协作 (Codex / AGY)",
        "description": "通过本机官方 Codex / AGY CLI 实现只读协同、代码委派、写盘互斥、改前快照联动与摘要回传（自动 / 关闭两档）。",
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


def get_builtin_plugin_settings(directory: Path, *, include_catalog: bool = False) -> dict[str, Any]:
    disabled = sorted(get_disabled_builtin_plugins(directory))
    result = {"disabled": disabled, "disabled_builtin_plugins": disabled}
    if include_catalog:
        result.update(plugins=list_builtin_plugins(), token_policy=get_token_policy(directory))
    return result
