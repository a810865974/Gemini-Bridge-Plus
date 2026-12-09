"""Bridge connecting GemBridge's McpHub & Checkpoints to Gemini-Bridge."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
import socket
import ssl
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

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
    "net.probe",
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
    if op == "net.probe":
        return probe_endpoint(
            str(request.get("endpoint") or ""),
            auth_mode=str(request.get("authMode") or "secret-url"),
            local_port=request.get("port"),
        )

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
