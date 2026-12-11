"""Bridge connecting GemBridge's McpHub & Checkpoints to Gemini-Bridge."""
from __future__ import annotations

import asyncio
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from mcp.types import ToolAnnotations

from ..permission_scope import Scope
from ..settings import read_json, state_dir
from .ai_reviewer import get_public_review_config, save_review_config, test_review_connection
from .checkpoints import CheckpointStore
from .hud_org import apply_hud_org, load_hud_org, mark_hud_deleted, rename_hud_item, set_hud_archived
from .hud_support import assemble_context_markdown, estimate_tokens, list_project_tree
from .mcp_discovery import resolve_launch_argv
from .mcp_hub import McpHub
from .multi_engine import (
    get_multi_engine_config,
    get_multi_engine_manager,
    save_multi_engine_config,
)
from .ops_groups import build_ops_groups
from .power_pack import parse_doc_impl, project_inspect_impl, project_pipeline_impl, web_audit_impl
from .task_progress import TaskProgressStore, build_unified_timeline
from .workspace_memory import WorkspaceMemoryStore

HUB_PLUGIN_ID = "mcp_hub"
HUB_PLUGIN_KEY = "mcp_hub"
HUB_ACTIONS = {"mcp_hub_search", "mcp_hub_call"}
CHECKPOINT_ACTIONS = {"checkpoints_list", "checkpoints_restore"}
MEMORY_ACTIONS = {"workspace_memory_read", "workspace_memory_update"}
TASK_ACTIONS = {"ctl_todo", "ctl_report"}
POWER_PACK_ACTIONS = {"project_inspect", "project_pipeline", "parse_doc", "web_audit"}
MULTI_ENGINE_ACTIONS = {"agent_consult", "agent_delegate", "agent_job_status", "agent_job_cancel"}

BUILTIN_PLUGIN_TOOL_MAP: dict[str, tuple[str, set[str]]] = {
    HUB_PLUGIN_ID: ("本地 MCP 聚合 (MCP Hub)", set(HUB_ACTIONS)),
    "builtin_project_inspect": ("复合项目探针 (project_inspect)", {"project_inspect"}),
    "builtin_project_pipeline": ("原子编辑流水线 (project_pipeline)", {"project_pipeline"}),
    "builtin_parse_doc": ("本地办公文档直读 (parse_doc)", {"parse_doc"}),
    "builtin_web_audit": ("本地前端自检 (web_audit)", {"web_audit"}),
    "builtin_multi_engine": ("双引擎协同 (Codex + AGY)", set(MULTI_ENGINE_ACTIONS)),
}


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
    disabled = get_disabled_builtin_plugins(directory)
    if enabled:
        disabled.discard(pid)
    else:
        disabled.add(pid)
    ordered = sorted(disabled)
    p = _builtin_toggles_path(directory)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"disabled": ordered}, ensure_ascii=False, indent=2), encoding="utf-8")
    return ordered


def get_disabled_tool_map(directory: Path | None = None) -> dict[str, str]:
    """Return {tool_name: plugin_display_name} for all currently disabled built-in plugins."""
    disabled = get_disabled_builtin_plugins(directory)
    if not disabled:
        return {}
    out: dict[str, str] = {}
    for pid in disabled:
        label, tools = BUILTIN_PLUGIN_TOOL_MAP[pid]
        for tool_name in tools:
            out[tool_name] = label
    return out

_HUB_CACHE: dict[str, McpHub] = {}


def get_hub(directory: Path | None = None) -> McpHub:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    hub = _HUB_CACHE.get(key)
    if hub is None:
        hub = McpHub(home_dir=base)
        _HUB_CACHE[key] = hub
    return hub


def _run_coro_sync(coro):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is not None and loop.is_running():
        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result(timeout=45)
    return asyncio.run(coro)


def register_extensions(ctx, state: Path) -> None:
    """Register MCP Hub and Checkpoint tools on Gemini-Bridge's PluginContext."""
    hub = get_hub(state)
    cp_store = CheckpointStore(state / "checkpoints")
    mem_store = WorkspaceMemoryStore(state / "workspace_memory")
    task_store = TaskProgressStore(state)
    me_mgr = get_multi_engine_manager(state)
    mcp = ctx.mcp

    def resolve_hub(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(None, None)
        if action == "mcp_hub_search":
            return Scope(project_id, (), [], "mcp_hub_search")
        server = str(arguments.get("server") or "").strip()
        tool = str(arguments.get("tool") or "").strip()
        return Scope(
            project_id,
            (f"plugin:{HUB_PLUGIN_KEY}",),
            [f"{server}/{tool}" if server else tool],
            f"mcp_hub_call · {server}:{tool}"[:240],
        )

    def _match_project_for_path(projects_reg, path_str: str) -> str | None:
        try:
            target = Path(path_str).resolve()
        except Exception:
            return None
        matches: list[tuple[int, str]] = []
        for pid, spec in (projects_reg.config.get("projects") or {}).items():
            try:
                root = projects_reg.guard(spec["root"]).resolve()
                if target.is_relative_to(root):
                    matches.append((len(root.parts), pid))
            except Exception:
                continue
        if not matches:
            return None
        matches.sort(key=lambda x: x[0], reverse=True)
        return matches[0][1]

    def resolve_checkpoints(resolver, cid, action, arguments):
        req_project = arguments.get("project")
        if action == "checkpoints_list":
            project_id, _, _ = resolver.projects.select(req_project, None)
            return Scope(project_id, ("read",), [], "checkpoints_list")
        cp_id = str(arguments.get("checkpoint_id") or "").strip()
        meta = cp_store.get_checkpoint_meta(cp_id)
        if meta is not None:
            rec_files = meta.get("files") or []
            matched_projects: set[str] = set()
            for f in rec_files:
                fpath = str(f.get("path") or "").strip()
                owner = _match_project_for_path(resolver.projects, fpath) if fpath else None
                if not owner:
                    raise PermissionError(f"快照 {cp_id} 包含已登记项目之外的路径，拒绝恢复。")
                matched_projects.add(owner)
            if len(matched_projects) > 1:
                raise PermissionError(f"快照 {cp_id} 跨越多个项目，拒绝恢复。")
            if len(matched_projects) == 1:
                real_project = next(iter(matched_projects))
                if req_project:
                    sel_pid, _, _ = resolver.projects.select(req_project, None)
                    if sel_pid != real_project:
                        raise PermissionError(f"快照 {cp_id} 属于项目 {real_project}，与请求项目 {sel_pid} 不一致。")
                targets = [str(f.get("path") or "") for f in rec_files[:6] if f.get("path")] or [cp_id]
                return Scope(real_project, ("write",), targets, f"checkpoints_restore · {cp_id}")
        project_id, _, _ = resolver.projects.select(req_project, None)
        return Scope(project_id, ("write",), [cp_id], f"checkpoints_restore · {cp_id}")

    def resolve_memory(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(arguments.get("project"), None)
        if action == "workspace_memory_read":
            return Scope(project_id, ("read",), [], "workspace_memory_read")
        sec = str(arguments.get("section") or "").strip()
        return Scope(project_id, ("write",), [sec], f"workspace_memory_update · {sec}")

    def resolve_tasks(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(arguments.get("project"), None)
        return Scope(project_id, (), [], action)

    def _resolve_project_target(projects_obj, root: Path, raw_path: str) -> Path:
        path_fn = getattr(projects_obj, "path", None)
        if callable(path_fn):
            return path_fn(root, raw_path)
        root_resolved = Path(root).resolve()
        cand = (Path(raw_path) if Path(raw_path).is_absolute() else (root_resolved / raw_path)).resolve()
        if not cand.is_relative_to(root_resolved):
            raise PermissionError(f"拒绝越界路径 {raw_path!r}：目标文件必须位于项目目录内。")
        return cand

    def _current_connection_id() -> str:
        try:
            from ..permission_engine import executing_job
            cur = executing_job.get()
            if isinstance(cur, tuple) and len(cur) >= 3 and cur[2]:
                return str(cur[2])
        except Exception:
            pass
        return ""

    def resolve_power_pack(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(arguments.get("project"), None)
        if action == "project_inspect":
            parts = []
            if arguments.get("list_dirs"):
                parts.append(f"dirs×{len(arguments['list_dirs'])}")
            if arguments.get("search_query"):
                parts.append(f"search:{str(arguments['search_query'])[:30]}")
            if arguments.get("grep_queries"):
                parts.append(f"grep×{len(arguments['grep_queries'])}")
            if arguments.get("read_items"):
                parts.append(f"read×{len(arguments['read_items'])}")
            return Scope(project_id, ("read",), [], f"project_inspect · {' + '.join(parts) or 'probe'}"[:240])
        if action == "parse_doc":
            raw_p = str(arguments.get("path") or "").strip()
            targets = [str(_resolve_project_target(resolver.projects, root, raw_p))] if raw_p else []
            return Scope(project_id, ("read",), targets, f"parse_doc · {raw_p}"[:240])
        if action == "web_audit":
            url = str(arguments.get("url") or "").strip()
            return Scope(project_id, ("read",), [url] if url else [], f"web_audit · {url}"[:240])
        # project_pipeline
        edits = arguments.get("edits") or []
        cmds = arguments.get("commands") or []
        rights = tuple(r for r, flag in (("write", bool(edits)), ("command", bool(cmds))) if flag) or ("write",)
        targets = []
        for e in edits[:16]:
            if isinstance(e, dict) and e.get("path"):
                raw_ep = str(e.get("path") or "").strip()
                if raw_ep:
                    targets.append(str(_resolve_project_target(resolver.projects, root, raw_ep)))
        summary = f"project_pipeline · edit×{len(edits)} + cmd×{len(cmds)}"
        return Scope(project_id, rights, targets, summary[:240])

    def resolve_multi_engine(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(arguments.get("project"), None)
        eng = str(arguments.get("engine") or "codex").strip().lower()
        eff = str(arguments.get("effort") or "").strip().lower()
        mdl = str(arguments.get("model") or "").strip()
        tag_eng = "Codex" if eng == "codex" else "AGY"
        tag_detail = mdl or eff or "auto"
        badge = f"[{tag_eng} · {tag_detail}]"
        if action == "agent_consult":
            return Scope(project_id, ("read",), [], f"{badge} 只读协同分析"[:240])
        if action == "agent_delegate":
            tfiles: list[str] = []
            for raw_x in (arguments.get("target_files") or []):
                sx = str(raw_x or "").strip()
                if not sx:
                    continue
                cand = _resolve_project_target(resolver.projects, root, sx)
                tfiles.append(str(cand))
            return Scope(project_id, ("write", "command"), tfiles[:16], f"{badge} 代码执行与验证"[:240])
        jid = str(arguments.get("job_id") or "").strip()
        if jid:
            owner_pid = me_mgr.get_job_project_id(jid)
            if owner_pid and owner_pid in (resolver.projects.config.get("projects") or {}):
                project_id = owner_pid
        if action == "agent_job_status":
            return Scope(project_id, ("read",), [], f"查询协同任务 {jid}".strip()[:240])
        return Scope(project_id, ("command",), [], f"中止协同任务 {jid}".strip()[:240])

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def mcp_hub_search(query: str = "", server: str = "", include_schema: bool = False) -> dict[str, Any]:
        """Search tools exposed by enabled local stdio MCP servers aggregated in the MCP Hub."""
        hub._load_config()
        return hub.search_tools(query=query, server=server or None, include_schema=include_schema)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))
    async def mcp_hub_call(server: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a tool on an enabled local stdio MCP server managed by the MCP Hub."""
        hub._load_config()
        return await hub.call_tool(
            tool,
            arguments or {},
            server_name=server,
            read_only=False,
            writes_paused=False,
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def checkpoints_list(limit: int = 20, project: str | None = None) -> dict[str, Any]:
        """List automatic pre-mutation file snapshots created before edits."""
        project_id, _, root = ctx.projects.select(project, None)
        return {"checkpoints": cp_store.list_checkpoints(limit=limit, project=project_id, allowed_root=root)}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def checkpoints_restore(checkpoint_id: str, force: bool = False, project: str | None = None) -> dict[str, Any]:
        """Atomically restore local files to a previously captured pre-mutation checkpoint (captures a pre-restore undo snapshot)."""
        meta = cp_store.get_checkpoint_meta(checkpoint_id)
        target_project = project
        if target_project is None and meta is not None:
            rec_files = meta.get("files") or []
            if rec_files:
                target_project = _match_project_for_path(ctx.projects, str(rec_files[0].get("path") or ""))
        _, _, root = ctx.projects.select(target_project, None)
        return cp_store.restore_checkpoint(checkpoint_id, force=force, allowed_root=root)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def workspace_memory_read(project: str | None = None) -> dict[str, Any]:
        """Read the per-workspace cross-session Markdown progress memory (stored outside the Git repository)."""
        _, _, root = ctx.projects.select(project, None)
        return mem_store.read(root)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def workspace_memory_update(
        section: str,
        content: str,
        mode: str = "replace",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Update one section (目标/已定决策/已改文件/下一步/未决问题) of the per-workspace progress memory (rejects secrets)."""
        _, _, root = ctx.projects.select(project, None)
        return mem_store.update(root, section, content, mode=mode)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def ctl_todo(
        todos: list[dict[str, Any]],
        title: str = "",
        replace: bool = True,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Update the persistent task checklist (with optional top-level task title) shown in the Sidecar HUD. Batch with substantive tools instead of spending a solo turn."""
        return task_store.update_todos(todos, title=title, replace=replace, project=project or "")

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def ctl_report(
        message: str,
        phase: str = "",
        progress: int | None = None,
        title: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Report current execution progress or milestone (with optional task title) to the Sidecar HUD and Overview. Batch with substantive tools instead of spending a solo turn."""
        return task_store.report_progress(message, phase=phase, progress=progress, title=title, project=project or "")

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def project_inspect(
        list_dirs: list[str] | None = None,
        search_query: str | None = None,
        grep_queries: list[str] | None = None,
        grep_regex: bool = False,
        read_items: list[dict[str, Any]] | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """1-step compound read-only project probe: list directories, search filenames, grep content (up to 6 queries), and read numbered file slices in a single call."""
        _, _, root = ctx.projects.select(project, None)
        return project_inspect_impl(
            root,
            list_dirs=list_dirs,
            search_query=search_query,
            grep_queries=grep_queries,
            grep_regex=grep_regex,
            read_items=read_items,
            path_guard=getattr(ctx.projects, "path", None),
            blocked_roots=(state.resolve(),),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def project_pipeline(
        edits: list[dict[str, Any]] | None = None,
        commands: list[dict[str, Any]] | None = None,
        stop_on_error: bool = True,
        project: str | None = None,
    ) -> dict[str, Any]:
        """1-step atomic multi-file edit (preflights in memory, captures a pre-mutation Checkpoint snapshot, and writes atomically) followed by bounded verification/build commands (capped at 25s each)."""
        project_id, _, root = ctx.projects.select(project, None)
        return project_pipeline_impl(
            root,
            edits=edits,
            commands=commands,
            stop_on_error=stop_on_error,
            cp_store=cp_store,
            task_store=task_store,
            project_id=project_id,
            path_guard=getattr(ctx.projects, "path", None),
            blocked_roots=(state.resolve(),),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def parse_doc(
        path: str,
        start_char: int = 0,
        max_chars: int = 24_000,
        max_pages: int = 40,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Extract structured text and Markdown tables from local Office/PDF documents (.pdf, .docx, .xlsx, .pptx) without manual upload."""
        _, _, root = ctx.projects.select(project, None)
        return parse_doc_impl(
            path,
            project_root=root,
            blocked_roots=(state.resolve(),),
            path_guard=getattr(ctx.projects, "path", None),
            start_char=start_char,
            max_chars=max_chars,
            max_pages=max_pages,
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def web_audit(
        url: str,
        width: int = 1280,
        height: int = 800,
        wait_ms: int = 900,
        capture_screenshot: bool = False,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Audit a local loopback frontend URL (http://localhost or 127.0.0.1) via local headless Chrome/Edge CDP: checks blank screen, console/page errors, failed network requests, broken images, horizontal overflow, and interactive controls."""
        return web_audit_impl(
            url,
            width=width,
            height=height,
            wait_ms=wait_ms,
            capture_screenshot=capture_screenshot,
            screenshot_dir=state / ".runs" / "web_audit",
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def agent_consult(
        prompt: str,
        engine: str = "codex",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Run a read-only consultation, codebase exploration, brainstorming, or independent code review via official local Codex or AGY CLI (no workspace edits). Prefer passing `anchors` for known locations (auto-inlined locally) and reusing `conversation_id` on follow-ups to preserve prompt cache."""
        project_id, _, root = ctx.projects.select(project, None)
        return await me_mgr.start_job(
            project_id=project_id,
            project_root=root,
            prompt=prompt,
            engine=engine,
            readonly=True,
            effort=effort,
            model=model,
            conversation_id=conversation_id,
            target_files=target_files,
            anchors=anchors,
            timeout_sec=timeout_sec,
            wait_sec=wait_sec,
            explicit_override=explicit_override,
            cp_store=None,
            connection_id=_current_connection_id(),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def agent_delegate(
        prompt: str,
        engine: str = "codex",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        verify_cmd: str = "",
        verify_cmds: list[str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Delegate workspace code editing/refactoring to official local Codex or AGY CLI with write-mutex protection, pre-edit Checkpoint snapshot, zero-intrusion Git diff, optional local verification (`verify_cmds` runs locally at zero token cost), and L0 digest return. Pass `target_files`/`anchors` to scope reads and reuse `conversation_id` on follow-ups."""
        project_id, _, root = ctx.projects.select(project, None)
        return await me_mgr.start_job(
            project_id=project_id,
            project_root=root,
            prompt=prompt,
            engine=engine,
            readonly=False,
            effort=effort,
            model=model,
            conversation_id=conversation_id,
            target_files=target_files,
            anchors=anchors,
            verify_cmd=verify_cmd,
            verify_cmds=verify_cmds,
            timeout_sec=timeout_sec,
            wait_sec=wait_sec,
            explicit_override=explicit_override,
            cp_store=cp_store,
            connection_id=_current_connection_id(),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def agent_job_status(
        job_id: str = "",
        limit: int = 10,
        wait_sec: int = 0,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Check status and retrieve L0 digest of a Codex/AGY collaboration job (pass wait_sec up to 120s to wait server-side instead of polling; set include_log_tail=true to read full log tail), or list recent jobs if job_id is omitted."""
        if job_id.strip():
            owner_pid = me_mgr.get_job_project_id(job_id)
            scoped_pid = None
            if project is not None:
                scoped_pid, _, _ = ctx.projects.select(project, None)
            elif owner_pid and owner_pid in (ctx.projects.config.get("projects") or {}):
                scoped_pid = owner_pid
            item = await me_mgr.wait_for_job(
                job_id,
                wait_sec=wait_sec,
                include_log_tail=include_log_tail,
                tail_chars=tail_chars,
                project_id=scoped_pid,
            )
            if item is None:
                return {"ok": False, "error": f"未找到任务或无权访问: {job_id}"}
            return {"ok": True, "job": item}
        project_id, _, _ = ctx.projects.select(project, None)
        return {"ok": True, "jobs": me_mgr.list_jobs(limit=limit, project_id=project_id)}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def agent_job_cancel(job_id: str, project: str | None = None) -> dict[str, Any]:
        """Cancel/interrupt a running local Codex or AGY collaboration job."""
        scoped_pid = None
        if project is not None:
            scoped_pid, _, _ = ctx.projects.select(project, None)
        return me_mgr.cancel_job(job_id, project_id=scoped_pid)

    ctx.register_tools(HUB_ACTIONS, resolve_hub)
    ctx.register_tools(CHECKPOINT_ACTIONS, resolve_checkpoints)
    ctx.register_tools(MEMORY_ACTIONS, resolve_memory)
    ctx.register_tools(TASK_ACTIONS, resolve_tasks)
    ctx.register_tools(POWER_PACK_ACTIONS, resolve_power_pack)
    ctx.register_tools(MULTI_ENGINE_ACTIONS, resolve_multi_engine)
    ctx.metadata.extend([
        {
            "id": HUB_PLUGIN_ID,
            "name": "本地 MCP 聚合 (MCP Hub)",
            "description": "扫描并聚合本机 stdio MCP 服务（Playwright、Chrome DevTools、Context7 等）到当前连接",
            "permissionKey": HUB_PLUGIN_KEY,
            "risk": "normal",
        },
        {
            "id": "builtin_project_inspect",
            "name": "复合项目探针 (project_inspect)",
            "description": "1 步同时完成目录列举、文件名搜索、正文检索（最多 6 条，优先 ripgrep）与批量按行号读代码，大幅减少多轮对话步数。",
            "permissionKey": "read",
            "permissionLabel": "复用基础「读取」权限",
            "builtinCore": True,
            "risk": "normal",
        },
        {
            "id": "builtin_project_pipeline",
            "name": "原子编辑流水线 (project_pipeline)",
            "description": "1 步完成多文件内存预检原子编辑与有界命令验证（单条 ≤25s 防 60s 断连）；落盘前自动写入时光机 Checkpoint 快照并上报任务时间线。",
            "permissionKey": "write / command",
            "permissionLabel": "复用基础「写入 / 命令」权限",
            "builtinCore": True,
            "risk": "high",
        },
        {
            "id": "builtin_parse_doc",
            "name": "本地办公文档直读 (parse_doc)",
            "description": "直接抽取本地 .docx / .xlsx / .pptx / .pdf 中的文字与 Markdown 表格（免手动上传，自动屏蔽 Bridge 凭据目录；少量含图表或扫描件 PDF 建议直接拖入对话窗口）。",
            "permissionKey": "read",
            "permissionLabel": "复用基础「读取」权限",
            "builtinCore": True,
            "risk": "normal",
        },
        {
            "id": "builtin_web_audit",
            "name": "本地前端自检 (web_audit)",
            "description": "零 Playwright 依赖，复用本机 Chrome / Edge 无头 CDP 检测 localhost / 127.0.0.1 页面的白屏、Console 报错、失败网络请求、裂图与横向溢出元素。",
            "permissionKey": "read",
            "permissionLabel": "复用基础「读取」权限",
            "builtinCore": True,
            "risk": "normal",
        },
        {
            "id": "builtin_multi_engine",
            "name": "双引擎协同 (Codex + AGY)",
            "description": "通过本机官方 Codex / AGY CLI 实现只读协同、代码委派、写盘互斥、改前快照联动与 L0 摘要回传（自动 / 关闭两档）。",
            "permissionKey": "write / command",
            "permissionLabel": "复用基础「读取 / 写入 / 命令」权限",
            "builtinCore": True,
            "risk": "high",
        },
    ])
    ctx.capabilities["mcpHub"] = True
    ctx.capabilities["checkpoints"] = True

    async def _shutdown_hub():
        await hub.close_all()
        await me_mgr.close()

    ctx.shutdown.append(_shutdown_hub)


NATIVE_OPS = {
    "hub.status",
    "hub.discover",
    "hub.import",
    "hub.upsert",
    "hub.toggle",
    "hub.remove",
    "hub.probe",
    "checkpoints.list",
    "checkpoints.diff",
    "checkpoints.restore",
    "net.probe",
    "net.doctor",
    "hud.tree",
    "hud.assemble",
    "hud.context_stats",
    "hud.handoff",
    "review.config.get",
    "review.config.save",
    "review.config.test",
    "tasks.get",
    "tasks.clear",
    "timeline.get",
    "timeline.diff",
    "timeline.restore",
    "ops.groups",
    "ops.detail",
    "hud.batch",
    "hud.org.rename",
    "hud.org.archive",
    "hud.org.delete",
    "hud.archive.list",
    "hud.open_project_folder",
    "plugins.toggles.get",
    "plugins.toggle",
    "multi_engine.config.get",
    "multi_engine.config.save",
    "multi_engine.quota.get",
    "multi_engine.models.list",
    "multi_engine.models.seen",
    "multi_engine.engine.test",
    "multi_engine.jobs.list",
    "multi_engine.jobs.cancel",
    "multi_engine.usage.list",
}

_SECRET_PATH_RE = re.compile(r"(/mcp/)[^/\s?#]+")


def _redact_endpoint(text: str) -> str:
    return _SECRET_PATH_RE.sub(r"\1***", text)


def probe_endpoint(
    endpoint: str,
    *,
    auth_mode: str = "secret-url",
    local_port: int | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Two-stage local port + public tunnel/proxy end-to-end connectivity probe."""
    url = str(endpoint or "").strip()
    if not url or not url.startswith(("http://", "https://")):
        return {
            "ok": False,
            "stage": "config",
            "message": "尚未生成公网 MCP 接入地址，请先启动服务。",
        }

    port_int: int | None = None
    if local_port is not None and str(local_port).strip():
        try:
            port_int = int(str(local_port).strip())
        except ValueError:
            port_int = None

    local_ok = True
    if port_int and 1 <= port_int <= 65535:
        try:
            with socket.create_connection(("127.0.0.1", port_int), timeout=1.5):
                local_ok = True
        except OSError:
            local_ok = False
            return {
                "ok": False,
                "stage": "local",
                "localOk": False,
                "message": f"本机服务端口 127.0.0.1:{port_int} 未监听，请确认服务已启动。",
            }

    mode = str(auth_mode or "secret-url").strip().lower()
    init_body = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "gemini-bridge-plus-probe", "version": "1.0"},
        },
    }).encode("utf-8")

    t0 = time.monotonic()

    def _latency_ms() -> int:
        return max(1, int((time.monotonic() - t0) * 1000))

    if mode != "secret-url":
        parsed = urllib.parse.urlsplit(url)
        meta_url = f"{parsed.scheme}://{parsed.netloc}/.well-known/oauth-authorization-server"
        req = urllib.request.Request(
            meta_url,
            method="GET",
            headers={"Accept": "application/json", "User-Agent": "Gemini-Bridge-Plus-Probe/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(8192).decode("utf-8", errors="replace")
                ms = _latency_ms()
                if resp.status == 200 and ("authorization_endpoint" in raw or "token_endpoint" in raw):
                    return {
                        "ok": True,
                        "stage": "public",
                        "localOk": local_ok,
                        "status": resp.status,
                        "latencyMs": ms,
                        "message": f"公网端到端连通正常（{ms} ms · OAuth 元数据就绪）",
                    }
        except urllib.error.HTTPError as exc:
            if exc.code in (502, 503, 530):
                return {
                    "ok": False,
                    "stage": "tunnel",
                    "localOk": local_ok,
                    "status": exc.code,
                    "latencyMs": _latency_ms(),
                    "message": f"隧道返回 HTTP {exc.code}：公网已到达 Cloudflare/反代，但未转发到本机端口 {port_int or ''}".strip(),
                }
        except Exception:
            pass

    req = urllib.request.Request(
        url,
        data=init_body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "Gemini-Bridge-Plus-Probe/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(16384).decode("utf-8", errors="replace")
            ms = _latency_ms()
            if resp.status == 200 and ("serverInfo" in raw or "protocolVersion" in raw or '"jsonrpc"' in raw):
                return {
                    "ok": True,
                    "stage": "public",
                    "localOk": local_ok,
                    "status": resp.status,
                    "latencyMs": ms,
                    "message": f"公网端到端连通正常（{ms} ms · MCP 握手成功）",
                }
            return {
                "ok": False,
                "stage": "public",
                "localOk": local_ok,
                "status": resp.status,
                "latencyMs": ms,
                "message": f"公网返回 HTTP {resp.status}，但响应内容不是有效的 MCP 握手结果（请检查反代路径是否指向 /mcp）",
            }
    except urllib.error.HTTPError as exc:
        ms = _latency_ms()
        if mode != "secret-url" and exc.code == 401:
            return {
                "ok": True,
                "stage": "public",
                "localOk": local_ok,
                "status": 401,
                "latencyMs": ms,
                "message": f"公网端到端连通正常（{ms} ms · OAuth 鉴权端点响应正常）",
            }
        if exc.code == 404:
            return {
                "ok": False,
                "stage": "public",
                "localOk": local_ok,
                "status": 404,
                "latencyMs": ms,
                "message": "公网返回 HTTP 404：路径不匹配或私密密钥已变更，请确认隧道指向本机并刷新地址。",
            }
        if exc.code in (502, 503, 530):
            return {
                "ok": False,
                "stage": "tunnel",
                "localOk": local_ok,
                "status": exc.code,
                "latencyMs": ms,
                "message": f"隧道返回 HTTP {exc.code}：域名已解析，但 Cloudflare Tunnel/反代无法连到本机端口 {port_int or ''}。",
            }
        return {
            "ok": False,
            "stage": "public",
            "localOk": local_ok,
            "status": exc.code,
            "latencyMs": ms,
            "message": f"公网返回 HTTP {exc.code}：{_redact_endpoint(str(exc.reason or ''))}".strip(),
        }
    except urllib.error.URLError as exc:
        ms = _latency_ms()
        reason = exc.reason
        if isinstance(reason, socket.gaierror):
            msg = "DNS 无法解析该域名，请检查域名拼写或 DNS 记录是否生效。"
        elif isinstance(reason, ssl.SSLError):
            msg = f"HTTPS 证书校验失败：{_redact_endpoint(str(reason))}"
        elif isinstance(reason, (TimeoutError, socket.timeout)):
            msg = f"连接超时（>{int(timeout)} 秒），请检查隧道是否运行以及本机代理/防火墙设置。"
        else:
            msg = f"无法连接公网地址：{_redact_endpoint(str(reason))}"
        return {
            "ok": False,
            "stage": "network",
            "localOk": local_ok,
            "latencyMs": ms,
            "message": msg,
        }
    except (TimeoutError, socket.timeout):
        return {
            "ok": False,
            "stage": "network",
            "localOk": local_ok,
            "latencyMs": _latency_ms(),
            "message": f"连接超时（>{int(timeout)} 秒），请检查隧道是否运行以及本机网络。",
        }
    except Exception as exc:
        return {
            "ok": False,
            "stage": "network",
            "localOk": local_ok,
            "latencyMs": _latency_ms(),
            "message": f"连通测试异常：{_redact_endpoint(str(exc))}",
        }


def run_doctor(
    directory: Path,
    *,
    endpoint: str = "",
    auth_mode: str = "secret-url",
    local_port: int | None = None,
) -> dict[str, Any]:
    """Run local environment and tunnel diagnostics (Doctor)."""
    checks: list[dict[str, Any]] = []

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    checks.append({
        "id": "python",
        "label": "Python 运行时",
        "status": "ok" if sys.version_info >= (3, 11) else "warn",
        "detail": f"Python {py_ver} ({sys.executable})",
    })

    cf = shutil.which("cloudflared")
    checks.append({
        "id": "cloudflared",
        "label": "Cloudflare Tunnel (cloudflared)",
        "status": "ok" if cf else "warn",
        "detail": cf or "未在 PATH 中找到 cloudflared（仅自建反代模式可忽略）",
    })

    node = shutil.which("node")
    npx_detail = ""
    npx_ok = False
    try:
        argv = resolve_launch_argv("npx", ["--version"])
        npx_ok = True
        npx_detail = f"Node={node or 'ok'} · npx -> {Path(argv[0]).name}"
    except Exception as exc:
        npx_detail = f"npx 不可用：{exc}"
    checks.append({
        "id": "node",
        "label": "Node.js / npx（本地 MCP 预设）",
        "status": "ok" if (node and npx_ok) else "warn",
        "detail": npx_detail,
    })

    git_bin = shutil.which("git")
    checks.append({
        "id": "git",
        "label": "Git 工具",
        "status": "ok" if git_bin else "warn",
        "detail": git_bin or "未找到 git（Git 只读/提交工具不可用）",
    })

    hub = get_hub(directory)
    hub._load_config()
    snap = hub.get_ui_summary()
    total_servers = len(snap.get("servers") or [])
    enabled_servers = int(snap.get("enabled_servers", 0))
    cached_tools = int(snap.get("total_bridged_tools", 0))
    checks.append({
        "id": "mcp_hub",
        "label": "本地 MCP Hub",
        "status": "ok",
        "detail": f"已配置 {total_servers} 个服务，启用 {enabled_servers} 个，已缓存 {cached_tools} 个工具",
    })

    if endpoint and endpoint.startswith(("http://", "https://")):
        probe = probe_endpoint(endpoint, auth_mode=auth_mode, local_port=local_port, timeout=6.0)
        checks.append({
            "id": "endpoint",
            "label": "公网隧道端到端握手",
            "status": "ok" if probe.get("ok") else "error",
            "detail": probe.get("message") or "",
            "latencyMs": probe.get("latencyMs"),
        })
    else:
        checks.append({
            "id": "endpoint",
            "label": "公网隧道端到端握手",
            "status": "warn",
            "detail": "服务尚未启动或无公网接入地址，已跳过在线握手检查",
        })

    ok_all = all(c["status"] != "error" for c in checks)
    return {"ok": ok_all, "checks": checks}


def _status_with_presets(hub: McpHub, directory: Path | None = None) -> dict[str, Any]:
    snap = hub.get_ui_summary()
    snap["presets"] = hub.list_presets()
    snap["disabled_builtin_plugins"] = sorted(get_disabled_builtin_plugins(directory))
    return snap


@lru_cache(maxsize=8)
def _hud_checkpoint_store(root: Path) -> CheckpointStore:
    return CheckpointStore(root)


def _hud_read(read, *args, **kwargs):
    try:
        return read(*args, **kwargs)
    except Exception:
        return None


def _load_hud_max_items(directory: Path) -> int:
    """Return configured max activity rows for Sidecar HUD (0 = unlimited, default 300)."""
    raw = read_json(directory / "desktop_prefs.json", {})
    if isinstance(raw, dict) and "hudMaxItems" in raw and raw.get("hudMaxItems") not in (None, ""):
        try:
            val = int(raw.get("hudMaxItems"))
            if val >= 0:
                return min(val, 100000)
        except (TypeError, ValueError):
            pass
    return 300


def _resolve_hud_limit(directory: Path, request: dict[str, Any]) -> tuple[int, int]:
    """Return (card_limit, fetch_limit) where 0 means unlimited."""
    req_raw = request.get("limit")
    if req_raw not in (None, ""):
        req_lim = int(req_raw)
        if req_lim <= 0:
            return 0, 0
        return req_lim, max(req_lim, 80)
    max_items = _load_hud_max_items(directory)
    if max_items == 0:
        return 0, 0
    card_lim = max(40, max_items)
    return card_lim, max(card_lim, 80)


def _hud_cards(page: dict[str, Any], org: dict[str, Any], limit: int) -> dict[str, Any]:
    filtered, archived_count = apply_hud_org(page.get("items") or [], org, archived_only=False)
    items = filtered if limit <= 0 else filtered[:limit]
    return {
        **page,
        "items": items,
        "count": len(items),
        "activeCount": sum(1 for item in items if item.get("isActive")),
        "archivedCount": archived_count,
    }


def _ops_activity(directory: Path, store) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    max_items = _load_hud_max_items(directory)
    activity: list[dict[str, Any]] = []
    if store is not None:
        target = 100000 if max_items == 0 else max_items
        cursor = None
        while len(activity) < target:
            page_sz = min(200, target - len(activity))
            page = _hud_read(lambda c=cursor, n=page_sz: store.activity(c, limit=n))
            if not isinstance(page, dict):
                break
            chunk = page.get("items") or []
            if not chunk:
                break
            activity.extend(chunk)
            cursor = page.get("nextCursor")
            if not cursor:
                break
    usage_limit = 5000 if max_items == 0 else max(240, max_items)
    usage = (_hud_read(store.list_engine_usage, limit=usage_limit) or []) if store is not None else []
    live_jobs = _hud_read(lambda: get_multi_engine_manager(directory).list_jobs(limit=60, include_running=True)) or []
    return activity, [*live_jobs, *usage]


def _hud_batch(directory: Path, request: dict[str, Any]) -> dict[str, Any]:
    from ..control_store import Store
    from ..native_host import dashboard, health

    instance, service = _hud_read(health, directory) or (None, {})
    ctrl_path = directory / "control.sqlite3"
    store = _hud_read(Store, ctrl_path, note_instance=instance or "") if _hud_read(ctrl_path.is_file) else None
    status = _hud_read(dashboard, directory, store if instance else None, instance, service)
    approvals = _hud_read(store.approvals) if instance and store is not None else None

    org = _hud_read(load_hud_org, directory)
    checkpoints = _hud_read(lambda: _hud_checkpoint_store((directory / "checkpoints").resolve()).list_checkpoints(limit=100))
    limits = _hud_read(lambda: _resolve_hud_limit(directory, request))
    ops = timeline = None
    if org is not None and checkpoints is not None and limits is not None:
        limit, fetch_limit = limits

        def read_ops() -> dict[str, Any]:
            activity, usage = _ops_activity(directory, store)
            grouped = build_ops_groups(
                (status or {}).get("activeCalls") or [], activity, checkpoints=checkpoints,
                engine_usage=usage, limit=fetch_limit, lang=str(request.get("lang") or "zh-CN"),
            )
            return _hud_cards(grouped, org, limit)

        def read_timeline() -> dict[str, Any]:
            tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
            page = build_unified_timeline(directory, None, limit=tl_limit, checkpoints=checkpoints)
            return _hud_cards(page, org, limit)

        ops = _hud_read(read_ops)
        timeline = _hud_read(read_timeline)
    return {"dashboard": status, "approvals": approvals, "ops": ops, "timeline": timeline}


def handle_native_op(op: str, request: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Handle local control-plane operations for MCP Hub and Checkpoints."""
    if op == "hud.batch":
        return _hud_batch(directory, request)
    if op == "plugins.toggles.get":
        disabled = sorted(get_disabled_builtin_plugins(directory))
        return {"disabled": disabled, "disabled_builtin_plugins": disabled}
    if op == "plugins.toggle":
        pid = str(request.get("pluginId") or "").strip()
        enabled = bool(request.get("enabled", True))
        disabled = set_builtin_plugin_enabled(directory, pid, enabled)
        return {
            "disabled": disabled,
            "disabled_builtin_plugins": disabled,
            "pluginId": pid,
            "enabled": enabled,
        }
    if op == "review.config.get":
        return get_public_review_config(directory)
    if op == "review.config.save":
        cfg = request.get("config") if isinstance(request.get("config"), dict) else request
        return save_review_config(directory, cfg)
    if op == "review.config.test":
        cfg = request.get("config") if isinstance(request.get("config"), dict) else None
        return test_review_connection(directory, override=cfg)
    if op == "multi_engine.config.get":
        return get_multi_engine_config(directory)
    if op == "multi_engine.config.save":
        cfg = request.get("config") if isinstance(request.get("config"), dict) else request
        return save_multi_engine_config(directory, cfg)
    if op == "multi_engine.quota.get":
        disabled = get_disabled_builtin_plugins(directory)
        if "builtin_multi_engine" in disabled:
            return {"pluginEnabled": False, "newModels": []}
        force = bool(request.get("force", False))
        mgr = get_multi_engine_manager(directory)
        snap = _run_coro_sync(mgr.get_dual_quota(force=force))
        nm_status = mgr.get_new_models_status()
        if nm_status.get("stale"):
            try:
                _run_coro_sync(mgr.list_available_models(force=False))
                nm_status = mgr.get_new_models_status()
            except Exception:
                pass
        snap["pluginEnabled"] = True
        snap["newModels"] = nm_status.get("newModels") or []
        snap["newModelsSeenAt"] = nm_status.get("newModelsSeenAt")
        return snap
    if op == "multi_engine.models.list":
        force = bool(request.get("force", False))
        return _run_coro_sync(get_multi_engine_manager(directory).list_available_models(force=force))
    if op == "multi_engine.models.seen":
        return get_multi_engine_manager(directory).mark_new_models_seen()
    if op == "multi_engine.engine.test":
        eng = str(request.get("engine") or "").strip().lower()
        return _run_coro_sync(get_multi_engine_manager(directory).test_engine(eng))
    if op == "multi_engine.jobs.list":
        limit = int(request.get("limit") or 20)
        return {"items": get_multi_engine_manager(directory).list_jobs(limit=limit)}
    if op == "multi_engine.jobs.cancel":
        jid = str(request.get("jobId") or request.get("job_id") or "").strip()
        return get_multi_engine_manager(directory).cancel_job(jid)
    if op == "multi_engine.usage.list":
        from ..control_store import Store

        limit = int(request.get("limit") or 200)
        proj = str(request.get("projectId") or "").strip() or None
        ctrl_path = directory / "control.sqlite3"
        items = Store(ctrl_path).list_engine_usage(limit=limit, project_id=proj) if ctrl_path.is_file() else []
        return {"items": items, "count": len(items)}
    if op == "tasks.get":
        return TaskProgressStore(directory).get_state()
    if op == "tasks.clear":
        completed_only = bool(request.get("completedOnly", True))
        return TaskProgressStore(directory).clear(completed_only=completed_only)
    if op == "timeline.get":
        limit, fetch_limit = _resolve_hud_limit(directory, request)
        cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
        tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
        raw_tl = build_unified_timeline(directory, cp_store, limit=tl_limit)
        return _hud_cards(raw_tl, load_hud_org(directory), limit)
    if op == "timeline.diff":
        cp_ids = [str(x).strip() for x in (request.get("checkpointIds") or []) if str(x).strip()]
        return CheckpointStore(directory / "checkpoints").diff_checkpoints_batch(cp_ids)
    if op == "timeline.restore":
        cp_ids = [str(x).strip() for x in (request.get("checkpointIds") or []) if str(x).strip()]
        force = bool(request.get("force", False))
        cfg = read_json(directory / "projects.json", {})
        raw_projs = cfg.get("projects") if isinstance(cfg, dict) else {}
        trusted_roots: list[Path] = []
        if isinstance(raw_projs, dict):
            req_pid = str(request.get("projectId") or "").strip()
            if req_pid and req_pid in raw_projs and isinstance(raw_projs[req_pid], dict):
                rp = str(raw_projs[req_pid].get("root") or raw_projs[req_pid].get("path") or "").strip()
                if rp:
                    trusted_roots.append(Path(rp))
            else:
                for spec in raw_projs.values():
                    if isinstance(spec, dict):
                        rp = str(spec.get("root") or spec.get("path") or "").strip()
                        if rp:
                            trusted_roots.append(Path(rp))
        return CheckpointStore(directory / "checkpoints").restore_checkpoints_batch(
            cp_ids,
            force=force,
            allowed_roots=trusted_roots or None,
        )
    if op == "hud.org.rename":
        return rename_hud_item(
            directory,
            scope=str(request.get("scope") or ""),
            key=str(request.get("key") or ""),
            title=str(request.get("title") or ""),
        )
    if op == "hud.org.archive":
        return set_hud_archived(
            directory,
            scope=str(request.get("scope") or ""),
            key=str(request.get("key") or ""),
            archived=bool(request.get("archived", True)),
        )
    if op == "hud.org.delete":
        scope = str(request.get("scope") or "").strip().lower()
        key = str(request.get("key") or "").strip()
        chat_id = str(request.get("chatId") or "").strip() or None
        turn_id = str(request.get("turnId") or "").strip() or None
        act_ids = [str(x) for x in (request.get("activityIds") or []) if str(x).strip()]
        cp_ids = [str(x) for x in (request.get("checkpointIds") or []) if str(x).strip()]
        extra_keys = [str(x) for x in (request.get("extraCardKeys") or []) if str(x).strip()]

        deleted_acts = 0
        ctrl_path = directory / "control.sqlite3"
        if ctrl_path.is_file() and (act_ids or chat_id or turn_id):
            try:
                from ..control_store import Store

                store = Store(ctrl_path, note_instance="")
                deleted_acts = store.delete_activity(
                    ids=act_ids or None,
                    chat_id=chat_id if scope == "chat" else None,
                    turn_id=turn_id if scope == "card" else None,
                )
            except Exception:
                deleted_acts = 0

        cp_store = CheckpointStore(directory / "checkpoints")
        if scope == "chat" and chat_id:
            for cp in cp_store.list_checkpoints(limit=100):
                if str(cp.get("chatId") or "") == chat_id and cp.get("id") not in cp_ids:
                    cp_ids.append(str(cp["id"]))
        elif scope == "card" and turn_id:
            for cp in cp_store.list_checkpoints(limit=100):
                if str(cp.get("turnId") or "") == turn_id and cp.get("id") not in cp_ids:
                    cp_ids.append(str(cp["id"]))
        deleted_cps = cp_store.delete_checkpoints(cp_ids) if cp_ids else 0

        res = mark_hud_deleted(directory, scope=scope, key=key, extra_card_keys=extra_keys)
        res["deletedActivity"] = deleted_acts
        res["deletedCheckpoints"] = deleted_cps
        return res
    if op == "hud.open_project_folder":
        cfg = read_json(directory / "projects.json", {})
        raw_projs = cfg.get("projects") if isinstance(cfg, dict) else {}
        proj_id = str(request.get("projectId") or "").strip()
        proj_path = ""
        if isinstance(raw_projs, dict):
            if proj_id and proj_id in raw_projs and isinstance(raw_projs[proj_id], dict):
                proj_path = str(raw_projs[proj_id].get("root") or raw_projs[proj_id].get("path") or "")
            elif raw_projs:
                default_id = str(cfg.get("default") or "")
                picked = raw_projs.get(default_id) if default_id in raw_projs else next(iter(raw_projs.values()))
                if isinstance(picked, dict):
                    proj_path = str(picked.get("root") or picked.get("path") or "")
        if not proj_path or not Path(proj_path).is_dir():
            raise ValueError("未找到对应的本地项目目录")
        target_dir = str(Path(proj_path).resolve())
        if sys.platform == "win32":
            os.startfile(target_dir)  # type: ignore[attr-defined]
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", target_dir])
        return {"ok": True, "path": target_dir}
    if op in ("ops.groups", "ops.detail", "hud.archive.list"):
        from ..control_store import Store
        from ..native_host import health

        active_calls: list[dict[str, Any]] = []
        store = None
        ctrl_path = directory / "control.sqlite3"
        if ctrl_path.is_file():
            instance, _service = health(directory)
            store = Store(ctrl_path, note_instance=instance or "")
            if instance:
                try:
                    active_calls = store.dashboard(instance).get("activeCalls") or []
                except Exception:
                    active_calls = []
        recent_activity, engine_usage = _ops_activity(directory, store)
        cp_store = _hud_checkpoint_store((directory / "checkpoints").resolve())
        cps = cp_store.list_checkpoints(limit=100)
        lang = str(request.get("lang") or "zh-CN")
        org = load_hud_org(directory)
        if op == "ops.groups":
            limit, fetch_limit = _resolve_hud_limit(directory, request)
            grouped = build_ops_groups(active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage, limit=fetch_limit, lang=lang)
            return _hud_cards(grouped, org, limit)
        if op == "hud.archive.list":
            grouped = build_ops_groups(active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage, limit=120, lang=lang)
            arch_ops, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
            raw_tl = build_unified_timeline(directory, cp_store, limit=120)
            arch_tl, _ = apply_hud_org(raw_tl.get("items") or [], org, archived_only=True)
            return {
                "ops": arch_ops,
                "timeline": arch_tl,
                "archivedChats": org.get("archivedChats") or [],
                "archivedCards": org.get("archivedCards") or [],
            }
        group_id = str(request.get("groupId") or "").strip()
        grouped = build_ops_groups(active_calls, recent_activity, checkpoints=cps, engine_usage=engine_usage, limit=120, lang=lang)
        # Allow viewing details for both active and archived items
        active_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=False)
        arch_items, _ = apply_hud_org(grouped.get("items") or [], org, archived_only=True)
        items = [*active_items, *arch_items]
        card = next((x for x in items if x.get("id") == group_id), None)
        if card is None and group_id.startswith("ops_") and group_id != "ops_":
            step_id = group_id.removeprefix("ops_")
            call_id = step_id.removeprefix("live_")
            card = next((item for item in items if any(
                step.get("id") in (step_id, call_id)
                or step.get("callId") == call_id
                or step_id in step.get("aliases", ())
                or call_id in step.get("aliases", ())
                for step in item["steps"]
            )), None)
            if card is None:
                chat_id = request.get("chatId")
                turn_id = request.get("turnId")
                job_ids = request.get("jobIds")
                matches = [item for item in items if not chat_id or item.get("chatId") == chat_id]
                jobs = [item for item in matches if isinstance(job_ids, list) and any(
                    job_id in job_ids
                    for step in item["steps"]
                    if (job_id := step.get("jobId") or (step.get("jobRef") or {}).get("jobId"))
                )]
                turns = [item for item in matches if turn_id and item.get("turnId") == turn_id]
                if len(jobs) == 1:
                    card = jobs[0]
                elif len(turns) == 1:
                    card = turns[0]
        if card is None and items and not group_id:
            card = items[0]
        diffs: list[dict[str, Any]] = []
        if card and card.get("checkpointIds"):
            diff_res = cp_store.diff_checkpoints_batch(card["checkpointIds"])
            diffs = (diff_res.get("diffs") or []) if isinstance(diff_res, dict) else []
        return {"card": card, "diffs": diffs}
    if op == "checkpoints.list":
        limit = int(request.get("limit") or 30)
        return {"items": CheckpointStore(directory / "checkpoints").list_checkpoints(limit=limit)}
    if op == "checkpoints.diff":
        cp_id = str(request.get("id") or "").strip()
        return CheckpointStore(directory / "checkpoints").diff_checkpoint(cp_id)
    if op == "checkpoints.restore":
        cp_id = str(request.get("id") or "").strip()
        force = bool(request.get("force", False))
        cfg = read_json(directory / "projects.json", {})
        raw_projs = cfg.get("projects") if isinstance(cfg, dict) else {}
        trusted_roots: list[Path] = []
        if isinstance(raw_projs, dict):
            req_pid = str(request.get("projectId") or "").strip()
            if req_pid and req_pid in raw_projs and isinstance(raw_projs[req_pid], dict):
                rp = str(raw_projs[req_pid].get("root") or raw_projs[req_pid].get("path") or "").strip()
                if rp:
                    trusted_roots.append(Path(rp))
            else:
                for spec in raw_projs.values():
                    if isinstance(spec, dict):
                        rp = str(spec.get("root") or spec.get("path") or "").strip()
                        if rp:
                            trusted_roots.append(Path(rp))
        return CheckpointStore(directory / "checkpoints").restore_checkpoint(
            cp_id,
            force=force,
            allowed_roots=trusted_roots or None,
        )
    if op == "net.probe":
        return probe_endpoint(
            str(request.get("endpoint") or ""),
            auth_mode=str(request.get("authMode") or "secret-url"),
            local_port=request.get("port"),
        )
    if op == "net.doctor":
        return run_doctor(
            directory,
            endpoint=str(request.get("endpoint") or ""),
            auth_mode=str(request.get("authMode") or "secret-url"),
            local_port=request.get("port"),
        )
    if op in ("hud.tree", "hud.assemble", "hud.context_stats", "hud.handoff"):
        cfg = read_json(directory / "projects.json", {})
        raw_projs = cfg.get("projects") if isinstance(cfg, dict) else {}
        proj_id = str(request.get("projectId") or "").strip()
        proj_path = ""
        resolved_proj_id = proj_id
        if isinstance(raw_projs, dict):
            if proj_id and proj_id in raw_projs and isinstance(raw_projs[proj_id], dict):
                proj_path = str(raw_projs[proj_id].get("root") or raw_projs[proj_id].get("path") or "")
            elif not proj_id and raw_projs:
                default_id = str(cfg.get("default") or "")
                if default_id and default_id in raw_projs and isinstance(raw_projs[default_id], dict):
                    resolved_proj_id = default_id
                    picked = raw_projs[default_id]
                else:
                    resolved_proj_id, picked = next(iter(raw_projs.items()))
                if isinstance(picked, dict):
                    proj_path = str(picked.get("root") or picked.get("path") or "")

        if op == "hud.context_stats":
            spill_count = 0
            spill_bytes = 0
            cmd_log_dir = directory / "cmd_logs"
            if cmd_log_dir.is_dir():
                for p in cmd_log_dir.glob("cmd_*.log"):
                    try:
                        spill_bytes += p.stat().st_size
                        spill_count += 1
                    except OSError:
                        pass
            mem_tokens = 0
            if proj_path and Path(proj_path).is_dir():
                try:
                    mem_res = WorkspaceMemoryStore(directory / "workspace_memory").read(Path(proj_path))
                    mem_text = str(mem_res.get("markdown") or "") if isinstance(mem_res, dict) else ""
                    mem_tokens = estimate_tokens(len(mem_text))
                except Exception:
                    mem_tokens = 0
            t_state = TaskProgressStore(directory).get_state()
            todos = t_state.get("todos") if isinstance(t_state, dict) else []
            done_todos = sum(1 for item in (todos or []) if isinstance(item, dict) and item.get("status") == "completed")
            cps = CheckpointStore(directory / "checkpoints").list_checkpoints(limit=30)
            return {
                "projectId": resolved_proj_id,
                "memoryTokens": mem_tokens,
                "spillCount": spill_count,
                "spillSavedTokens": estimate_tokens(spill_bytes),
                "checkpointCount": len(cps),
                "todoTotal": len(todos or []),
                "todoDone": done_todos,
            }

        if op == "hud.handoff":
            lines: list[str] = ["# 新对话上下文交接摘要"]
            if resolved_proj_id or proj_path:
                lines.append(f"- **工作区项目**：`{resolved_proj_id or Path(proj_path).name}`（`{proj_path}`）")
            lines.append("")

            if proj_path and Path(proj_path).is_dir():
                try:
                    mem_res = WorkspaceMemoryStore(directory / "workspace_memory").read(Path(proj_path))
                    mem_text = str(mem_res.get("markdown") or "").strip() if isinstance(mem_res, dict) else ""
                    if mem_text:
                        lines.append("## 工作区记忆")
                        lines.append(mem_text[:4000])
                        lines.append("")
                except Exception:
                    pass

            t_state = TaskProgressStore(directory).get_state()
            todos = (t_state.get("todos") if isinstance(t_state, dict) else None) or []
            task_title = str((t_state.get("title") if isinstance(t_state, dict) else "") or "").strip()
            if todos:
                lines.append(f"## 当前任务进度{f'（{task_title}）' if task_title else ''}")
                for item in todos[:20]:
                    if not isinstance(item, dict):
                        continue
                    st = str(item.get("status") or "pending")
                    mark = "x" if st == "completed" else ("/" if st == "in_progress" else " ")
                    txt = str(item.get("content") or item.get("text") or "").strip()
                    if txt:
                        lines.append(f"- [{mark}] {txt}")
                lines.append("")

            cps = CheckpointStore(directory / "checkpoints").list_checkpoints(limit=10)
            seen_files: list[str] = []
            for cp in cps:
                for f in (cp.get("files") or []):
                    fp = str(f.get("path") or "").strip()
                    if fp and fp not in seen_files:
                        seen_files.append(fp)
            if seen_files:
                lines.append("## 最近改动文件（时光机记录）")
                for fp in seen_files[:15]:
                    lines.append(f"- `{fp}`")
                lines.append("")

            lines.append("请基于以上上下文继续当前工作，如需查看最新代码细节请直接调用本地工具读取。")
            md = "\n".join(lines).strip() + "\n"
            return {
                "ok": True,
                "projectId": resolved_proj_id,
                "markdown": md,
                "estimatedTokens": estimate_tokens(len(md)),
                "fileCount": len(seen_files),
            }

        if not proj_path:
            raise ValueError("未找到已登记的项目目录，请先在「项目与权限」中添加工作区。")
        root = Path(proj_path)
        if op == "hud.tree":
            return list_project_tree(
                root,
                max_files=int(request.get("maxFiles") or 800),
                max_depth=int(request.get("maxDepth") or 6),
            )
        return assemble_context_markdown(
            root,
            list(request.get("paths") or []),
            include_line_numbers=bool(request.get("includeLineNumbers", True)),
        )

    hub = get_hub(directory)
    hub._load_config()

    if op == "hub.status":
        return _status_with_presets(hub, directory)

    if op == "hub.discover":
        found = hub.discover_local_configs()
        return {"discovered": found, "presets": hub.list_presets()}

    if op == "hub.import":
        source_path = str(request.get("sourcePath") or "").strip()
        server_names = request.get("serverNames")
        mode = str(request.get("mode") or "catalog")
        if not source_path:
            raise ValueError("sourcePath is required.")
        res = hub.import_from_source(source_path, server_names=server_names, mode=mode)
        return {"result": res, "status": _status_with_presets(hub, directory)}

    if op == "hub.upsert":
        payload = request.get("server") or {}
        if not isinstance(payload, dict):
            raise ValueError("server payload must be an object")
        preset_id = str(payload.get("preset") or "").strip()
        if preset_id:
            built = hub.build_preset_config(preset_id)
            name = str(payload.get("name") or built.get("name") or preset_id).strip()
            res = hub.upsert_server(
                name,
                command=str(built["command"]),
                args=list(built.get("args") or []),
                env=dict(built.get("env") or {}),
                cwd=str(built.get("cwd") or ""),
                enabled=bool(payload.get("enabled", True)),
                mode=str(payload.get("mode") or built.get("mode") or "catalog"),
                read_only=bool(payload.get("read_only", built.get("read_only", False))),
            )
        else:
            name = str(payload.get("name") or "").strip()
            command = str(payload.get("command") or "").strip()
            if not name or not command:
                raise ValueError("Server name and command are required.")
            res = hub.upsert_server(
                name,
                command=command,
                args=list(payload.get("args") or []),
                env=dict(payload.get("env") or {}) if isinstance(payload.get("env"), dict) else None,
                cwd=str(payload.get("cwd") or ""),
                enabled=bool(payload.get("enabled", True)),
                mode=str(payload.get("mode") or "catalog"),
                read_only=bool(payload.get("read_only", False)),
            )
        return {"result": res, "status": _status_with_presets(hub, directory)}

    if op == "hub.toggle":
        name = str(request.get("name") or "").strip()
        if not name:
            raise ValueError("Server name is required.")
        res = hub.toggle_server(
            name,
            enabled=request.get("enabled"),
            mode=request.get("mode"),
            read_only=request.get("read_only"),
        )
        return {"result": res, "status": _status_with_presets(hub, directory)}

    if op == "hub.remove":
        name = str(request.get("name") or "").strip()
        if not name:
            raise ValueError("Server name is required.")
        res = _run_coro_sync(hub.delete_server(name))
        return {"result": res, "status": _status_with_presets(hub, directory)}

    if op == "hub.probe":
        name = str(request.get("name") or "").strip()
        if not name:
            raise ValueError("Server name is required.")
        res = _run_coro_sync(hub.probe_server(name))
        return {"probe": res, "status": _status_with_presets(hub, directory)}

    raise ValueError(f"Unsupported extension op: {op}")
