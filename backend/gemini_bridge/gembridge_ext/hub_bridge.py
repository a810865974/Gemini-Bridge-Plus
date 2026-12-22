"""Thin acyclic facade connecting GemBridge's McpHub, Checkpoints, HUD, and Native Ops."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import hub_hud_ops, hub_mcp_tools, hub_native_ops, hub_runtime
from .builtin_plugins import (
    get_disabled_builtin_plugins,  # noqa: F401
    get_hidden_legacy_tools,  # noqa: F401
    set_builtin_plugin_enabled,  # noqa: F401
)
from .hub_hud_ops import _hud_checkpoint_store, _hud_read, _resolve_hud_limit  # noqa: F401
from .hub_mcp_tools import _project_inspect_summary  # noqa: F401
from .hub_native_ops import NATIVE_OP_HANDLERS, NATIVE_OPS  # noqa: F401
from .hub_runtime import (
    _HUB_CACHE,
    _HUB_CACHE_LOCK,  # noqa: F401
    _SHUTDOWN_TASKS,  # noqa: F401
    _close_hub,  # noqa: F401
    _run_coro_sync,
    _running_loop,  # noqa: F401
    _ui_mutation,
    _ui_status,
    get_disabled_tool_map,  # noqa: F401
)
from .hud_ai_summary import (
    _hud_ai_cards,  # noqa: F401
    _hud_ai_turns,  # noqa: F401
)
from .hud_org import apply_hud_org, load_hud_org
from .mcp_hub import McpHub
from .multi_engine import get_multi_engine_manager
from .ops_groups import build_ops_groups
from .task_progress import build_unified_timeline


def get_hub(directory: Path | None = None) -> McpHub:
    return hub_runtime.get_hub(directory, hub_cache=_HUB_CACHE, hub_cls=McpHub)


def close_cached_hubs(timeout: float = 5.0) -> None:
    hub_runtime.close_cached_hubs(timeout=timeout, hub_cache=_HUB_CACHE)


def register_extensions(ctx, state: Path) -> None:
    hub_mcp_tools.register_extensions(
        ctx,
        state,
        get_hub_fn=get_hub,
        get_multi_engine_manager_fn=get_multi_engine_manager,
    )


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


def handle_native_op(op: str, request: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Dispatch native control-plane ops while honoring test patches on hub_bridge."""
    return hub_native_ops.handle_native_op(
        op,
        request,
        directory,
        deps={
            "get_hub": get_hub,
            "get_multi_engine_manager": get_multi_engine_manager,
            "_run_coro_sync": _run_coro_sync,
            "_ui_status": _ui_status,
            "_ui_mutation": _ui_mutation,
            "_ops_activity": _ops_activity,
            "_hud_cards": _hud_cards,
            "_hud_batch": _hud_batch,
            "_resolve_hud_limit": _resolve_hud_limit,
            "_hud_checkpoint_store": _hud_checkpoint_store,
            "load_hud_org": load_hud_org,
            "apply_hud_org": apply_hud_org,
            "build_ops_groups": build_ops_groups,
            "build_unified_timeline": build_unified_timeline,
        },
    )
