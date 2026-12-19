"""Local environment and MCP endpoint diagnostics."""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


_SECRET_PATH_RE = re.compile(r"(/mcp/)[^/\s?#]+")

COMMON_CLI_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "rg",
        "name": "ripgrep (rg)",
        "command": "rg",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "winget install --exact --id BurntSushi.ripgrep.MSVC",
    },
    {
        "id": "pwsh",
        "name": "PowerShell 7 (pwsh)",
        "command": "pwsh",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "winget install --exact --id Microsoft.PowerShell",
    },
    {
        "id": "fd",
        "name": "fd",
        "command": "fd",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "winget install --exact --id sharkdp.fd",
    },
    {
        "id": "ast-grep",
        "name": "ast-grep (sg)",
        "command": "ast-grep",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "winget install --exact --id ast-grep.ast-grep",
    },
    {
        "id": "rtk",
        "name": "RTK (Rust Token Killer)",
        "command": "rtk",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "irm https://raw.githubusercontent.com/rtk-ai/rtk/master/install.ps1 | iex",
    },
    {
        "id": "ruff",
        "name": "Ruff",
        "command": "ruff",
        "versionArgs": ["--version"],
        "level": "recommended",
        "installCmd": "winget install --exact --id astral-sh.ruff",
    },
    {
        "id": "pymupdf",
        "name": "PyMuPDF (PDF)",
        "command": "pymupdf",
        "kind": "python_pkg",
        "pythonModule": "fitz",
        "distName": "PyMuPDF",
        "packages": "pymupdf rapidocr-onnxruntime",
        "level": "recommended",
        "installCmd": "uv pip install pymupdf rapidocr-onnxruntime",
    },
    {
        "id": "rapidocr",
        "name": "RapidOCR (PDF OCR)",
        "command": "rapidocr-onnxruntime",
        "kind": "python_pkg",
        "pythonModule": "rapidocr_onnxruntime",
        "distName": "rapidocr-onnxruntime",
        "packages": "pymupdf rapidocr-onnxruntime",
        "level": "recommended",
        "installCmd": "uv pip install pymupdf rapidocr-onnxruntime",
    },
    {
        "id": "jq",
        "name": "jq",
        "command": "jq",
        "versionArgs": ["--version"],
        "level": "optional",
        "installCmd": "winget install --exact --id jqlang.jq",
    },
    {
        "id": "gh",
        "name": "GitHub CLI (gh)",
        "command": "gh",
        "versionArgs": ["--version"],
        "level": "optional",
        "installCmd": "winget install --exact --id GitHub.cli",
    },
)


def merged_system_path() -> str:
    """Merge current process PATH with fresh Windows Registry Machine/User PATH."""
    parts: list[str] = []
    seen: set[str] = set()

    def _add(raw: str) -> None:
        for entry in str(raw or "").split(os.pathsep):
            cleaned = os.path.expandvars(entry.strip().strip('"'))
            if not cleaned:
                continue
            key = os.path.normcase(cleaned)
            if key not in seen:
                seen.add(key)
                parts.append(cleaned)

    _add(os.environ.get("PATH", ""))
    if sys.platform == "win32":
        try:
            import winreg

            for root, subkey in (
                (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
                (winreg.HKEY_CURRENT_USER, r"Environment"),
            ):
                try:
                    with winreg.OpenKey(root, subkey) as reg_key:
                        val, _ = winreg.QueryValueEx(reg_key, "Path")
                        if isinstance(val, str):
                            _add(val)
                except OSError:
                    continue
        except Exception:
            pass
    return os.pathsep.join(parts)


_merged_system_path = merged_system_path


def refresh_process_path() -> str:
    """Merge fresh Windows Registry Machine/User PATH into os.environ['PATH'] in place."""
    merged = merged_system_path()
    if merged and merged != os.environ.get("PATH", ""):
        os.environ["PATH"] = merged
    return merged


def _read_cli_version(executable: str, version_args: list[str]) -> str:
    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 2.5,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run([executable, *version_args], **kwargs)
        output = (proc.stdout or proc.stderr or "").strip()
        for line in output.splitlines():
            trimmed = line.strip()
            if trimmed:
                return trimmed[:80]
    except Exception:
        pass
    return ""


def _running_python_exe() -> str:
    exe = Path(sys.executable)
    if sys.platform == "win32" and exe.name.lower() == "pythonw.exe":
        console_py = exe.with_name("python.exe")
        if console_py.is_file():
            return str(console_py)
    return str(exe)


def probe_common_clis() -> dict[str, Any]:
    """Check installation status and version of common developer CLIs and runtime Python extras."""
    from concurrent.futures import ThreadPoolExecutor

    merged_path = _merged_system_path()
    py_exe = _running_python_exe()
    resolved_entries: list[tuple[dict[str, Any], str | None, bool]] = []
    for spec in COMMON_CLI_SPECS:
        if spec.get("kind") == "python_pkg":
            resolved_entries.append((spec, None, True))
            continue
        cmd = str(spec["command"])
        in_proc = shutil.which(cmd)
        resolved = in_proc or shutil.which(cmd, path=merged_path)
        resolved_entries.append((spec, resolved, bool(in_proc)))

    def _probe_one(entry: tuple[dict[str, Any], str | None, bool]) -> dict[str, Any]:
        spec, resolved, in_process_path = entry
        if spec.get("kind") == "python_pkg":
            mod_name = str(spec.get("pythonModule") or "")
            dist_name = str(spec.get("distName") or mod_name)
            pkgs = str(spec.get("packages") or dist_name)
            try:
                found_spec = importlib.util.find_spec(mod_name) if mod_name else None
            except Exception:
                found_spec = None
            ver = ""
            if found_spec is not None:
                try:
                    ver = f"{dist_name} {importlib.metadata.version(dist_name)}"
                except Exception:
                    ver = "installed"
                if spec["id"] == "rapidocr":
                    try:
                        import onnxruntime as ort

                        accel = "DirectML" if "DmlExecutionProvider" in (ort.get_available_providers() or ()) else "CPU"
                        ver = f"{ver} · {accel}"
                    except Exception:
                        pass
            return {
                "id": spec["id"],
                "name": spec["name"],
                "command": str(spec["command"]),
                "level": spec["level"],
                "installed": found_spec is not None,
                "inProcessPath": found_spec is not None,
                "version": ver,
                "path": (getattr(found_spec, "origin", "") or "") if found_spec is not None else "",
                "installCmd": f'uv pip install --python "{py_exe}" {pkgs}',
            }
        version = _read_cli_version(resolved, list(spec.get("versionArgs") or ["--version"])) if resolved else ""
        return {
            "id": spec["id"],
            "name": spec["name"],
            "command": str(spec["command"]),
            "level": spec["level"],
            "installed": bool(resolved),
            "inProcessPath": in_process_path,
            "version": version,
            "path": resolved or "",
            "installCmd": spec["installCmd"],
        }

    with ThreadPoolExecutor(max_workers=min(5, max(1, len(resolved_entries)))) as pool:
        items = list(pool.map(_probe_one, resolved_entries))

    installed_count = sum(1 for item in items if item["installed"])
    restart_recommended = any(item["installed"] and not item["inProcessPath"] for item in items)

    return {
        "items": items,
        "installedCount": installed_count,
        "totalCount": len(items),
        "restartRecommended": restart_recommended,
    }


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
    get_hub,
    probe_endpoint,
    resolve_launch_argv,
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

    cli_snap = probe_common_clis()
    cli_ok = int(cli_snap.get("installedCount") or 0)
    cli_total = int(cli_snap.get("totalCount") or 0)
    cli_missing = [str(item["command"]) for item in (cli_snap.get("items") or []) if not item.get("installed")]
    if cli_missing:
        cli_detail = f"{cli_ok}/{cli_total} 就绪，未安装：{', '.join(cli_missing)}（可在「设置」查看安装命令）"
    elif cli_snap.get("restartRecommended"):
        cli_detail = f"{cli_ok}/{cli_total} 就绪（部分新装工具需重启桌面端生效）"
    else:
        cli_detail = f"{cli_ok}/{cli_total} 全部就绪"
    checks.append({
        "id": "common_clis",
        "label": "常用开发 CLI（rg / pwsh / fd / jq / gh）",
        "status": "ok" if not cli_missing else "warn",
        "detail": cli_detail,
    })

    # Import here because hub_bridge also uses these diagnostics.
    from .hub_bridge import BUILTIN_PLUGIN_META, HUB_PLUGIN_ID

    hub = get_hub(directory)
    hub._load_config()
    snap = hub.get_ui_summary()
    total_servers = len(snap.get("servers") or [])
    enabled_servers = int(snap.get("enabled_servers", 0))
    cached_tools = int(snap.get("total_bridged_tools", 0))
    checks.append({
        "id": HUB_PLUGIN_ID,
        "label": BUILTIN_PLUGIN_META[HUB_PLUGIN_ID]["name"],
        "status": "ok",
        "detail": f"已配置 {total_servers} 个服务，启用 {enabled_servers} 个，已缓存 {cached_tools} 个工具",
    })

    try:
        from .multi_engine.manager import get_multi_engine_manager

        persistence = get_multi_engine_manager(directory).persistence_status()
        failure_count = int(persistence["failure_count"])
        persistence_ok = persistence["ok"]
        if persistence_ok:
            detail = f"当前正常（进程内历史失败 {failure_count} 次）" if failure_count else "正常"
        else:
            failures = []
            for operation, error in persistence["errors"].items():
                error_type = error["error_type"]
                safe_op = operation if operation.isidentifier() else "unknown"
                safe_type = error_type if error_type.isidentifier() else "unknown"
                failures.append(f"{safe_op} ({safe_type})")
            detail = f"{'、'.join(failures)}，累计失败 {failure_count} 次"
    except Exception:
        persistence_ok = False
        detail = "无法读取会话持久化状态"
    checks.append({
        "id": "session_persistence",
        "label": "多模型会话持久化",
        "status": "ok" if persistence_ok else "warn",
        "detail": detail,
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
