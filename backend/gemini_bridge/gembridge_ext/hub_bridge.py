"""Thin facade connecting GemBridge's McpHub, Checkpoints, HUD, and Native Ops to Gemini-Bridge."""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from pathlib import Path
from typing import Any

from ..settings import state_dir
from . import hub_diagnostics, hub_hud_ops
from .ai_reviewer import get_public_review_config
from .builtin_plugins import (
    BUILTIN_PLUGIN_META,  # noqa: F401
    BUILTIN_PLUGIN_TOOL_MAP,
    HUB_ACTIONS,  # noqa: F401
    HUB_PLUGIN_ID,  # noqa: F401
    HUB_PLUGIN_KEY,  # noqa: F401
    MULTI_ENGINE_ACTIONS,  # noqa: F401
    get_builtin_plugin_settings,  # noqa: F401
    get_disabled_builtin_plugins,
    get_hidden_legacy_tools,  # noqa: F401
    list_builtin_plugins,  # noqa: F401
    set_builtin_plugin_enabled,  # noqa: F401
)
from .config import get_token_policy
from .hub_diagnostics import _SECRET_PATH_RE, _redact_endpoint, probe_endpoint  # noqa: F401
from .hub_hud_ops import _hud_checkpoint_store, _hud_read, _load_hud_max_items, _resolve_hud_limit  # noqa: F401
from .hub_mcp_tools import (
    CHECKPOINT_ACTIONS,  # noqa: F401
    MEMORY_ACTIONS,  # noqa: F401
    POWER_PACK_ACTIONS,  # noqa: F401
    TASK_ACTIONS,  # noqa: F401
    _MODEL_JOB_CORE_KEYS,  # noqa: F401
    _MODEL_JOB_LIST_KEYS,  # noqa: F401
    _MODEL_JOB_OPTIONAL_KEYS,  # noqa: F401
    _project_agent_job_for_model,  # noqa: F401
    _project_agent_job_list_item_for_model,  # noqa: F401
    _project_inspect_summary,  # noqa: F401
    register_extensions,  # noqa: F401
)
from .hub_native_ops import NATIVE_OP_HANDLERS, NATIVE_OPS, handle_native_op  # noqa: F401
from .hud_ai_summary import (
    _append_hud_ai_summary,  # noqa: F401
    _hud_ai_cards,  # noqa: F401
    _hud_ai_summary,  # noqa: F401
    _hud_ai_turns,  # noqa: F401
)
from .hud_org import apply_hud_org, load_hud_org, mark_hud_deleted, rename_hud_item, set_hud_archived  # noqa: F401
from .mcp_discovery import resolve_launch_argv
from .mcp_hub import McpHub
from .multi_engine import (
    get_multi_engine_config,  # noqa: F401
    get_multi_engine_manager,
    save_multi_engine_config,  # noqa: F401
)
from .ops_groups import build_ops_groups
from .task_progress import build_unified_timeline

_HUB_CACHE: dict[str, McpHub] = {}
_HUB_CACHE_LOCK = threading.RLock()
_SHUTDOWN_TASKS: set[asyncio.Task[Any]] = set()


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


def get_hub(directory: Path | None = None) -> McpHub:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    with _HUB_CACHE_LOCK:
        hub = _HUB_CACHE.get(key)
        if hub is None:
            hub = McpHub(home_dir=base)
            hub.sync_grace_sec = max(float(hub.call_timeout_sec), 600.0)
            _HUB_CACHE[key] = hub
        return hub


def _running_loop():
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _run_coro_sync(coro, *, target_loop=None, timeout=45.0):
    loop = _running_loop()
    if target_loop is not None and not target_loop.is_closed() and target_loop.is_running():
        if target_loop is loop:
            coro.close()
            raise RuntimeError("Cannot synchronously wait on the current event loop")
        try:
            future = asyncio.run_coroutine_threadsafe(coro, target_loop)
        except RuntimeError:
            coro.close()
            raise
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise
    async def _bounded():
        if timeout is not None and timeout > 0:
            return await asyncio.wait_for(coro, timeout=timeout)
        return await coro

    if loop is not None:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
        timed_out = False
        try:
            future = pool.submit(asyncio.run, _bounded())
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError:
            timed_out = True
            raise
        finally:
            pool.shutdown(wait=not timed_out, cancel_futures=timed_out)
    return asyncio.run(_bounded())


async def _close_hub(hub, timeout):
    try:
        await asyncio.wait_for(hub.close_all(), timeout=timeout)
    except (Exception, asyncio.CancelledError):
        pass


def close_cached_hubs(timeout=5.0) -> None:
    """Detach cached hubs before waiting for shutdown on their owning loops."""
    with _HUB_CACHE_LOCK:
        hubs = list(_HUB_CACHE.values())
        _HUB_CACHE.clear()
    current = _running_loop()
    for hub in hubs:
        try:
            target = getattr(hub, "_loop", None)
            if current is not None and target is current:
                task = current.create_task(_close_hub(hub, timeout))
                _SHUTDOWN_TASKS.add(task)
                task.add_done_callback(_SHUTDOWN_TASKS.discard)
            else:
                _run_coro_sync(_close_hub(hub, timeout), target_loop=target, timeout=timeout)
        except (Exception, asyncio.CancelledError):
            continue


def run_doctor(
    directory: Path,
    *,
    endpoint: str = "",
    auth_mode: str = "secret-url",
    local_port: int | None = None,
) -> dict[str, Any]:
    """Run local environment and tunnel diagnostics (Doctor)."""
    return hub_diagnostics.run_doctor(
        directory,
        get_hub=get_hub,
        probe_endpoint=probe_endpoint,
        resolve_launch_argv=resolve_launch_argv,
        endpoint=endpoint,
        auth_mode=auth_mode,
        local_port=local_port,
    )


def _ui_status(hub: McpHub, directory: Path, *, summary_only: bool) -> dict[str, Any]:
    snap = hub.get_ui_summary(include_tools=not summary_only)
    if summary_only:
        return snap
    snap["presets"] = hub.list_presets(probe_cdp=False)
    snap["disabled_builtin_plugins"] = sorted(get_disabled_builtin_plugins(directory))
    snap["token_policy"] = get_token_policy(directory)
    review = get_public_review_config(directory)
    snap["ai_model_verified"] = review["verified"]
    snap["ai_model_name"] = review["model"]
    snap["ai_model_reason"] = review["verifiedReason"]
    snap["ai_model_verified_at"] = review["verifiedAt"]
    return snap


def _ui_mutation(result: dict, hub: McpHub, directory: Path, *, summary_only: bool, key: str = "result") -> dict:
    status = _ui_status(hub, directory, summary_only=summary_only)
    if summary_only and isinstance(result.get("server"), dict):
        name = result["server"].get("name")
        result = {**result, "server": next((server for server in status["servers"] if server["name"] == name), None)}
    return {key: result, "status": status}


# Resolve HUD dependencies here so callers/tests can patch attributes on hub_bridge.
def _hud_cards(
    page: dict[str, Any],
    org: dict[str, Any],
    limit: int,
    *,
    page_size: int | None = None,
    db_has_more: bool = False,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    chat_db_has_more: dict[str, bool] | None = None,
) -> dict[str, Any]:
    return hub_hud_ops._hud_cards(
        page,
        org,
        limit,
        apply_hud_org=apply_hud_org,
        page_size=page_size,
        db_has_more=db_has_more,
        per_chat=per_chat,
        chat_limits=chat_limits,
        chat_db_has_more=chat_db_has_more,
    )


def _ops_activity(
    directory: Path,
    store,
    *,
    include_heavy: bool = True,
    max_items: int | None = None,
    card_limit: int | None = None,
    meta: dict[str, Any] | None = None,
    org: dict[str, Any] | None = None,
    detail_query: dict[str, Any] | None = None,
    per_chat: bool = False,
    chat_limits: dict[str, int] | None = None,
    max_chats: int | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    activity, usage = hub_hud_ops._ops_activity(
        directory,
        store,
        get_multi_engine_manager=get_multi_engine_manager,
        include_heavy=include_heavy,
        max_items=max_items,
        card_limit=card_limit,
        meta=meta,
        org=org,
        detail_query=detail_query,
        per_chat=per_chat,
        chat_limits=chat_limits,
        max_chats=max_chats,
    )
    if store is not None:
        usage.extend(_hud_read(lambda: store.list_live_engine_prompts()) or [])
    return activity, usage


def _hud_batch(directory: Path, request: dict[str, Any]) -> dict[str, Any]:
    return hub_hud_ops.hud_batch(
        directory,
        request,
        _ops_activity=_ops_activity,
        _hud_cards=_hud_cards,
        load_hud_org=load_hud_org,
        build_ops_groups=build_ops_groups,
        build_unified_timeline=build_unified_timeline,
        get_multi_engine_manager=get_multi_engine_manager,
    )


def _hud_delta(directory: Path, lang: str = "zh-CN") -> dict[str, Any] | None:
    return hub_hud_ops.build_hud_delta(
        directory,
        lang=lang,
        _hud_batch_fn=_hud_batch,
    )
