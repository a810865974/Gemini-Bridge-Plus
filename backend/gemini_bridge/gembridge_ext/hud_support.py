"""Sidecar HUD support: project file tree, context assembler, and pure Win32 docking (MIT)."""

from __future__ import annotations

import math
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

IGNORED_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".env",
    "dist",
    "build",
    "out",
    ".next",
    ".nuxt",
    ".cache",
    "target",
    ".idea",
    ".vscode",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "coverage",
    ".tox",
    "eggs",
})

BINARY_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".svgz",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv", ".flac",
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar", ".whl", ".jar",
    ".exe", ".dll", ".so", ".dylib", ".pyd", ".bin", ".obj", ".o", ".a", ".lib",
    ".pyc", ".pyo", ".class", ".wasm",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".ttf", ".otf", ".woff", ".woff2", ".eot",
    ".sqlite", ".db", ".db-shm", ".db-wal",
})

LANG_BY_EXT = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".jsx": "jsx",
    ".json": "json",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".md": "markdown",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
    ".sh": "bash",
    ".ps1": "powershell",
    ".bat": "batch",
    ".cmd": "batch",
    ".sql": "sql",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".xml": "xml",
    ".ini": "ini",
    ".cfg": "ini",
}


def estimate_tokens(char_or_byte_count: int) -> int:
    if char_or_byte_count <= 0:
        return 0
    return int(math.ceil(char_or_byte_count / 3.5))


def list_project_tree(
    root: Path,
    *,
    max_files: int = 800,
    max_depth: int = 6,
) -> dict[str, Any]:
    """Return a clean nested directory tree of text-like project files."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError(f"Project directory not found: {base}")

    counter = {"files": 0, "truncated": False}

    def _walk(cur: Path, rel_prefix: str, depth: int) -> list[dict[str, Any]]:
        if depth > max_depth or counter["files"] >= max_files:
            if counter["files"] >= max_files:
                counter["truncated"] = True
            return []
        try:
            entries = list(os.scandir(cur))
        except OSError:
            return []

        dirs = []
        files = []
        for ent in entries:
            name = ent.name
            if name.startswith(".") and name in IGNORED_DIRS:
                continue
            try:
                is_dir = ent.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if name in IGNORED_DIRS or name.endswith(".egg-info"):
                    continue
                dirs.append(ent)
            else:
                ext = Path(name).suffix.lower()
                if ext in BINARY_EXTS:
                    continue
                files.append(ent)

        dirs.sort(key=lambda e: e.name.lower())
        files.sort(key=lambda e: e.name.lower())

        nodes: list[dict[str, Any]] = []
        for d in dirs:
            if counter["files"] >= max_files:
                counter["truncated"] = True
                break
            rel = f"{rel_prefix}/{d.name}" if rel_prefix else d.name
            children = _walk(Path(d.path), rel, depth + 1)
            if children:
                nodes.append({
                    "type": "dir",
                    "name": d.name,
                    "relPath": rel,
                    "children": children,
                })

        for f in files:
            if counter["files"] >= max_files:
                counter["truncated"] = True
                break
            try:
                st = f.stat(follow_symlinks=False)
                size = int(st.st_size)
            except OSError:
                continue
            if size > 2 * 1024 * 1024:
                continue
            rel = f"{rel_prefix}/{f.name}" if rel_prefix else f.name
            counter["files"] += 1
            nodes.append({
                "type": "file",
                "name": f.name,
                "relPath": rel,
                "size": size,
                "approxTokens": estimate_tokens(size),
            })
        return nodes

    tree = _walk(base, "", 0)
    return {
        "root": str(base),
        "totalFiles": counter["files"],
        "truncated": counter["truncated"],
        "tree": tree,
    }


def _build_ascii_tree(rel_paths: list[str]) -> str:
    root_map: dict[str, Any] = {}
    for p in rel_paths:
        parts = [seg for seg in p.replace("\\", "/").split("/") if seg]
        node = root_map
        for seg in parts:
            node = node.setdefault(seg, {})

    lines: list[str] = []

    def _emit(mapping: dict[str, Any], prefix: str = "") -> None:
        keys = sorted(mapping.keys(), key=lambda k: (len(mapping[k]) == 0, k.lower()))
        for idx, k in enumerate(keys):
            last = idx == len(keys) - 1
            branch = "└── " if last else "├── "
            lines.append(f"{prefix}{branch}{k}")
            if mapping[k]:
                _emit(mapping[k], prefix + ("    " if last else "│   "))

    _emit(root_map)
    return "\n".join(lines)


def assemble_context_markdown(
    root: Path,
    rel_paths: list[str],
    *,
    max_total_chars: int = 180_000,
    include_line_numbers: bool = True,
) -> dict[str, Any]:
    """Assemble selected project files into a clean Markdown context bundle."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise ValueError(f"Project directory not found: {base}")

    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in rel_paths or []:
        rel = str(raw or "").strip().replace("\\", "/").lstrip("/")
        if not rel or rel in seen:
            continue
        seen.add(rel)
        cleaned.append(rel)

    if not cleaned:
        raise ValueError("请先勾选至少一个文件。")

    included_paths: list[str] = []
    blocks: list[str] = []
    skipped: list[dict[str, str]] = []
    used_chars = 0

    for rel in cleaned:
        candidate = (base / rel).resolve()
        try:
            candidate.relative_to(base)
        except ValueError:
            skipped.append({"path": rel, "reason": "outside_project"})
            continue
        if not candidate.is_file():
            skipped.append({"path": rel, "reason": "not_found"})
            continue
        if candidate.suffix.lower() in BINARY_EXTS:
            skipped.append({"path": rel, "reason": "binary"})
            continue
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            skipped.append({"path": rel, "reason": str(exc)})
            continue

        remaining = max_total_chars - used_chars
        if remaining <= 200:
            skipped.append({"path": rel, "reason": "budget_exceeded"})
            continue

        truncated_file = False
        if len(text) > remaining:
            text = text[:remaining] + "\n... [truncated due to context budget]"
            truncated_file = True

        if include_line_numbers:
            numbered = "\n".join(
                f"{idx}: {line}" for idx, line in enumerate(text.splitlines(), 1)
            )
        else:
            numbered = text

        lang = LANG_BY_EXT.get(candidate.suffix.lower(), "")
        block = f"### `{rel}`" + (" (已截断)" if truncated_file else "") + f"\n```{lang}\n{numbered}\n```"
        blocks.append(block)
        included_paths.append(rel)
        used_chars += len(block)

    header = f"## Project Context: `{base.name}` ({len(included_paths)} files)\n\n"
    tree_block = "```text\n" + _build_ascii_tree(included_paths) + "\n```\n\n"
    markdown = header + tree_block + "\n\n".join(blocks) + "\n"
    return {
        "ok": True,
        "markdown": markdown,
        "fileCount": len(included_paths),
        "totalChars": len(markdown),
        "approxTokens": estimate_tokens(len(markdown)),
        "skipped": skipped,
    }


# ---------------------------------------------------------------------------
# Pure Win32 Magnetic Docking & 3:1 Split Layout (stdlib ctypes only, MIT)
# ---------------------------------------------------------------------------

_BROWSER_EXES = frozenset({"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "arc.exe"})


def _win32_ready() -> bool:
    return sys.platform == "win32"


def get_pywebview_hwnd(window: Any) -> int:
    """Extract Win32 HWND from a pywebview Window instance (0 if unavailable)."""
    if not _win32_ready() or window is None:
        return 0
    try:
        native = getattr(window, "native", None)
        if native is not None:
            handle = getattr(native, "Handle", None)
            if handle is not None:
                val = handle.ToInt64() if hasattr(handle, "ToInt64") else int(handle)
                if val:
                    return int(val)
    except Exception:
        pass
    try:
        import ctypes
        title = getattr(window, "title", None)
        if title:
            hwnd = ctypes.windll.user32.FindWindowW(None, str(title))
            if hwnd:
                return int(hwnd)
    except Exception:
        pass
    return 0


def _get_process_basename(pid: int) -> str:
    if not _win32_ready() or pid <= 0:
        return ""
    import ctypes
    from ctypes import wintypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    kernel32 = ctypes.windll.kernel32
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
            return Path(buf.value).name
        return ""
    finally:
        kernel32.CloseHandle(hproc)


def get_window_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not _win32_ready() or not hwnd:
        return None
    import ctypes
    from ctypes import wintypes

    rect = wintypes.RECT()
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    try:
        hr = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if hr == 0 and (rect.right - rect.left) > 0 and (rect.bottom - rect.top) > 0:
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return None


def get_monitor_work_area(hwnd: int) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of the monitor work area containing hwnd."""
    if not _win32_ready():
        return (0, 0, 1920, 1040)
    import ctypes
    from ctypes import wintypes

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    MONITOR_DEFAULTTONEAREST = 2
    user32 = ctypes.windll.user32
    hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), MONITOR_DEFAULTTONEAREST)
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
        r = info.rcWork
        return (r.left, r.top, r.right, r.bottom)
    w = user32.GetSystemMetrics(0)
    h = user32.GetSystemMetrics(1)
    return (0, 0, w or 1920, (h or 1080) - 40)


def find_gemini_target_hwnd(exclude_hwnds: set[int] | None = None) -> dict[str, Any] | None:
    """Locate the official Gemini desktop client or a browser window running Gemini."""
    if not _win32_ready():
        return None
    import ctypes
    from ctypes import wintypes

    excluded = {int(h) for h in (exclude_hwnds or set()) if h}
    user32 = ctypes.windll.user32
    matches: list[tuple[int, dict[str, Any]]] = []

    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        ih = int(hwnd)
        if ih in excluded:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or "gemini bridge" in title.lower():
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = _get_process_basename(int(pid.value))
        proc_low = proc.lower()
        title_low = title.lower()

        priority = 99
        if proc_low == "gemini.exe" or ("gemini" in proc_low and "bridge" not in proc_low):
            priority = 0
        elif proc_low in _BROWSER_EXES and "gemini" in title_low:
            priority = 1
        else:
            return True

        rect = get_window_rect(ih)
        if not rect:
            return True
        if (rect[2] - rect[0]) < 240 or (rect[3] - rect[1]) < 200:
            return True
        matches.append((
            priority,
            {
                "hwnd": ih,
                "title": title,
                "process": proc or "unknown",
                "rect": rect,
                "minimized": bool(user32.IsIconic(hwnd)),
            },
        ))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def apply_3_to_1_layout(target_hwnd: int, hud_hwnd: int) -> dict[str, Any]:
    """Arrange target Gemini window (left ~75%) and HUD window (right ~25%)."""
    if not _win32_ready():
        return {"ok": False, "error": "Win32 排版仅支持 Windows。"}
    if not target_hwnd or not hud_hwnd:
        return {"ok": False, "error": "未找到可排版的 Gemini 目标窗口。"}

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    SW_RESTORE = 9
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010

    if user32.IsZoomed(wintypes.HWND(target_hwnd)) or user32.IsIconic(wintypes.HWND(target_hwnd)):
        user32.ShowWindow(wintypes.HWND(target_hwnd), SW_RESTORE)
    if user32.IsZoomed(wintypes.HWND(hud_hwnd)) or user32.IsIconic(wintypes.HWND(hud_hwnd)):
        user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_RESTORE)

    wl, wt, wr, wb = get_monitor_work_area(target_hwnd)
    work_w = max(800, wr - wl)
    work_h = max(480, wb - wt)
    hud_w = max(350, min(500, int(work_w * 0.25)))
    target_w = max(450, work_w - hud_w)

    user32.SetWindowPos(
        wintypes.HWND(target_hwnd), 0, wl, wt, target_w, work_h, SWP_NOZORDER | SWP_NOACTIVATE
    )
    user32.SetWindowPos(
        wintypes.HWND(hud_hwnd), 0, wl + target_w, wt, hud_w, work_h, SWP_NOZORDER | SWP_NOACTIVATE
    )
    return {
        "ok": True,
        "targetWidth": target_w,
        "hudWidth": hud_w,
        "workHeight": work_h,
    }


class Win32DockFollower:
    """Lightweight background follower that docks the HUD window beside Gemini."""

    def __init__(
        self,
        get_hud_hwnd: Callable[[], int],
        get_exclude_hwnds: Callable[[], set[int]],
        *,
        poll_interval: float = 0.25,
    ) -> None:
        self._get_hud_hwnd = get_hud_hwnd
        self._get_exclude_hwnds = get_exclude_hwnds
        self._poll_interval = poll_interval
        self._enabled = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._last_target: dict[str, Any] | None = None
        self._last_hud_rect: tuple[int, int, int, int] | None = None

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def status(self) -> dict[str, Any]:
        with self._lock:
            tgt = dict(self._last_target) if self._last_target else None
        return {
            "supported": _win32_ready(),
            "enabled": self._enabled.is_set(),
            "target": {
                "title": tgt["title"],
                "process": tgt["process"],
            } if tgt else None,
        }

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if not _win32_ready():
            return {"ok": False, "supported": False, "enabled": False, "error": "仅支持 Windows"}
        if enabled:
            self._enabled.set()
            self._stop.clear()
            self._last_hud_rect = None
            with self._lock:
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._loop, daemon=True)
                    self._thread.start()
            self.sync_once()
        else:
            self._enabled.clear()
            self._last_hud_rect = None
        return {"ok": True, **self.status()}

    def stop(self) -> None:
        self._enabled.clear()
        self._stop.set()

    def arrange_3_to_1(self) -> dict[str, Any]:
        if not _win32_ready():
            return {"ok": False, "error": "仅支持 Windows"}
        hud_hwnd = self._get_hud_hwnd()
        excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
        target = find_gemini_target_hwnd(excludes)
        if not target:
            return {"ok": False, "error": "未检测到正在运行的 Gemini.exe 或 Gemini 浏览器窗口。"}
        with self._lock:
            self._last_target = target
        res = apply_3_to_1_layout(target["hwnd"], hud_hwnd)
        if res.get("ok"):
            self._last_hud_rect = None
            res["target"] = {"title": target["title"], "process": target["process"]}
        return res

    def sync_once(self) -> bool:
        if not _win32_ready() or not self._enabled.is_set():
            return False
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return False
        excludes = set(self._get_exclude_hwnds()) | {hud_hwnd}
        target = find_gemini_target_hwnd(excludes)
        with self._lock:
            self._last_target = target
        if not target:
            return False

        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010

        if target.get("minimized"):
            return False

        tl, tt, tr, tb = target["rect"]
        hud_rect = get_window_rect(hud_hwnd)
        hud_w = (hud_rect[2] - hud_rect[0]) if hud_rect else 400
        hud_w = max(340, min(560, hud_w))
        hud_h = max(480, tb - tt)

        wl, wt, wr, wb = get_monitor_work_area(target["hwnd"])
        if tr + hud_w <= wr + 8:
            nx = tr
        elif tl - hud_w >= wl - 8:
            nx = tl - hud_w
        else:
            nx = max(wl, wr - hud_w)
        ny = max(wt, min(tt, wb - 200))
        nh = min(hud_h, wb - ny)

        desired = (int(nx), int(ny), int(hud_w), int(nh))
        if desired == self._last_hud_rect:
            return True
        user32.SetWindowPos(
            wintypes.HWND(hud_hwnd),
            0,
            desired[0],
            desired[1],
            desired[2],
            desired[3],
            SWP_NOZORDER | SWP_NOACTIVATE,
        )
        self._last_hud_rect = desired
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._enabled.is_set():
                try:
                    self.sync_once()
                except Exception:
                    pass
            time.sleep(self._poll_interval)
