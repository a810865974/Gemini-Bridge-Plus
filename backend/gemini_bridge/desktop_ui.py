"""独立桌面审批伴侣（Windows WebView2 + 系统托盘），用于配合官方 Gemini 桌面客户端。

安全模型：
- 仅使用 127.0.0.1 随机端口提供只读前端静态资源（HTML/JS/CSS/SVG/PNG）；
- 所有权限变更、审批决议、目录添加与配对确认均通过同进程 pywebview js_api
  直接调用本地 native_host.dispatch / SQLite，绝不暴露任何 HTTP 控制接口。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import functools
import http.server
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote, urlsplit

from . import native_host
from .gembridge_ext.desktop_prefs import (
    CONSOLE_SETTING_KEYS,
    DEFAULT_CHECKPOINT_MAX_COUNT,
    DEFAULT_DESKTOP_PREFS as DEFAULT_DESKTOP_PREFS,
    DEFAULT_HUD_MAX_ITEMS,
    DEFAULT_HUD_SPLIT_RATIO,
    HUD_PAGE_SIZES as HUD_PAGE_SIZES,
    HUD_SPLIT_RATIOS,
    load_desktop_prefs,
    load_hud_max_items as load_hud_max_items,
    normalize_hud_page_size as normalize_hud_page_size,
    sanitize_desktop_prefs,
    save_desktop_prefs as save_desktop_prefs,
    update_desktop_pref,
    update_desktop_prefs,
)
from .gembridge_ext.desktop_runtime import DesktopRuntime, open_archive_window, open_plan_window
from .i18n import load_ui_lang_pref, resolve_lang, t
from .owner_auth import OwnerAuth, TICKET, ensure_secret_url_token
from .settings import read_json, state_dir, state_lock, write_json

logger = logging.getLogger(__name__)

APP_NAME_PLUS = "Gemini Bridge Plus"
APP_NAME_BASE = "Gemini Bridge"

ALLOWED_STATIC_EXTS = {".html", ".js", ".css", ".svg", ".png", ".ico"}
CHAT_MEDIA_FILENAME_RE = re.compile(r"^[0-9a-f]{32}\.(?:webp|png|jpe?g)$")
OWNER_URL_TICKET_RE = re.compile(r"/owner/([A-Za-z0-9_-]{32}|[0-9a-f]{48})(?:[/?#]|$)")
APPROVE_CMD_TICKET_RE = re.compile(r"\bapprove\s+(?:--\s+)?([A-Za-z0-9_-]{32}|[0-9a-f]{48})\b")


def _desktop_window_title(base_title: str) -> str:
    return base_title.replace(APP_NAME_BASE, APP_NAME_PLUS, 1)


def _plus_window_title(section: str) -> str:
    return f"{APP_NAME_PLUS} · {section}"


def extract_approval_code(raw: str) -> str | None:
    """从纯配对码、approve 命令或浏览器 /owner/<ticket> 链接中提取合法配对码。"""
    text = (raw or "").strip()
    if not text:
        return None
    if TICKET.fullmatch(text):
        return text
    match = OWNER_URL_TICKET_RE.search(text)
    if match and TICKET.fullmatch(match.group(1)):
        return match.group(1)
    match = APPROVE_CMD_TICKET_RE.search(text)
    if match and TICKET.fullmatch(match.group(1)):
        return match.group(1)
    for token in re.split(r"[\s\"']+", text):
        if TICKET.fullmatch(token):
            return token
    return None


def resolve_ui_dir(*, directory: Path | None = None) -> Path:
    """定位前端控制台静态资源目录（支持源码目录与打包目录）。"""
    env_dir = os.environ.get("GEMINI_BRIDGE_UI_DIR")
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    pkg_dir = Path(__file__).resolve().parent
    if len(pkg_dir.parents) >= 2:
        candidates.append(pkg_dir.parents[1] / "desktop_ui_v2")
    candidates.append(pkg_dir / "desktop_ui_v2")
    for candidate in candidates:
        if (candidate / "index.html").is_file() and (candidate / "panel.js").is_file():
            return candidate.resolve()
    raise FileNotFoundError(t("desktop.missing_ui_assets", directory=directory))


def resolve_skill_dir() -> Path | None:
    """定位仓库内置的 gemini-bridge-local-code Skill 目录。"""
    pkg_dir = Path(__file__).resolve().parent
    candidates: list[Path] = [pkg_dir / "skills" / "gemini-bridge-local-code"]
    if len(pkg_dir.parents) >= 2:
        candidates.append(pkg_dir.parents[1] / "skills" / "gemini-bridge-local-code")
    for candidate in candidates:
        if (candidate / "SKILL.md").is_file():
            return candidate.resolve()
    return None


def count_pending_links(directory: Path) -> int:
    """统计当前尚未过期的待确认 OAuth 配对请求数量（只读，不读取明文码）。"""
    db_path = directory / "owner.sqlite3"
    if not db_path.is_file():
        return 0
    try:
        conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1.0)
        try:
            rows = conn.execute(
                "SELECT data FROM records WHERE kind='pending' AND expiry>?",
                (int(time.time()),),
            ).fetchall()
        finally:
            conn.close()
        count = 0
        for (raw,) in rows:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list) and len(parsed) >= 3 and parsed[2] is False:
                    count += 1
            except (ValueError, TypeError):
                continue
        return count
    except sqlite3.Error:
        return 0


def copy_to_clipboard(text: str) -> bool:
    """将文本写入本机剪贴板（Windows 优先使用 win32clipboard / clip.exe）。"""
    if not text:
        return False
    if sys.platform == "win32":
        try:
            import win32clipboard  # type: ignore
            import win32con  # type: ignore

            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardData(win32con.CF_UNICODETEXT, text)
            finally:
                win32clipboard.CloseClipboard()
            return True
        except Exception:
            try:
                subprocess.run(
                    ["clip.exe"],
                    input=b"\xff\xfe" + text.encode("utf-16-le"),
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                return True
            except Exception:
                return False
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["pbcopy"]):
        try:
            subprocess.run(
                cmd,
                input=text.encode("utf-8"),
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            continue
    return False


class _ReadOnlyStaticHandler(http.server.SimpleHTTPRequestHandler):
    """仅提供 UI 目录白名单静态文件的最小回环 HTTP 处理器，校验 Host、禁用缓存与目录浏览。"""

    def log_message(self, format, *args):  # noqa: A002
        return

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def list_directory(self, path):
        self.send_error(403, "Directory listing is disabled")
        return None

    def send_head(self):
        expected_host = f"127.0.0.1:{self.server.server_address[1]}"
        if (self.headers.get("Host") or "").strip() != expected_host:
            self.send_error(403, "Invalid Host header")
            return None
        parsed = urlsplit(self.path)
        rel = parsed.path.lstrip("/") or "index.html"
        if rel.startswith("chat_media/"):
            media_root = getattr(self.server, "media_dir", None)
            fname = rel[len("chat_media/"):]
            if media_root is None or not CHAT_MEDIA_FILENAME_RE.fullmatch(fname):
                self.send_error(404, "Not found")
                return None
            target = (Path(media_root).resolve() / fname).resolve()
            if not target.is_relative_to(Path(media_root).resolve()) or not target.is_file():
                self.send_error(404, "Not found")
                return None
            ctype = "image/webp" if target.suffix.lower() == ".webp" else self.guess_type(str(target))
            st_size = target.stat().st_size
            f = target.open("rb")
            try:
                self.send_response(200)
                self.send_header("Content-type", ctype)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(st_size))
                self.end_headers()
                return f
            except Exception:
                f.close()
                raise
        target = Path(self.translate_path(rel)).resolve()
        root = Path(self.directory).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            self.send_error(404, "Not found")
            return None
        if target.suffix.lower() not in ALLOWED_STATIC_EXTS:
            self.send_error(403, "Forbidden file type")
            return None
        return super().send_head()


class LocalStaticAssetServer:
    """仅绑定 127.0.0.1 随机空闲端口的只读静态资源服务（用于 WebView2 加载 ES Module）。"""

    def __init__(self, ui_dir: Path, *, media_dir: Path | None = None):
        from .settings import state_dir as _default_state_dir

        self.ui_dir = ui_dir.resolve()
        self.media_dir = (
            Path(media_dir).resolve()
            if media_dir is not None
            else (_default_state_dir() / "chat_media").resolve()
        )
        handler = functools.partial(_ReadOnlyStaticHandler, directory=str(self.ui_dir))
        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._httpd.media_dir = self.media_dir  # type: ignore[attr-defined]
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def index_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html?desktop=1"

    @property
    def hud_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/hud.html?desktop=1"

    def task_detail_url(self, task_id: str = "", *, prewarm: bool = False) -> str:
        q = f"&taskId={quote(str(task_id), safe='')}" if task_id else ("&prewarm=1" if prewarm else "")
        return f"http://127.0.0.1:{self.port}/task_detail.html?desktop=1{q}"

    @property
    def archive_viewer_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/archive_viewer.html?desktop=1"

    def plan_detail_url(self, plan_id: str = "") -> str:
        q = f"&planId={quote(str(plan_id), safe='')}" if plan_id else ""
        return f"http://127.0.0.1:{self.port}/plan_detail.html?desktop=1{q}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


RESTART_STATE_FILE = "restart_state.json"


def save_restart_state(directory: Path, payload: dict) -> None:
    p = Path(directory).resolve() / RESTART_STATE_FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    write_json(p, {**payload, "ts": time.time()})


def load_restart_state(directory: Path, *, max_age_seconds: float = 120.0) -> dict | None:
    p = Path(directory).resolve() / RESTART_STATE_FILE
    if not p.is_file():
        return None
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    ts = float(raw.get("ts") or 0.0)
    if ts <= 0 or (time.time() - ts) > max_age_seconds:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return raw


def clear_restart_state(directory: Path) -> None:
    p = Path(directory).resolve() / RESTART_STATE_FILE
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass


def build_restart_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *sys.argv[1:]]
    launch_script = (os.environ.get("GEMINI_BRIDGE_LAUNCH_SCRIPT") or "").strip()
    if launch_script and Path(launch_script).is_file():
        return [sys.executable, launch_script]
    arg0 = sys.argv[0] if sys.argv else ""
    if arg0 and Path(arg0).suffix.lower() == ".exe" and Path(arg0).is_file():
        return [arg0, *sys.argv[1:]]
    return [sys.executable, "-m", "gemini_bridge.cli", *sys.argv[1:]]


def spawn_restart_process() -> bool:
    argv = build_restart_argv()
    kwargs: dict = {"close_fds": True}
    if sys.platform == "win32":
        # Note: DETACHED_PROCESS and CREATE_NO_WINDOW are mutually exclusive on Windows;
        # combining them breaks GUI/pythonw launches. Use CREATE_NEW_PROCESS_GROUP only
        # for pythonw.exe, and add CREATE_NO_WINDOW for console python.exe.
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        if not str(argv[0]).lower().endswith("pythonw.exe"):
            flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    try:
        subprocess.Popen(argv, **kwargs)
        return True
    except Exception:
        logger.warning("Failed to spawn restarted process: %r", argv, exc_info=True)
        return False


LOG_LIMIT = 256 * 1024


def log_startup_failure(directory: Path, exc: BaseException) -> None:
    """Append why a service start failed to desktop.log.

    The companion runs windowless (pythonw) and its worker failures would
    otherwise be invisible: the panel shows a one-line error and nothing at all
    survives for later diagnosis. Keeping the traceback on disk is what makes a
    Quick Tunnel 429, a busy port, or a missing cloudflared explainable after
    the fact.
    """
    try:
        import traceback

        path = directory / "desktop.log"
        if path.is_file() and path.stat().st_size > LOG_LIMIT:
            path.replace(directory / "desktop.log.1")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] service start failed: {exc!r}\n")
            fh.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
            fh.write("\n")
    except Exception:
        pass


class ServiceController:
    """托管后台 MCP 服务（serve/tunnel）与授权模式（oauth/secret-url）的启停控制器。"""

    def __init__(self, directory: Path, initial_config: dict | None = None, *, runner=None):
        self.directory = directory
        self._runner = runner
        self._lock = threading.RLock()
        self._startup_overrides: dict = {}
        if isinstance(initial_config, dict):
            self._startup_overrides = {
                key: initial_config[key] for key in DEFAULT_DESKTOP_PREFS if key in initial_config
            }
            self._no_plugins = bool(initial_config.get("noPlugins", False))
            self._plugins = list(initial_config.get("plugins") or [])
            self._enable_power = bool(initial_config.get("enablePower", False))
            self._approval_wait = initial_config.get("approvalWait")
            self._tunnel_provider = initial_config.get("tunnelProvider")
        else:
            self._no_plugins = False
            self._plugins = []
            self._enable_power = False
            self._approval_wait = None
            self._tunnel_provider = None
        initial = self._current_prefs()
        self._lifecycle = "stopped"
        self._origin = ""
        self._mcp_path = ""
        self._active_mode = initial["mode"]
        self._active_auth = initial["authMode"]
        self._error = ""
        self._stop_event: threading.Event | None = None
        self._service = None
        self._worker: threading.Thread | None = None
        self._run_seq = 0
        self._tunnel_proc = None
        self._tunnel_origin = ""
        self._tunnel_key = None
        self._reconnect_event: threading.Event | None = None
        self._reconnect_lock = threading.Lock()

    def _current_prefs(self) -> dict:
        disk = load_desktop_prefs(self.directory)
        if not self._startup_overrides:
            return disk
        return sanitize_desktop_prefs({**disk, **self._startup_overrides})

    def status(self) -> dict:
        with self._lock:
            origin = self._origin
            mcp_path = self._mcp_path
            lifecycle = self._lifecycle
            if not origin and lifecycle == "running":
                rt = read_json(self.directory / "runtime.json", {})
                origin = rt.get("origin") or ""
                mcp_path = rt.get("mcpPath") or "/mcp"
            tunnel_warning = ""
            if self._tunnel_proc is not None and self._tunnel_proc.poll() is None:
                raw_warning = getattr(self._tunnel_proc, "_gb_tunnel_warning", None)
                if isinstance(raw_warning, str):
                    tunnel_warning = raw_warning
            return {
                "lifecycle": lifecycle,
                "mode": self._active_mode,
                "authMode": self._active_auth,
                "origin": origin,
                "mcpPath": mcp_path,
                "mcpEndpoint": f"{origin}{mcp_path}" if (origin and mcp_path) else "",
                "error": self._error,
                "tunnelWarning": tunnel_warning,
                "prefs": self._current_prefs(),
            }

    def start(self, config: dict | None = None) -> dict:
        with self._lock:
            try:
                from .gembridge_ext.hub_diagnostics import refresh_process_path

                refresh_process_path()
            except Exception:
                pass
            overrides = {**self._startup_overrides, **(config or {})}
            prefs = update_desktop_prefs(self.directory, overrides)
            self._startup_overrides.clear()
            if config is not None:
                if "approvalWait" in config:
                    self._approval_wait = config.get("approvalWait")
                if "tunnelProvider" in config:
                    self._tunnel_provider = config.get("tunnelProvider")
            if self._worker is not None and self._worker.is_alive():
                return {
                    **self.status(),
                    "ok": False,
                    "error": t("desktop.service_already_running", directory=self.directory),
                }
            approval_wait = self._approval_wait
            if approval_wait is None and not os.environ.get("GEMINI_BRIDGE_APPROVAL_WAIT_SECONDS"):
                approval_wait = 25.0
            tunnel_provider = self._tunnel_provider
            self._run_seq += 1
            seq = self._run_seq
            stop_event = threading.Event()
            reconnect_event = threading.Event()
            self._stop_event = stop_event
            self._reconnect_event = reconnect_event
            self._service = None
            self._lifecycle = "starting"
            self._active_mode, self._active_named_tunnel = prefs["mode"], bool(prefs["mode"] == "tunnel" and ((prefs.get("tunnelToken") or "").strip() or (os.environ.get("GEMINI_BRIDGE_TUNNEL_TOKEN") or "").strip()))
            self._active_auth = prefs["authMode"]
            self._origin = ""
            self._mcp_path = ""
            self._error = ""

            args = SimpleNamespace(
                command=prefs["mode"],
                mode=prefs["mode"],
                auth=prefs["authMode"],
                origin=prefs["origin"] or None,
                tunnel_token=prefs["tunnelToken"] or None,
                port=prefs["port"],
                no_plugins=self._no_plugins,
                plugin=list(self._plugins) if self._plugins else None,
                enable_power=self._enable_power,
                approval_wait=approval_wait,
                tunnel_provider=tunnel_provider,
            )

            def on_ready(origin, service, mcp_path="/mcp", auth_mode="oauth"):
                with self._lock:
                    if self._run_seq != seq or stop_event.is_set():
                        return
                    self._service = service
                    self._origin = origin
                    self._mcp_path = mcp_path
                    self._active_auth = auth_mode
                    self._lifecycle = "running"
                    self._error = ""

            def worker():
                run_fn = self._runner
                use_managed_tunnel = run_fn is None and prefs["mode"] == "tunnel"
                if run_fn is None:
                    from .cli import run as run_fn
                created_tunnel_proc = None
                external_tunnel = None
                try:
                    if use_managed_tunnel:
                        from .cli import (
                            _resolve_tunnel_provider,
                            start_named_tunnel_process,
                            start_quick_tunnel_process,
                            stop_tunnel_process,
                        )
                        from .settings import port_number

                        resolved_port = port_number(prefs["port"])
                        if prefs["port"] is None and not os.environ.get("GEMINI_BRIDGE_PORT"):
                            import socket

                            opt = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
                            preferred_port = None
                            with self._lock:
                                if (
                                    self._tunnel_proc is not None
                                    and self._tunnel_proc.poll() is None
                                    and self._tunnel_key is not None
                                    and self._tunnel_origin
                                ):
                                    preferred_port = self._tunnel_key[0]

                            def _can_bind(candidate_port: int) -> bool:
                                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                                    probe.setsockopt(socket.SOL_SOCKET, opt, 1)
                                    try:
                                        probe.bind(("127.0.0.1", candidate_port))
                                        return True
                                    except OSError as exc:
                                        if (getattr(exc, "winerror", None) in (10013, 10048)
                                                or exc.errno == errno.EADDRINUSE):
                                            return False
                                        raise

                            if preferred_port is not None and _can_bind(preferred_port):
                                resolved_port = preferred_port
                                args.port = resolved_port
                            elif not _can_bind(resolved_port):
                                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as eph:
                                    eph.setsockopt(socket.SOL_SOCKET, opt, 1)
                                    eph.bind(("127.0.0.1", 0))
                                    resolved_port = eph.getsockname()[1]
                                args.port = resolved_port
                        token_val = prefs["tunnelToken"] or os.environ.get("GEMINI_BRIDGE_TUNNEL_TOKEN") or ""
                        origin_val = prefs["origin"] or os.environ.get("GEMINI_BRIDGE_ORIGIN") or ""
                        provider_key = "" if token_val else _resolve_tunnel_provider(tunnel_provider)
                        tkey = (resolved_port, token_val, origin_val if token_val else "", provider_key)
                        old_proc_to_stop = None
                        with self._lock:
                            reusable = (
                                self._tunnel_proc is not None
                                and self._tunnel_proc.poll() is None
                                and self._tunnel_key == tkey
                                and self._tunnel_origin
                            )
                            if reusable:
                                external_tunnel = (self._tunnel_origin, self._tunnel_proc)
                            else:
                                old_proc_to_stop = self._tunnel_proc
                                self._tunnel_proc = None
                                self._tunnel_origin = ""
                                self._tunnel_key = None
                        if old_proc_to_stop is not None:
                            stop_tunnel_process(old_proc_to_stop)
                        if external_tunnel is None:
                            if token_val:
                                t_origin, t_proc = start_named_tunnel_process(
                                    token_val, origin_val, resolved_port, directory=self.directory
                                )
                            else:
                                t_origin, t_proc = start_quick_tunnel_process(
                                    resolved_port,
                                    stop_event=stop_event,
                                    directory=self.directory,
                                    provider=provider_key,
                                )
                            created_tunnel_proc = t_proc
                            with self._lock:
                                if not stop_event.is_set():
                                    self._tunnel_proc = t_proc
                                    self._tunnel_origin = t_origin
                                    self._tunnel_key = tkey
                                    external_tunnel = (t_origin, t_proc)
                            if external_tunnel is None:
                                stop_tunnel_process(t_proc)
                                created_tunnel_proc = None
                                raise InterruptedError(t("desktop.tunnel_cancelled", directory=self.directory))
                    if external_tunnel is not None:
                        current_tunnel_proc = [external_tunnel[1]]

                        def on_tunnel_recovered(new_proc):
                            adopted = False
                            with self._lock:
                                if not stop_event.is_set():
                                    self._tunnel_proc = new_proc
                                    adopted = True
                            if adopted:
                                current_tunnel_proc[0] = new_proc
                            else:
                                stop_tunnel_process(new_proc)

                        from .gembridge_ext.tunnel_watchdog import attach_optional_run_kwargs

                        run_kwargs = attach_optional_run_kwargs(
                            run_fn,
                            {"mode": prefs["mode"], "on_ready": on_ready, "stop_event": stop_event, "external_tunnel": external_tunnel},
                            on_tunnel_recovered=on_tunnel_recovered,
                            reconnect_event=reconnect_event,
                        )
                        run_fn(self.directory, args, **run_kwargs)
                        tunnel_proc = current_tunnel_proc[0]
                        if tunnel_proc is not None and not stop_event.is_set():
                            rc = tunnel_proc.poll()
                            if rc is not None:
                                raise RuntimeError(
                                    f"The managed HTTPS tunnel exited unexpectedly (exit code {rc}). "
                                    "Restart the service after checking your network connection. "
                                    "If the MCP URL changes, re-add the connector using the new URL."
                                )
                    else:
                        from .gembridge_ext.tunnel_watchdog import attach_optional_run_kwargs

                        run_kwargs = attach_optional_run_kwargs(
                            run_fn,
                            {"mode": prefs["mode"], "on_ready": on_ready, "stop_event": stop_event},
                            reconnect_event=reconnect_event,
                        )
                        run_fn(self.directory, args, **run_kwargs)
                except BaseException as exc:
                    failed_proc = created_tunnel_proc
                    if failed_proc is None and external_tunnel is not None:
                        reused_proc = external_tunnel[1]
                        if reused_proc is not None and reused_proc.poll() is not None:
                            failed_proc = reused_proc
                    if failed_proc is not None:
                        from .cli import stop_tunnel_process

                        with self._lock:
                            if self._tunnel_proc is failed_proc:
                                self._tunnel_proc = None
                                self._tunnel_origin = ""
                                self._tunnel_key = None
                        stop_tunnel_process(failed_proc)
                    if not isinstance(exc, KeyboardInterrupt):
                        log_startup_failure(self.directory, exc)
                    with self._lock:
                        if self._run_seq == seq and not stop_event.is_set() and not isinstance(exc, KeyboardInterrupt):
                            self._error = str(exc)
                            self._lifecycle = "error"
                            self._origin = ""
                            self._mcp_path = ""
                            self._service = None
                            return
                with self._lock:
                    if self._run_seq == seq:
                        if self._lifecycle != "error":
                            self._lifecycle = "stopped"
                        self._origin = ""
                        self._mcp_path = ""
                        self._service = None

            self._worker = threading.Thread(target=worker, daemon=True)
            self._worker.start()
            return {"ok": True, **self.status()}

    def _stop_worker(self, *, keep_tunnel: bool = False) -> dict:
        with self._lock:
            worker = self._worker
            stop_event = self._stop_event
            svc = self._service
            if worker is not None and worker.is_alive():
                self._lifecycle = "stopping"
                if stop_event is not None:
                    stop_event.set()
                if svc is not None:
                    svc.should_exit = True
        if worker is not None and worker.is_alive():
            worker.join(timeout=8)
        still_alive = worker is not None and worker.is_alive()
        tunnel_to_stop = None
        with self._lock:
            if not keep_tunnel and self._tunnel_proc is not None:
                tunnel_to_stop = self._tunnel_proc
                self._tunnel_proc = None
                self._tunnel_origin = ""
                self._tunnel_key = None
            if not still_alive:
                self._lifecycle = "stopped"
                self._origin = ""
                self._mcp_path = ""
                self._service = None
                if not keep_tunnel:
                    self._error = ""
        if tunnel_to_stop is not None:
            from .cli import stop_tunnel_process

            stop_tunnel_process(tunnel_to_stop)
        if still_alive:
            return {
                **self.status(),
                "ok": False,
                "error": t("desktop.service_still_stopping", directory=self.directory),
            }
        return {"ok": True, **self.status()}

    def stop(self) -> dict:
        return self._stop_worker(keep_tunnel=False)

    def restart(self, config: dict | None = None) -> dict:
        with self._lock:
            next_prefs = sanitize_desktop_prefs({**self._current_prefs(), **(config or {})})
            keep = next_prefs["mode"] == "tunnel" and self._tunnel_proc is not None and self._tunnel_proc.poll() is None
        stopped = self._stop_worker(keep_tunnel=keep)
        if not stopped.get("ok"):
            return stopped
        return self.start(config)

    def reconnect_tunnel(self) -> dict:
        with self._lock:
            running = (
                self._worker is not None
                and self._worker.is_alive()
                and self._lifecycle in ("running", "starting")
            )
            if not running:
                return {**self.status(), "ok": False, "error": "Service is not running."}
            if self._active_mode != "tunnel":
                return {**self.status(), "ok": False, "error": "Tunnel reconnect is only available in tunnel mode."}
            is_named = bool(getattr(self, "_active_named_tunnel", False))
            reconnect_event = self._reconnect_event
            tunnel_proc = self._tunnel_proc
        if is_named:
            if reconnect_event is not None:
                reconnect_event.set()
            elif tunnel_proc is not None:
                from .cli import stop_tunnel_process

                stop_tunnel_process(tunnel_proc)
            else:
                return {**self.status(), "ok": False, "error": "No active tunnel handle to reconnect."}
            return {**self.status(), "ok": True, "reconnecting": True, "tunnelType": "named"}
        if not self._reconnect_lock.acquire(blocking=False):
            return {**self.status(), "ok": False, "error": "Tunnel reconnect already in progress."}
        try:
            stopped = self._stop_worker(keep_tunnel=False)
            if not stopped.get("ok"):
                return stopped
            res = self.start()
            return {**res, "reconnecting": bool(res.get("ok")), "tunnelType": "quick"}
        finally:
            self._reconnect_lock.release()

    @staticmethod
    def _restore_secret_file(secret_path: Path, had_secret: bool, previous_bytes: bytes | None) -> None:
        try:
            if had_secret and previous_bytes is not None:
                try:
                    parsed = json.loads(previous_bytes.decode("utf-8"))
                    write_json(secret_path, parsed)
                except (ValueError, UnicodeDecodeError):
                    tmp = secret_path.with_suffix(".tmp")
                    tmp.write_bytes(previous_bytes)
                    os.replace(tmp, secret_path)
            else:
                secret_path.unlink(missing_ok=True)
        except OSError:
            pass

    def rotate_secret(self) -> dict:
        secret_path = self.directory / "secret_url.json"
        had_secret = secret_path.is_file()
        previous_bytes = secret_path.read_bytes() if had_secret else None
        with self._lock:
            should_restart = (
                self._worker is not None
                and self._worker.is_alive()
                and self._active_auth == "secret-url"
            )
        ensure_secret_url_token(self.directory, rotate=True)
        if should_restart:
            try:
                res = self.restart()
            except BaseException:
                self._restore_secret_file(secret_path, had_secret, previous_bytes)
                raise
            if not res.get("ok"):
                self._restore_secret_file(secret_path, had_secret, previous_bytes)
            return res
        return {"ok": True, **self.status()}


class BackgroundOpCache:
    """Unified non-blocking background poll/refresh cache with per-op TTL, versioning, and invalidation."""

    def __init__(self, dispatch_fn, *, ttls: dict[str, float] | None = None, error_factory=None) -> None:
        self._dispatch = dispatch_fn
        self._ttls: dict[str, float] = {k: max(0.0, float(v)) for k, v in (ttls or {}).items()}
        self._error_factory = error_factory or native_host.error
        self._lock = threading.Lock()
        self._slots: dict[str, dict] = {}

    def _slot_locked(self, op: str) -> dict:
        return self._slots.setdefault(
            op,
            {"pending": False, "snapshot": None, "error": None, "updated_at": 0.0, "version": 0, "run_id": 0},
        )

    def request(
        self,
        op: str,
        inner_request: dict,
        *,
        refresh: bool,
        force: bool = False,
        ttl_sec: float | None = None,
        thread_name: str | None = None,
    ) -> dict:
        ttl = self._ttls.get(op, 0.0) if ttl_sec is None else max(0.0, float(ttl_sec))
        with self._lock:
            slot = self._slot_locked(op)
            fresh = ttl > 0.0 and slot["snapshot"] is not None and (time.monotonic() - slot["updated_at"]) < ttl
            if refresh and not slot["pending"] and (force or not fresh):
                slot["pending"] = True
                slot["error"] = None
                slot["run_id"] += 1
                run_id, version = slot["run_id"], slot["version"]
                try:
                    threading.Thread(
                        target=self._collect,
                        args=(op, dict(inner_request), run_id, version),
                        name=thread_name or f"desktop-bg-{op}",
                        daemon=True,
                    ).start()
                except RuntimeError:
                    slot["pending"] = False
                    raise
            if not slot["pending"] and slot["error"] is not None:
                return slot["error"]
            snapshot = slot["snapshot"] if refresh or not slot["pending"] else None
            return {
                "v": 1,
                "ok": True,
                "data": {"pending": slot["pending"], "snapshot": snapshot, "version": slot["version"]},
            }

    def invalidate(self, op: str, *, snapshot: dict | None = None) -> int:
        with self._lock:
            slot = self._slot_locked(op)
            slot["version"] += 1
            slot["snapshot"] = snapshot
            slot["error"] = None
            slot["pending"] = False
            slot["updated_at"] = time.monotonic() if snapshot is not None else 0.0
            return slot["version"]

    def _collect(self, op: str, inner_request: dict, run_id: int, version: int) -> None:
        try:
            reply = self._dispatch(inner_request)
        except Exception:
            logger.exception("Failed to collect desktop background op %s", op)
            reply = self._error_factory("unavailable", f"{op} unavailable")
        with self._lock:
            slot = self._slots.get(op)
            if slot is None:
                return
            if slot["run_id"] == run_id:
                slot["pending"] = False
            if slot["run_id"] != run_id or slot["version"] != version:
                return
            if reply.get("ok"):
                slot["snapshot"] = reply.get("data")
                slot["updated_at"] = time.monotonic()
                slot["version"] += 1
            slot["error"] = None if reply.get("ok") else reply


class DesktopBridgeApi:
    """暴露给 pywebview 前端的同进程安全桥接对象。"""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        managed_state: dict | None = None,
        controller: ServiceController | None = None,
        skill_dir: Path | None = None,
    ):
        self._directory = directory
        self._managed_state = managed_state if managed_state is not None else {}
        self._controller = controller
        self._skill_dir = skill_dir if skill_dir is not None else resolve_skill_dir()
        self._window = None
        self._user_pinned = False
        self._hud_hooks: dict = {}
        self._bg_cache = BackgroundOpCache(
            lambda req: native_host.dispatch(req, directory=self._directory),
            ttls={"hub.status": self._HUB_STATUS_TTL},
        )

    def attach_window(self, window) -> None:
        self._window = window

    def attach_hud_hooks(self, hooks: dict) -> None:
        self._hud_hooks = dict(hooks or {})

    def open_console_memory(self, project_id="", locate=None) -> dict:
        try:
            self._hud_hooks["show_console"]()
            if self._window is not None:
                arg = json.dumps(str(project_id or ""), ensure_ascii=True)
                target = json.dumps(locate, ensure_ascii=True)
                self._window.evaluate_js(
                    f"window.__geminiBridgeDesktopFocusMemory && window.__geminiBridgeDesktopFocusMemory({arg}, {target})"
                )
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_hud(self) -> dict:
        fn = self._hud_hooks.get("open")
        return fn() if callable(fn) else {"ok": False, "error": "伴随侧窗未初始化"}

    def close_hud(self) -> dict:
        fn = self._hud_hooks.get("close")
        return fn() if callable(fn) else {"ok": True}

    def hud_set_dock(self, enabled: bool) -> dict:
        fn = self._hud_hooks.get("set_dock")
        return fn(bool(enabled)) if callable(fn) else {"ok": False, "supported": False, "enabled": False}

    def hud_set_follow_minimize(self, enabled: bool) -> dict:
        fn = self._hud_hooks.get("set_follow_minimize")
        return fn(bool(enabled)) if callable(fn) else {"ok": False, "followMinimize": False}

    def hud_arrange_3_1(self) -> dict:
        fn = self._hud_hooks.get("arrange_3_1")
        return fn() if callable(fn) else {"ok": False, "error": "当前环境不支持 3:1 排版"}

    def hud_dock_status(self) -> dict:
        fn = self._hud_hooks.get("dock_status")
        return fn() if callable(fn) else {"supported": False, "enabled": False, "target": None}

    def hud_resize(self, width: int) -> dict:
        fn = self._hud_hooks.get("resize")
        return fn(int(width)) if callable(fn) else {"ok": False}

    def hud_state(self) -> dict:
        fn = self._hud_hooks.get("state")
        return fn() if callable(fn) else {"open": False, "minimized": False, "dockEnabled": True, "followMinimize": True}

    def open_task_detail(self, task_id: str = "") -> dict:
        fn = self._hud_hooks.get("open_task_detail")
        return fn(str(task_id or "")) if callable(fn) else {"ok": False, "error": "任务详情窗口未初始化"}

    def open_archive_viewer(self) -> dict:
        fn = self._hud_hooks.get("open_archive_viewer")
        return fn() if callable(fn) else {"ok": False, "error": "归档窗口未初始化"}

    def open_plan_detail(self, plan_id: str = "") -> dict:
        fn = self._hud_hooks.get("open_plan_detail")
        return fn(str(plan_id or "")) if callable(fn) else {"ok": False, "error": "规划详情窗口未初始化"}

    def open_project_folder(self, project_id: str = "") -> dict:
        res = self.dispatch({"v": 1, "op": "hud.open_project_folder", "projectId": str(project_id or "")})
        if res.get("ok"):
            return {"ok": True, **(res.get("data") or {})}
        err = res.get("error") or {}
        return {"ok": False, "error": err.get("message") or "无法打开项目目录"}

    @property
    def directory(self) -> Path:
        return self._directory if self._directory is not None else state_dir()

    @property
    def user_pinned(self) -> bool:
        return self._user_pinned

    _BACKGROUND_OPS = frozenset({
        "multi_engine.config.get",
        "multi_engine.models.list",
        "env.cli_check",
    })
    _HUB_STATUS_TTL = 5.0

    def dispatch(self, request: dict) -> dict:
        """Forward native operations and support non-blocking background probes for the desktop panel."""
        if (
            isinstance(request, dict)
            and type(request.get("v")) is int
            and request["v"] == 1
            and request.get("background") in ("refresh", "poll")
        ):
            op = request.get("op")
            if op == "hub.status":
                return self._hub_status(request["background"] == "refresh", force=request.get("force") is True)
            if op in self._BACKGROUND_OPS:
                inner = {k: v for k, v in request.items() if k != "background"}
                return self._bg_cache.request(op, inner, refresh=request["background"] == "refresh")
        reply = native_host.dispatch(request, directory=self._directory)
        if isinstance(request, dict) and reply.get("ok"):
            op = request.get("op")
            data = reply.get("data") if isinstance(reply.get("data"), dict) else {}
            if (
                (isinstance(op, str) and op.startswith("memory.") and op not in (
                    "memory.overview", "memory.timeline", "memory.day", "memory.detail", "memory.backfill.status",
                ))
                or (op == "hud.ai_summary" and request.get("scope") == "card" and request.get("mode") != "view")
                or op in ("hud.card.star", "hud.card.note")
            ) and data.get("ok") is not False and not data.get("cached"):
                self._notify_state_changed("memory")
            if op == "tasks.clear":
                notify = self._hud_hooks.get("notify_state_change")
                if callable(notify):
                    notify({"reason": "state"})
            if op in ("hub.import", "hub.upsert", "hub.toggle", "hub.remove", "hub.probe"):
                status = reply["data"].get("status") if request.get("summaryOnly") is True else None
                self._bg_cache.invalidate("hub.status", snapshot=status)
        return reply

    def _hub_status(self, refresh: bool, *, force: bool = False) -> dict:
        return self._bg_cache.request(
            "hub.status",
            {"v": 1, "op": "hub.status", "summaryOnly": True},
            refresh=refresh,
            force=force,
            ttl_sec=self._HUB_STATUS_TTL,
            thread_name="desktop-hub-status",
        )

    def get_desktop_info(self) -> dict:
        directory = self.directory
        runtime = read_json(directory / "runtime.json", {})
        if self._controller is not None:
            st = self._controller.status()
            origin = st["origin"] or runtime.get("origin") or ""
            mcp_path = st["mcpPath"] or runtime.get("mcpPath") or ("/mcp" if origin else "")
            auth_mode = runtime.get("authMode") or st["authMode"]
            return {
                "origin": origin,
                "mcpPath": mcp_path,
                "mcpEndpoint": f"{origin}{mcp_path}" if (origin and mcp_path) else "",
                "authMode": auth_mode,
                "mode": st["mode"],
                "lifecycle": st["lifecycle"],
                "prefs": st["prefs"],
                "canControlService": True,
                "pendingLinks": count_pending_links(directory) if auth_mode == "oauth" else 0,
                "alwaysOnTop": self._user_pinned,
                "skillDir": str(self._skill_dir) if self._skill_dir else "",
                "startupError": st["error"],
                "tunnelWarning": st.get("tunnelWarning") or "",
                "managedService": True,
            }
        origin = runtime.get("origin") or self._managed_state.get("origin") or ""
        mcp_path = runtime.get("mcpPath") or ("/mcp" if origin else "")
        auth_mode = runtime.get("authMode") or "oauth"
        prefs = load_desktop_prefs(directory)
        return {
            "origin": origin,
            "mcpPath": mcp_path,
            "mcpEndpoint": f"{origin}{mcp_path}" if (origin and mcp_path) else "",
            "authMode": auth_mode,
            "mode": prefs["mode"],
            "lifecycle": "running" if origin else "stopped",
            "prefs": prefs,
            "canControlService": False,
            "pendingLinks": count_pending_links(directory) if auth_mode == "oauth" else 0,
            "alwaysOnTop": self._user_pinned,
            "skillDir": str(self._skill_dir) if self._skill_dir else "",
            "startupError": self._managed_state.get("error") or "",
            "tunnelWarning": self._managed_state.get("tunnelWarning") or "",
            "managedService": bool(self._managed_state.get("managed", False)),
        }

    def start_service(self, config: dict | None = None) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.start(config)

    def stop_service(self) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.stop()

    def restart_service(self, config: dict | None = None) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.restart(config)

    def reconnect_tunnel(self) -> dict:
        if self._controller is None:
            return {"ok": False, "error": t("desktop.standalone_mode", directory=self.directory)}
        return self._controller.reconnect_tunnel()

    def rotate_secret_url(self) -> dict:
        directory = self.directory
        if self._controller is not None:
            res = self._controller.rotate_secret()
            if res.get("ok"):
                return {"ok": True, "message": t("desktop.secret_rotated", directory=directory), **res}
            return {"ok": False, **res}
        ensure_secret_url_token(directory, rotate=True)
        return {"ok": True, "message": t("desktop.secret_rotated_after_restart", directory=directory)}

    def approve_link(self, raw_code: str) -> dict:
        directory = self.directory
        code = extract_approval_code(raw_code)
        if not code:
            return {"ok": False, "error": t("desktop.pairing_code_missing", directory=directory)}
        runtime = read_json(directory / "runtime.json", {})
        if not runtime or not runtime.get("origin"):
            return {"ok": False, "error": t("desktop.pairing_service_unavailable", directory=directory)}
        auth = OwnerAuth(directory / "owner.sqlite3", runtime["origin"], "registered project permissions")
        if not auth.approve(code):
            return {"ok": False, "error": t("desktop.pairing_code_invalid", directory=directory)}
        return {"ok": True, "message": t("desktop.pairing_approved", directory=directory)}

    def _notify_state_changed(self, reason: str = "state") -> None:
        fn = self._hud_hooks.get("notify_state_change")
        if callable(fn):
            try:
                fn({"reason": reason})
            except Exception:
                pass

    def add_folder_path(self, folder_path: str) -> dict:
        """将指定目录加入工作区白名单（服务在线时热添加，离线时直接写入配置）。"""
        directory = self.directory
        cleaned = (folder_path or "").strip()
        if not cleaned:
            return {"ok": False, "error": t("desktop.no_folder_selected", directory=directory)}
        # 优先尝试通过运行中的控制面热添加（无需重启服务）
        reply = self.dispatch({"v": 1, "op": "projects.add", "path": cleaned})
        if reply.get("ok"):
            data = reply.get("data") or {}
            self._notify_state_changed("projects")
            return {
                "ok": True,
                "projectId": data.get("projectId") or data.get("id") or Path(cleaned).name,
                "path": cleaned,
            }
        # 服务离线时回退到直接修改 projects.json
        error = reply.get("error", {})
        if error.get("code") == "unavailable":
            from .cli import edit_projects

            args = SimpleNamespace(
                command="add",
                path=Path(cleaned),
                name=None,
                default=False,
                replace=False,
                tasks_file=None,
            )
            try:
                with state_lock(directory):
                    project_id = edit_projects(directory, args)
                self._notify_state_changed("projects")
                return {"ok": True, "projectId": project_id, "path": cleaned}
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": t("desktop.add_folder_error", directory=directory, detail=exc)}
        return {"ok": False, "error": error.get("message") or t("desktop.add_folder_failed", directory=directory)}

    def remove_project(self, project_id: str) -> dict:
        """从工作区白名单移除指定项目（不删除磁盘文件；离线时直接更新 projects.json）。"""
        directory = self.directory
        cleaned = (project_id or "").strip()
        if not cleaned:
            return {"ok": False, "error": t("desktop.no_workspace_selected", directory=directory)}
        reply = self.dispatch({"v": 1, "op": "projects.remove", "projectId": cleaned})
        if reply.get("ok"):
            self._notify_state_changed("projects")
            return {"ok": True, **(reply.get("data") or {})}
        error = reply.get("error", {})
        if error.get("code") == "unavailable":
            from .cli import config as read_projects_config, edit_projects

            args = SimpleNamespace(command="remove", name=cleaned)
            try:
                with state_lock(directory):
                    edit_projects(directory, args)
                    latest = read_projects_config(directory)
                self._notify_state_changed("projects")
                return {
                    "ok": True,
                    "removedId": cleaned,
                    "defaultProjectId": latest.get("default"),
                    "projectsCount": len(latest.get("projects") or {}),
                }
            except (ValueError, OSError) as exc:
                return {"ok": False, "error": t("desktop.remove_workspace_error", directory=directory, detail=exc)}
        return {"ok": False, "error": error.get("message") or t("desktop.remove_workspace_failed", directory=directory)}

    def pick_folder_and_add(self) -> dict:
        if self._window is None:
            return {"ok": False, "error": t("desktop.window_not_ready", directory=self.directory)}
        if sys.platform == "darwin":
            from .path_reveal import RevealError, pick_directory, picker_available

            if picker_available():
                try:
                    picked = pick_directory(directory=self.directory)
                except RevealError as exc:
                    return {"ok": False, "error": str(exc)}
                if picked["cancelled"]:
                    return {"ok": False, "cancelled": True}
                return self.add_folder_path(picked["path"])
        import webview  # type: ignore

        dialog_type = getattr(webview, "FileDialog", None)
        mode = dialog_type.FOLDER if dialog_type is not None else webview.FOLDER_DIALOG
        selected = self._window.create_file_dialog(mode)
        if not selected:
            return {"ok": False, "cancelled": True}
        folder = selected[0] if isinstance(selected, (list, tuple)) else str(selected)
        return self.add_folder_path(folder)

    def copy_text(self, text: str) -> dict:
        ok = copy_to_clipboard(text)
        return {"ok": ok}

    def reveal_path(self, path: str) -> dict:
        from .path_reveal import RevealError, show_target

        if not isinstance(path, str) or not path.strip() or any(ord(ch) < 32 for ch in path):
            return {"ok": False, "error": t("reveal.invalid_path", directory=self.directory)}
        try:
            candidate = Path(path)
            if path.startswith(("\\", "//")) or (candidate.anchor and not candidate.is_absolute()):
                return {"ok": False, "error": t("reveal.local_only", directory=self.directory)}
            target = (self.directory / candidate).resolve(strict=True)
            is_directory = target.is_dir()
            if not is_directory and not target.is_file():
                return {"ok": False, "error": t("reveal.regular_only", directory=self.directory)}
            show_target({"path": str(target), "kind": "directory" if is_directory else "file"}, directory=self.directory)
        except RevealError as exc:
            return {"ok": False, "error": str(exc)}
        except (FileNotFoundError, NotADirectoryError):
            return {"ok": False, "error": t("reveal.not_found", directory=self.directory)}
        except (OSError, ValueError, RuntimeError, ImportError):
            return {"ok": False, "error": t("reveal.inaccessible", directory=self.directory)}
        return {"ok": True}

    def retry_bubble_summary(self, job_id: str, target: str = "reply", text: str = "") -> dict:
        import asyncio
        from .gembridge_ext.multi_engine.hud_summarizer import HudSummarizer

        try:
            return asyncio.run(HudSummarizer(self.directory).retry_summary(job_id, target, text))
        except Exception as exc:
            return {"ok": False, "error": str(exc) or "AI 总结失败"}

    def get_desktop_notify(self) -> dict:
        prefs = load_desktop_prefs(self.directory)
        return {"ok": True, "enabled": bool(prefs.get("desktopNotify", True))}

    def set_desktop_notify(self, enabled: bool) -> dict:
        saved = update_desktop_pref(self.directory, "desktopNotify", bool(enabled))
        return {"ok": True, "enabled": bool(saved.get("desktopNotify", True))}

    def get_console_settings(self) -> dict:
        prefs = load_desktop_prefs(self.directory)
        return {
            "ok": True,
            "hudMaxItems": int(prefs.get("hudMaxItems", DEFAULT_HUD_MAX_ITEMS)),
            "checkpointMaxCount": int(prefs.get("checkpointMaxCount", DEFAULT_CHECKPOINT_MAX_COUNT)),
            "hudMaxSplitRatio": str(prefs.get("hudMaxSplitRatio") or DEFAULT_HUD_SPLIT_RATIO),
            "hudSplitRatioOptions": list(HUD_SPLIT_RATIOS),
            "skipSessionTicket": bool(prefs.get("skipSessionTicket", False)),
            "theme": prefs["theme"],
            "autoMentionPillVisible": bool(prefs.get("autoMentionPillVisible", True)),
            "autoMentionAllChats": bool(prefs.get("autoMentionAllChats", False)),
            "autoMentionPrefix": str(prefs.get("autoMentionPrefix") or "ArcPilot"),
            "taskDetailFileFilter": dict(prefs.get("taskDetailFileFilter") or {"prod": True, "test": True}),
            "taskDetailDiffMode": str(prefs.get("taskDetailDiffMode") or "unified"),
            "animationPrefs": dict(prefs.get("animationPrefs") or DEFAULT_DESKTOP_PREFS["animationPrefs"]),
        }

    def save_console_settings(self, settings: dict | None = None) -> dict:
        src = settings if isinstance(settings, dict) else {}
        saved = update_desktop_prefs(self.directory, src, allowed_keys=CONSOLE_SETTING_KEYS)
        fn = self._hud_hooks.get("set_max_split_ratio")
        if "hudMaxSplitRatio" in src and callable(fn):
            try:
                fn(str(saved.get("hudMaxSplitRatio") or DEFAULT_HUD_SPLIT_RATIO))
            except Exception:
                pass
        am_fn = self._hud_hooks.get("apply_auto_mention_settings")
        if any(k in src for k in ("autoMentionPillVisible", "autoMentionAllChats", "autoMentionPrefix")) and callable(am_fn):
            try:
                am_fn(saved)
            except Exception:
                pass
        return {
            "ok": True,
            "hudMaxItems": int(saved.get("hudMaxItems", DEFAULT_HUD_MAX_ITEMS)),
            "checkpointMaxCount": int(saved.get("checkpointMaxCount", DEFAULT_CHECKPOINT_MAX_COUNT)),
            "hudMaxSplitRatio": str(saved.get("hudMaxSplitRatio") or DEFAULT_HUD_SPLIT_RATIO),
            "hudSplitRatioOptions": list(HUD_SPLIT_RATIOS),
            "skipSessionTicket": bool(saved.get("skipSessionTicket", False)),
            "theme": saved["theme"],
            "autoMentionPillVisible": bool(saved.get("autoMentionPillVisible", True)),
            "autoMentionAllChats": bool(saved.get("autoMentionAllChats", False)),
            "autoMentionPrefix": str(saved.get("autoMentionPrefix") or "ArcPilot"),
            "taskDetailFileFilter": dict(saved.get("taskDetailFileFilter") or {"prod": True, "test": True}),
            "taskDetailDiffMode": str(saved.get("taskDetailDiffMode") or "unified"),
            "animationPrefs": dict(saved.get("animationPrefs") or DEFAULT_DESKTOP_PREFS["animationPrefs"]),
        }

    def set_always_on_top(self, enabled: bool) -> dict:
        target = bool(enabled)
        if self._window is not None:
            if not set_window_on_top(self._window, target):
                return {
                    "ok": False,
                    "alwaysOnTop": self._user_pinned,
                    "error": t("desktop.toggle_pin_failed", directory=self.directory),
                }
        self._user_pinned = target
        return {"ok": True, "alwaysOnTop": self._user_pinned}

    def open_skill_folder(self) -> dict:
        if not self._skill_dir or not self._skill_dir.is_dir():
            return {"ok": False, "error": t("desktop.missing_skill_folder", directory=self.directory)}
        try:
            if sys.platform == "win32":
                os.startfile(str(self._skill_dir))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(self._skill_dir)])
            else:
                subprocess.Popen(["xdg-open", str(self._skill_dir)])
            return {"ok": True, "path": str(self._skill_dir)}
        except OSError as exc:
            return {"ok": False, "error": t("desktop.open_skill_folder_error", directory=self.directory, detail=exc)}


@functools.lru_cache(maxsize=1)
def _win32_kernel32():
    import ctypes
    from ctypes import wintypes

    dll = ctypes.WinDLL("kernel32", use_last_error=True)
    dll.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    dll.CreateMutexW.restype = wintypes.HANDLE
    dll.CloseHandle.argtypes = (wintypes.HANDLE,)
    dll.CloseHandle.restype = wintypes.BOOL
    return dll


@functools.lru_cache(maxsize=1)
def _win32_user32():
    import ctypes
    from ctypes import wintypes

    dll = ctypes.WinDLL("user32", use_last_error=True)
    dll.SetWindowPos.argtypes = (
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    dll.SetWindowPos.restype = wintypes.BOOL
    return dll


@functools.lru_cache(maxsize=1)
def _win32_shell32():
    import ctypes
    from ctypes import wintypes

    dll = ctypes.WinDLL("shell32", use_last_error=True)
    dll.SetCurrentProcessExplicitAppUserModelID.argtypes = (wintypes.LPCWSTR,)
    dll.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
    return dll


class SingleInstanceGuard:
    """防止桌面伴侣重复启动多份互相抢锁（Windows 用命名互斥锁，POSIX 用 fcntl.flock），重复启动时自动唤起已有窗口。"""

    def __init__(self, directory: Path):
        self.directory = directory
        self.wakeup_file = directory / "desktop_wakeup"
        self.lock_file = directory / "desktop.lock"
        self._handle = None
        self._lock_fh = None
        self.acquired = False

    def acquire(self) -> bool:
        if sys.platform != "win32":
            import fcntl

            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fh = self.lock_file.open("a", encoding="utf-8")
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                fh.close()
                self.acquired = False
                return False
            except OSError:
                fh.close()
                raise
            self._lock_fh = fh
            self.acquired = True
            return True
        import ctypes
        import hashlib

        tag = hashlib.sha256(str(self.directory.resolve()).lower().encode("utf-8")).hexdigest()[:16]
        mutex_name = f"Local\\GeminiBridgeDesktopApp_{tag}"
        kernel32 = _win32_kernel32()
        ctypes.set_last_error(0)
        handle = kernel32.CreateMutexW(None, False, mutex_name)
        last_err = ctypes.get_last_error()
        ERROR_ALREADY_EXISTS = 183
        if not handle:
            self.acquired = False
            return False
        if last_err == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            self.acquired = False
            return False
        self._handle = handle
        self.acquired = True
        return True

    def signal_existing(self) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.wakeup_file.write_text(str(time.time()), encoding="utf-8")
        except OSError:
            pass

    def release(self) -> None:
        if self._lock_fh is not None:
            try:
                import fcntl

                fcntl.flock(self._lock_fh, fcntl.LOCK_UN)
            except Exception:
                pass
            try:
                self._lock_fh.close()
            except Exception:
                pass
            self._lock_fh = None
        if self._handle and sys.platform == "win32":
            try:
                _win32_kernel32().CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        self.acquired = False


class StateBroadcastCoalescer:
    """Non-blocking per-window coalescing JS dispatcher so a slow window never stalls other windows or polling."""

    def __init__(
        self,
        collect_targets,
        *,
        exiting: threading.Event | None = None,
    ):
        self._collect_targets = collect_targets
        self._exiting = exiting or threading.Event()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._slots: dict[int, dict[str, object]] = {}
        self._executor: ThreadPoolExecutor | None = None

    @staticmethod
    def _merge_payload(prev: dict | None, incoming: dict) -> dict:
        if prev is None:
            return dict(incoming)
        p_raw = prev.get("reasons") if isinstance(prev.get("reasons"), list) else ([prev["reason"]] if prev.get("reason") else [])
        n_raw = incoming.get("reasons") if isinstance(incoming.get("reasons"), list) else ([incoming["reason"]] if incoming.get("reason") else [])
        p_reasons = [str(r) for r in p_raw if r]
        n_reasons = [str(r) for r in n_raw if r]
        reasons = list(dict.fromkeys([*p_reasons, *n_reasons]))
        merged = dict(incoming)
        if reasons:
            merged["reasons"] = reasons
        prev_is_quota, in_is_quota = "quota" in p_reasons, "quota" in n_reasons
        if prev_is_quota or in_is_quota:
            merged["reason"] = "quota"
            p_eng = str(prev.get("engine") or "").strip().lower() if prev_is_quota else ""
            n_eng = str(incoming.get("engine") or "").strip().lower() if in_is_quota else ""
            if (prev_is_quota and not p_eng) or (in_is_quota and not n_eng) or (p_eng and n_eng and p_eng != n_eng):
                merged.pop("engine", None)
            elif n_eng or p_eng:
                merged["engine"] = n_eng or p_eng
        return merged

    def submit(self, payload: dict) -> None:
        if self._exiting.is_set() or self._stop.is_set():
            return
        try:
            targets = list(self._collect_targets() or ())
        except Exception:
            targets = []
        if not targets:
            return
        incoming = payload or {"reason": "state"}
        to_schedule: list[int] = []
        with self._lock:
            if self._exiting.is_set() or self._stop.is_set():
                return
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="gb-js-push")
            active_keys: set[int] = set()
            for win in targets:
                key = id(win)
                active_keys.add(key)
                slot = self._slots.get(key)
                if slot is None:
                    slot = {"win": win, "pending": None, "in_flight": False}
                    self._slots[key] = slot
                else:
                    slot["win"] = win
                slot["pending"] = self._merge_payload(slot["pending"], incoming)
                if not slot["in_flight"]:
                    slot["in_flight"] = True
                    to_schedule.append(key)
            for stale_key in [k for k, s in self._slots.items() if k not in active_keys and not s["in_flight"] and s["pending"] is None]:
                self._slots.pop(stale_key, None)
            executor = self._executor
        for key in to_schedule:
            try:
                executor.submit(self._drain_window, key)
            except RuntimeError:
                with self._lock:
                    slot = self._slots.get(key)
                    if slot is not None:
                        slot["in_flight"] = False

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for slot in self._slots.values():
                slot["pending"] = None
            self._slots.clear()
            executor = self._executor
            self._executor = None
        if executor is not None:
            try:
                executor.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass

    def _drain_window(self, key: int) -> None:
        while True:
            with self._lock:
                slot = self._slots.get(key)
                if slot is None or self._stop.is_set() or self._exiting.is_set() or slot["pending"] is None:
                    if slot is not None:
                        slot["in_flight"] = False
                        if self._stop.is_set() or self._exiting.is_set():
                            self._slots.pop(key, None)
                    return
                payload = slot["pending"]
                slot["pending"] = None
                win = slot["win"]
            payload_json = json.dumps(payload, ensure_ascii=False)
            js = (
                f"(window.__gbOnStateChanged ? window.__gbOnStateChanged({payload_json})"
                " : (window.__gbRefreshArchive && window.__gbRefreshArchive()))"
            )
            try:
                win.evaluate_js(js)
            except Exception as exc:
                logger.debug("State broadcast evaluate_js failed: %s", exc)


class ApprovalWatcher:
    """后台监测本地待审批队列、状态变更与单实例唤醒信号，及时推送前端刷新并自动唤起待审批窗口。"""

    def __init__(self, directory: Path, on_new_pending, on_all_cleared, *,
                 on_wakeup=None, on_tick=None, on_state_change=None, interval: float = 0.35):
        self.directory = directory
        self.on_new_pending = on_new_pending
        self.on_all_cleared = on_all_cleared
        self.on_wakeup = on_wakeup
        self.on_tick = on_tick
        self.on_state_change = on_state_change
        self.interval = interval
        self._stop = threading.Event()
        self._seen_pending: set[str] = set()
        self._had_pending = False
        self._last_state_sig: tuple | None = None
        self._last_memory_sig = None
        self._last_usage_id: int | None = None
        self._last_quota_mtime: int | None = None
        self._last_proj_mtime: int | None = None
        self._last_data_version: int | None = None
        self._last_active_calls: int = 0
        self._idle_rounds: int = 0
        self._current_interval: float = interval
        self._ro_conn: sqlite3.Connection | None = None
        self._ro_conn_key: tuple[int, int] | None = None
        self._conn_lock = threading.Lock()
        self._last_tick_ts: float = 0.0
        self._wakeup_warn_until: float = 0.0
        self._thread: threading.Thread | None = None

    @property
    def active_calls_count(self) -> int:
        return int(self._last_active_calls)

    @property
    def has_pending_approvals(self) -> bool:
        return bool(self._had_pending)

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._close_ro_conn()
        self._thread = None

    def __del__(self) -> None:
        try:
            self._close_ro_conn()
        except Exception:
            pass

    def _close_ro_conn(self) -> None:
        with self._conn_lock:
            self._close_ro_conn_locked()

    def _close_ro_conn_locked(self) -> None:
        conn = self._ro_conn
        if conn is None:
            self._ro_conn_key = None
            self._last_data_version = None
            return
        try:
            conn.close()
        except Exception:
            return
        self._ro_conn = None
        self._ro_conn_key = None
        self._last_data_version = None

    def _get_ro_conn_locked(self, db_path: Path) -> sqlite3.Connection:
        st = db_path.stat()
        file_key = (int(st.st_dev), int(st.st_ino))
        if self._ro_conn is not None and self._ro_conn_key == file_key:
            return self._ro_conn
        self._close_ro_conn_locked()
        conn = sqlite3.connect(
            Path(db_path).resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=1.0,
            check_same_thread=False,
        )
        conn.execute("PRAGMA busy_timeout=1000")
        self._ro_conn = conn
        self._ro_conn_key = file_key
        return conn

    def _update_backoff(self, *, changed: bool, active: bool) -> None:
        if changed or active:
            self._idle_rounds = 0
            self._current_interval = self.interval
        else:
            self._idle_rounds += 1
            if self._idle_rounds >= 10:
                self._current_interval = min(1.5, max(self.interval, 1.5))

    def _poll_memory(self) -> bool:
        if self.on_state_change is None:
            return False
        from .gembridge_ext.project_memory_distiller import digests_state_sig
        previous = self._last_memory_sig
        self._last_memory_sig = digests_state_sig(self.directory)
        if previous is None or previous == self._last_memory_sig:
            return False
        self._update_backoff(changed=True, active=False)
        try:
            self.on_state_change({"reason": "memory"})
        except Exception:
            pass
        return True

    def _read_usage_state(self, conn: sqlite3.Connection) -> tuple[int, list[str]]:
        try:
            u_row = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM engine_usage_records").fetchone()
            usage_id = int(u_row[0] or 0) if u_row else 0
        except sqlite3.Error:
            usage_id = 0
        usage_engines: list[str] = []
        if self._last_usage_id is not None and usage_id > self._last_usage_id:
            try:
                u_rows = conn.execute(
                    "SELECT DISTINCT LOWER(TRIM(COALESCE(engine, ''))) "
                    "FROM engine_usage_records WHERE rowid > ?",
                    (self._last_usage_id,),
                ).fetchall()
                usage_engines = [str(r[0]) for r in u_rows if r and r[0] and str(r[0]) != "copilot_web"]
            except sqlite3.Error:
                usage_engines = []
        return usage_id, usage_engines

    def poll_once(self) -> set[str]:
        db_path = self.directory / "control.sqlite3"
        state_sig: tuple | None = None
        usage_id: int = 0
        usage_engines: list[str] = []
        changed = self._poll_memory()
        proj_path = self.directory / "projects.json"
        try:
            proj_mtime = proj_path.stat().st_mtime_ns if proj_path.is_file() else 0
        except OSError:
            proj_mtime = 0
        from .gembridge_ext.multi_engine.common import QUOTA_CACHE_FILENAME
        from .gembridge_ext.chat_transcripts import get_chat_revision
        quota_path = self.directory / QUOTA_CACHE_FILENAME
        try:
            quota_mtime = quota_path.stat().st_mtime_ns if quota_path.is_file() else 0
        except OSError:
            quota_mtime = 0
        chat_sig: int | None
        try:
            chat_sig = get_chat_revision(self.directory)
        except Exception:
            chat_sig = None
        if not db_path.is_file():
            self._close_ro_conn()
            current: set[str] = set()
        else:
            try:
                from .gembridge_ext.hub_hud_ops import read_hud_rev, read_sqlite_data_version
                from .gembridge_ext.live_file_index import files_rev
                from .gembridge_ext.plan_gate import get_waiting_plan_id
                file_revision = files_rev()
                waiting_plan_id = get_waiting_plan_id()
                now_ts = time.time()
                with self._conn_lock:
                    conn = self._get_ro_conn_locked(db_path)
                    data_version = read_sqlite_data_version(conn)
                    if (
                        self._last_data_version is not None
                        and data_version == self._last_data_version
                        and proj_mtime == self._last_proj_mtime
                        and quota_mtime == self._last_quota_mtime
                        and file_revision == getattr(self, "_last_file_revision", -1)
                        and waiting_plan_id == getattr(self, "_last_waiting_plan_id", "")
                        and chat_sig is not None
                        and chat_sig == getattr(self, "_last_chat_sig", None)
                        and not self._seen_pending
                    ):
                        self._update_backoff(changed=changed, active=bool(self._last_active_calls))
                        return set()
                    rows = conn.execute(
                        "SELECT id FROM approvals WHERE status='pending' AND expires>?",
                        (now_ts,),
                    ).fetchall()
                    if self.on_state_change is not None:
                        try:
                            hud_rev = read_hud_rev(conn)
                            rev_token = ("rev", hud_rev) if hud_rev is not None else ("dv", data_version)
                            act_cnt = int(conn.execute("SELECT COUNT(*) FROM active_tool_calls").fetchone()[0] or 0)
                            self._last_active_calls = act_cnt
                            usage_id, usage_engines = self._read_usage_state(conn)
                            eff_chat_sig = chat_sig if chat_sig is not None else getattr(self, "_last_chat_sig", None)
                            state_sig = (
                                rev_token, act_cnt, len(rows), usage_id, proj_mtime, quota_mtime, file_revision, waiting_plan_id, eff_chat_sig,
                            )
                        except sqlite3.Error:
                            state_sig = None
                    if self.on_state_change is None or state_sig is not None:
                        self._last_file_revision = file_revision
                        self._last_waiting_plan_id = waiting_plan_id
                        if chat_sig is not None:
                            self._last_chat_sig = chat_sig
                        self._last_data_version = data_version
                        self._last_proj_mtime = proj_mtime
                    if self.on_state_change is None:
                        self._last_quota_mtime = quota_mtime
                    current = {row[0] for row in rows if row and row[0]}
            except (OSError, sqlite3.Error, KeyError, TypeError):
                self._close_ro_conn()
                return set(self._seen_pending)
        if state_sig is not None and self.on_state_change is not None:
            if self._last_state_sig is None:
                self._last_state_sig = state_sig
                self._last_usage_id = usage_id
                self._last_quota_mtime = quota_mtime
            elif state_sig != self._last_state_sig:
                changed = True
                usage_changed = self._last_usage_id is not None and usage_id != self._last_usage_id
                quota_changed = self._last_quota_mtime is not None and quota_mtime != self._last_quota_mtime
                self._last_state_sig = state_sig
                self._last_usage_id = usage_id
                self._last_quota_mtime = quota_mtime
                try:
                    is_quota_usage = usage_changed and bool(usage_engines)
                    payload = {"reason": "quota"} if (is_quota_usage or quota_changed) else {"reason": "state"}
                    if is_quota_usage and not quota_changed and len(usage_engines) == 1 and usage_engines[0] in ("codex", "agy", "gemini_web", "gemini_web_2"):
                        payload["engine"] = usage_engines[0]
                    self.on_state_change(payload)
                except Exception:
                    pass
        new_ids = current - self._seen_pending
        if new_ids:
            changed = True
            self._seen_pending |= new_ids
            self._had_pending = True
            self.on_new_pending(sorted(new_ids))
        elif self._had_pending and not current:
            changed = True
            self._had_pending = False
            self._seen_pending.clear()
            self.on_all_cleared()
        else:
            self._seen_pending &= current
        self._update_backoff(changed=changed, active=bool(self._last_active_calls or current))
        return current

    def _check_wakeup(self) -> None:
        if self.on_wakeup is None:
            return
        wake = self.directory / "desktop_wakeup"
        if wake.is_file():
            try:
                wake.unlink()
            except FileNotFoundError:
                return
            except OSError as exc:
                now = time.monotonic()
                if now >= self._wakeup_warn_until:
                    self._wakeup_warn_until = now + 60.0
                    logger.warning("Could not consume desktop wakeup signal %s: %s", wake, exc)
                return
            self._wakeup_warn_until = 0.0
            self._idle_rounds = 0
            self._current_interval = self.interval
            self.on_wakeup()

    def _loop(self) -> None:
        try:
            while not self._stop.wait(self._current_interval):
                try:
                    self._check_wakeup()
                    self.poll_once()
                    if self.on_tick is not None:
                        now = time.monotonic()
                        if now - self._last_tick_ts >= 1.0:
                            self._last_tick_ts = now
                            self.on_tick()
                except Exception:
                    continue
        finally:
            self._close_ro_conn()


def set_window_on_top(window, enabled: bool) -> bool:
    """线程安全地切换窗口置顶状态，避免 pywebview WinForms 跨线程写 Form.TopMost 导致界面卡死。"""
    target = bool(enabled)
    if window is None:
        return False
    if sys.platform == "win32":
        uid = getattr(window, "uid", None)
        if uid is not None:
            # Windows 下对真实 pywebview 窗口仅走 WinForms UI 线程派发 + Win32 SetWindowPos；
            # 异常或未找到窗体时记录日志并直接返回 False，绝不回退写 window.on_top 避免跨线程死锁。
            try:
                from webview.platforms import winforms  # type: ignore

                form = winforms.BrowserView.instances.get(uid)
                if form is None or getattr(form, "IsDisposed", False):
                    logger.warning(
                        "Cannot toggle always-on-top: WinForms window instance unavailable (uid=%s)",
                        uid,
                    )
                    return False

                HWND_TOPMOST = -1
                HWND_NOTOPMOST = -2
                SWP_NOSIZE = 0x0001
                SWP_NOMOVE = 0x0002
                SWP_NOACTIVATE = 0x0010
                user32 = _win32_user32()

                def _apply() -> None:
                    if getattr(form, "IsDisposed", False):
                        return
                    hwnd = int(form.Handle.ToInt64())
                    insert_after = HWND_TOPMOST if target else HWND_NOTOPMOST
                    user32.SetWindowPos(
                        hwnd,
                        insert_after,
                        0,
                        0,
                        0,
                        0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
                    )

                if form.InvokeRequired:
                    from System import Action  # type: ignore

                    form.BeginInvoke(Action(_apply))
                else:
                    _apply()
                # 仅同步 pywebview 内部标志，避免再次触发非线程安全的 winforms.set_on_top
                try:
                    setattr(window, "_Window__on_top", target)
                except Exception:
                    pass
                return True
            except Exception:
                logger.warning(
                    "Failed to toggle always-on-top on Windows via Win32 SetWindowPos (uid=%s)",
                    uid,
                    exc_info=True,
                )
                return False
    try:
        window.on_top = target
        return True
    except Exception:
        logger.warning("Failed to toggle window.on_top", exc_info=True)
        return False


def _set_windows_app_user_model_id(app_id: str = "GeminiBridge.DesktopCompanion") -> None:
    """为 Windows 进程设置独立 AppUserModelID，确保任务栏显示专属应用图标而非 Python 默认图标。"""
    if sys.platform != "win32":
        return
    try:
        _win32_shell32().SetCurrentProcessExplicitAppUserModelID(app_id)
    except Exception:
        pass


def _resolve_window_icon(ui_dir: Path, directory: Path) -> str | None:
    """定位桌面窗口与任务栏使用的 .ico 应用图标（必要时自动从高清 PNG 生成缓存）。"""
    icons_dir = ui_dir / "icons"
    ico_path = icons_dir / "icon.ico"
    if ico_path.is_file():
        return str(ico_path.resolve())
    for png_name in ("icon-256.png", "icon-128.png", "icon-48.png", "icon-32.png"):
        png_path = icons_dir / png_name
        if png_path.is_file():
            try:
                from PIL import Image  # type: ignore

                directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                cached_ico = directory / "app_icon.ico"
                with Image.open(png_path) as img:
                    rgba = img.convert("RGBA")
                    rgba.save(
                        cached_ico,
                        format="ICO",
                        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
                    )
                return str(cached_ico.resolve())
            except Exception:
                return None
    return None


def _load_tray_image(ui_dir: Path):
    from PIL import Image, ImageDraw  # type: ignore

    for name in ("icon-128.png", "icon-48.png", "icon-256.png", "icon-32.png", "icon.ico"):
        icon_path = ui_dir / "icons" / name
        if icon_path.is_file():
            return Image.open(icon_path)
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=(51, 103, 232, 255))
    draw.ellipse((20, 20, 44, 44), fill=(255, 255, 255, 255))
    return img


def _make_desktop_cleanup(on_shutdown, *timers):
    lock = threading.Lock()
    done = threading.Event()
    started = False
    owner_tid: int | None = None

    def cleanup():
        nonlocal started, owner_tid
        tid = threading.get_ident()
        with lock:
            if started:
                if owner_tid == tid:
                    return
                wait_for_owner = True
            else:
                started = True
                owner_tid = tid
                wait_for_owner = False
        if wait_for_owner:
            done.wait(timeout=8.0)
            return
        try:
            for timer in timers:
                if timer is not None:
                    timer.cancel()
            try:
                if on_shutdown is not None:
                    on_shutdown()
            except Exception:
                logger.debug("Desktop shutdown callback failed", exc_info=True)
            finally:
                try:
                    from .gembridge_ext import hub_runtime

                    hub_runtime.close_cached_hubs()
                except Exception:
                    logger.debug("Hub cleanup failed", exc_info=True)
        finally:
            done.set()

    return cleanup


def _setup_auto_mention_and_pill(directory: Path, dock_follower, runtime: DesktopRuntime) -> dict:
    """Wire Win32 AutoMentionWatcher + magnetic MentionPillWindow safely alongside Win32DockFollower."""
    try:
        from .gembridge_ext.mention_pill import setup_auto_mention_and_pill
        return setup_auto_mention_and_pill(
            directory, dock_follower, runtime,
            load_prefs=load_desktop_prefs, update_pref=update_desktop_pref,
        )
    except Exception:
        logger.warning("Auto-mention pill setup failed", exc_info=True)
        return {"get_pill_hwnd": lambda: 0, "stop": lambda: None}


def _create_detail_window(
    webview, assets, api, runtime: DesktopRuntime, exiting: threading.Event,
    *, title: str, tid: str = "", hidden: bool = False,
):
    dw = webview.create_window(
        title=title,
        url=assets.task_detail_url(tid, prewarm=hidden and not tid),
        js_api=api,
        width=1040,
        height=700,
        min_size=(760, 480),
        resizable=True,
        hidden=hidden,
    )

    def _on_detail_closing():
        with runtime.lock:
            runtime.set_detail_visible(False)
            hide_seq = runtime.bump_detail_hide_seq()
        if not exiting.is_set():
            def _clear_and_hide() -> None:
                try:
                    dw.evaluate_js(
                        f"window.__gbClearTaskDetail && window.__gbClearTaskDetail({hide_seq})"
                    )
                except Exception:
                    pass
                time.sleep(0.04)
                if runtime.should_hide_detail(hide_seq):
                    try:
                        dw.hide()
                    except Exception:
                        pass
            threading.Thread(target=_clear_and_hide, daemon=True, name="gb-detail-hide").start()
            return False
        return True

    dw.events.closing += _on_detail_closing
    return dw


def _prewarm_detail_window_bg(
    webview, assets, api, runtime: DesktopRuntime, exiting: threading.Event,
    lock: threading.Lock, *, title: str,
) -> None:
    if exiting.is_set():
        return
    with lock:
        with runtime.lock:
            if runtime.detail_window is not None or exiting.is_set():
                return
        try:
            dw = _create_detail_window(webview, assets, api, runtime, exiting, title=title, tid="", hidden=True)
            with runtime.lock:
                runtime.set_detail_window(dw, visible=False)
        except Exception:
            logger.debug("Detail window prewarm skipped", exc_info=True)


def _reuse_task_detail_window(dw, assets, tid: str, open_seq: int) -> dict:
    if tid:
        status = dw.evaluate_js(
            f"(typeof window.__gbLoadTaskDetail === 'function' ? window.__gbLoadTaskDetail({json.dumps(tid)}, {open_seq}) : 'unavailable')"
        )
        if status == "stale":
            return {"ok": True, "created": False, "stale": True}
        if status != "loaded" and status is not True:
            dw.load_url(assets.task_detail_url(tid))
    dw.show()
    dw.restore()
    return {"ok": True, "created": False}


def _bind_state_broadcasting(runtime, exiting: threading.Event):
    from .gembridge_ext.project_memory_distiller import set_memory_change_notifier

    state_broadcaster = StateBroadcastCoalescer(
        runtime.collect_broadcast_targets,
        exiting=exiting,
    )

    def broadcast_state_change(payload: dict) -> None:
        state_broadcaster.submit(payload)

    runtime.set_state_notifier(broadcast_state_change)
    set_memory_change_notifier(lambda: broadcast_state_change({"reason": "memory"}))
    return state_broadcaster, broadcast_state_change, set_memory_change_notifier


def _prewarm_hub_status_once(api: DesktopBridgeApi, directory: Path, exiting: threading.Event) -> None:
    if exiting.is_set():
        return
    try:
        api._hub_status(refresh=True)
    except Exception:
        pass
    try:
        from .gembridge_ext.hub_hud_ops import _hud_checkpoint_store

        _hud_checkpoint_store((directory / "checkpoints").resolve()).list_checkpoints(limit=100, copy=False)
    except Exception:
        pass


def run_desktop_companion(
    directory: Path,
    *,
    managed_state: dict | None = None,
    controller: ServiceController | None = None,
    use_tray: bool = True,
    start_hidden: bool = False,
    open_hud: bool = False,
    on_shutdown=None,
    restart_state: dict | None = None,
) -> None:
    """启动独立桌面审批伴侣窗口（以及可选的系统托盘图标）。"""
    try:
        import webview  # type: ignore
    except ImportError as exc:
        raise ValueError(t("desktop.missing_dependencies", directory=directory)) from exc

    _set_windows_app_user_model_id()

    ui_dir = resolve_ui_dir(directory=directory)
    window_icon = _resolve_window_icon(ui_dir, directory)
    assets = LocalStaticAssetServer(ui_dir)
    assets.start()

    api = DesktopBridgeApi(directory, managed_state=managed_state, controller=controller)
    exiting = threading.Event()
    restart_requested = threading.Event()
    pending_restart = restart_state if isinstance(restart_state, dict) else load_restart_state(directory)
    if pending_restart is not None and use_tray:
        start_hidden = not bool(pending_restart.get("mainVisible", True))
    lang = resolve_lang(load_ui_lang_pref(directory))
    tray_lang = lang

    base_title = t("desktop.window_title", lang=lang)
    window_title = _desktop_window_title(base_title)
    window = webview.create_window(
        title=window_title,
        url=assets.index_url,
        js_api=api,
        width=1080,
        height=740,
        min_size=(760, 540),
        resizable=True,
        hidden=start_hidden and use_tray,
    )
    api.attach_window(window)

    from .gembridge_ext.hud_support import Win32DockFollower, get_pywebview_hwnd

    runtime = DesktopRuntime(
        hwnd_resolver=get_pywebview_hwnd,
        main_window=window,
        main_visible=not (start_hidden and use_tray),
    )
    dock_follower = Win32DockFollower(
        get_hud_hwnd=runtime.get_hud_hwnd,
        get_exclude_hwnds=runtime.get_exclude_hwnds,
        get_hud_window=lambda: runtime.hud_window,
    )
    auto_mention_rt = _setup_auto_mention_and_pill(directory, dock_follower, runtime)

    def _apply_saved_hud_prefs(hw=None) -> None:
        prefs = load_desktop_prefs(directory)
        dock_follower.set_max_split_ratio(str(prefs.get("hudMaxSplitRatio") or DEFAULT_HUD_SPLIT_RATIO))
        dock_follower.set_follow_minimize(bool(prefs.get("hudFollowMinimize", True)))
        if hw is not None:
            dock_follower.install_hud_subclass(hw)
        dock_follower.set_enabled(bool(prefs.get("hudDockEnabled", True)))

    def hud_set_dock_pref(enabled: bool) -> dict:
        val = bool(enabled)
        update_desktop_pref(directory, "hudDockEnabled", val)
        return dock_follower.set_enabled(val)

    def hud_set_follow_min_pref(enabled: bool) -> dict:
        val = bool(enabled)
        update_desktop_pref(directory, "hudFollowMinimize", val)
        return dock_follower.set_follow_minimize(val)

    def get_hud_state() -> dict:
        prefs = load_desktop_prefs(directory)
        is_open = runtime.is_hud_open()
        is_min = False
        if is_open and sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                hh = runtime.get_hud_hwnd()
                if hh:
                    is_min = bool(ctypes.windll.user32.IsIconic(wintypes.HWND(hh)))
            except Exception:
                pass
        return {
            "open": is_open,
            "minimized": is_min,
            "minimizedByTarget": dock_follower.minimized_by_target,
            "dockEnabled": bool(prefs.get("hudDockEnabled", True)),
            "followMinimize": bool(prefs.get("hudFollowMinimize", True)),
            "maxItems": int(prefs.get("hudMaxItems", DEFAULT_HUD_MAX_ITEMS)),
            "maxSplitRatio": str(prefs.get("hudMaxSplitRatio") or DEFAULT_HUD_SPLIT_RATIO),
        }

    _hud_open_lock = threading.Lock()
    _archive_open_lock = threading.Lock()
    _plan_open_lock = threading.Lock()

    def open_hud_window() -> dict:
        with _hud_open_lock:
            with runtime.lock:
                hw = runtime.hud_window
                was_visible = runtime.hud_visible
            if hw is not None:
                try:
                    hw.show()
                    hw.restore()
                    runtime.set_hud_visible(True)
                    _apply_saved_hud_prefs(hw)
                    if was_visible:
                        threading.Thread(target=dock_follower.restore_target_if_minimized, daemon=True).start()
                    return {"ok": True, "created": False}
                except Exception:
                    runtime.set_hud_window(None, visible=False)
            hw = webview.create_window(
                title=_plus_window_title("Sidecar HUD"),
                url=assets.hud_url,
                js_api=api,
                width=340,
                height=740,
                min_size=(300, 480),
                resizable=True,
            )

            def _on_hud_loaded():
                _apply_saved_hud_prefs(hw)

            def _on_hud_closing():
                dock_follower.set_enabled(False)
                runtime.set_hud_visible(False)
                if not exiting.is_set():
                    try:
                        hw.hide()
                    except Exception:
                        pass
                    return False
                return True

            hw.events.loaded += _on_hud_loaded
            hw.events.closing += _on_hud_closing
            runtime.set_hud_window(hw, visible=True)
            return {"ok": True, "created": True}

    def close_hud_window() -> dict:
        dock_follower.set_enabled(False)
        runtime.set_hud_visible(False)
        hw = runtime.hud_window
        if hw is not None:
            try:
                hw.hide()
            except Exception:
                pass
        return {"ok": True}

    def resize_hud_window(width: int) -> dict:
        hw = runtime.hud_window
        if hw is None:
            return {"ok": False}
        try:
            w = max(300, min(960, int(width)))
            hw.resize(w, hw.height or 740)
            return {"ok": True, "width": w}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    _detail_open_lock = threading.Lock()

    def open_task_detail_window(task_id: str = "") -> dict:
        tid = str(task_id or "")
        with runtime.lock:
            open_seq = runtime.bump_detail_hide_seq()
            dw = runtime.detail_window
        if dw is not None:
            try:
                res = _reuse_task_detail_window(dw, assets, tid, open_seq)
                if not res.get("stale"):
                    with runtime.lock:
                        if runtime.detail_window is dw:
                            runtime.set_detail_visible(True)
                return res
            except Exception:
                runtime.clear_detail_window_if(dw)
        with _detail_open_lock:
            with runtime.lock:
                if runtime.detail_window is not None:
                    dw = runtime.detail_window
                    existing = True
                else:
                    dw = None
                    existing = False
            if not existing:
                detail_title = _plus_window_title("Task Details" if lang == "en" else "任务详情")
                dw = _create_detail_window(
                    webview, assets, api, runtime, exiting, title=detail_title, tid=tid, hidden=False,
                )
                with runtime.lock:
                    runtime.set_detail_window(dw, visible=True)
        if existing:
            try:
                res = _reuse_task_detail_window(dw, assets, tid, open_seq)
                if not res.get("stale"):
                    with runtime.lock:
                        if runtime.detail_window is dw:
                            runtime.set_detail_visible(True)
                return res
            except Exception:
                return {"ok": False, "error": "任务详情窗口打开失败"}
        return {"ok": True, "created": True}

    def open_archive_viewer_window() -> dict:
        arch_title = _plus_window_title("Archived Activity" if lang == "en" else "已归档记录")
        return open_archive_window(webview, assets, api, runtime, exiting, _archive_open_lock, arch_title)

    def open_plan_detail_window(plan_id: str = "") -> dict:
        plan_title = _plus_window_title("Plan Details" if lang == "en" else "规划详情")
        return open_plan_window(webview, assets, api, runtime, exiting, _plan_open_lock, plan_title, plan_id)

    api.attach_hud_hooks({
        "show_console": lambda: show_window(),
        "open": open_hud_window,
        "close": close_hud_window,
        "set_dock": hud_set_dock_pref,
        "set_follow_minimize": hud_set_follow_min_pref,
        "set_max_split_ratio": dock_follower.set_max_split_ratio,
        "arrange_3_1": dock_follower.arrange_3_to_1,
        "dock_status": dock_follower.status,
        "resize": resize_hud_window,
        "state": get_hud_state,
        "open_task_detail": open_task_detail_window,
        "open_archive_viewer": open_archive_viewer_window,
        "open_plan_detail": open_plan_detail_window,
        "notify_state_change": runtime.notify_state_change,
        "apply_auto_mention_settings": auto_mention_rt.get("apply_settings"),
    })

    def show_window(*, focus_approvals: bool = False, force_top: bool = False):
        try:
            window.show()
            window.restore()
            runtime.set_main_visible(True)
            if force_top or api.user_pinned:
                set_window_on_top(window, True)
            if focus_approvals:
                window.evaluate_js(
                    "window.__geminiBridgeDesktopFocusApprovals && window.__geminiBridgeDesktopFocusApprovals()"
                )
        except Exception:
            pass

    def clear_temp_top():
        if not api.user_pinned:
            try:
                set_window_on_top(window, False)
            except Exception:
                pass

    def _is_main_window_visible() -> bool:
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                mh = runtime.get_main_hwnd()
                if mh:
                    return bool(ctypes.windll.user32.IsWindowVisible(wintypes.HWND(mh)))
            except Exception:
                pass
        return runtime.main_visible

    set_memory_change_notifier = None

    def shutdown_all():
        if exiting.is_set():
            return
        exiting.set()
        if set_memory_change_notifier is not None:
            set_memory_change_notifier(None)
        auto_mention_rt["stop"]()
        dock_follower.stop()
        watcher.stop()
        state_broadcaster.stop()
        icon = runtime.tray_icon
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        cleanup_desktop()
        for win in runtime.secondary_windows():
            try:
                win.destroy()
            except Exception:
                pass
        try:
            window.destroy()
        except Exception:
            pass

    def restart_all():
        if exiting.is_set():
            return
        svc_running = False
        if controller is not None:
            try:
                svc_running = controller.status().get("lifecycle") in ("running", "starting")
            except Exception:
                svc_running = True
        try:
            save_restart_state(
                directory,
                {
                    "mainVisible": _is_main_window_visible(),
                    "hudOpen": runtime.is_hud_open(),
                    "archiveOpen": runtime.is_archive_open(),
                    "userPinned": bool(api.user_pinned),
                    "serviceRunning": svc_running,
                },
            )
        except Exception:
            logger.warning("Failed to save restart state", exc_info=True)
        restart_requested.set()
        shutdown_all()

    def on_closing():
        if use_tray and not exiting.is_set() and runtime.tray_icon is not None:
            try:
                window.hide()
                runtime.set_main_visible(False)
            except Exception:
                pass
            return False
        exiting.set()
        return True

    window.events.closing += on_closing

    def refresh_language():
        nonlocal lang, tray_lang
        if exiting.is_set():
            return
        # Native Messaging and the companion run in separate processes, so
        # read their shared preference even when the companion is hidden.
        lang = resolve_lang(load_ui_lang_pref(directory))
        icon = runtime.tray_icon
        if icon is not None and icon.visible and tray_lang != lang:
            icon.update_menu()
            tray_lang = lang
        base_t = t("desktop.window_title", lang=lang)
        title = _desktop_window_title(base_t)
        if window.events.loaded.is_set() and window.title != title:
            window.title = title

    def notify_new_pending(new_ids: list[str]) -> None:
        show_window(focus_approvals=True, force_top=True)
        try:
            prefs = load_desktop_prefs(directory)
            if not prefs.get("desktopNotify", True):
                return
            icon = runtime.tray_icon
            if icon is None or not getattr(icon, "visible", False):
                return
            count = len(new_ids)
            title = APP_NAME_PLUS
            if lang == "zh-CN":
                body = f"收到 {count} 条待审批操作，请在控制台确认。"
            else:
                body = f"{count} pending approval{'s' if count != 1 else ''} waiting for confirmation."
            icon.notify(body, title)
        except Exception:
            pass

    state_broadcaster, broadcast_state_change, set_memory_change_notifier = _bind_state_broadcasting(runtime, exiting)

    watcher = ApprovalWatcher(
        directory,
        on_new_pending=notify_new_pending,
        on_all_cleared=clear_temp_top,
        on_wakeup=lambda: show_window(focus_approvals=False, force_top=False),
        on_tick=refresh_language,
        on_state_change=broadcast_state_change,
    )
    runtime.set_watcher(watcher)

    def start_tray():
        if not use_tray:
            return
        try:
            import pystray  # type: ignore
        except ImportError:
            return

        def copy_endpoint_action(_icon, _item):
            info = api.get_desktop_info()
            if info.get("mcpEndpoint"):
                copy_to_clipboard(info["mcpEndpoint"])

        def toggle_pin_action(_icon, _item):
            res = api.set_always_on_top(not api.user_pinned)
            try:
                pinned_js = "true" if res.get("alwaysOnTop") else "false"
                window.evaluate_js(
                    f"window.__geminiBridgeDesktopSyncPin && window.__geminiBridgeDesktopSyncPin({pinned_js})"
                )
            except Exception:
                pass

        def toggle_service_action(_icon, _item):
            if controller is None:
                return
            st = controller.status()
            if st["lifecycle"] in ("running", "starting"):
                controller.stop()
            else:
                controller.start()

        def label(key):
            return lambda _item: t(key, lang=lang)

        def service_label(_item):
            running = controller.status()["lifecycle"] in ("running", "starting")
            key = "desktop.tray_stop_service" if running else "desktop.tray_start_service"
            return t(key, lang=lang)

        items = [
            pystray.MenuItem(label("desktop.tray_open_console"), lambda _i, _m: show_window(), default=True),
        ]

        def _tray_hud_label(_item):
            st = get_hud_state()
            if st["open"] and not st["minimized"]:
                return "隐藏伴随侧窗 (HUD)" if lang == "zh-CN" else "Hide Sidecar HUD"
            if st["open"] and st["minimized"]:
                return "唤出伴随侧窗 (HUD)" if lang == "zh-CN" else "Restore Sidecar HUD"
            return "打开伴随侧窗 (HUD)" if lang == "zh-CN" else "Open Sidecar HUD"

        def _tray_hud_toggle(_i, _m):
            st = get_hud_state()
            if st["open"] and not st["minimized"]:
                close_hud_window()
            else:
                open_hud_window()

        items.append(pystray.MenuItem(_tray_hud_label, _tray_hud_toggle))
        items.append(pystray.MenuItem(label("desktop.tray_copy_mcp_url"), copy_endpoint_action))
        if controller is not None:
            items.append(pystray.MenuItem(service_label, toggle_service_action))
            items.append(pystray.MenuItem(lambda _i: "重连隧道" if lang == "zh-CN" else "Reconnect Tunnel", lambda _i, _m: threading.Thread(target=controller.reconnect_tunnel, daemon=True).start(), enabled=lambda _i: controller.status()["lifecycle"] in ("running", "starting") and controller.status().get("mode") == "tunnel"))
        items.extend([
            pystray.MenuItem(label("desktop.tray_pin_window"), toggle_pin_action, checked=lambda _item: api.user_pinned),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _item: "重启应用" if lang == "zh-CN" else "Restart App", lambda _i, _m: restart_all()),
            pystray.MenuItem(label("desktop.tray_quit"), lambda _i, _m: shutdown_all()),
        ])
        menu = pystray.Menu(*items)
        tray_name = "gemini-bridge-plus"
        tray_title = APP_NAME_PLUS
        icon = pystray.Icon(tray_name, _load_tray_image(ui_dir), tray_title, menu)
        runtime.set_tray_icon(icon)
        threading.Thread(target=icon.run, daemon=True).start()

    hub_prewarm_timer = threading.Timer(0.5, _prewarm_hub_status_once, args=(api, directory, exiting))
    hub_prewarm_timer.daemon = True
    detail_prewarm_timer = threading.Timer(
        2.5,
        _prewarm_detail_window_bg,
        args=(webview, assets, api, runtime, exiting, _detail_open_lock),
        kwargs={"title": _plus_window_title("Task Details" if lang == "en" else "任务详情")},
    )
    detail_prewarm_timer.daemon = True
    cleanup_desktop = _make_desktop_cleanup(on_shutdown, hub_prewarm_timer, detail_prewarm_timer)

    def on_loaded():
        watcher.start()
        start_tray()
        hub_prewarm_timer.start()
        detail_prewarm_timer.start()
        hud_opened = False
        if pending_restart is not None:
            clear_restart_state(directory)
            if pending_restart.get("userPinned"):
                api.set_always_on_top(True)
            if pending_restart.get("hudOpen"):
                open_hud_window()
                hud_opened = True
            if pending_restart.get("archiveOpen"):
                open_archive_viewer_window()
        if open_hud and not hud_opened:
            open_hud_window()

    try:
        webview.start(
            on_loaded,
            gui="edgechromium" if sys.platform == "win32" else None,
            icon=window_icon,
        )
    finally:
        exiting.set()
        if set_memory_change_notifier is not None:
            set_memory_change_notifier(None)
        cleanup_desktop()
        auto_mention_rt["stop"]()
        dock_follower.stop()
        watcher.stop()
        state_broadcaster.stop()
        icon = runtime.tray_icon
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        assets.stop()
        if restart_requested.is_set():
            spawn_restart_process()
