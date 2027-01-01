"""MCP tool registrations and permission scope resolvers for GemBridge extensions."""
from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal
import asyncio
import json
import logging
import os
import shlex
import time
import uuid

from mcp.server.fastmcp import Image
from mcp.types import ToolAnnotations
from pydantic import Field

from ..git_tools import (
    MAX_GIT_OUTPUT_CHARS,
    _GIT_REMOTE_RE,
    _is_valid_branch_name,
    _normalize_ship_paths,
    git_ship_sync,
    require_git,
)
from ..permission_scope import Scope
from ..project_registry import git as _registry_git
from .browser_reader import list_browser_tabs_impl, read_browser_tab_impl
from .builtin_plugins import HUB_ACTIONS, HUB_PLUGIN_KEY, MULTI_ENGINE_ACTIONS, list_builtin_plugins
from .chat_transcripts import search_chat_log
from .checkpoints import CheckpointStore
from .hub_runtime import get_hub
from .multi_engine import get_multi_engine_manager
from .multi_engine.common import DEFAULT_SYNC_GRACE_SEC, ENGINE_LABELS
from . import plan_gate, plan_store
from .power_pack import parse_doc_impl, project_inspect_impl
from .task_progress import TaskProgressStore
from .visual_download import (
    DEFAULT_VISUAL_DOWNLOAD_TTL,
    DEFAULT_VISUAL_MAX_USES,
    persist_visual_download,
    prepare_visual_cache,
)
from .visual_inspector import inspect_visual_impl
from .workspace_memory import WorkspaceMemoryStore

CHECKPOINT_ACTIONS = {"checkpoints_list", "checkpoints_restore"}
MEMORY_ACTIONS = {"workspace_memory_read", "workspace_memory_update", "project_memory"}
TASK_ACTIONS = {"ctl_todo", "ctl_report"}
POWER_PACK_ACTIONS = {"project_inspect", "project_scout", "parse_doc", "inspect_visual", "browser_list_tabs", "browser_read_tab", "chat_log_search"}
GIT_SHIP_ACTIONS = {"git_ship"}

from .multi_engine.scene_prompts import (
    REVIEW_TERMINAL_FAIL_STATUSES as _REVIEW_TERMINAL_FAIL_STATUSES,
)

_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "interrupted"})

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
    "reviewPolicy",
    "progress",
    "lastEventAgeSec",
    "preview_version",
    "logTail",
    "logTruncated",
    "browserState",
    "stopRequired",
    "nextAction",
)
_MODEL_JOB_LIST_KEYS = (
    "reviewPolicy",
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
        preview("读", [clean(item.get("path")) for item in values("read_items") if isinstance(item, dict)], paths=True),
        preview("符", [
            f"{clean(item.get('path'))}:{clean(item.get('symbol'))}"
            for item in values("read_symbols")
            if isinstance(item, dict) and clean(item.get("path")) and clean(item.get("symbol"))
        ]),
        preview("纲", [clean(item) for item in values("outline_files")], paths=True),
        preview("列", [clean(item) for item in values("list_dirs")], paths=True),
        preview("搜", [clean(arguments.get("search_query")), *[clean(item) for item in values("grep_queries")]], quoted=True),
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


def _make_multi_engine_scope_resolver(me_mgr):
    def resolve_multi_engine(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(arguments.get("project"), None)
        eng = str(arguments.get("engine") or "auto").strip().lower()
        eff = str(arguments.get("effort") or "").strip().lower()
        mdl = str(arguments.get("model") or "").strip()
        labels = ENGINE_LABELS
        if action == "agent_consult":
            raw_engines = arguments.get("engines")
            if isinstance(raw_engines, (list, tuple)) and raw_engines:
                seen_engs: list[str] = []
                for raw_item in raw_engines:
                    if isinstance(raw_item, str):
                        ek = raw_item.strip().lower()
                        if ek and ek not in seen_engs:
                            seen_engs.append(ek)
                            if len(seen_engs) >= 6:
                                break
                if seen_engs:
                    joined = " + ".join(labels.get(k, k) for k in seen_engs)
                    return Scope(project_id, ("read",), [], f"[{joined}] 只读协同分析"[:240])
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
            return Scope(project_id, ("write", "command"), tfiles, f"{badge} 代码执行与验证"[:240])
        known_projects = resolver.projects.config.get("projects") or {}
        if action == "agent_job_status" and arguments.get("job_ids") is not None:
            raw_ids = arguments.get("job_ids")
            clean_ids: list[str] = []
            seen_ids: set[str] = set()
            if isinstance(raw_ids, (list, tuple)):
                for raw_id in raw_ids:
                    s = str(raw_id or "").strip()
                    if s and s not in seen_ids:
                        seen_ids.add(s)
                        clean_ids.append(s)
            explicit_proj = arguments.get("project") is not None and str(arguments.get("project") or "").strip() != ""
            owner_pids: set[str] = set()
            for item_id in clean_ids:
                owner_pid = me_mgr.get_job_project_id(item_id)
                if owner_pid:
                    if owner_pid not in known_projects:
                        raise PermissionError(f"任务 {item_id} 属于未登记项目或无权访问，拒绝批量查询。")
                    owner_pids.add(owner_pid)
            if len(owner_pids) > 1:
                raise PermissionError(
                    f"job_ids 跨越多个项目（{', '.join(sorted(owner_pids))}），拒绝批量查询。"
                )
            if len(owner_pids) == 1:
                real_pid = next(iter(owner_pids))
                if explicit_proj and real_pid != project_id:
                    raise PermissionError(
                        f"job_ids 属于项目 {real_pid}，与请求项目 {project_id} 不一致，拒绝批量查询。"
                    )
                project_id = real_pid
            shown = ", ".join(clean_ids[:3])
            extra = f" +{len(clean_ids) - 3}" if len(clean_ids) > 3 else ""
            summary = f"批量查询协同任务 ({len(clean_ids)}) {shown}{extra}".strip() if clean_ids else "批量查询协同任务 (0)"
            return Scope(project_id, ("read",), [], summary[:240])
        jid = str(arguments.get("job_id") or "").strip()
        if jid:
            owner_pid = me_mgr.get_job_project_id(jid)
            if owner_pid and owner_pid in known_projects:
                project_id = owner_pid
        if action == "agent_job_status":
            return Scope(project_id, ("read",), [], f"查询协同任务 {jid}".strip()[:240])
        return Scope(project_id, ("command",), [], f"中止协同任务 {jid}".strip()[:240])

    return resolve_multi_engine


def _resolve_git_ship_scope(resolver, cid, action, arguments):
    raw_repo = str(arguments.get("repo_path") or "").strip()
    if not raw_repo:
        raise ValueError("repo_path is required.")
    checkout = resolver.projects.file_path(raw_repo)
    checkouts = resolver.projects.checkouts
    project_roots = resolver.project_roots(checkouts)
    project_id = resolver.owner(checkout, project_roots)
    _, _, main_root = resolver.projects.select(project_id, None, checkouts=checkouts)
    checkout_root = main_root
    if not (checkout.is_relative_to(main_root) and checkout.is_dir()):
        _, _, checkout_root = resolver.projects.select(project_id, str(checkout), checkouts=checkouts)
    from .git_guard import validate_git_checkout

    validate_git_checkout(checkout, main_root, checkout_root=checkout_root)

    raw_paths = arguments.get("paths")
    protected = tuple(getattr(resolver.projects, "protected", ()) or ())
    clean_paths = _normalize_ship_paths(raw_paths, checkout, protected)
    resolved_targets = [str(checkout)]
    for rel in clean_paths:
        target_path = resolver.projects.path(checkout, rel)
        owner_pid = resolver.owner(target_path, project_roots)
        if owner_pid != project_id:
            raise PermissionError(
                f"Path {rel!r} belongs to project {owner_pid!r}, not {project_id!r}."
            )
        resolved_targets.append(str(target_path))

    clean_msg = str(arguments.get("message") or "").strip()
    if not clean_msg:
        raise ValueError("Commit message cannot be empty.")
    if "\x00" in clean_msg:
        raise ValueError("Commit message cannot contain NUL bytes.")

    do_push = bool(arguments.get("push", False))
    clean_remote = str(arguments.get("remote") or "origin").strip()
    clean_branch = str(arguments.get("branch") or "").strip() or None
    if clean_branch is not None and not _is_valid_branch_name(clean_branch):
        raise PermissionError(f"Invalid git branch name: {clean_branch!r}")
    if do_push:
        if clean_branch == "HEAD":
            raise PermissionError("Cannot push to literal branch name 'HEAD'.")
        if not _GIT_REMOTE_RE.fullmatch(clean_remote):
            raise PermissionError(f"Invalid git remote name: {clean_remote!r}")
        remotes = os.fsdecode(_registry_git(checkout, "remote")).splitlines()
        if clean_remote not in remotes:
            raise PermissionError(f"Remote {clean_remote!r} is not configured in this repository.")

    rights = ("write", "push") if do_push else ("write",)
    mode = "commit+push" if do_push else "commit"
    dest = ""
    if do_push:
        dest = f" → {clean_remote}/{clean_branch}" if clean_branch else f" → {clean_remote}"
    msg_preview = " ".join(clean_msg.splitlines()[0].split())[:80]
    summary = f"git_ship ({mode}) · {len(clean_paths)} 文件{dest} · {msg_preview}"
    return Scope(project_id, rights, resolved_targets, summary[:240])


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
        if action in ("workspace_memory_read", "project_memory"):
            return Scope(project_id, ("read",), [], action)
        sec = str(arguments.get("section") or "").strip()
        return Scope(project_id, ("write",), [sec], f"workspace_memory_update · {sec}")

    def resolve_tasks(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(arguments.get("project"), None)
        return Scope(project_id, (), [], action)

    def resolve_power_pack(resolver, cid, action, arguments):
        project_id, _, root = resolver.projects.select(
            arguments.get("project"), arguments.get("worktree") if action in ("project_inspect", "project_scout") else None
        )
        if action == "project_scout":
            if scout_id := arguments.get("scout_id"):
                return Scope(project_id, ("read",), [], f"project_scout · poll {scout_id}"[:160])
            question = arguments.get("question") or (arguments.get("questions") or [""])[0]
            return Scope(project_id, ("read",), [], f"project_scout · {question}"[:160])
        if action == "project_inspect":
            raw_targets: list[str] = []
            for key in ("read_items", "read_symbols"):
                for item in (arguments.get(key) or []):
                    if isinstance(item, dict) and isinstance(item.get("path"), str) and item["path"].strip():
                        raw_targets.append(item["path"].strip())
            for raw_p in (arguments.get("outline_files") or []):
                if isinstance(raw_p, str) and raw_p.strip():
                    raw_targets.append(raw_p.strip())
            resolved_targets: list[str] = []
            seen_targets: set[str] = set()
            for raw_p in raw_targets:
                try:
                    cand = _resolve_project_target(resolver.projects, root, raw_p)
                    if cand.is_dir():
                        continue
                    cand_str = str(cand)
                except Exception:
                    continue
                if cand_str not in seen_targets:
                    seen_targets.add(cand_str)
                    resolved_targets.append(cand_str)
                if len(resolved_targets) >= 24:
                    break
            return Scope(project_id, ("read",), resolved_targets, _project_inspect_summary(arguments))
        if action in ("parse_doc", "inspect_visual"):
            raw_p = str(arguments.get("path") or "").strip()
            targets = [str(_resolve_project_target(resolver.projects, root, raw_p))] if raw_p else []
            return Scope(project_id, ("read",), targets, f"{action} · {raw_p}"[:240])
        if action == "browser_list_tabs":
            return Scope(project_id, ("read",), [], "browser_list_tabs · 列出本地 Chrome 标签页")
        if action == "browser_read_tab":
            tid = str(arguments.get("tab_id") or "").strip()[:24]
            mode = str(arguments.get("mode") or "text").strip().lower()
            return Scope(project_id, ("read",), [], f"browser_read_tab ({mode}) · {tid}"[:240])
        if action == "chat_log_search":
            size = len(str(arguments.get("query") or ""))
            scope = "specified" if str(arguments.get("chat_id") or "").strip() else "active"
            return Scope(project_id, ("read",), [], f"chat_log_search · {scope} chat · {size} chars")

    ctx.register_tools(HUB_ACTIONS, resolve_hub)
    ctx.register_tools(CHECKPOINT_ACTIONS, resolve_checkpoints)
    ctx.register_tools(MEMORY_ACTIONS, resolve_memory)
    ctx.register_tools(TASK_ACTIONS, resolve_tasks)
    ctx.register_tools(POWER_PACK_ACTIONS, resolve_power_pack)
    ctx.register_tools(MULTI_ENGINE_ACTIONS, _make_multi_engine_scope_resolver(me_mgr))
    ctx.register_tools(GIT_SHIP_ACTIONS, _resolve_git_ship_scope)


_PDF_VISUAL_DOWNLOAD_TTL = DEFAULT_VISUAL_DOWNLOAD_TTL
_PDF_VISUAL_CACHE_MAX_FILES = 64


def _cleanup_pdf_visual_cache(cache_dir: Path, *, ttl_seconds: int = _PDF_VISUAL_DOWNLOAD_TTL) -> None:
    if not cache_dir.is_dir():
        return
    now = time.time()
    kept: list[tuple[float, Path]] = []
    try:
        for entry in cache_dir.iterdir():
            if not entry.is_file() or entry.suffix.lower() != ".jpg":
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if (now - mtime) > ttl_seconds:
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                kept.append((mtime, entry))
    except OSError:
        return
    if len(kept) > _PDF_VISUAL_CACHE_MAX_FILES:
        kept.sort(key=lambda item: item[0], reverse=True)
        for _, stale in kept[_PDF_VISUAL_CACHE_MAX_FILES:]:
            try:
                stale.unlink(missing_ok=True)
            except OSError:
                pass


def _register_core_tools(ctx, state: Path, hub, cp_store: CheckpointStore, mem_store: WorkspaceMemoryStore, task_store: TaskProgressStore) -> None:
    mcp = ctx.mcp
    pdf_visual_dir = (state / "pdf_visual_cache").resolve()
    if hasattr(ctx, "generated_downloads"):
        ctx.generated_downloads("parse_doc", pdf_visual_dir, core_permission="read")
    if isinstance(getattr(ctx, "cleanup", None), list):
        ctx.cleanup.append(lambda: _cleanup_pdf_visual_cache(pdf_visual_dir))
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))
    async def git_ship(
        repo_path: str,
        paths: list[str],
        message: str,
        remote: str = "origin",
        branch: str | None = None,
        expected_head: str | None = None,
        push: bool = False,
        allow_existing_staged: bool = False,
        timeout_seconds: Annotated[float, Field(ge=0.0)] = 0.0,
        max_output_chars: Annotated[int, Field(ge=500, le=MAX_GIT_OUTPUT_CHARS)] = 16000,
    ) -> dict[str, Any]:
        """Stage explicit paths, commit, and optionally push in one call. Non-atomic on push: local commit + push failure returns status='partial' with commitId and resumeFrom='push'."""
        repo_dir = ctx.projects.file_path(repo_path)
        if not repo_dir.is_dir():
            raise FileNotFoundError(f"Repository directory does not exist: {repo_dir}")
        protected = tuple(dict.fromkeys([*(getattr(ctx.projects, "protected", ()) or ()), state]))
        clean_paths = _normalize_ship_paths(paths, repo_dir, protected)
        total_bytes = 0
        for rel in clean_paths:
            p = ctx.projects.path(repo_dir, rel)
            try:
                if p.is_file():
                    total_bytes += p.stat().st_size
            except OSError:
                pass
        eff_timeout = float(timeout_seconds) if timeout_seconds > 0.0 else max(30.0, total_bytes / (100.0 * 1024.0))
        git_bin = require_git()
        return await asyncio.to_thread(
            git_ship_sync,
            git_bin,
            repo_dir,
            clean_paths,
            message,
            blocked=protected,
            remote=remote,
            branch=branch,
            expected_head=expected_head,
            push=push,
            allow_existing_staged=allow_existing_staged,
            timeout_seconds=eff_timeout,
            max_output_chars=max_output_chars,
        )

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
        """恢复检查点并创建恢复前快照。默认拒绝与后续修改冲突的恢复，失败时尝试回滚并报告残留。"""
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
        """读取工作区跨会话交接进度，存储在 Git 仓库外。"""
        _, _, root = ctx.projects.select(project, None)
        return mem_store.read(root)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def workspace_memory_update(
        section: str,
        content: str,
        mode: Literal["replace", "append"] = "replace",
        project: str | None = None,
    ) -> dict[str, Any]:
        """更新工作区交接进度章节（目标/已定决策/已改文件/下一步/未决问题，上限32KiB），禁写密钥。"""
        _, _, root = ctx.projects.select(project, None)
        return mem_store.update(root, section, content, mode=mode)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def ctl_todo(
        todos: Annotated[list[dict[str, Any]], Field(max_length=80)],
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
        progress: Annotated[int | None, Field(ge=0, le=100)] = None,
        title: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """Report current execution progress or milestone (with optional task title) to the Sidecar HUD and Overview. Batch with substantive tools instead of spending a solo turn."""
        return task_store.report_progress(message, phase=phase, progress=progress, title=title, project=project or "")

    _register_doc_tools(ctx, state, pdf_visual_dir)
    _register_visual_and_browser_tools(ctx, state, pdf_visual_dir)


def _register_doc_tools(ctx, state: Path, pdf_visual_dir: Path) -> None:
    mcp = ctx.mcp
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def project_inspect(
        list_dirs: list[str] | None = None,
        search_query: str | None = None,
        grep_queries: list[str] | None = None,
        grep_regex: bool = False,
        grep_case_sensitive: bool = False,
        grep_glob: str | None = None,
        grep_context: Annotated[int | None, Field(ge=0, le=5)] = None,
        grep_files_only: bool = False,
        grep_expand: str | None = None,
        outline_files: list[str] | None = None,
        read_items: list[Any] | None = None,
        read_symbols: list[Any] | None = None,
        expand_hits: dict[str, Any] | None = None,
        project: str | None = None,
        worktree: str | None = None,
    ) -> dict[str, Any]:
        """定点只读查证。已知多目标单次合并 read_items/read_symbols/grep_queries/outline_files 批量读全，忌分轮逐个查；未知范围、遗漏排查和根因调查按当前侦察策略处理。
        list_dirs, search_query (filenames), grep_queries (<=12 concurrent; sparse hits auto-expand context unless grep_context=0), outline_files (symbols+ranges), read_symbols ([{path,symbol}], +sha256), read_items ([{path,start_line,max_lines}], +sha256), expand_hits ({limit:1..12,outline,symbols,fallback_lines:0..200,max_total_chars:1000..32000} auto-expands top hits). Ex: read_symbols=[{"path":"a.py","symbol":"Foo.bar"}], read_items=[{"path":"a.py","start_line":1,"max_lines":60}]."""
        _, _, root = ctx.projects.select(project, worktree)
        return await asyncio.to_thread(
            project_inspect_impl,
            root,
            list_dirs=list_dirs,
            search_query=search_query,
            grep_queries=grep_queries,
            grep_regex=grep_regex,
            grep_case_sensitive=grep_case_sensitive,
            grep_glob=grep_glob,
            grep_context=grep_context,
            grep_files_only=grep_files_only,
            grep_expand=grep_expand,
            outline_files=outline_files,
            read_items=read_items,
            read_symbols=read_symbols,
            expand_hits=expand_hits,
            path_guard=getattr(ctx.projects, "path", None),
            blocked_roots=(state.resolve(),),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def parse_doc(
        path: str,
        start_char: int = 0,
        max_chars: Annotated[int, Field(ge=1000, le=60_000)] = 24_000,
        start_page: int = 1,
        end_page: int | None = None,
        max_pages: int = 40,
        ocr: bool = True,
        visual_pages: Annotated[list[int] | None, Field(max_length=6)] = None, question: str = "",
        project: str | None = None,
    ) -> list:
        """提取 PDF 和 Office 文档的文本、表格与 OCR 内容。扫描件截断后从 ocr_next_page 续读。question 可筛选内容，visual_pages 指定 PDF 图页，传空列表仅取文本。"""
        _, _, root = ctx.projects.select(project, None)
        collected_images: list[dict[str, Any]] = []
        result = await asyncio.to_thread(
            parse_doc_impl,
            path,
            project_root=root,
            blocked_roots=(state.resolve(),),
            path_guard=getattr(ctx.projects, "path", None),
            start_char=start_char,
            max_chars=max_chars,
            start_page=start_page,
            end_page=end_page,
            max_pages=max_pages,
            ocr=ocr,
            visual_pages=visual_pages,
            collect_images=collected_images, question=question, state_dir=state,
        )
        auth = getattr(ctx, "auth", None)
        issuer = getattr(auth, "issuer", None)
        create_ticket = getattr(auth, "create_download_ticket", None)
        if collected_images and issuer and callable(create_ticket):
            writer = getattr(ctx, "write_bytes", None)

            def _persist_visual_pages() -> list[dict[str, Any]]:
                prepare_visual_cache(pdf_visual_dir, cleanup_fn=_cleanup_pdf_visual_cache)
                items: list[dict[str, Any]] = []
                for img in collected_images:
                    _, ticket, actual_max_uses = persist_visual_download(
                        pdf_visual_dir,
                        f"pdf-p{img['page']}-{uuid.uuid4().hex[:12]}.jpg",
                        img["data"],
                        create_download_ticket=create_ticket,
                        ttl=_PDF_VISUAL_DOWNLOAD_TTL,
                        max_uses=DEFAULT_VISUAL_MAX_USES,
                        write_bytes_fn=writer,
                    )
                    url = f"{issuer}/download/{ticket}"
                    items.append({
                        "page": img["page"],
                        "reason": img["reason"],
                        "mime_type": img["mime_type"],
                        "width": img["width"],
                        "height": img["height"],
                        "bytes": img["bytes"],
                        "download_url": url,
                        "expires_in_seconds": _PDF_VISUAL_DOWNLOAD_TTL,
                        "max_uses": actual_max_uses,
                        "example_curl": f"curl -fsSL -o page_{img['page']}.jpg {shlex.quote(url)}",
                    })
                return items

            try:
                downloads = await asyncio.to_thread(_persist_visual_pages)
            except Exception:
                logging.getLogger(__name__).warning("Failed to persist PDF visual downloads", exc_info=True)
                downloads = []
            if downloads:
                result["visual_pages_downloads"] = downloads
                result["visual_delivery_note"] = (
                    "Inline JPEG ImageContent blocks are also attached; if your MCP client strips ImageContent, "
                    "download via visual_pages_downloads[].download_url and open with your image viewer."
                )
        out: list[Any] = [json.dumps(result, ensure_ascii=False)]
        for img in collected_images:
            out.append(Image(data=img["data"], format="jpeg"))
        return out

def _register_visual_and_browser_tools(ctx, state: Path, pdf_visual_dir: Path) -> None:
    mcp = ctx.mcp
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def inspect_visual(
        path: str,
        question: Annotated[str, Field(min_length=1)],
        page: int | None = None,
        crop_box: list[float] | None = None,
        dpi: int | None = None,
        grid_overlay: bool = False,
        project: str | None = None,
    ) -> dict[str, Any]:
        """用视觉模型解读本地图片或 PDF 页面并返回文字。crop_box 使用归一化坐标 [x0,y0,x1,y1]，grid_overlay=true 叠加网格。预览链接使用次数以返回的 max_uses 为准。"""
        _, _, root = ctx.projects.select(project, None)
        auth = getattr(ctx, "auth", None)
        return await asyncio.to_thread(
            inspect_visual_impl,
            path,
            question,
            project_root=root,
            state_dir=state,
            blocked_roots=(state.resolve(),),
            path_guard=getattr(ctx.projects, "path", None),
            page=page,
            crop_box=crop_box,
            dpi=dpi,
            grid_overlay=grid_overlay,
            cache_dir=pdf_visual_dir,
            cleanup_fn=_cleanup_pdf_visual_cache,
            write_bytes_fn=getattr(ctx, "write_bytes", None),
            issuer=getattr(auth, "issuer", None),
            create_download_ticket=getattr(auth, "create_download_ticket", None),
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def browser_list_tabs(
        port: int | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """通过 CDP 列出本机 Chrome 标签页的 tab_id、标题、网址和可读状态，不切换焦点。"""
        ctx.projects.select(project, None)
        return await list_browser_tabs_impl(port=port, state_dir=state)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def browser_read_tab(
        tab_id: Annotated[str, Field(min_length=1)],
        mode: str = "text",
        question: str = "",
        start_char: int = 0,
        max_chars: Annotated[int, Field(ge=500, le=100_000)] = 24_000,
        port: int | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """通过 CDP 后台读取已打开的 Chrome 标签页。text 提取可见文本，可用 question 筛选；visual 静默截图并由视觉模型回答 question。"""
        ctx.projects.select(project, None)
        auth = getattr(ctx, "auth", None)
        return await read_browser_tab_impl(
            tab_id,
            mode=mode,
            question=question,
            start_char=start_char,
            max_chars=max_chars,
            port=port,
            state_dir=state,
            cache_dir=pdf_visual_dir,
            cleanup_fn=_cleanup_pdf_visual_cache,
            write_bytes_fn=getattr(ctx, "write_bytes", None),
            issuer=getattr(auth, "issuer", None),
            create_download_ticket=getattr(auth, "create_download_ticket", None),
        )


def _register_scout_tools(ctx, state: Path) -> None:
    from .project_scout import (
        DEFAULT_MAX_CALLS, DEFAULT_MAX_ROUNDS, DEFAULT_TIMEOUT_SEC, DEFAULT_WAIT_SEC,
        MAX_SCOUT_CONCURRENCY, project_scout_impl,
    )

    @ctx.mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def project_scout(
        question: str = "", questions: list[str] | None = None,
        mode: str = "explore",
        project: str | None = None, worktree: str | None = None,
        max_rounds: int = DEFAULT_MAX_ROUNDS, max_calls: int = DEFAULT_MAX_CALLS,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC, max_concurrency: int = MAX_SCOUT_CONCURRENCY,
        include_evidence: bool = False,
        scout_id: str = "",
        wait_sec: Annotated[int, Field(ge=0, le=45)] = DEFAULT_WAIT_SEC,
    ) -> dict[str, Any]:
        """并发只读侦察。explore 定位代码、追溯讨论，verify 核查主张。按方向拆分 questions，向配置网关发送脱敏片段。超时将 scoutId 传入 scout_id 续等。"""
        pid, _, root = ctx.projects.select(project, worktree)
        return await asyncio.to_thread(
            project_scout_impl, root, state, pid, question=question, questions=questions,
            mode=mode,
            blocked_roots=(state.resolve(),),
            scout_id=scout_id, wait_sec=wait_sec,
            max_rounds=max_rounds, max_calls=max_calls, timeout_sec=timeout_sec,
            max_concurrency=max_concurrency, include_evidence=include_evidence,
        )


def _register_project_memory(ctx, state: Path) -> None:
    from .project_memory_ops import read_project_memory

    @ctx.mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def project_memory(
        action: str = "overview", project: str | None = None, module_id: str | None = None,
        query: str = "", path_prefix: str = "", exact_path: bool = False, day: str = "",
        cycle_id: str = "", starred_only: bool = False, include_removed: bool = False,
        sync: bool = False, limit: int = 30, offset: int = 0,
        summarized_only: bool = True, group_by_card: bool = True, view: str = "catalog",
        search_scope: str | None = None,
    ) -> dict[str, Any]:
        """查询项目历史工作与模块摘要。action 支持 overview、module、day、search 和 detail。用 view="timeline" 查看详细摘要，detail 将 digestCycleId 或 cycle_id 传给 cycle_id 追溯原文。search_scope="all" 包含摘录，sync 可先刷新。"""
        pid, _, _ = ctx.projects.select(project, None)
        request = dict(moduleId=module_id, query=query, pathPrefix=path_prefix, exactPath=exact_path,
                       day=day, cycleId=cycle_id, starredOnly=starred_only, includeRemoved=include_removed,
                       limit=limit, offset=offset, summarizedOnly=summarized_only, groupByCard=group_by_card,
                       view=view, searchScope=search_scope)
        return read_project_memory(state, pid, action, request, sync=sync)


def _register_chat_log_tools(ctx, state: Path) -> None:
    mcp = ctx.mcp

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def chat_log_search(
        query: str = "",
        chat_id: str = "",
        limit: int = 8,
    ) -> dict[str, Any]:
        """检索原始对话记录。默认查当前对话，可用 chat_id 指定其他对话。"""
        return search_chat_log(state, query, chat_id, limit)


def _append_note(target: dict[str, Any], text: str) -> None:
    if not text:
        return
    notes = list(target.get("notes") or [])
    if text not in notes:
        notes.append(text)
    target["notes"] = notes


def _mark_review_stop_gate(target: dict[str, Any]) -> None:
    from .multi_engine.scene_prompts import REVIEW_STOP_GATE_TEXT

    target["stopRequired"] = True
    target["nextAction"] = "ask_user"
    _append_note(target, REVIEW_STOP_GATE_TEXT)


def _apply_review_stop_gate(target: dict[str, Any], *, is_review: bool, status: str | None = None) -> bool:
    st = str(status if status is not None else target.get("status") or "").strip().lower()
    if is_review and st in _REVIEW_TERMINAL_FAIL_STATUSES:
        _mark_review_stop_gate(target)
        return True
    return False


def _apply_consult_semantics(
    resp: dict[str, Any], *, review: bool, engine_count: int = 1, jobs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from .multi_engine.scene_prompts import REVIEW_SOP_SCENE_PROMPT, ROUNDTABLE_SCENE_PROMPT

    if review:
        _append_note(resp, REVIEW_SOP_SCENE_PROMPT)
        if jobs is not None:
            if any(_apply_review_stop_gate(j, is_review=True) for j in jobs if isinstance(j, dict)):
                _mark_review_stop_gate(resp)
        else:
            _apply_review_stop_gate(resp, is_review=True)
    elif engine_count >= 2:
        _append_note(resp, ROUNDTABLE_SCENE_PROMPT)
    return resp


async def _fanout_agent_consult(
    ctx,
    me_mgr,
    *,
    engines: Any,
    prompt: str,
    effort: str,
    model: str,
    conversation_id: str,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    relay_context: str,
    moderator_take: str,
    wait_sec: int | None,
    explicit_override: bool,
    session_policy: str,
    review: bool,
    project: str | None,
    wait_mode: str,
) -> dict[str, Any]:
    if not isinstance(engines, (list, tuple)):
        return {"ok": False, "error": "engines 必须为字符串列表。"}
    clean_engines: list[str] = []
    seen_engines: set[str] = set()
    for raw_eng in engines:
        if not isinstance(raw_eng, str):
            return {"ok": False, "error": f"engines 仅支持字符串引擎名，收到非法项: {raw_eng!r}"}
        eng_key = raw_eng.strip().lower()
        if not eng_key:
            continue
        if eng_key == "auto":
            return {
                "ok": False,
                "error": 'engines 批量派发不允许包含 "auto"，请显式指定引擎名（如 "codex"、"agy"、"gemini_web"、"copilot_web"）。',
            }
        if eng_key not in seen_engines:
            seen_engines.add(eng_key)
            clean_engines.append(eng_key)
    clean_engines = clean_engines[:6]
    if not clean_engines:
        return {"ok": False, "error": "engines 清洗去重后无有效引擎名。"}
    if not str(prompt or "").strip():
        raise ValueError("prompt cannot be empty.")

    project_id, _, root = ctx.projects.select(project, None)
    conn_id = _current_connection_id()

    async def _launch_one(eng_name: str) -> tuple[str, dict[str, Any] | None, Exception | None]:
        try:
            res = await me_mgr.start_job(
                project_id=project_id,
                project_root=root,
                prompt=prompt,
                engine=eng_name,
                readonly=True,
                effort=effort,
                model=model,
                conversation_id=conversation_id,
                target_files=target_files,
                anchors=anchors,
                relay_context=relay_context,
                moderator_take=moderator_take,
                wait_sec=0,
                explicit_override=explicit_override,
                session_policy=session_policy,
                review=review,
                cp_store=None,
                connection_id=conn_id,
            )
            return eng_name, (res if isinstance(res, dict) else {"engine": eng_name, "status": "failed", "error": "invalid start_job response"}), None
        except Exception as exc:
            return eng_name, None, exc

    launched = await asyncio.gather(*(_launch_one(eng_name) for eng_name in clean_engines))
    started_job_ids = [
        str(res.get("jobId") or "").strip()
        for _, res, exc in launched
        if exc is None and isinstance(res, dict) and str(res.get("jobId") or "").strip()
    ]
    effective_wait = DEFAULT_SYNC_GRACE_SEC if wait_sec is None else max(0, min(DEFAULT_SYNC_GRACE_SEC, int(wait_sec)))

    waited_by_id: dict[str, dict[str, Any]] = {}
    wait_error: str | None = None
    if started_job_ids and effective_wait > 0:
        try:
            waited_items = await me_mgr.wait_for_jobs(
                started_job_ids, wait_sec=effective_wait, wait_mode=wait_mode, project_id=project_id,
            )
        except Exception as wait_exc:
            wait_error = str(wait_exc)
            waited_items = []
        for item in waited_items:
            if isinstance(item, dict) and str(item.get("jobId") or "").strip():
                waited_by_id[str(item.get("jobId") or "").strip()] = item

    projected_jobs: list[dict[str, Any]] = []
    for eng_name, res, exc in launched:
        if exc is not None:
            projected_jobs.append({"engine": eng_name, "status": "failed", "error": str(exc)})
            continue
        if not isinstance(res, dict):
            projected_jobs.append({"engine": eng_name, "status": "failed", "error": "invalid start_job response"})
            continue
        jid = str(res.get("jobId") or "").strip()
        if not jid:
            projected_jobs.append({
                "engine": eng_name,
                "status": str(res.get("status") or "failed"),
                "error": str(res.get("error") or "start_job did not return jobId"),
            })
            continue
        raw_item = waited_by_id.get(jid, res) if effective_wait > 0 else res
        if raw_item.get("ok") is False and "status" not in raw_item:
            projected_jobs.append(raw_item)
            continue
        proj = _project_agent_job_for_model(raw_item)
        proj.setdefault("engine", eng_name)
        projected_jobs.append(proj)

    all_done = all(
        (j.get("ok") is False and "status" not in j)
        or str(j.get("status") or "").lower() in _TERMINAL_JOB_STATUSES
        for j in projected_jobs
    )
    return _apply_consult_semantics(
        {
            "ok": True,
            "allDone": all_done,
            "jobs": projected_jobs,
            **({"waitError": wait_error} if wait_error is not None else {}),
            "pilotGuard": me_mgr.get_pilot_guard_watermark(),
        },
        review=review,
        engine_count=len(clean_engines),
        jobs=projected_jobs,
    )


def _register_multi_engine_tools(ctx, cp_store: CheckpointStore, me_mgr, *, state_dir: Path | None = None) -> None:
    mcp = ctx.mcp

    async def _start_agent_job(**params):
        if not str(params.get("prompt") or "").strip():
            raise ValueError("prompt cannot be empty.")
        res = await me_mgr.start_job(**params)
        if isinstance(res, dict) and "pilotGuard" not in res:
            res["pilotGuard"] = me_mgr.get_pilot_guard_watermark()
        return res

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def agent_consult(
        prompt: Annotated[str, Field(min_length=1)],
        engine: str = "auto",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        relay_context: str = "",
        moderator_take: str = "",
        wait_sec: Annotated[int | None, Field(ge=0, le=40)] = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        review: bool = False,
        project: str | None = None,
        engines: list[str] | None = None,
        wait_mode: str = "all",
    ) -> dict[str, Any]:
        """只读咨询或审查，不修改文件。涉及仓库文件时带 target_files/anchors 锚定范围；同任务同范围追问复用 conversation_id，跨任务或代码审查 R1 必须新开（R2+ 续接 R1 原会话）。代码审查传 review=true；并发咨询用 engines（不含 auto）；调 gemini_web 按难度显式传 model/effort，缺省兜底中档。"""
        if engines is None or (isinstance(engines, (list, tuple)) and len(engines) == 0):
            project_id, _, root = ctx.projects.select(project, None)
            res = await _start_agent_job(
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
                review=review,
                cp_store=None,
                connection_id=_current_connection_id(),
            )
            return _apply_consult_semantics(res, review=review, engine_count=1) if isinstance(res, dict) else res
        return await _fanout_agent_consult(
            ctx,
            me_mgr,
            engines=engines,
            prompt=prompt,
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
            review=review,
            project=project, wait_mode=wait_mode,
        )

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def agent_delegate(
        prompt: Annotated[str, Field(min_length=1)],
        engine: str = "auto",
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        verify_cmds: list[str] | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        session_policy: str = "auto",
        plan_step_id: str = "",
        project: str | None = None,
    ) -> dict[str, Any]:
        """委派工作区编辑。默认 engine="auto" 遵循当前动态策略；仅用户明确指定引擎时传 explicit_override=true。涉及仓库文件时带 target_files/anchors 锚定文件与行号；同范围续改复用 conversation_id，跨任务新开；优先传 verify_cmds 由宿主验证、禁外部自测；派 gemini_web 按难度显式传 model/effort，缺省兜底中档。"""
        project_id, _, root = ctx.projects.select(project, None)
        step_id = str(plan_step_id or "").strip()
        effective_engine = engine
        if state_dir is not None and not explicit_override and str(engine or "").strip().lower() in ("", "auto"):
            active_plan = plan_store.get_active_plan(state_dir, project_id)
            if active_plan is not None:
                from . import plan_policy as _plan_policy

                locked_author, _ = _plan_policy.resolve_locked_author_engine(active_plan)
                if locked_author and locked_author != "host":
                    effective_engine = locked_author
        try:
            res = await _start_agent_job(
                project_id=project_id,
                project_root=root,
                prompt=prompt,
                engine=effective_engine,
                readonly=False,
                effort=effort,
                model=model,
                conversation_id=conversation_id,
                target_files=target_files,
                anchors=anchors,
                verify_cmds=verify_cmds,
                wait_sec=wait_sec,
                explicit_override=explicit_override,
                session_policy=session_policy,
                cp_store=cp_store,
                connection_id=_current_connection_id(),
            )
        except Exception as exc:
            if step_id and state_dir is not None:
                plan_store.mark_delegate_step_failed(state_dir, project_id, step_id, str(exc))
            raise
        if step_id and state_dir is not None and isinstance(res, dict):
            jid = str(res.get("jobId") or "").strip()
            if jid:
                plan_store.bind_delegate_step(state_dir, project_id, step_id, jid)
            if str(res.get("status") or "").lower() in ("failed", "cancelled", "interrupted"):
                plan_store.mark_delegate_step_failed(
                    state_dir, project_id, step_id, str(res.get("error") or res.get("status") or "failed")
                )
        return res

    _register_agent_job_tools(ctx, me_mgr)


def _register_agent_job_tools(ctx, me_mgr) -> None:
    mcp = ctx.mcp

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def agent_job_status(
        job_id: str = "",
        job_ids: Annotated[list[str] | None, Field(max_length=8)] = None,
        limit: int = 10,
        wait_sec: Annotated[int, Field(ge=0, le=40)] = 0,
        wait_mode: str = "all",
        include_log_tail: bool = False,
        tail_chars: Annotated[int, Field(ge=200, le=16_000)] = 4000,
        project: str | None = None,
        preview_version: str | None = None,
        preview_versions: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """查询任务状态与摘要。单任务 job_id 用 preview_version，批量 job_ids 用 preview_versions（任务 ID 到版本的映射）。首次传空字符串请求预览，后续回传版本跳过未变化内容。可用 wait_sec 等待，省略任务 ID 列出近期任务。"""
        def _with_health_note(proj: dict[str, Any]) -> dict[str, Any]:
            if str(proj.get("status") or "").lower() == "running":
                age = proj.get("lastEventAgeSec")
                if isinstance(age, (int, float)) and age >= 120.0:
                    notes = list(proj.get("notes") or [])
                    notes.append(f"[健康度提醒] 该任务已连续 {int(age)}s 无新事件，请结合 progress/liveText 判断是否疑似卡滞；若怀疑异常请停止轮询并向用户汇报现场（切勿擅自 cancel 或补派重跑）。")
                    proj["notes"] = notes
            return proj
        if job_ids is not None:
            clean_ids: list[str] = []
            seen_ids: set[str] = set()
            for raw_id in job_ids:
                s = str(raw_id or "").strip()
                if s and s not in seen_ids:
                    seen_ids.add(s)
                    clean_ids.append(s)
                    if len(clean_ids) >= 8:
                        break
            known_projects = ctx.projects.config.get("projects") or {}
            if project is not None and str(project).strip():
                scoped_pid, _, _ = ctx.projects.select(project, None)
            else:
                owner_pids = {
                    pid for item_id in clean_ids
                    if (pid := me_mgr.get_job_project_id(item_id))
                }
                if len(owner_pids) == 1:
                    only_pid = next(iter(owner_pids))
                    scoped_pid = only_pid if only_pid in known_projects else ctx.projects.select(None, None)[0]
                else:
                    scoped_pid, _, _ = ctx.projects.select(None, None)
            raw_items = await me_mgr.wait_for_jobs(
                clean_ids,
                wait_sec=wait_sec,
                wait_mode=wait_mode,
                include_log_tail=include_log_tail,
                tail_chars=tail_chars,
                project_id=scoped_pid,
            )
            from .multi_engine.manager import preview_delta
            pv_map = preview_versions if isinstance(preview_versions, dict) else {}
            projected_jobs: list[dict[str, Any]] = []
            for item in raw_items:
                if item.get("ok") is False and "status" not in item:
                    projected_jobs.append(item)
                    continue
                item_pv = pv_map.get(str(item.get("jobId") or ""))
                delta_item = item if (include_log_tail or item.get("status") != "running") else preview_delta(item, item_pv)
                proj = _with_health_note(_project_agent_job_for_model(delta_item))
                _apply_review_stop_gate(proj, is_review=bool(item.get("review") or item.get("isReview")))
                projected_jobs.append(proj)
            all_done = all(
                (j.get("ok") is False and "status" not in j)
                or str(j.get("status") or "").lower() in _TERMINAL_JOB_STATUSES
                for j in projected_jobs
            )
            resp = {
                "ok": True,
                "allDone": all_done,
                "jobs": projected_jobs,
                "pilotGuard": me_mgr.get_pilot_guard_watermark(),
            }
            if any(j.get("stopRequired") is True for j in projected_jobs if isinstance(j, dict)):
                _mark_review_stop_gate(resp)
            return resp
        if job_id.strip():
            owner_pid = me_mgr.get_job_project_id(job_id)
            scoped_pid = None
            if project is not None and str(project).strip():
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
            proj = _with_health_note(_project_agent_job_for_model(projected))
            stopped = _apply_review_stop_gate(proj, is_review=bool(item.get("review") or item.get("isReview")))
            resp = {
                "ok": True,
                "job": proj,
                "pilotGuard": me_mgr.get_pilot_guard_watermark(),
            }
            if stopped:
                _mark_review_stop_gate(resp)
            return resp
        project_id, _, _ = ctx.projects.select(project, None)
        raw_jobs = me_mgr.list_jobs(limit=limit, project_id=project_id)
        return {
            "ok": True,
            "jobs": [_project_agent_job_list_item_for_model(j) for j in raw_jobs],
            "pilotGuard": me_mgr.get_pilot_guard_watermark(),
        }

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def agent_job_cancel(job_id: str, project: str | None = None) -> dict[str, Any]:
        """Cancel/interrupt a running collaboration job (Codex/AGY/Gemini Web/Copilot Web) ONLY when the user explicitly requests cancellation or a tool confirms an unrecoverable dead state; never preemptively cancel a running job on suspected stall—pause waiting and ask the user to inspect first."""
        scoped_pid = None
        if project is not None:
            scoped_pid, _, _ = ctx.projects.select(project, None)
        return me_mgr.cancel_job(job_id, project_id=scoped_pid)


def register_extensions(
    ctx,
    state: Path,
    *,
    get_hub_fn=None,
    get_multi_engine_manager_fn=None,
) -> None:
    """Register MCP Hub and Checkpoint tools on Gemini-Bridge's PluginContext."""
    hub = (get_hub_fn or get_hub)(state)
    cp_store = CheckpointStore(state / "checkpoints")
    mem_store = WorkspaceMemoryStore(state / "workspace_memory")
    task_store = TaskProgressStore(state)
    me_mgr = (get_multi_engine_manager_fn or get_multi_engine_manager)(state)

    _register_core_tools(ctx, state, hub, cp_store, mem_store, task_store)
    _register_project_memory(ctx, state)
    _register_scout_tools(ctx, state)
    _register_chat_log_tools(ctx, state)
    _register_multi_engine_tools(ctx, cp_store, me_mgr, state_dir=state)
    plan_gate.register_plan_tools(ctx, state)
    _register_scope_resolvers(ctx, cp_store, me_mgr)

    ctx.metadata.extend(list_builtin_plugins())
    ctx.capabilities["mcpHub"] = True
    ctx.capabilities["checkpoints"] = True

    async def _shutdown_hub():
        await hub.close_all()
        await me_mgr.close()

    ctx.shutdown.append(_shutdown_hub)
