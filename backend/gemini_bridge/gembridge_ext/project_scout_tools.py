"""Read-only, project-scoped tools exposed to the scout model."""
from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Iterator
from fnmatch import fnmatch
from pathlib import Path

from . import project_memory_ops, redactor
from .config import is_link_or_junction

_SKIP = {".git", "node_modules", "__pycache__", "build", "dist", ".venv", "venv",
         ".pytest_cache", ".ruff_cache"}
_SOURCE = set("""
.py .pyi .js .mjs .cjs .ts .tsx .jsx .vue .svelte .html .css .scss .less .go .rs .java .kt
.c .cc .cpp .h .hpp .cs .rb .php .swift .dart .scala .lua .sh .ps1 .bat .cmd .sql .md .rst
.txt .json .toml .yaml .yml .xml .ini .cfg .gradle .proto .cmake .fs .ex .exs .r .pl .zig
""".split())
_OUTSIDE = "ERROR: path outside project root"
_SENSITIVE = ("credentials.json", "secrets.json", ".env", ".env.*", "*.pem", "*.key",
              "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*")


def _schema(name: str, description: str, properties: dict, *required: str) -> dict:
    return dict(type="function", function=dict(
        name=name, description=description,
        parameters=dict(type="object", properties=properties, required=list(required), additionalProperties=False),
    ))


_STRING = {"type": "string"}
_DIR = {"type": "string", "default": "."}
SCOUT_TOOL_SCHEMAS = [
    _schema("project_memory_read", "只读项目记忆：overview 看模块目录，module 需 module_id，search 需 query 查历史记录。", {
        "view": dict(type="string", enum=["overview", "module", "search"], default="overview"),
        "module_id": _STRING,
        "query": _STRING,
    }),
    _schema("list_files", "递归列出源码相对路径，pattern 为 glob。", {
        "subdir": _DIR, "pattern": _STRING,
    }),
    _schema("grep_code", "默认 regex=false 纯字面量忽略大小写匹配；需正则时显式传 regex=true；自动排除 build/node_modules，返回 path:line 命中。", {
        "query": _STRING, "subdir": _DIR, "regex": dict(type="boolean", default=False), "glob": _STRING,
    }, "query"),
    _schema("read_lines", "按行号读取源码（含首尾行，不传 end 则读到文件末尾，返回头附总行数）。", {
        "path": _STRING, "start": dict(type="integer", default=1), "end": dict(type="integer"),
    }, "path"),
]


def _checked(root: Path, value: str, *, blocked_roots=()) -> Path:
    raw = root / value
    # Reject foreign drives and UNC shares before any filesystem lookup.
    if not raw.is_relative_to(root) or ".." in raw.relative_to(root).parts:
        raise PermissionError
    if os.name == "nt" and any(":" in part or part.rstrip(" .") != part for part in raw.relative_to(root).parts):
        raise PermissionError
    current = root
    for part in raw.relative_to(root).parts:
        current /= part
        if is_link_or_junction(current, check_hardlink=current == raw):
            raise PermissionError
    path = raw.resolve()
    if not path.is_relative_to(root) or any(path.is_relative_to(p) for p in blocked_roots):
        raise PermissionError
    if any(p.lower() in _SKIP for p in path.relative_to(root).parts):
        raise FileNotFoundError
    if any(fnmatch(name.casefold(), pattern) for name in (raw.name, path.name) for pattern in _SENSITIVE):
        raise PermissionError
    return path


def _source(path: Path) -> bool:
    return path.suffix.lower() in _SOURCE or path.name in {"Dockerfile", "Makefile", "CMakeLists.txt"}


def _files(root: Path, base: Path, pattern: str, blocked_roots) -> Iterator[Path]:
    if base.is_file():
        if _source(base) and (not pattern or fnmatch(base.name, pattern) or base.relative_to(root).match(pattern)):
            yield base
        return
    for directory, dirs, names in os.walk(base):
        parent = Path(directory)
        dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP
                         and parent / d not in blocked_roots and not is_link_or_junction(parent / d))
        for name in sorted(names):
            path = parent / name
            if not _source(path) or (pattern and not (fnmatch(name, pattern) or path.relative_to(base).match(pattern))):
                continue
            try:
                safe = _checked(root, str(path), blocked_roots=blocked_roots)
                if safe.is_file():
                    yield safe
            except (OSError, RuntimeError):
                continue


def _search(root: Path, base: Path, args: dict, blocked_roots) -> Iterator[str]:
    query = args["query"]
    if not query:
        raise ValueError
    matcher = re.compile(query if args.get("regex") is True else re.escape(query), re.IGNORECASE)
    for path in _files(root, base, args.get("glob", ""), blocked_roots):
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                for number, line in enumerate(source, 1):
                    if matcher.search(line):
                        yield f"{path.relative_to(root).as_posix()}:{number}: {line.rstrip()}"
        except OSError:
            continue


def _memory(state: Path, pid: str, args: dict) -> str:
    view = args.get("view", "overview")
    if view not in ("overview", "catalog", "module", "search"):
        return "EMPTY_MEMORY"
    query = str(args.get("query") or "").strip()
    if view == "search" and not query:
        return "EMPTY_MEMORY"
    try:
        action = view if view in ("module", "search") else "overview"
        request = dict(view="catalog", moduleId=args.get("module_id", ""),
                       query=query, searchScope="summary", summarizedOnly=True)
        result = project_memory_ops.read_project_memory(
            state, pid, action, request, sync=False,
        )
        if result and result.get("ok", True):
            return json.dumps(redactor.redact_json(result, state_dir=state), ensure_ascii=False)
    except Exception:
        return "EMPTY_MEMORY"
    return "EMPTY_MEMORY"


def _read(root: Path, name: str, args: dict, blocked_roots) -> str:
    if name == "read_lines":
        path = _checked(root, args["path"], blocked_roots=blocked_roots)
        if not _source(path) or not path.is_file():
            return "ERROR: expected source file"
        all_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        total = len(all_lines)
        start = max(1, int(args.get("start") or 1))
        raw_end = args.get("end")
        end = total if raw_end is None or int(raw_end) <= 0 else min(total, int(raw_end))
        lines = [f"L{i}: {all_lines[i - 1]}" for i in range(start, end + 1)] if start <= end else []
        header = f"{path.relative_to(root).as_posix()} (L{start}-L{end} / {total})"
        return "\n".join([header, *lines]) if lines else ""
    base = _checked(root, args.get("subdir", "."), blocked_roots=blocked_roots)
    if name == "list_files":
        paths = _files(root, base, args.get("pattern", ""), blocked_roots)
        return "\n".join(p.relative_to(root).as_posix() for p in paths)
    if name == "grep_code":
        return "\n".join(_search(root, base, args, blocked_roots))
    return "ERROR: unknown tool"


def build_scout_tool_executor(
    root: Path, state_dir: Path, project_id: str, evidence_log: list[dict],
    *, blocked_roots: tuple[Path, ...] = (),
) -> Callable[[str, dict], str]:
    root = root.resolve()
    blocked = {state_dir.resolve(), *(path.resolve() for path in blocked_roots)}

    def execute(name: str, args: dict) -> str:
        try:
            raw = (_memory(state_dir, project_id, args) if name == "project_memory_read"
                   else _read(root, name, args, blocked))
            if not raw:
                return "NO_MATCH"
            if raw in ("EMPTY_MEMORY", "ERROR: expected source file", "ERROR: unknown tool"):
                return raw
            text = redactor.redact_text(raw, state_dir=state_dir)
            key = f"E{len(evidence_log) + 1:02d}"
            evidence_log.append(dict(id=key, tool=name, args=redactor.redact_json(args, state_dir=state_dir),
                                     summary=text[:320]))
            return f"[{key}] {text}"
        except PermissionError:
            return _OUTSIDE
        except (OSError, KeyError, TypeError, ValueError, RuntimeError, OverflowError, re.error):
            return "ERROR: invalid arguments or unreadable path"

    return execute
