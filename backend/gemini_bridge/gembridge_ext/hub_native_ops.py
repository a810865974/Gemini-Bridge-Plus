"""Table-driven native control-plane operation handlers for GemBridge extensions."""
from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Any, Callable

from ..settings import read_json
from . import hub_diagnostics, hub_hud_ops
from .ai_reviewer import get_public_review_config, save_review_config, test_review_connection
from .builtin_plugins import (
    get_builtin_plugin_settings,
    get_disabled_builtin_plugins,
    set_builtin_plugin_enabled,
)
from .checkpoints import CheckpointStore
from .config import get_token_policy, save_token_policy
from .hud_org import mark_hud_deleted, rename_hud_item, set_hud_archived
from .hud_support import assemble_context_markdown, estimate_tokens, list_project_tree
from .multi_engine import get_multi_engine_config, save_multi_engine_config
from .task_progress import TaskProgressStore
from .workspace_memory import WorkspaceMemoryStore

NativeOpHandler = Callable[[dict[str, Any], Path], dict[str, Any]]


def _bridge():
    from . import hub_bridge
    return hub_bridge


def _trusted_project_roots(directory: Path, request: dict[str, Any]) -> list[Path] | None:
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
    return trusted_roots or None


def _resolve_hud_project(directory: Path, request: dict[str, Any]) -> tuple[str, str]:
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
    return resolved_proj_id, proj_path


def _prepare_hub(directory: Path, request: dict[str, Any]):
    hub = _bridge().get_hub(directory)
    hub._load_config()
    return hub, request.get("summaryOnly") is True


# ---------------------------------------------------------------------------
# HUD & Ops handlers
# ---------------------------------------------------------------------------


def _op_ops_live(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return hub_hud_ops.read_ops_live(
        directory,
        request,
        get_multi_engine_manager=_bridge().get_multi_engine_manager,
    )


def _make_read_ops_handler(op: str) -> NativeOpHandler:
    def _handler(request: dict[str, Any], directory: Path) -> dict[str, Any]:
        bridge = _bridge()
        return hub_hud_ops.read_ops(
            op,
            request,
            directory,
            _ops_activity=bridge._ops_activity,
            _hud_cards=bridge._hud_cards,
            load_hud_org=bridge.load_hud_org,
            build_ops_groups=bridge.build_ops_groups,
            build_unified_timeline=bridge.build_unified_timeline,
            apply_hud_org=bridge.apply_hud_org,
        )

    return _handler


def _op_hud_batch(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge()._hud_batch(directory, request)


def _op_hud_ai_summary(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge()._hud_ai_summary(directory, request)


def _op_hud_ai_summary_append_memory(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge()._append_hud_ai_summary(directory, request)


def _op_hud_org_rename(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return rename_hud_item(
        directory,
        scope=str(request.get("scope") or ""),
        key=str(request.get("key") or ""),
        title=str(request.get("title") or ""),
    )


def _op_hud_org_archive(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return set_hud_archived(
        directory,
        scope=str(request.get("scope") or ""),
        key=str(request.get("key") or ""),
        archived=bool(request.get("archived", True)),
    )


def _op_hud_org_delete(request: dict[str, Any], directory: Path) -> dict[str, Any]:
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
            from ..control_store import get_store

            store = get_store(ctrl_path, note_instance="")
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


def _op_hud_open_project_folder(request: dict[str, Any], directory: Path) -> dict[str, Any]:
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


def _op_hud_context_stats(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    resolved_proj_id, proj_path = _resolve_hud_project(directory, request)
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


def _op_hud_handoff(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    resolved_proj_id, proj_path = _resolve_hud_project(directory, request)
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


def _op_hud_tree(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    _, proj_path = _resolve_hud_project(directory, request)
    if not proj_path:
        raise ValueError("未找到已登记的项目目录，请先在「项目与权限」中添加工作区。")
    return list_project_tree(
        Path(proj_path),
        max_files=int(request.get("maxFiles") or 800),
        max_depth=int(request.get("maxDepth") or 6),
    )


def _op_hud_assemble(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    _, proj_path = _resolve_hud_project(directory, request)
    if not proj_path:
        raise ValueError("未找到已登记的项目目录，请先在「项目与权限」中添加工作区。")
    return assemble_context_markdown(
        Path(proj_path),
        list(request.get("paths") or []),
        include_line_numbers=bool(request.get("includeLineNumbers", True)),
    )


# ---------------------------------------------------------------------------
# Plugins, Token Policy & Review Config handlers
# ---------------------------------------------------------------------------


def _op_plugins_toggles_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return get_builtin_plugin_settings(directory, include_catalog=request.get("includeCatalog") is True)


def _op_plugins_toggle(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    pid = str(request.get("pluginId") or "").strip()
    enabled = bool(request.get("enabled", True))
    disabled = set_builtin_plugin_enabled(directory, pid, enabled)
    return {
        "disabled": disabled,
        "disabled_builtin_plugins": disabled,
        "pluginId": pid,
        "enabled": enabled,
    }


def _op_token_policy_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return get_token_policy(directory)


def _op_token_policy_save(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cfg = request.get("config") if isinstance(request.get("config"), dict) else request
    return save_token_policy(directory, cfg)


def _op_review_config_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return get_public_review_config(directory)


def _op_review_config_save(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cfg = request.get("config") if isinstance(request.get("config"), dict) else request
    return save_review_config(directory, cfg)


def _op_review_config_test(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cfg = request.get("config") if isinstance(request.get("config"), dict) else None
    return test_review_connection(directory, override=cfg)


# ---------------------------------------------------------------------------
# Multi-Engine handlers
# ---------------------------------------------------------------------------


def _op_multi_engine_config_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return get_multi_engine_config(directory)


def _op_multi_engine_config_save(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cfg = request.get("config") if isinstance(request.get("config"), dict) else request
    saved = save_multi_engine_config(directory, cfg)
    try:
        from .multi_engine.gemini_web_runner import sync_gemini_web_config

        sync_gemini_web_config(saved)
    except Exception:
        pass  # The settings were persisted even if live refresh failed.
    try:
        _bridge().get_multi_engine_manager(directory).sync_quota_cache_config(saved)
    except Exception:
        pass  # Best-effort: bump existing quota cache so HUD immediately reflects engine toggle changes.
    return saved


def _op_gemini_web_probe_modes(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from .multi_engine.gemini_web_runner import probe_gemini_web_modes

    eng = str(request.get("engine") or "gemini_web").strip().lower() or "gemini_web"
    return _bridge()._run_coro_sync(probe_gemini_web_modes(
        get_multi_engine_config(directory), launch_if_needed=request.get("launch") is True, engine=eng,
    ))


def _op_gemini_web_show_window(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from .multi_engine.gemini_web_runner import show_gemini_web_window

    eng = str(request.get("engine") or "gemini_web").strip().lower() or "gemini_web"
    return _bridge()._run_coro_sync(show_gemini_web_window(get_multi_engine_config(directory), engine=eng))


def _op_gemini_web_move_secondary_desktop(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from .multi_engine.gemini_web_runner import move_gemini_web_to_secondary_desktop

    eng = str(request.get("engine") or "gemini_web").strip().lower() or "gemini_web"
    res = _bridge()._run_coro_sync(move_gemini_web_to_secondary_desktop(get_multi_engine_config(directory), engine=eng))
    if isinstance(res, dict) and res.get("ok") and (res.get("moved") or res.get("windowState") == "other_desktop"):
        save_multi_engine_config(directory, {"geminiWebWindowMode": "secondary_desktop"})
        res["windowMode"] = "secondary_desktop"
    return res


def _op_gemini_web_window_states(_request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from .multi_engine.gemini_web_runner import get_gemini_web_window_states

    return _bridge()._run_coro_sync(get_gemini_web_window_states(get_multi_engine_config(directory)))


def _op_gemini_web_restart_chrome(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from .multi_engine.gemini_web_runner import restart_gemini_web_chrome

    eng = str(request.get("engine") or "gemini_web").strip().lower() or "gemini_web"
    return _bridge()._run_coro_sync(restart_gemini_web_chrome(get_multi_engine_config(directory), engine=eng))


def _op_multi_engine_quota_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    disabled = get_disabled_builtin_plugins(directory)
    if "builtin_multi_engine" in disabled:
        return {"pluginEnabled": False, "newModels": []}
    force = bool(request.get("force", False))
    engine = str(request.get("engine") or "").strip().lower() or None
    bridge = _bridge()
    mgr = bridge.get_multi_engine_manager(directory)
    snap = bridge._run_coro_sync(mgr.get_dual_quota(force=force, engine=engine))
    nm_status = mgr.get_new_models_status()
    if nm_status.get("stale"):
        mgr.start_models_refresh()
    snap["pluginEnabled"] = True
    snap["newModels"] = nm_status.get("newModels") or []
    snap["newModelsSeenAt"] = nm_status.get("newModelsSeenAt")
    return snap


def _op_multi_engine_models_list(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    bridge = _bridge()
    force = bool(request.get("force", False))
    return bridge._run_coro_sync(bridge.get_multi_engine_manager(directory).list_available_models(force=force))


def _op_multi_engine_models_seen(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge().get_multi_engine_manager(directory).mark_new_models_seen()


def _op_multi_engine_engine_test(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    bridge = _bridge()
    eng = str(request.get("engine") or "").strip().lower()
    return bridge._run_coro_sync(bridge.get_multi_engine_manager(directory).test_engine(eng))


def _op_multi_engine_jobs_list(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    limit = int(request.get("limit") or 20)
    return {"items": _bridge().get_multi_engine_manager(directory).list_jobs(limit=limit)}


def _op_multi_engine_jobs_cancel(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    jid = str(request.get("jobId") or request.get("job_id") or "").strip()
    return _bridge().get_multi_engine_manager(directory).cancel_job(jid)


def _op_multi_engine_usage_list(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    from ..control_store import get_store

    limit = int(request.get("limit") or 200)
    proj = str(request.get("projectId") or "").strip() or None
    ctrl_path = directory / "control.sqlite3"
    items = get_store(ctrl_path).list_engine_usage(limit=limit, project_id=proj) if ctrl_path.is_file() else []
    return {"items": items, "count": len(items)}


# ---------------------------------------------------------------------------
# Tasks, Timeline & Checkpoints handlers
# ---------------------------------------------------------------------------


def _op_tasks_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return TaskProgressStore(directory).get_state()


def _op_tasks_clear(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    completed_only = bool(request.get("completedOnly", True))
    return TaskProgressStore(directory).clear(completed_only=completed_only)


def _op_timeline_get(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    bridge = _bridge()
    limit, fetch_limit = bridge._resolve_hud_limit(directory, request)
    cp_store = bridge._hud_checkpoint_store((directory / "checkpoints").resolve())
    if request.get("taskId"):
        task_id = str(request["taskId"])
        page = bridge.build_unified_timeline(directory, cp_store, limit=None)
        selected = [c for c in page["items"] if c["id"] == task_id]
        org = bridge.load_hud_org(directory)
        visible, _ = bridge.apply_hud_org(selected, org, archived_only=False)
        archived, _ = bridge.apply_hud_org(selected, org, archived_only=True)
        return {"items": visible + archived, "count": len(visible) + len(archived)}
    tl_limit = 10000 if fetch_limit <= 0 else fetch_limit
    raw_tl = bridge.build_unified_timeline(directory, cp_store, limit=tl_limit)
    return bridge._hud_cards(raw_tl, bridge.load_hud_org(directory), limit)


def _op_timeline_diff(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cp_ids = [str(x).strip() for x in (request.get("checkpointIds") or []) if str(x).strip()]
    return CheckpointStore(directory / "checkpoints").diff_checkpoints_batch(cp_ids)


def _op_timeline_restore(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cp_ids = [str(x).strip() for x in (request.get("checkpointIds") or []) if str(x).strip()]
    force = bool(request.get("force", False))
    return CheckpointStore(directory / "checkpoints").restore_checkpoints_batch(
        cp_ids,
        force=force,
        allowed_roots=_trusted_project_roots(directory, request),
    )


def _op_checkpoints_list(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    limit = int(request.get("limit") or 30)
    return {"items": CheckpointStore(directory / "checkpoints").list_checkpoints(limit=limit)}


def _op_checkpoints_diff(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cp_id = str(request.get("id") or "").strip()
    return CheckpointStore(directory / "checkpoints").diff_checkpoint(cp_id)


def _op_checkpoints_restore(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    cp_id = str(request.get("id") or "").strip()
    force = bool(request.get("force", False))
    return CheckpointStore(directory / "checkpoints").restore_checkpoint(
        cp_id,
        force=force,
        allowed_roots=_trusted_project_roots(directory, request),
    )


# ---------------------------------------------------------------------------
# Network & Diagnostics handlers
# ---------------------------------------------------------------------------


def _op_net_probe(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge().probe_endpoint(
        str(request.get("endpoint") or ""),
        auth_mode=str(request.get("authMode") or "secret-url"),
        local_port=request.get("port"),
    )


def _op_net_doctor(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return _bridge().run_doctor(
        directory,
        endpoint=str(request.get("endpoint") or ""),
        auth_mode=str(request.get("authMode") or "secret-url"),
        local_port=request.get("port"),
    )


def _op_env_cli_check(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    return hub_diagnostics.probe_common_clis()


# ---------------------------------------------------------------------------
# MCP Hub handlers
# ---------------------------------------------------------------------------


def _op_hub_status(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, summary_only = _prepare_hub(directory, request)
    return _bridge()._ui_status(hub, directory, summary_only=summary_only)


def _op_hub_server_tools(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, _ = _prepare_hub(directory, request)
    return hub.get_server_tools(
        str(request.get("name") or ""),
        offset=int(request.get("offset", 0)),
        limit=int(request.get("limit", 25)),
    )


def _op_hub_presets(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, _ = _prepare_hub(directory, request)
    return {"presets": hub.list_presets(probe_cdp=False)}


def _op_hub_discover(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, _ = _prepare_hub(directory, request)
    found = hub.discover_local_configs()
    return {"discovered": found, "presets": hub.list_presets()}


def _op_hub_import(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, summary_only = _prepare_hub(directory, request)
    source_path = str(request.get("sourcePath") or "").strip()
    server_names = request.get("serverNames")
    mode = str(request.get("mode") or "catalog")
    if not source_path:
        raise ValueError("sourcePath is required.")
    res = hub.import_from_source(source_path, names=server_names, default_mode=mode)
    return _bridge()._ui_mutation(res, hub, directory, summary_only=summary_only)


def _op_hub_upsert(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, summary_only = _prepare_hub(directory, request)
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
    return _bridge()._ui_mutation(res, hub, directory, summary_only=summary_only)


def _op_hub_toggle(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    hub, summary_only = _prepare_hub(directory, request)
    name = str(request.get("name") or "").strip()
    if not name:
        raise ValueError("Server name is required.")
    res = hub.toggle_server(
        name,
        enabled=request.get("enabled"),
        mode=request.get("mode"),
        read_only=request.get("read_only"),
    )
    return _bridge()._ui_mutation(res, hub, directory, summary_only=summary_only)


def _op_hub_remove(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    bridge = _bridge()
    hub, summary_only = _prepare_hub(directory, request)
    name = str(request.get("name") or "").strip()
    if not name:
        raise ValueError("Server name is required.")
    res = bridge._run_coro_sync(hub.delete_server(name))
    return bridge._ui_mutation(res, hub, directory, summary_only=summary_only)


def _op_hub_probe(request: dict[str, Any], directory: Path) -> dict[str, Any]:
    bridge = _bridge()
    hub, summary_only = _prepare_hub(directory, request)
    name = str(request.get("name") or "").strip()
    if not name:
        raise ValueError("Server name is required.")
    res = bridge._run_coro_sync(hub.probe_server(name))
    return bridge._ui_mutation(res, hub, directory, summary_only=summary_only, key="probe")


# ---------------------------------------------------------------------------
# Table-driven dispatch registry (NATIVE_OPS derived automatically)
# ---------------------------------------------------------------------------


NATIVE_OP_HANDLERS: dict[str, NativeOpHandler] = {
    # MCP Hub
    "hub.status": _op_hub_status,
    "hub.server_tools": _op_hub_server_tools,
    "hub.presets": _op_hub_presets,
    "hub.discover": _op_hub_discover,
    "hub.import": _op_hub_import,
    "hub.upsert": _op_hub_upsert,
    "hub.toggle": _op_hub_toggle,
    "hub.remove": _op_hub_remove,
    "hub.probe": _op_hub_probe,
    # Checkpoints
    "checkpoints.list": _op_checkpoints_list,
    "checkpoints.diff": _op_checkpoints_diff,
    "checkpoints.restore": _op_checkpoints_restore,
    # Network & Diagnostics
    "net.probe": _op_net_probe,
    "net.doctor": _op_net_doctor,
    "env.cli_check": _op_env_cli_check,
    # HUD Context & AI Summary
    "hud.tree": _op_hud_tree,
    "hud.assemble": _op_hud_assemble,
    "hud.context_stats": _op_hud_context_stats,
    "hud.handoff": _op_hud_handoff,
    "hud.ai_summary": _op_hud_ai_summary,
    "hud.ai_summary.append_memory": _op_hud_ai_summary_append_memory,
    # Review Config
    "review.config.get": _op_review_config_get,
    "review.config.save": _op_review_config_save,
    "review.config.test": _op_review_config_test,
    # Tasks & Timeline
    "tasks.get": _op_tasks_get,
    "tasks.clear": _op_tasks_clear,
    "timeline.get": _op_timeline_get,
    "timeline.diff": _op_timeline_diff,
    "timeline.restore": _op_timeline_restore,
    # Ops & HUD Org
    "ops.groups": _make_read_ops_handler("ops.groups"),
    "ops.detail": _make_read_ops_handler("ops.detail"),
    "ops.live": _op_ops_live,
    "hud.batch": _op_hud_batch,
    "hud.org.rename": _op_hud_org_rename,
    "hud.org.archive": _op_hud_org_archive,
    "hud.org.delete": _op_hud_org_delete,
    "hud.archive.list": _make_read_ops_handler("hud.archive.list"),
    "hud.open_project_folder": _op_hud_open_project_folder,
    # Built-in Plugins & Token Policy
    "plugins.toggles.get": _op_plugins_toggles_get,
    "plugins.toggle": _op_plugins_toggle,
    "token_policy.get": _op_token_policy_get,
    "token_policy.save": _op_token_policy_save,
    # Multi-Engine
    "multi_engine.config.get": _op_multi_engine_config_get,
    "multi_engine.config.save": _op_multi_engine_config_save,
    "multi_engine.gemini_web.show_window": _op_gemini_web_show_window,
    "multi_engine.gemini_web.move_secondary_desktop": _op_gemini_web_move_secondary_desktop,
    "multi_engine.gemini_web.window_states": _op_gemini_web_window_states,
    "multi_engine.gemini_web.probe_modes": _op_gemini_web_probe_modes,
    "multi_engine.gemini_web.restart_chrome": _op_gemini_web_restart_chrome,
    "multi_engine.quota.get": _op_multi_engine_quota_get,
    "multi_engine.models.list": _op_multi_engine_models_list,
    "multi_engine.models.seen": _op_multi_engine_models_seen,
    "multi_engine.engine.test": _op_multi_engine_engine_test,
    "multi_engine.jobs.list": _op_multi_engine_jobs_list,
    "multi_engine.jobs.cancel": _op_multi_engine_jobs_cancel,
    "multi_engine.usage.list": _op_multi_engine_usage_list,
}

NATIVE_OPS: frozenset[str] = frozenset(NATIVE_OP_HANDLERS)


def handle_native_op(op: str, request: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Handle local control-plane operations for MCP Hub and Checkpoints."""
    handler = NATIVE_OP_HANDLERS.get(op)
    if handler is None:
        raise ValueError(f"Unsupported extension op: {op}")
    return handler(request, directory)
