"""Bridge connecting GemBridge's McpHub & Checkpoints to Gemini-Bridge."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from ..permission_scope import Scope
from ..settings import state_dir
from .checkpoints import CheckpointStore
from .mcp_hub import McpHub

HUB_PLUGIN_ID = "mcp_hub"
HUB_PLUGIN_KEY = "mcp_hub"
HUB_ACTIONS = {"mcp_hub_search", "mcp_hub_call"}
CHECKPOINT_ACTIONS = {"checkpoints_list", "checkpoints_restore"}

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

    def resolve_checkpoints(resolver, cid, action, arguments):
        project_id, _, _ = resolver.projects.select(None, None)
        if action == "checkpoints_list":
            return Scope(project_id, ("read",), [], "checkpoints_list")
        cp_id = str(arguments.get("checkpoint_id") or "").strip()
        return Scope(project_id, ("write",), [cp_id], f"checkpoints_restore · {cp_id}")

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
    def checkpoints_list(limit: int = 20) -> dict[str, Any]:
        """List automatic pre-mutation file snapshots created before edits."""
        return {"checkpoints": cp_store.list_checkpoints(limit=limit)}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def checkpoints_restore(checkpoint_id: str) -> dict[str, Any]:
        """Atomically restore local files to a previously captured pre-mutation checkpoint."""
        return cp_store.restore_checkpoint(checkpoint_id)

    ctx.register_tools(HUB_ACTIONS, resolve_hub)
    ctx.register_tools(CHECKPOINT_ACTIONS, resolve_checkpoints)
    ctx.metadata.append({
        "id": HUB_PLUGIN_ID,
        "name": "本地 MCP 聚合 (MCP Hub)",
        "description": "扫描并聚合本机 stdio MCP 服务（Playwright、Chrome DevTools、Context7 等）到当前连接",
        "permissionKey": HUB_PLUGIN_KEY,
        "risk": "normal",
    })
    ctx.capabilities["mcpHub"] = True
    ctx.capabilities["checkpoints"] = True

    async def _shutdown_hub():
        await hub.close_all()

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
}


def _status_with_presets(hub: McpHub) -> dict[str, Any]:
    snap = hub.get_ui_summary()
    snap["presets"] = hub.list_presets()
    return snap


def handle_native_op(op: str, request: dict[str, Any], directory: Path) -> dict[str, Any]:
    """Handle local control-plane operations for MCP Hub and Checkpoints."""
    if op == "checkpoints.list":
        limit = int(request.get("limit") or 30)
        return {"items": CheckpointStore(directory / "checkpoints").list_checkpoints(limit=limit)}
    if op == "checkpoints.diff":
        cp_id = str(request.get("id") or "").strip()
        return CheckpointStore(directory / "checkpoints").diff_checkpoint(cp_id)
    if op == "checkpoints.restore":
        cp_id = str(request.get("id") or "").strip()
        return CheckpointStore(directory / "checkpoints").restore_checkpoint(cp_id)

    hub = get_hub(directory)
    hub._load_config()

    if op == "hub.status":
        return _status_with_presets(hub)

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
        return {"result": res, "status": _status_with_presets(hub)}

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
        return {"result": res, "status": _status_with_presets(hub)}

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
        return {"result": res, "status": _status_with_presets(hub)}

    if op == "hub.remove":
        name = str(request.get("name") or "").strip()
        if not name:
            raise ValueError("Server name is required.")
        res = _run_coro_sync(hub.delete_server(name))
        return {"result": res, "status": _status_with_presets(hub)}

    if op == "hub.probe":
        name = str(request.get("name") or "").strip()
        if not name:
            raise ValueError("Server name is required.")
        res = _run_coro_sync(hub.probe_server(name))
        return {"probe": res, "status": _status_with_presets(hub)}

    raise ValueError(f"Unsupported extension op: {op}")
