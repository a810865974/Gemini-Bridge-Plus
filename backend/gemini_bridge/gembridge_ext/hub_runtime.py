"""Acyclic runtime primitives for MCP Hub caching, async bridging, and UI status."""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from pathlib import Path
from typing import Any

from ..settings import state_dir
from .ai_reviewer import get_public_review_config
from .builtin_plugins import BUILTIN_PLUGIN_TOOL_MAP, get_disabled_builtin_plugins
from .config import get_token_policy
from .mcp_hub import McpHub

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


def get_hub(
    directory: Path | None = None,
    *,
    hub_cache: dict[str, McpHub] | None = None,
    hub_cls: Any = None,
) -> McpHub:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    cache = _HUB_CACHE if hub_cache is None else hub_cache
    factory = McpHub if hub_cls is None else hub_cls
    with _HUB_CACHE_LOCK:
        hub = cache.get(key)
        if hub is None:
            hub = factory(home_dir=base)
            hub.sync_grace_sec = max(float(hub.call_timeout_sec), 600.0)
            cache[key] = hub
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


def close_cached_hubs(timeout=5.0, *, hub_cache: dict[str, McpHub] | None = None) -> None:
    """Detach cached hubs before waiting for shutdown on their owning loops."""
    cache = _HUB_CACHE if hub_cache is None else hub_cache
    with _HUB_CACHE_LOCK:
        hubs = list(cache.values())
        cache.clear()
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
