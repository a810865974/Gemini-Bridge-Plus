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


def _is_gemini_browser_title(title_low: str) -> bool:
    """Match actual Gemini web app tab titles; ignore unrelated pages mentioning Gemini."""
    if not title_low:
        return False
    return (
        title_low == "gemini"
        or title_low == "google gemini"
        or title_low.startswith("gemini - ")
        or title_low.startswith("gemini · ")
        or title_low.startswith("google gemini - ")
        or title_low.endswith(" - gemini")
        or title_low.endswith(" · gemini")
        or title_low.endswith(" - google gemini")
    )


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
        elif proc_low in _BROWSER_EXES and _is_gemini_browser_title(title_low):
            priority = 1
        else:
            return True

        is_minimized = bool(user32.IsIconic(hwnd))
        rect = get_window_rect(ih)
        if not is_minimized:
            if not rect:
                return True
            if (rect[2] - rect[0]) < 240 or (rect[3] - rect[1]) < 200:
                return True
        matches.append((
            priority,
            {
                "hwnd": ih,
                "pid": int(pid.value),
                "title": title,
                "process": proc or "unknown",
                "rect": rect,
                "minimized": is_minimized,
                "priority": priority,
            },
        ))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    return matches[0][1]


def _get_shadow_insets(hwnd: int) -> tuple[int, int, int, int]:
    """Return invisible DWM shadow border insets (left, top, right, bottom)."""
    if not _win32_ready() or not hwnd:
        return (0, 0, 0, 0)
    import ctypes
    from ctypes import wintypes

    outer = wintypes.RECT()
    if not ctypes.windll.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(outer)):
        return (0, 0, 0, 0)
    vis = get_window_rect(hwnd)
    if not vis:
        return (0, 0, 0, 0)
    return (
        max(0, vis[0] - outer.left),
        max(0, vis[1] - outer.top),
        max(0, outer.right - vis[2]),
        max(0, outer.bottom - vis[3]),
    )


HUD_SPLIT_RATIO_MAP: dict[str, float] = {
    "3:1": 3.0,
    "3.5:1": 3.5,
    "4:1": 4.0,
}

MIN_TARGET_WIDTH = 420
MIN_TARGET_HEIGHT = 360


def compute_target_rect_for_hud_sizing(
    edge: int,
    hud_outer: tuple[int, int, int, int],
    hud_insets: tuple[int, int, int, int],
    target_vis: tuple[int, int, int, int],
    target_insets: tuple[int, int, int, int],
    work_area: tuple[int, int, int, int],
    *,
    min_target_w: int = MIN_TARGET_WIDTH,
    min_target_h: int = MIN_TARGET_HEIGHT,
) -> tuple[tuple[int, int, int, int] | None, tuple[int, int, int, int] | None]:
    """Compute synchronized target window outer rect (x, y, w, h) when user drags HUD borders.

    Returns (target_outer_xywh, clamped_hud_outer_ltrb).
    - Left/TopLeft/BottomLeft (edges 1, 4, 7): moves shared divider edge of target window.
    - Top/Bottom/corners (edges 3, 4, 5, 6, 7, 8): aligns target vertical edges with HUD.
    - Right edge only (edge 2): resizes HUD outer edge without moving target.
    """
    touches_left = edge in (1, 4, 7)
    touches_top = edge in (3, 4, 5)
    touches_bottom = edge in (6, 7, 8)
    if not (touches_left or touches_top or touches_bottom):
        return None, None

    hl, ht, hr, hb = hud_outer
    hl_in, ht_in, hr_in, hb_in = hud_insets
    tl, tt, tr, tb = target_vis
    tl_in, tt_in, tr_in, tb_in = target_insets
    _wl, wt, _wr, wb = work_area

    hvl = hl + hl_in
    hvt = ht + ht_in
    hvr = hr - hr_in
    hvb = hb - hb_in

    ntl, ntt, ntr, ntb = tl, tt, tr, tb
    new_hl, new_ht, new_hr, new_hb = hl, ht, hr, hb
    clamped = False

    if touches_left:
        # Sync shared divider only when target sits to the left of HUD
        if tl < hvr:
            ntr = hvl
            if ntr - ntl < min_target_w:
                ntr = ntl + min_target_w
                new_hl = ntr - hl_in
                clamped = True

    if touches_top:
        ntt = max(wt, hvt)
        if ntb - ntt < min_target_h:
            ntt = ntb - min_target_h
            new_ht = ntt - ht_in
            clamped = True

    if touches_bottom:
        ntb = min(wb, hvb)
        if ntb - ntt < min_target_h:
            ntb = ntt + min_target_h
            new_hb = ntb + hb_in
            clamped = True

    ox = int(ntl - tl_in)
    oy = int(ntt - tt_in)
    ow = int((ntr - ntl) + tl_in + tr_in)
    oh = int((ntb - ntt) + tt_in + tb_in)
    clamped_hud = (int(new_hl), int(new_ht), int(new_hr), int(new_hb)) if clamped else None
    return (ox, oy, ow, oh), clamped_hud


def parse_hud_split_ratio(ratio: str | None) -> tuple[str, float]:
    key = str(ratio or "").strip()
    if key in HUD_SPLIT_RATIO_MAP:
        return key, HUD_SPLIT_RATIO_MAP[key]
    return "3:1", HUD_SPLIT_RATIO_MAP["3:1"]


def apply_3_to_1_layout(target_hwnd: int, hud_hwnd: int, *, ratio: str = "3:1") -> dict[str, Any]:
    """Arrange target Gemini window (left) and HUD window (right) by split ratio with DWM border compensation."""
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
    SWP_ASYNCWINDOWPOS = 0x4000

    if user32.IsZoomed(wintypes.HWND(target_hwnd)) or user32.IsIconic(wintypes.HWND(target_hwnd)):
        user32.ShowWindow(wintypes.HWND(target_hwnd), SW_RESTORE)
    if user32.IsZoomed(wintypes.HWND(hud_hwnd)) or user32.IsIconic(wintypes.HWND(hud_hwnd)):
        user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_RESTORE)

    ratio_label, ratio_val = parse_hud_split_ratio(ratio)
    wl, wt, wr, wb = get_monitor_work_area(target_hwnd)
    work_w = max(800, wr - wl)
    work_h = max(480, wb - wt)
    hud_w = max(300, min(640, int(round(work_w / (ratio_val + 1.0)))))
    target_w = max(450, work_w - hud_w)

    tl_in, tt_in, tr_in, tb_in = _get_shadow_insets(target_hwnd)
    hl_in, ht_in, hr_in, hb_in = _get_shadow_insets(hud_hwnd)

    user32.SetWindowPos(
        wintypes.HWND(target_hwnd),
        0,
        wl - tl_in,
        wt - tt_in,
        target_w + tl_in + tr_in,
        work_h + tt_in + tb_in,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
    )
    user32.SetWindowPos(
        wintypes.HWND(hud_hwnd),
        0,
        wl + target_w - hl_in,
        wt - ht_in,
        hud_w + hl_in + hr_in,
        work_h + ht_in + hb_in,
        SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
    )
    return {
        "ok": True,
        "ratio": ratio_label,
        "targetWidth": target_w,
        "hudWidth": hud_w,
        "workHeight": work_h,
    }


class Win32DockFollower:
    """Event-driven Win32 magnetic dock using SetWinEventHook + DwmFlush VSync pacing."""

    def __init__(
        self,
        get_hud_hwnd: Callable[[], int],
        get_exclude_hwnds: Callable[[], set[int]],
        *,
        get_hud_window: Callable[[], Any] | None = None,
        poll_interval: float = 0.25,
    ) -> None:
        self._get_hud_hwnd = get_hud_hwnd
        self._get_exclude_hwnds = get_exclude_hwnds
        self._get_hud_window = get_hud_window
        self._enabled = threading.Event()
        self._follow_minimize = threading.Event()
        self._follow_minimize.set()  # Default ON
        self._minimized_by_target: bool = False
        self._minimized_by_target_ts: float = 0.0
        self._target_in_movesize: bool = False
        self._target_movesize_end_ts: float = 0.0
        self._hud_in_movesize: bool = False
        self._hud_movesize_end_ts: float = 0.0
        self._hud_resize_target_hwnd: int = 0
        self._hud_resize_target_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hud_resize_hud_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._hud_resize_last_target_outer: tuple[int, int, int, int] | None = None
        self._stop = threading.Event()
        self._gen: int = 0
        self._thread: threading.Thread | None = None
        self._vsync_thread: threading.Thread | None = None
        self._dirty_event = threading.Event()
        self._pending_hwnd: int = 0
        self._pending_force: bool = False
        self._win_tid: int = 0
        self._lock = threading.Lock()
        self._last_target: dict[str, Any] | None = None
        self._last_hud_outer: tuple[int, int, int, int] | None = None
        self._last_sync_ts: float = 0.0
        self._shadow_insets: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._subclass_hwnd: int = 0
        self._subclass_cb: Any = None
        self._subclass_id: int = 0x47425001  # 'GBP\x01'
        self._max_split_ratio: str = "3:1"

    @property
    def enabled(self) -> bool:
        return self._enabled.is_set()

    def status(self) -> dict[str, Any]:
        with self._lock:
            tgt = dict(self._last_target) if self._last_target else None
        return {
            "supported": _win32_ready(),
            "enabled": self._enabled.is_set(),
            "followMinimize": self._follow_minimize.is_set(),
            "maxSplitRatio": self._max_split_ratio,
            "target": {
                "title": tgt["title"],
                "process": tgt["process"],
            } if tgt else None,
        }

    def set_max_split_ratio(self, ratio: str) -> dict[str, Any]:
        label, _ = parse_hud_split_ratio(ratio)
        self._max_split_ratio = label
        return {"ok": True, **self.status()}

    def set_follow_minimize(self, enabled: bool) -> dict[str, Any]:
        if enabled:
            self._follow_minimize.set()
        else:
            self._follow_minimize.clear()
            self._minimized_by_target = False
        return {"ok": True, **self.status()}

    def _post_quit_to_hook_thread(self) -> None:
        if not _win32_ready():
            return
        with self._lock:
            tid = self._win_tid
        if tid:
            try:
                import ctypes
                WM_QUIT = 0x0012
                ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            except Exception:
                pass

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        if not _win32_ready():
            return {"ok": False, "supported": False, "enabled": False, "error": "仅支持 Windows"}
        if enabled:
            self._enabled.set()
            self._stop.clear()
            self._last_hud_outer = None
            with self._lock:
                self._gen += 1
                my_gen = self._gen
                prev_tid = self._win_tid
                self._win_tid = 0
            if prev_tid:
                try:
                    import ctypes
                    ctypes.windll.user32.PostThreadMessageW(prev_tid, 0x0012, 0, 0)
                except Exception:
                    pass
            with self._lock:
                self._thread = threading.Thread(
                    target=self._hook_pump_loop, args=(my_gen,), daemon=True
                )
                self._thread.start()
                self._vsync_thread = threading.Thread(
                    target=self._vsync_loop, args=(my_gen,), daemon=True
                )
                self._vsync_thread.start()
            self.sync_once()
        else:
            with self._lock:
                self._gen += 1
            self._enabled.clear()
            self._minimized_by_target = False
            self._last_hud_outer = None
            self._dirty_event.set()
            self._post_quit_to_hook_thread()
        return {"ok": True, **self.status()}

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
        self._enabled.clear()
        self._stop.set()
        self._dirty_event.set()
        self._post_quit_to_hook_thread()
        self.uninstall_hud_subclass()

    def _set_hud_minimize_box(self, enabled: bool) -> None:
        """Temporarily clear WS_MINIMIZEBOX during target drag so Aero Shake skips HUD without corrupting WebView2."""
        if not _win32_ready():
            return
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return
        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            GWL_STYLE = -16
            WS_MINIMIZEBOX = 0x00020000
            get_wl = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
            set_wl = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
            get_wl.argtypes = [wintypes.HWND, ctypes.c_int]
            get_wl.restype = ctypes.c_ssize_t
            set_wl.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            set_wl.restype = ctypes.c_ssize_t

            style = int(get_wl(wintypes.HWND(hud_hwnd), GWL_STYLE))
            new_style = (style | WS_MINIMIZEBOX) if enabled else (style & ~WS_MINIMIZEBOX)
            if new_style != style:
                set_wl(wintypes.HWND(hud_hwnd), GWL_STYLE, new_style)
        except Exception:
            pass

    def _start_drag_tracker(self, target_hwnd: int) -> None:
        """High-frequency (~300Hz, <4ms latency) drag-only tracker using live GetWindowRect + sync SetWindowPos."""
        if not _win32_ready() or not target_hwnd:
            return
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return

        def _drag_loop() -> None:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32
            winmm = None
            try:
                winmm = ctypes.windll.winmm
                winmm.timeBeginPeriod(1)
            except Exception:
                winmm = None

            SWP_NOSIZE = 0x0001
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            flags = SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE

            th_w = wintypes.HWND(target_hwnd)
            hh_w = wintypes.HWND(hud_hwnd)
            t_rect = wintypes.RECT()
            h_rect = wintypes.RECT()

            # Snapshot static metrics ONCE at drag start (zero DWM latency inside hot loop)
            tl_in, tt_in, tr_in, _tb_in = _get_shadow_insets(target_hwnd)
            hl_in, ht_in, hr_in, _hb_in = _get_shadow_insets(hud_hwnd)
            self._shadow_insets = (hl_in, ht_in, hr_in, _hb_in)
            wl, wt, wr, wb = get_monitor_work_area(target_hwnd)

            hud_w = 340
            if user32.GetWindowRect(hh_w, ctypes.byref(h_rect)):
                hud_w = max(300, min(560, (h_rect.right - h_rect.left) - hl_in - hr_in))

            gap = 0
            last_pos: tuple[int, int] | None = None
            drag_start = time.monotonic()
            max_drag_sec = float(getattr(self, "_DRAG_MAX_DURATION_SEC", 30.0))
            SM_SWAPBUTTON = 23
            VK_LBUTTON = 0x01
            VK_RBUTTON = 0x02
            primary_vk = VK_RBUTTON if bool(user32.GetSystemMetrics(SM_SWAPBUTTON)) else VK_LBUTTON
            button_up_ticks = 0
            aborted_movesize = False
            try:
                while self._target_in_movesize and self._enabled.is_set() and not self._stop.is_set():
                    elapsed = time.monotonic() - drag_start
                    if elapsed >= max_drag_sec:
                        aborted_movesize = True
                        break
                    if (user32.GetAsyncKeyState(primary_vk) & 0x8000) == 0:
                        button_up_ticks += 1
                        if elapsed >= 0.05 and button_up_ticks >= 8:
                            aborted_movesize = True
                            break
                    else:
                        button_up_ticks = 0
                    if not user32.GetWindowRect(th_w, ctypes.byref(t_rect)):
                        aborted_movesize = True
                        break
                    # Live visual edges (0-frame lag vs DwmGetWindowAttribute)
                    tr = t_rect.right - tr_in
                    tt = t_rect.top + tt_in
                    if tr + gap + hud_w <= wr + 8:
                        vis_x = tr + gap
                    else:
                        vis_x = max(wl, wr - hud_w)
                    vis_y = max(wt, min(tt, wb - 200))
                    ox = int(vis_x - hl_in)
                    oy = int(vis_y - ht_in)
                    pos = (ox, oy)
                    if pos != last_pos:
                        user32.SetWindowPos(hh_w, 0, ox, oy, 0, 0, flags)
                        last_pos = pos
                    time.sleep(0.003)
            except Exception:
                aborted_movesize = True
            finally:
                if winmm is not None:
                    try:
                        winmm.timeEndPeriod(1)
                    except Exception:
                        pass
                if aborted_movesize and self._target_in_movesize:
                    self._target_in_movesize = False
                    self._target_movesize_end_ts = time.perf_counter()
                    self._set_hud_minimize_box(True)
                    self._last_hud_outer = None
                    if self._enabled.is_set() and not self._stop.is_set():
                        self._schedule_vsync_align(target_hwnd, force=True)

        threading.Thread(target=_drag_loop, daemon=True).start()

    def _is_hud_in_movesize_guard(self) -> bool:
        return self._hud_in_movesize or (time.perf_counter() - self._hud_movesize_end_ts) < 0.25

    def _on_hud_entersizemove(self, hud_hwnd: int) -> None:
        if not _win32_ready() or not self._enabled.is_set() or not hud_hwnd:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        target_hwnd = 0
        with self._lock:
            if self._last_target and self._last_target.get("hwnd"):
                cand = int(self._last_target["hwnd"])
                if user32.IsWindow(wintypes.HWND(cand)) and user32.IsWindowVisible(wintypes.HWND(cand)):
                    target_hwnd = cand
        if not target_hwnd:
            excludes = set(self._get_exclude_hwnds()) | {hud_hwnd}
            found = find_gemini_target_hwnd(excludes)
            if found:
                with self._lock:
                    self._last_target = found
                target_hwnd = int(found["hwnd"])

        self._hud_in_movesize = True
        self._hud_resize_last_target_outer = None
        if (
            target_hwnd
            and not user32.IsIconic(wintypes.HWND(target_hwnd))
            and not user32.IsZoomed(wintypes.HWND(target_hwnd))
        ):
            self._hud_resize_target_hwnd = target_hwnd
            self._hud_resize_target_insets = _get_shadow_insets(target_hwnd)
            self._hud_resize_hud_insets = _get_shadow_insets(hud_hwnd)
        else:
            self._hud_resize_target_hwnd = 0

    def _on_hud_sizing(self, edge: int, rect_obj: Any) -> bool:
        target_hwnd = self._hud_resize_target_hwnd
        if not target_hwnd or not self._enabled.is_set():
            return False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if not user32.IsWindow(wintypes.HWND(target_hwnd)) or user32.IsIconic(wintypes.HWND(target_hwnd)):
            return False
        t_vis = get_window_rect(target_hwnd)
        if not t_vis:
            return False
        work_area = get_monitor_work_area(target_hwnd)
        hud_outer = (int(rect_obj.left), int(rect_obj.top), int(rect_obj.right), int(rect_obj.bottom))
        target_outer, clamped_hud = compute_target_rect_for_hud_sizing(
            int(edge),
            hud_outer,
            self._hud_resize_hud_insets,
            t_vis,
            self._hud_resize_target_insets,
            work_area,
        )
        if clamped_hud is not None:
            rect_obj.left, rect_obj.top, rect_obj.right, rect_obj.bottom = clamped_hud
        if target_outer is not None and target_outer != self._hud_resize_last_target_outer:
            ox, oy, ow, oh = target_outer
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            SWP_ASYNCWINDOWPOS = 0x4000
            user32.SetWindowPos(
                wintypes.HWND(target_hwnd),
                0,
                ox,
                oy,
                ow,
                oh,
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
            )
            self._hud_resize_last_target_outer = target_outer
        return clamped_hud is not None

    def _on_hud_exitsizemove(self, hud_hwnd: int) -> None:
        if not self._hud_in_movesize:
            return
        self._hud_in_movesize = False
        self._hud_movesize_end_ts = time.perf_counter()
        self._hud_resize_target_hwnd = 0
        self._hud_resize_last_target_outer = None
        if _win32_ready() and hud_hwnd:
            try:
                import ctypes
                from ctypes import wintypes

                r = wintypes.RECT()
                if ctypes.windll.user32.GetWindowRect(wintypes.HWND(hud_hwnd), ctypes.byref(r)):
                    self._last_hud_outer = (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
            except Exception:
                self._last_hud_outer = None

    def install_hud_subclass(self, window: Any = None) -> bool:
        """Install Win32 subclass on HUD window: Maximize->split, two-way restore, and bidirectional border resize."""
        if not _win32_ready():
            return False
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd:
            return False
        if self._subclass_hwnd == hud_hwnd and self._subclass_cb is not None:
            return True

        import ctypes
        from ctypes import wintypes

        WM_ACTIVATE = 0x0006
        WM_NCDESTROY = 0x0082
        WM_SYSCOMMAND = 0x0112
        WM_SIZING = 0x0214
        WM_ENTERSIZEMOVE = 0x0231
        WM_EXITSIZEMOVE = 0x0232
        SC_MAXIMIZE = 0xF030
        SC_RESTORE = 0xF120

        comctl32 = ctypes.windll.comctl32
        LRESULT = ctypes.c_ssize_t
        UINT_PTR = ctypes.c_size_t
        DWORD_PTR = ctypes.c_size_t

        SUBCLASSPROC = ctypes.WINFUNCTYPE(
            LRESULT,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
            UINT_PTR,
            DWORD_PTR,
        )

        comctl32.SetWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR, DWORD_PTR]
        comctl32.SetWindowSubclass.restype = wintypes.BOOL
        comctl32.RemoveWindowSubclass.argtypes = [wintypes.HWND, SUBCLASSPROC, UINT_PTR]
        comctl32.RemoveWindowSubclass.restype = wintypes.BOOL
        comctl32.DefSubclassProc.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        comctl32.DefSubclassProc.restype = LRESULT

        follower = self
        sid = self._subclass_id

        def _proc(hwnd, msg, wparam, lparam, uid, _ref):
            try:
                if msg == WM_SYSCOMMAND:
                    cmd = int(wparam) & 0xFFF0
                    if cmd == SC_MAXIMIZE:
                        threading.Thread(target=follower.arrange_3_to_1, daemon=True).start()
                        return 0
                    if cmd == SC_RESTORE:
                        if follower._minimized_by_target and (time.perf_counter() - follower._minimized_by_target_ts) > 0.5:
                            threading.Thread(target=follower.restore_target_if_minimized, daemon=True).start()
                elif msg == WM_ENTERSIZEMOVE:
                    follower._on_hud_entersizemove(int(hwnd))
                elif msg == WM_SIZING:
                    if follower._hud_in_movesize and lparam:
                        rect_ptr = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT))
                        if follower._on_hud_sizing(int(wparam), rect_ptr.contents):
                            return 1
                elif msg == WM_EXITSIZEMOVE:
                    follower._on_hud_exitsizemove(int(hwnd))
                elif msg == WM_ACTIVATE:
                    # Guard against OS focus handoff to HUD right as Gemini minimizes.
                    if (
                        (int(wparam) & 0xFFFF) != 0
                        and follower._minimized_by_target
                        and (time.perf_counter() - follower._minimized_by_target_ts) > 0.5
                    ):
                        threading.Thread(target=follower.restore_target_if_minimized, daemon=True).start()
                elif msg == WM_NCDESTROY:
                    comctl32.RemoveWindowSubclass(hwnd, cb_ref, uid)
                    follower._subclass_hwnd = 0
                    follower._subclass_cb = None
            except Exception:
                pass
            return comctl32.DefSubclassProc(hwnd, msg, wparam, lparam)

        cb_ref = SUBCLASSPROC(_proc)

        def _do_install() -> bool:
            ok = bool(comctl32.SetWindowSubclass(wintypes.HWND(hud_hwnd), cb_ref, sid, 0))
            if ok:
                self._subclass_hwnd = hud_hwnd
                self._subclass_cb = cb_ref
            return ok

        # Win32 SetWindowSubclass must run on the window's owning UI thread.
        try:
            native = getattr(window, "native", None) if window is not None else None
            if native is not None and hasattr(native, "InvokeRequired") and native.InvokeRequired:
                import System  # type: ignore

                res_box = [False]

                def _inv():
                    res_box[0] = _do_install()

                native.Invoke(System.Action(_inv))
                return res_box[0]
        except Exception:
            pass
        try:
            return _do_install()
        except Exception:
            return False

    def uninstall_hud_subclass(self) -> None:
        if not _win32_ready() or not self._subclass_hwnd or self._subclass_cb is None:
            return
        try:
            import ctypes
            from ctypes import wintypes
            ctypes.windll.comctl32.RemoveWindowSubclass(
                wintypes.HWND(self._subclass_hwnd),
                self._subclass_cb,
                self._subclass_id,
            )
        except Exception:
            pass
        self._subclass_hwnd = 0
        self._subclass_cb = None

    def restore_target_if_minimized(self) -> bool:
        """Two-way restore: when user clicks/restores minimized HUD, also restore minimized Gemini window."""
        if not _win32_ready() or not self._enabled.is_set() or not self._follow_minimize.is_set():
            return False
        self._minimized_by_target = False
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        with self._lock:
            tgt = self._last_target
        th = int(tgt.get("hwnd") or 0) if tgt else 0
        if (
            not th
            or not user32.IsWindow(wintypes.HWND(th))
            or not user32.IsWindowVisible(wintypes.HWND(th))
        ):
            hud_hwnd = self._get_hud_hwnd()
            excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
            found = find_gemini_target_hwnd(excludes)
            with self._lock:
                self._last_target = found
            th = int(found.get("hwnd") or 0) if found else 0
        if not th:
            return False
        if user32.IsIconic(wintypes.HWND(th)):
            user32.ShowWindow(wintypes.HWND(th), SW_RESTORE)
            try:
                user32.SetForegroundWindow(wintypes.HWND(th))
            except Exception:
                pass
            time.sleep(0.06)
        self._align_to_target_hwnd(th, force=True)
        hud_hwnd = self._get_hud_hwnd()
        if hud_hwnd:
            self._place_hud_above_target(hud_hwnd, th)
        return True

    @staticmethod
    def _place_hud_above_target(hud_hwnd: int, target_hwnd: int) -> None:
        """Place HUD directly ABOVE target_hwnd in Z-order (never behind it, never globally topmost)."""
        if not _win32_ready() or not hud_hwnd or not target_hwnd:
            return
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        GW_HWNDPREV = 3
        HWND_TOP = 0
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        SWP_ASYNCWINDOWPOS = 0x4000

        prev = user32.GetWindow(wintypes.HWND(target_hwnd), GW_HWNDPREV)
        if int(prev or 0) == int(hud_hwnd):
            return
        insert_after = prev if prev else HWND_TOP
        user32.SetWindowPos(
            wintypes.HWND(hud_hwnd),
            wintypes.HWND(insert_after),
            0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_ASYNCWINDOWPOS,
        )

    def _schedule_vsync_align(self, target_hwnd: int, *, force: bool = False) -> None:
        """Coalesce burst LOCATIONCHANGE events into 1 DWM-VSync-aligned update per frame."""
        if not target_hwnd:
            return
        with self._lock:
            self._pending_hwnd = target_hwnd
            if force:
                self._pending_force = True
        self._dirty_event.set()

    def _vsync_loop(self, gen: int) -> None:
        """Sleep at 0% CPU when idle; immediately align on non-drag location/resize events (zero DwmFlush lag)."""
        while self._gen == gen and self._enabled.is_set() and not self._stop.is_set():
            if not self._dirty_event.wait(timeout=0.5):
                continue
            if self._gen != gen or not self._enabled.is_set() or self._stop.is_set():
                break
            self._dirty_event.clear()
            if self._target_in_movesize or self._is_hud_in_movesize_guard():
                # High-frequency drag tracker or HUD border resize handles positioning
                continue
            with self._lock:
                hwnd = self._pending_hwnd
                force = self._pending_force
                self._pending_force = False
            if hwnd:
                try:
                    self._align_to_target_hwnd(hwnd, force=force)
                except Exception:
                    pass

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
        res = apply_3_to_1_layout(target["hwnd"], hud_hwnd, ratio=self._max_split_ratio)
        if res.get("ok"):
            self._last_hud_outer = None
            res["target"] = {"title": target["title"], "process": target["process"]}
        return res

    def _apply_hud_bounds_safe(
        self,
        hud_hwnd: int,
        ox: int,
        oy: int,
        ow: int,
        oh: int,
        flags: int,
        *,
        size_changed: bool,
    ) -> None:
        """Move/resize HUD safely; run size changes on WinForms UI thread to prevent WebView2 corruption."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        SWP_FRAMECHANGED = 0x0020
        RDW_INVALIDATE = 0x0001
        RDW_UPDATENOW = 0x0100
        RDW_ALLCHILDREN = 0x0080

        def _do_pos(native_form: Any = None) -> None:
            eff_flags = (flags | SWP_FRAMECHANGED) if size_changed else flags
            user32.SetWindowPos(wintypes.HWND(hud_hwnd), 0, ox, oy, ow, oh, eff_flags)
            if size_changed:
                if native_form is not None:
                    try:
                        native_form.PerformLayout()
                        native_form.Invalidate(True)
                        native_form.Update()
                    except Exception:
                        pass
                try:
                    user32.RedrawWindow(
                        wintypes.HWND(hud_hwnd),
                        None,
                        None,
                        RDW_INVALIDATE | RDW_UPDATENOW | RDW_ALLCHILDREN,
                    )
                except Exception:
                    pass

        if size_changed and self._get_hud_window is not None:
            try:
                hw = self._get_hud_window()
                native = getattr(hw, "native", None) if hw is not None else None
                if native is not None and hasattr(native, "InvokeRequired") and native.InvokeRequired:
                    import System  # type: ignore

                    native.BeginInvoke(System.Action(lambda: _do_pos(native)))
                    return
                _do_pos(native)
                return
            except Exception:
                pass
        _do_pos(None)

    def _align_to_target_hwnd(self, target_hwnd: int, *, force: bool = False) -> bool:
        """O(1) fast path: align HUD to target_hwnd without EnumWindows."""
        if not _win32_ready() or not self._enabled.is_set() or self._is_hud_in_movesize_guard():
            return False
        now = time.perf_counter()
        hud_hwnd = self._get_hud_hwnd()
        if not hud_hwnd or not target_hwnd:
            return False

        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        if not user32.IsWindow(wintypes.HWND(target_hwnd)) or not user32.IsWindowVisible(wintypes.HWND(target_hwnd)):
            return False
        if user32.IsIconic(wintypes.HWND(target_hwnd)):
            return False
        if user32.IsIconic(wintypes.HWND(hud_hwnd)):
            return False

        t_rect = get_window_rect(target_hwnd)
        if not t_rect:
            return False

        tl, tt, tr, tb = t_rect
        wl, wt, wr, wb = get_monitor_work_area(target_hwnd)
        work_w = max(800, wr - wl)
        hud_vis = get_window_rect(hud_hwnd)
        hud_w = (hud_vis[2] - hud_vis[0]) if hud_vis else 340
        hud_w = max(300, min(max(640, int(work_w * 0.6)), hud_w))
        hud_h = max(480, tb - tt)

        gap = 0
        # Always dock on the RIGHT; if no room on the right, pin to right work-area edge (overlap allowed).
        if tr + gap + hud_w <= wr + 8:
            vis_x = tr + gap
        else:
            vis_x = max(wl, wr - hud_w)
        vis_y = max(wt, min(tt, wb - 200))
        vis_h = min(hud_h, wb - vis_y)

        if force or self._shadow_insets == (0, 0, 0, 0):
            self._shadow_insets = _get_shadow_insets(hud_hwnd)
        hl_in, ht_in, hr_in, hb_in = self._shadow_insets

        ox = int(vis_x - hl_in)
        oy = int(vis_y - ht_in)
        ow = int(hud_w + hl_in + hr_in)
        oh = int(vis_h + ht_in + hb_in)
        desired = (ox, oy, ow, oh)
        if not force and desired == self._last_hud_outer:
            return True

        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010

        flags = SWP_NOZORDER | SWP_NOACTIVATE
        # Pure translation fast path: skip WebView2 DOM re-layout when size is unchanged.
        size_changed = True
        if self._last_hud_outer is not None and self._last_hud_outer[2] == ow and self._last_hud_outer[3] == oh:
            flags |= SWP_NOSIZE
            size_changed = False

        self._apply_hud_bounds_safe(hud_hwnd, ox, oy, ow, oh, flags, size_changed=size_changed)
        self._last_hud_outer = desired
        self._last_sync_ts = now
        return True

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
        th = int(target["hwnd"])
        if target.get("minimized") or user32.IsIconic(wintypes.HWND(th)):
            if self._follow_minimize.is_set() and not user32.IsIconic(wintypes.HWND(hud_hwnd)):
                self._minimized_by_target = True
                self._minimized_by_target_ts = time.perf_counter()
                user32.ShowWindow(wintypes.HWND(hud_hwnd), 7)  # SW_SHOWMINNOACTIVE
            return True
        if user32.IsIconic(wintypes.HWND(hud_hwnd)):
            self._minimized_by_target = False
            user32.ShowWindow(wintypes.HWND(hud_hwnd), 4)  # SW_SHOWNOACTIVATE
            user32.ShowWindow(wintypes.HWND(hud_hwnd), 9)  # SW_RESTORE
            self._last_hud_outer = None
        ok = self._align_to_target_hwnd(th, force=True)
        if ok:
            self._place_hud_above_target(hud_hwnd, th)
        return ok

    def _hook_pump_loop(self, gen: int) -> None:
        """Win32 SetWinEventHook message pump: ~0% idle CPU, instant drag tracking."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        EVENT_SYSTEM_FOREGROUND = 0x0003
        EVENT_SYSTEM_MOVESIZESTART = 0x000A
        EVENT_SYSTEM_MOVESIZEEND = 0x000B
        EVENT_SYSTEM_MINIMIZESTART = 0x0016
        EVENT_SYSTEM_MINIMIZEEND = 0x0017
        EVENT_OBJECT_LOCATIONCHANGE = 0x800B
        OBJID_WINDOW = 0
        WINEVENT_OUTOFCONTEXT = 0x0000
        WINEVENT_SKIPOWNPROCESS = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        SWP_ASYNCWINDOWPOS = 0x4000
        SW_SHOWNOACTIVATE = 4
        SW_MINIMIZE = 6
        SW_SHOWMINNOACTIVE = 7
        SW_RESTORE = 9
        WM_TIMER = 0x0113

        with self._lock:
            if self._gen != gen:
                return
            self._win_tid = int(kernel32.GetCurrentThreadId())

        WinEventProcType = ctypes.WINFUNCTYPE(
            None,
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.HWND,
            wintypes.LONG,
            wintypes.LONG,
            wintypes.DWORD,
            wintypes.DWORD,
        )

        hooks: list[int] = []
        fg_hook: int = 0
        hooked_pid = 0
        target_hwnd = 0
        target_priority = 99

        def _unhook_pid() -> None:
            nonlocal hooks, hooked_pid
            for h in hooks:
                if h:
                    try:
                        user32.UnhookWinEvent(wintypes.HANDLE(h))
                    except Exception:
                        pass
            hooks = []
            hooked_pid = 0

        def _unhook_all() -> None:
            nonlocal fg_hook
            _unhook_pid()
            if fg_hook:
                try:
                    user32.UnhookWinEvent(wintypes.HANDLE(fg_hook))
                except Exception:
                    pass
                fg_hook = 0

        def _restore_hud_for_dock(hud_hwnd: int) -> None:
            if not hud_hwnd or not user32.IsWindow(wintypes.HWND(hud_hwnd)):
                return
            self._minimized_by_target = False
            if user32.IsIconic(wintypes.HWND(hud_hwnd)):
                user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_SHOWNOACTIVATE)
                user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_RESTORE)
            elif not user32.IsWindowVisible(wintypes.HWND(hud_hwnd)):
                user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_SHOWNOACTIVATE)

        def _on_event(_hook, event, hwnd, id_object, id_child, _ev_tid, _ev_time):
            if not self._enabled.is_set() or self._stop.is_set():
                return
            ih = int(hwnd or 0)
            def _restore_if_minimized_by_target() -> None:
                if not self._minimized_by_target:
                    return
                self._minimized_by_target = False
                hud_hwnd = self._get_hud_hwnd()
                if hud_hwnd and user32.IsWindow(wintypes.HWND(hud_hwnd)):
                    user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_SHOWNOACTIVATE)
                    if user32.IsIconic(wintypes.HWND(hud_hwnd)):
                        user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_RESTORE)

            if event == EVENT_OBJECT_LOCATIONCHANGE:
                if ih != target_hwnd or id_object != OBJID_WINDOW or id_child != 0:
                    return
                if self._is_hud_in_movesize_guard():
                    return
                self._schedule_vsync_align(target_hwnd, force=False)
            elif event == EVENT_SYSTEM_MINIMIZESTART:
                if ih == target_hwnd and self._follow_minimize.is_set():
                    hud_hwnd = self._get_hud_hwnd()
                    if (
                        hud_hwnd
                        and user32.IsWindow(wintypes.HWND(hud_hwnd))
                        and user32.IsWindowVisible(wintypes.HWND(hud_hwnd))
                        and not user32.IsIconic(wintypes.HWND(hud_hwnd))
                    ):
                        self._minimized_by_target = True
                        self._minimized_by_target_ts = time.perf_counter()
                        user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_SHOWMINNOACTIVE)
            elif event == EVENT_SYSTEM_MINIMIZEEND:
                if ih == target_hwnd:
                    _restore_if_minimized_by_target()
                    self._schedule_vsync_align(target_hwnd, force=True)
            elif event == EVENT_SYSTEM_MOVESIZESTART:
                if ih == target_hwnd:
                    self._target_in_movesize = True
                    self._set_hud_minimize_box(False)
                    self._start_drag_tracker(target_hwnd)
            elif event == EVENT_SYSTEM_MOVESIZEEND:
                if ih == target_hwnd:
                    self._target_in_movesize = False
                    self._target_movesize_end_ts = time.perf_counter()
                    self._set_hud_minimize_box(True)
                    hud_hwnd = self._get_hud_hwnd()
                    if hud_hwnd and not user32.IsIconic(wintypes.HWND(target_hwnd)) and user32.IsIconic(wintypes.HWND(hud_hwnd)):
                        user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_RESTORE)
                    self._last_hud_outer = None
                    self._schedule_vsync_align(target_hwnd, force=True)
                    if hud_hwnd:
                        self._place_hud_above_target(hud_hwnd, target_hwnd)
            elif event == EVENT_SYSTEM_FOREGROUND:
                if ih == target_hwnd:
                    if not user32.IsIconic(wintypes.HWND(target_hwnd)):
                        _restore_if_minimized_by_target()
                    hud_hwnd = self._get_hud_hwnd()
                    if hud_hwnd:
                        self._place_hud_above_target(hud_hwnd, target_hwnd)
                    self._align_to_target_hwnd(target_hwnd, force=True)
                else:
                    _ensure_hooks()

        cb_ref = WinEventProcType(_on_event)

        def _ensure_fg_hook() -> None:
            nonlocal fg_hook
            if fg_hook:
                return
            flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
            fg_hook = int(
                user32.SetWinEventHook(
                    EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, 0, cb_ref, 0, 0, flags
                )
                or 0
            )

        def _ensure_hooks() -> None:
            nonlocal target_hwnd, target_priority, hooked_pid, hooks
            if self._gen != gen or not self._enabled.is_set():
                return
            _ensure_fg_hook()

            prev_hwnd = target_hwnd
            hud_hwnd = self._get_hud_hwnd()
            excludes = set(self._get_exclude_hwnds()) | ({hud_hwnd} if hud_hwnd else set())
            found = find_gemini_target_hwnd(excludes)
            with self._lock:
                self._last_target = found

            if not found:
                # Host window closed: leave Sidecar HUD untouched (user can drag/minimize freely).
                if target_hwnd:
                    target_hwnd = 0
                    target_priority = 99
                    self._minimized_by_target = False
                    _unhook_pid()
                return

            new_hwnd = int(found["hwnd"])
            new_prio = int(found.get("priority", 99))
            pid = int(found.get("pid") or 0)

            # Fast path: same valid visible target already hooked (unless a higher-priority Gemini.exe appeared).
            if (
                prev_hwnd
                and new_hwnd == prev_hwnd
                and pid == hooked_pid
                and hooks
                and user32.IsWindow(wintypes.HWND(prev_hwnd))
                and user32.IsWindowVisible(wintypes.HWND(prev_hwnd))
            ):
                return

            hwnd_changed = new_hwnd != prev_hwnd
            target_hwnd = new_hwnd
            target_priority = new_prio
            if pid != hooked_pid or not hooks:
                _unhook_pid()
                flags = WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS
                h1 = user32.SetWinEventHook(
                    EVENT_OBJECT_LOCATIONCHANGE, EVENT_OBJECT_LOCATIONCHANGE, 0, cb_ref, pid, 0, flags
                )
                h2 = user32.SetWinEventHook(
                    EVENT_SYSTEM_MOVESIZESTART, EVENT_SYSTEM_MINIMIZEEND, 0, cb_ref, pid, 0, flags
                )
                hooks = [int(h) for h in (h1, h2) if h]
                hooked_pid = pid

            if hwnd_changed:
                self._last_hud_outer = None

            if not (found.get("minimized") or user32.IsIconic(wintypes.HWND(target_hwnd))):
                # Host window appeared/reopened: restore HUD even if minimized/moved while detached, and snap directly.
                if hwnd_changed and hud_hwnd:
                    _restore_hud_for_dock(hud_hwnd)
                self._align_to_target_hwnd(target_hwnd, force=True)
                if hud_hwnd:
                    self._place_hud_above_target(hud_hwnd, target_hwnd)
            elif prev_hwnd == target_hwnd and self._follow_minimize.is_set():
                if hud_hwnd and not user32.IsIconic(wintypes.HWND(hud_hwnd)):
                    self._minimized_by_target = True
                    self._minimized_by_target_ts = time.perf_counter()
                    user32.ShowWindow(wintypes.HWND(hud_hwnd), SW_SHOWMINNOACTIVE)

        timer_id = user32.SetTimer(None, 0, 1500, None)
        _ensure_hooks()

        msg = wintypes.MSG()
        try:
            while self._gen == gen and self._enabled.is_set() and not self._stop.is_set():
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == WM_TIMER:
                    _ensure_hooks()
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if timer_id:
                try:
                    user32.KillTimer(None, timer_id)
                except Exception:
                    pass
            _unhook_all()
            with self._lock:
                if self._gen == gen:
                    self._win_tid = 0
