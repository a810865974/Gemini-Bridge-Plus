"""Sidecar HUD support: project file tree, context assembler, and Win32 docking re-exports (MIT)."""

from __future__ import annotations

import math
import os
from pathlib import Path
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
    "assemble_context_markdown",
    "compute_target_rect_for_hud_sizing",
    "estimate_tokens",
    "find_gemini_target_hwnd",
    "get_monitor_work_area",
    "get_pywebview_hwnd",
    "get_window_rect",
    "list_project_tree",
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
