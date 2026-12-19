"""Sidecar HUD support: file metadata, token estimation, and Win32 docking re-exports (MIT)."""

from __future__ import annotations

import math
from typing import Any

from .win32_dock import (
    HUD_SPLIT_RATIO_MAP,
    MIN_TARGET_HEIGHT,
    MIN_TARGET_WIDTH,
    Win32DockFollower,
    _BROWSER_EXES,
    _get_process_basename,
    _get_shadow_insets,
    _is_gemini_browser_title,
    _win32_ready,
    apply_3_to_1_layout,
    compute_target_rect_for_hud_sizing,
    find_gemini_target_hwnd,
    get_monitor_work_area,
    get_pywebview_hwnd,
    get_window_rect,
    parse_hud_split_ratio,
)

__all__ = [
    "BINARY_EXTS",
    "HUD_SPLIT_RATIO_MAP",
    "IGNORED_DIRS",
    "LANG_BY_EXT",
    "MIN_TARGET_HEIGHT",
    "MIN_TARGET_WIDTH",
    "Win32DockFollower",
    "_BROWSER_EXES",
    "_build_ascii_tree",
    "_get_process_basename",
    "_get_shadow_insets",
    "_is_gemini_browser_title",
    "_win32_ready",
    "apply_3_to_1_layout",
    "compute_target_rect_for_hud_sizing",
    "estimate_tokens",
    "find_gemini_target_hwnd",
    "get_monitor_work_area",
    "get_pywebview_hwnd",
    "get_window_rect",
    "parse_hud_split_ratio",
]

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
