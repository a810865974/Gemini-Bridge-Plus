"""MCP tool registrations and permission scope resolvers for GemBridge extensions."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from ..permission_scope import Scope
from .builtin_plugins import HUB_ACTIONS, HUB_PLUGIN_KEY, MULTI_ENGINE_ACTIONS, list_builtin_plugins
from .checkpoints import CheckpointStore
from .power_pack import parse_doc_impl, project_inspect_impl
from .task_progress import TaskProgressStore
from .workspace_memory import WorkspaceMemoryStore

CHECKPOINT_ACTIONS = {"checkpoints_list", "checkpoints_restore"}
MEMORY_ACTIONS = {"workspace_memory_read", "workspace_memory_update"}
TASK_ACTIONS = {"ctl_todo", "ctl_report"}
POWER_PACK_ACTIONS = {"project_inspect", "parse_doc"}

_MODEL_JOB_CORE_KEYS = (
    "jobId",
    "status",
    "badge",
    "engine",
    "model",
    "effort",
    "readonly",
    "projectId",
    "threadId",
    "createdAt",
    "finishedAt",
    "changedFiles",
    "checkpointId",
    "verifyExitCode",
    "fullLogPath",
    "tokenUsage",
    "quotaAfter",
    "error",
    "errorKind",
    "digest",
    "digestLayout",
)
_MODEL_JOB_OPTIONAL_KEYS = (
    "progress",
    "lastEventAgeSec",
    "preview_version",
    "logTail",
    "logTruncated",
)
_MODEL_JOB_LIST_KEYS = (
    "jobId",
    "engine",
    "model",
    "effort",
    "readonly",
    "status",
    "badge",
    "progress",
    "projectId",
    "createdAt",
    "finishedAt",
    "changedFiles",
    "checkpointId",
    "tokenUsage",
    "quotaAfter",
    "fullLogPath",
)


def _bridge():
    from . import hub_bridge
    return hub_bridge


def _project_inspect_summary(arguments: dict[str, Any]) -> str:
    def clean(value):
        return " ".join(value.split()).replace("；", ";").replace("、", ",") if isinstance(value, str) else ""

    def values(key):
        value = arguments.get(key)
        return value if isinstance(value, (list, tuple)) else ()

    def preview(label, entries, *, paths=False, quoted=False):
        entries = [value for value in entries if value]
        if not entries:
            return ""
        names = [value.replace("\\", "/").rstrip("/") for value in entries] if paths else entries
        basenames = [name.rsplit("/", 1)[-1] or "." for name in names]
        shown = []
        for i, name in enumerate(basenames[:2]):
            if paths and basenames.count(name) > 1:
                name = "/".join(names[i].split("/")[-2:])
                if sum(path.endswith("/" + name) or path == name for path in names) > 1:
                    name = names[i]
            name = name if len(name) <= 28 else "…" + name[-27:] if paths else name[:27] + "…"
            shown.append(f'"{name}"' if quoted else name)
        extra = f" +{len(entries) - len(shown)}" if len(entries) > len(shown) else ""
        return f"{label} {'、'.join(shown)}{extra}"

    parts = [
        preview("读", [clean(item.get("path")) for item in values("read_items")[:8] if isinstance(item, dict)], paths=True),
        preview("纲", [clean(item) for item in values("outline_files")[:8]], paths=True),
        preview("列", [clean(item) for item in values("list_dirs")[:8]], paths=True),
        preview("搜", [clean(arguments.get("search_query")), *[clean(item) for item in values("grep_queries")[:6]]], quoted=True),
    ]
    return "；".join(filter(None, parts)) or "复合项目探针"


def _project_agent_job_for_model(item: dict[str, Any]) -> dict[str, Any]:
    """Whitelist projection for MCP `agent_job_status` so HUD/prompt fields never bloat main-model context."""
    is_running = item.get("status") == "running"
    out: dict[str, Any] = {}
    for k in _MODEL_JOB_CORE_KEYS:
        if k in item:
            out[k] = item[k]
    if is_running and "liveText" in item:
        out["liveText"] = item["liveText"]
    for k in _MODEL_JOB_OPTIONAL_KEYS:
        if k in item and item[k] not in (None, ""):
            out[k] = item[k]
    if "unchanged" in item and isinstance(item["unchanged"], list):
        filtered_unchanged = [k for k in item["unchanged"] if k != "promptPreview"]
        if filtered_unchanged:
            out["unchanged"] = filtered_unchanged
    if item.get("notes"):
        out["notes"] = list(item["notes"])
    return out


def _project_agent_job_list_item_for_model(item: dict[str, Any]) -> dict[str, Any]:
    return {k: item[k] for k in _MODEL_JOB_LIST_KEYS if k in item}


def _summarize_hub_call(server: str, tool: str, raw_args: Any) -> str:
    inner = raw_args if isinstance(raw_args, dict) else {}
    compact = lambda val, lim=120: " ".join(str(val or "").split())[:lim]
    preview = ""
    for key in ("prompt", "query", "url", "output_dir", "path"):
        if inner.get(key):
            preview = compact(inner.get(key), 100)
            break
    base = f"mcp_hub_call · {server}:{tool}" if server else f"mcp_hub_call · {tool}"
    return f"{base} · {preview}"[:240] if preview else base[:240]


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


def _register_scope_resolvers(ctx, cp_store: CheckpointStore, me_mgr) -> None:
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
            _summarize_hub_call(server, tool, arguments.get("arguments")),
        )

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

    def resolve_power_pack(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(arguments.get("project"), None)
        if action == "project_inspect":
            return Scope(project_id, ("read",), [], _project_inspect_summary(arguments))
        if action == "parse_doc":
            raw_p = str(arguments.get("path") or "").strip()
            targets = [str(_resolve_project_target(resolver.projects, root, raw_p))] if raw_p else []
            return Scope(project_id, ("read",), targets, f"parse_doc · {raw_p}"[:240])

    def resolve_multi_engine(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(arguments.get("project"), None)
        eng = str(arguments.get("engine") or "auto").strip().lower()
        eff = str(arguments.get("effort") or "").strip().lower()
        mdl = str(arguments.get("model") or "").strip()
        labels = {"codex": "Codex", "agy": "AGY", "gemini_web": "Gemini Web"}
        if eng in labels:
            tag_eng = labels[eng]
        else:
            tag_eng = "Auto"
            if action in ("agent_consult", "agent_delegate"):
                try:
                    resolved, _, _ = me_mgr.resolve_engine_route(
                        engine=eng,
                        readonly=(action == "agent_consult"),
                        explicit_override=bool(arguments.get("explicit_override", False)),
                        conversation_id=str(arguments.get("conversation_id") or ""),
                    )
                    tag_eng = f"Auto→{labels.get(resolved, resolved)}"
                except Exception:
                    tag_eng = "Auto"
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

    ctx.register_tools(HUB_ACTIONS, resolve_hub)
    ctx.register_tools(CHECKPOINT_ACTIONS, resolve_checkpoints)
    ctx.register_tools(MEMORY_ACTIONS, resolve_memory)
    ctx.register_tools(TASK_ACTIONS, resolve_tasks)
    ctx.register_tools(POWER_PACK_ACTIONS, resolve_power_pack)
    ctx.register_tools(MULTI_ENGINE_ACTIONS, resolve_multi_engine)


def _register_core_tools(ctx, state: Path, hub, cp_store: CheckpointStore, mem_store: WorkspaceMemoryStore, task_store: TaskProgressStore) -> None:
    mcp = ctx.mcp

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def mcp_hub_search(query: str = "", server: str = "", include_schema: bool | None = None) -> dict[str, Any]:
        """Search tools exposed by enabled local stdio MCP servers aggregated in the MCP Hub."""
        hub._load_config()
        return hub.search_tools(query=query, server=server or None, include_schema=include_schema)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))
    async def mcp_hub_call(server: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Invoke a tool on an enabled local stdio MCP server managed by the MCP Hub."""
        hub._load_config()
        hub.sync_grace_sec = max(float(hub.call_timeout_sec), 600.0)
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
        grep_glob: str | None = None,
        grep_context: int = 0,
        grep_files_only: bool = False,
        outline_files: list[str] | None = None,
        read_items: list[Any] | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """1-step compound read-only project probe: list directories, search filenames (rg/fd accelerated), grep content concurrently (up to 6 queries, with optional glob/context/files_only), extract file symbol outlines with line ranges (outline_files), and read numbered file slices with sha256 in a single call. Each read_items entry accepts path, start_line, and max_lines."""
        _, _, root = ctx.projects.select(project, None)
        return project_inspect_impl(
            root,
            list_dirs=list_dirs,
            search_query=search_query,
            grep_queries=grep_queries,
            grep_regex=grep_regex,
            grep_glob=grep_glob,
            grep_context=grep_context,
            grep_files_only=grep_files_only,
            outline_files=outline_files,
            read_items=read_items,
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


def _register_multi_engine_tools(ctx, cp_store: CheckpointStore, me_mgr) -> None:
    mcp = ctx.mcp

    async def _start_agent_job(**params):
        res = await me_mgr.start_job(**params)
        if isinstance(res, dict) and "pilotGuard" not in res:
            res["pilotGuard"] = me_mgr.get_pilot_guard_watermark()
        return res

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def agent_consult(
        prompt: str,
        engine: str = "auto",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        relay_context: str = "",
        moderator_take: str = "",
        wait_sec: int | None = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Run a read-only consultation, codebase exploration, brainstorming, or independent code review via enabled local engines (Codex / AGY / Gemini Web, no workspace edits). Use engine="auto" (default) for single-call dynamic routing among enabled engines; for parallel multi-model roundtables or cross-reviews, ALWAYS specify explicit engine names ("codex", "agy", "gemini_web") and never pass "auto" twice in parallel. Prefer passing `anchors` for known locations (auto-inlined locally) and reusing `conversation_id` on follow-ups to preserve prompt cache. For 3-model roundtable discussions: pass `moderator_take` on Round 1 (recorded for group chat UI only, NOT leaked to peers so Round 1 stays blind) and pass packed peer replies via `relay_context` on Round 2+ (sent to peers, hidden from chat bubbles)."""
        project_id, _, root = ctx.projects.select(project, None)
        return await _start_agent_job(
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
            relay_context=relay_context,
            moderator_take=moderator_take,
            wait_sec=wait_sec,
            explicit_override=explicit_override,
            session_policy=session_policy,
            cp_store=None,
            connection_id=_current_connection_id(),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def agent_delegate(
        prompt: str,
        engine: str = "auto",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        verify_cmd: str = "",
        verify_cmds: list[str] | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Delegate one workspace edit to an enabled local CLI engine (Codex or AGY) with a write lock, Checkpoint, Git diff and L0 digest. Use engine="auto" (default) to pick dynamically among enabled write engines, or pass "codex"/"agy" explicitly.

        Scope reads with `target_files` and `anchors`. Reuse `conversation_id` for follow-ups.
        Optional `verify_cmds` run locally at zero token cost.
        """
        project_id, _, root = ctx.projects.select(project, None)
        return await _start_agent_job(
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
            wait_sec=wait_sec,
            explicit_override=explicit_override,
            session_policy=session_policy,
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
        preview_version: str | None = None,
    ) -> dict[str, Any]:
        """Check status and retrieve L0 digest of a Codex/AGY collaboration job (pass wait_sec up to 40s to wait server-side instead of polling; set include_log_tail=true to read full log tail), or list recent jobs if job_id is omitted."""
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
            from .multi_engine.manager import preview_delta
            projected = item if include_log_tail else preview_delta(item, preview_version)
            return {
                "ok": True,
                "job": _project_agent_job_for_model(projected),
                "pilotGuard": me_mgr.get_pilot_guard_watermark(),
            }
        project_id, _, _ = ctx.projects.select(project, None)
        raw_jobs = me_mgr.list_jobs(limit=limit, project_id=project_id)
        return {
            "ok": True,
            "jobs": [_project_agent_job_list_item_for_model(j) for j in raw_jobs],
            "pilotGuard": me_mgr.get_pilot_guard_watermark(),
        }

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def agent_job_cancel(job_id: str, project: str | None = None) -> dict[str, Any]:
        """Cancel/interrupt a running local Codex or AGY collaboration job."""
        scoped_pid = None
        if project is not None:
            scoped_pid, _, _ = ctx.projects.select(project, None)
        return me_mgr.cancel_job(job_id, project_id=scoped_pid)


def register_extensions(ctx, state: Path) -> None:
    """Register MCP Hub and Checkpoint tools on Gemini-Bridge's PluginContext."""
    bridge = _bridge()
    hub = bridge.get_hub(state)
    cp_store = CheckpointStore(state / "checkpoints")
    mem_store = WorkspaceMemoryStore(state / "workspace_memory")
    task_store = TaskProgressStore(state)
    me_mgr = bridge.get_multi_engine_manager(state)

    _register_core_tools(ctx, state, hub, cp_store, mem_store, task_store)
    _register_multi_engine_tools(ctx, cp_store, me_mgr)
    _register_scope_resolvers(ctx, cp_store, me_mgr)

    ctx.metadata.extend(list_builtin_plugins())
    ctx.capabilities["mcpHub"] = True
    ctx.capabilities["checkpoints"] = True

    async def _shutdown_hub():
        await hub.close_all()
        await me_mgr.close()

    ctx.shutdown.append(_shutdown_hub)
