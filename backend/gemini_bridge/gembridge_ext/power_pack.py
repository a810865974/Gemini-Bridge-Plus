"""Project inspection and document extraction tools for Gemini Bridge Plus (MIT):
- project_inspect: 1-step compound read-only probe (dirs + filename search + grep + read slices)
- parse_doc: local Office & PDF document text extraction (.pdf, .docx, .xlsx, .pptx)
"""
from __future__ import annotations

import ast
import base64
from collections import OrderedDict
from dataclasses import dataclass
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

from .hud_support import BINARY_EXTS, IGNORED_DIRS

MAX_DOC_BYTES = 64 * 1024 * 1024  # 64 MiB
SUPPORTED_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})


def _safe_resolve_in_root(
    root: Path,
    rel_or_abs: str,
    *,
    path_guard: Any = None,
    blocked_roots: tuple[Path, ...] = (),
) -> Path:
    base = Path(root).resolve()
    raw = str(rel_or_abs or "").strip()
    if not raw:
        raise ValueError("Path cannot be empty.")
    p = Path(raw)
    if any(part.casefold() == ".git" for part in p.parts):
        raise PermissionError("Git metadata is not a project document.")
    if callable(path_guard):
        target = Path(path_guard(base, raw)).resolve()
    else:
        target = (p if p.is_absolute() else (base / p)).resolve()
    try:
        rel_parts = target.relative_to(base).parts
    except ValueError as exc:
        raise PermissionError(f"Path escapes project root: {raw}") from exc
    if any(part.casefold() == ".git" for part in rel_parts):
        raise PermissionError("Path must stay in the selected checkout, outside .git.")
    if blocked_roots and _is_blocked_path(target, blocked_roots):
        raise PermissionError(f"Path is inside a protected directory: {raw}")
    return target


def _is_blocked_path(target: Path, blocked_roots: tuple[Path, ...]) -> bool:
    try:
        resolved = target.resolve()
    except OSError:
        resolved = target
    for root in blocked_roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------------------
# 1. project_inspect: 1-step compound read-only exploration
# ---------------------------------------------------------------------------

def _inspect_target(base, raw, path_guard, blocked_roots) -> Path | None:
    try:
        if not raw or raw != raw.strip():
            return None
        return _safe_resolve_in_root(base, raw, path_guard=path_guard, blocked_roots=blocked_roots)
    except (OSError, ValueError, RuntimeError):
        return None


def _blocked_prefixes(base: Path, blocked_roots: tuple[Path, ...]) -> list[str]:
    return [root.relative_to(base).as_posix() for root in blocked_roots if root.is_relative_to(base)]


def _iter_project_files(base: Path, *, max_files: int, blocked_roots: tuple[Path, ...]):
    count = 0
    protected = set(blocked_roots)
    for dirpath, dirnames, filenames in os.walk(base):
        directory = Path(dirpath)
        safe_dirs = []
        for name in sorted(dirnames):
            path = directory / name
            if name.casefold() in IGNORED_DIRS or name.endswith(".egg-info") or path in protected:
                continue
            try:
                info = path.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                continue
            safe_dirs.append(name)
        dirnames[:] = safe_dirs
        for name in sorted(filenames):
            if count >= max_files:
                yield None  # The walker found a candidate beyond its scan budget.
                return
            count += 1
            yield directory / name


def _normalize_rel_path(raw: str) -> str:
    rel = raw.replace("\\", "/") if os.name == "nt" else raw
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def _parse_grep_globs(grep_glob: str | None) -> list[str]:
    def split(value):
        start = depth = 0
        for idx, char in enumerate(value):
            if char == "{":
                depth += 1
            elif char == "}":
                depth = max(0, depth - 1)
            elif char == "," and depth == 0:
                yield value[start:idx].strip()
                start = idx + 1
        yield value[start:].strip()

    patterns = [part for part in split(grep_glob or "") if part]
    expanded = []
    patterns.reverse()
    while patterns:
        pattern = patterns.pop()
        group = re.search(r"\{([^{}]*,[^{}]*)\}", pattern)
        if group:
            alternatives = group[1].split(",", 128)
            if len(alternatives) + len(patterns) + len(expanded) > 128:
                raise ValueError("grep_glob exceeds 128 patterns")
            patterns.extend(
                pattern[:group.start()] + alt.strip() + pattern[group.end():]
                for alt in reversed(alternatives)
            )
        else:
            expanded.append(pattern)
        if len(patterns) + len(expanded) > 128:
            raise ValueError("grep_glob exceeds 128 patterns")
    return expanded


def _matches_globs(rel: str, name: str, globs: list[str]) -> bool:
    if not globs:
        return True
    rel_low = rel.casefold()
    name_low = name.casefold()
    includes = [g for g in globs if not g.startswith("!")]
    excludes = [g[1:] for g in globs if g.startswith("!") and g[1:]]

    def _hit(pat: str) -> bool:
        p = pat.replace("\\", "/").casefold()
        if fnmatch.fnmatch(rel_low, p) or fnmatch.fnmatch(name_low, p):
            return True
        if p.endswith("/**") and rel_low.startswith(p[:-2]):
            return True
        if p.startswith("**/") and (fnmatch.fnmatch(rel_low, p[3:]) or fnmatch.fnmatch(name_low, p[3:])):
            return True
        return False

    if excludes and any(_hit(e) for e in excludes):
        return False
    if includes and not any(_hit(i) for i in includes):
        return False
    return True


_INSPECT_PROCESS_TIMEOUT = 10


def _run_inspect_process(cmd, base, collect, *, no_match_code=None):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError

    extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
    env = os.environ.copy()
    env.pop("RIPGREP_CONFIG_PATH", None)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(base), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", env=env, **extra,
        )
    except OSError:
        return None

    def read_error():
        prefix = proc.stderr.read(2048)
        while proc.stderr.read(8192):
            pass
        return prefix.strip()

    with proc, ThreadPoolExecutor(max_workers=2) as pool:
        diagnostic = pool.submit(read_error)
        future = pool.submit(collect, proc.stdout)
        timed_out = False
        try:
            try:
                rows, reason = future.result(timeout=_INSPECT_PROCESS_TIMEOUT)
                if reason is None:
                    proc.wait(timeout=1)
            except (TimeoutError, subprocess.TimeoutExpired):
                timed_out = True
        finally:
            if proc.poll() is None:
                proc.kill()
        rows, reason = future.result()
        proc.wait()
        error = diagnostic.result()
        if timed_out:
            return rows, "timeout", None
        if reason is None and proc.returncode not in (0, no_match_code):
            return rows, None, error or f"Search process exited with code {proc.returncode}"
        return rows, reason, None


def _filename_match(rel, query, use_glob):
    if use_glob:
        return fnmatch.fnmatch(rel, query) or fnmatch.fnmatch(rel.rsplit("/", 1)[-1], query)
    return query in rel


def _literal_glob(path):
    # The protected prefix is a path, even when its name contains glob metacharacters.
    return "".join(f"[{char}]" if char in "*?[]{}" else char for char in path)


def _rg_exclusions(prefixes):
    args = []
    for rel in prefixes:
        literal = _literal_glob(rel)
        args.extend(["-g", f"!/{literal}/**", "-g", f"!/{literal}"])
    return args


def _search_files_fast(base, query, *, search_limit, rg_bin, fd_bin, prefixes, allowed):
    if rg_bin:
        cmd = [rg_bin, "--files", "--color", "never", "--null", *_rg_exclusions(prefixes)]
    elif fd_bin:
        cmd = [fd_bin, "--type", "f", "--color", "never", "--print0"]
        for rel in prefixes:
            cmd.extend(["--exclude", f"/{_literal_glob(rel)}"])
    else:
        return None

    q_low = query.casefold()
    use_glob = any(ch in query for ch in "*?[")

    def accept(rel):
        parts = rel.split("/")
        return (
            not any(part.casefold() in IGNORED_DIRS or part.endswith(".egg-info") for part in parts[:-1])
            and _filename_match(rel.casefold(), q_low, use_glob)
            and allowed(rel)
        )

    return _run_inspect_process(
        cmd, base, lambda stream: _collect_paths(stream, search_limit, accept),
        no_match_code=1 if rg_bin else None,
    )


def _grep_with_rg(
    base, query, *, regex, max_matches, file_hit_limit, line_len,
    globs, context_lines, files_only, rg_bin, prefixes, allowed,
    case_sensitive: bool = False,
):
    if not rg_bin:
        return None
    if files_only:
        cmd = [rg_bin, "--files-with-matches", "--null", "--color", "never", "--max-filesize", "2M"]
    else:
        cmd = [rg_bin, "--json", "--max-count", str(file_hit_limit), "--max-filesize", "2M", "-n"]
        if context_lines:
            cmd.extend(["-C", str(context_lines)])
    if not regex:
        cmd.append("-F")
    for glob in sorted(globs, key=lambda pattern: pattern.startswith("!")):
        cmd.extend(["-g", glob])
    cmd.extend(["-g", "!**/.git/**", "-g", "!**/.git", *_rg_exclusions(prefixes)])
    cmd.append("-s" if case_sensitive else "-i")
    cmd.extend(["--", query, "."])

    def collect(stream):
        if files_only:
            return _collect_paths(stream, max_matches, allowed)
        return _rg_matches(stream, max_matches, line_len, context_lines, allowed)

    return _run_inspect_process(cmd, base, collect, no_match_code=1)


def _grep_multi_with_rg(
    base, queries, *, max_matches, file_hit_limit, line_len,
    globs, rg_bin, prefixes, allowed, case_sensitive: bool = False,
):
    """Scan multiple fixed-string queries in a single ripgrep pass when context_lines == 0."""
    if not rg_bin or len(queries) < 2:
        return None
    cmd = [rg_bin, "--json", "--max-filesize", "2M", "-n", "-F"]
    for glob in sorted(globs, key=lambda pattern: pattern.startswith("!")):
        cmd.extend(["-g", glob])
    cmd.extend(["-g", "!**/.git/**", "-g", "!**/.git", *_rg_exclusions(prefixes)])
    cmd.append("-s" if case_sensitive else "-i")
    for q in queries:
        cmd.extend(["-e", q])
    cmd.append(".")

    needles = [(q, q if case_sensitive else q.casefold()) for q in queries]

    def collect(stream):
        buckets: dict[str, list[dict[str, Any]]] = {q: [] for q in queries}
        reasons: dict[str, str] = {}
        file_counts: dict[tuple[str, str], int] = {}
        checked_path, accepted = None, False
        for line in stream:
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if ev.get("type") != "match":
                continue
            data = ev["data"]
            rel = _normalize_rel_path((data.get("path") or {}).get("text") or "")
            if rel != checked_path:
                checked_path, accepted = rel, bool(rel and allowed(rel))
            if not accepted:
                continue
            number = data["line_number"]
            raw = data["lines"]
            text = raw.get("text")
            if text is None:
                encoded = base64.b64decode(raw.get("bytes", ""))
                text = encoded.decode("utf-8", errors="replace")
            text = text.rstrip("\r\n")
            hay = text if case_sensitive else text.casefold()
            for q, needle in needles:
                if q in reasons:
                    continue
                pos = hay.find(needle)
                if pos < 0:
                    continue
                fk = (q, rel)
                fc = file_counts.get(fk, 0)
                if fc >= file_hit_limit:
                    continue
                if len(buckets[q]) >= max_matches:
                    reasons[q] = "hit_limit"
                    continue
                file_counts[fk] = fc + 1
                snippet = _hit_window(text, pos, line_len) if len(text) > line_len else text[:line_len]
                buckets[q].append({"path": rel, "line": number, "text": snippet})
            if len(reasons) == len(queries):
                return (buckets, reasons), "hit_limit"
        return (buckets, reasons), None

    proc_out = _run_inspect_process(cmd, base, collect, no_match_code=1)
    if proc_out is None:
        return None
    res, proc_reason, err = proc_out
    if err:
        return None
    buckets, reasons = res
    if proc_reason and proc_reason != "hit_limit":
        for q in queries:
            reasons.setdefault(q, proc_reason)
    return [(buckets[q], reasons.get(q), None) for q in queries]


def _collect_paths(stream, limit, accept):
    paths = []
    pending = ""
    while chunk := stream.read(4096):
        records = (pending + chunk).split("\0")
        pending = records.pop()
        for raw in records:
            rel = _normalize_rel_path(raw)
            if rel and accept(rel):
                if len(paths) >= limit:
                    return paths, "hit_limit"
                paths.append(rel)
    return paths, None


def _hit_window(line, offset, line_len):
    start = max(0, min(offset - line_len // 2, len(line) - line_len))
    return line[start:start + line_len]


def _rg_matches(stream, max_matches, line_len, context_lines, allowed):
    matches = []
    pending = []
    match_count = 0
    last_path, last_line = "", 0
    checked_path, accepted = None, False
    for line in stream:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev_type = ev.get("type")
        if ev_type != "match" and not (context_lines and ev_type == "context"):
            continue
        data = ev["data"]
        rel = _normalize_rel_path((data.get("path") or {}).get("text") or "")
        if rel != checked_path:
            checked_path, accepted = rel, bool(rel and allowed(rel))
            pending.clear()
        if not accepted:
            continue
        number = data["line_number"]
        raw = data["lines"]
        text = raw.get("text")
        if text is None:
            encoded = base64.b64decode(raw.get("bytes", ""))
            text = encoded.decode("utf-8", errors="replace")
        else:
            encoded = text.encode("utf-8")
        text = text.rstrip("\r\n")
        item = {"path": rel, "line": number, "text": text[:line_len]}
        if ev_type == "context":
            item["context"] = True
            if rel == last_path and 0 < number - last_line <= context_lines:
                matches.append(item)
            else:
                pending.append(item)
                pending = pending[-context_lines:]
            continue
        if match_count >= max_matches:
            return matches, "hit_limit"
        matches.extend(row for row in pending if 0 < number - row["line"] <= context_lines)
        pending.clear()
        submatches = data.get("submatches")
        if submatches and len(text) > line_len:
            offset = len(encoded[:submatches[0]["start"]].decode("utf-8", errors="replace"))
            item["text"] = _hit_window(text, offset, line_len)
        matches.append(item)
        match_count += 1
        last_path, last_line = rel, number
    return matches, None


def _casefold_offset(line: str, folded: str, offset: int) -> int:
    if offset < 0 or len(folded) == len(line):
        return offset
    folded_offset = offset
    mapped = 0
    for char in line:
        folded_offset -= len(char.casefold())
        if folded_offset < 0:
            break
        mapped += 1
    return mapped


def _emit_python_grep_hits(
    rel: str,
    lines: list[str],
    hits: dict[int, int],
    context_lines: int,
    line_len: int,
    out: list[dict[str, Any]],
) -> None:
    last_emitted = 0
    for idx in hits:
        lo = max(1, idx - context_lines, last_emitted + 1)
        hi = min(len(lines), idx + context_lines)
        for number in range(lo, hi + 1):
            line = lines[number - 1]
            row = {"path": rel, "line": number, "text": line[:line_len]}
            if number in hits:
                row["text"] = _hit_window(line, hits[number], line_len)
            else:
                row["context"] = True
            out.append(row)
        last_emitted = hi


def _grep_python(
    base, query, *, regex, max_matches, max_files, file_hit_limit, line_len,
    globs, context_lines, files_only, blocked_roots, resolve_candidate,
    case_sensitive: bool = False,
):
    pattern = re.compile(query, 0 if case_sensitive else re.IGNORECASE) if regex else None
    q_low = query if case_sensitive else query.casefold()
    matches = []
    match_count = 0
    reason = None
    for path in _iter_project_files(base, max_files=max_files, blocked_roots=blocked_roots):
        if path is None:
            reason = "scan_limit"
            break
        rel = path.relative_to(base).as_posix()
        if not _matches_globs(rel, path.name, globs):
            continue
        target = resolve_candidate(rel)
        if target is None:
            continue
        try:
            text, _ = _read_inspect_text(target, 2 * 1024 * 1024, hash_content=False)
        except (OSError, ValueError):
            continue
        lines = text.splitlines()
        hits = {}
        for idx, line in enumerate(lines, 1):
            if pattern:
                match = pattern.search(line)
                offset = match.start() if match else -1
            elif case_sensitive:
                offset = line.find(q_low)
            else:
                folded = line.casefold()
                offset = _casefold_offset(line, folded, folded.find(q_low))
            if offset < 0:
                continue
            if match_count >= max_matches:
                reason = "hit_limit"
                break
            match_count += 1
            if files_only:
                matches.append(rel)
                break
            hits[idx] = offset
            if len(hits) >= file_hit_limit:
                break
        if hits:
            _emit_python_grep_hits(rel, lines, hits, context_lines, line_len, matches)
        if reason:
            break
    return matches, reason, None


class _PyGrepState:
    __slots__ = ("pattern", "q_low", "matches", "match_count", "reason", "error", "file_hits")

    def __init__(self, pattern: re.Pattern[str] | None, q_low: str) -> None:
        self.pattern = pattern
        self.q_low = q_low
        self.matches: list[Any] = []
        self.match_count = 0
        self.reason: str | None = None
        self.error: str | None = None
        self.file_hits: dict[int, int] = {}


def _grep_multi_python(
    base, queries, *, regex, max_matches, max_files, file_hit_limit, line_len,
    globs, context_lines, files_only, blocked_roots, resolve_candidate,
    case_sensitive: bool = False,
):
    """Scan multiple queries in a single Python filesystem pass when ripgrep is unavailable."""
    states: list[_PyGrepState] = []
    active_states: list[_PyGrepState] = []
    for query in queries:
        if regex:
            try:
                pat = re.compile(query, 0 if case_sensitive else re.IGNORECASE)
            except (re.error, ValueError, RecursionError, OverflowError) as exc:
                st = _PyGrepState(None, "")
                st.error = str(exc)
                states.append(st)
                continue
            st = _PyGrepState(pat, "")
        else:
            st = _PyGrepState(None, query if case_sensitive else query.casefold())
        states.append(st)
        active_states.append(st)

    if not active_states:
        return [(st.matches, st.reason, st.error) for st in states]

    need_casefold = not regex and not case_sensitive
    for path in _iter_project_files(base, max_files=max_files, blocked_roots=blocked_roots):
        if path is None:
            for st in active_states:
                if st.reason is None:
                    st.reason = "scan_limit"
            break
        rel = path.relative_to(base).as_posix()
        if not _matches_globs(rel, path.name, globs):
            continue
        target = resolve_candidate(rel)
        if target is None:
            continue
        try:
            text, _ = _read_inspect_text(target, 2 * 1024 * 1024, hash_content=False)
        except (OSError, ValueError):
            continue
        lines = text.splitlines()
        file_active = list(active_states)
        for idx, line in enumerate(lines, 1):
            if not file_active:
                break
            folded = line.casefold() if need_casefold else ""
            next_file_active: list[_PyGrepState] = []
            for st in file_active:
                if st.pattern is not None:
                    try:
                        match = st.pattern.search(line)
                    except (re.error, RecursionError) as exc:
                        st.error = str(exc)
                        st.file_hits.clear()
                        continue
                    offset = match.start() if match else -1
                elif case_sensitive:
                    offset = line.find(st.q_low)
                else:
                    offset = _casefold_offset(line, folded, folded.find(st.q_low))
                if offset < 0:
                    next_file_active.append(st)
                    continue
                if st.match_count >= max_matches:
                    st.reason = "hit_limit"
                    continue
                st.match_count += 1
                if files_only:
                    st.matches.append(rel)
                    continue
                st.file_hits[idx] = offset
                if len(st.file_hits) < file_hit_limit:
                    next_file_active.append(st)
            file_active = next_file_active
        for st in active_states:
            if st.file_hits:
                _emit_python_grep_hits(rel, lines, st.file_hits, context_lines, line_len, st.matches)
                st.file_hits.clear()
        active_states = [st for st in active_states if st.reason is None and st.error is None]
        if not active_states:
            break
    return [(st.matches, st.reason, st.error) for st in states]


@dataclass(frozen=True)
class _PythonSymbolIndex:
    outline_lines: tuple[str, ...]
    top_symbols: dict[str, list[tuple[int, int, str]]]
    qualified_methods: dict[str, list[tuple[int, int, str]]]
    unqualified_methods: dict[str, list[tuple[int, int, str]]]
    syntax_error: bool = False


def _build_python_symbol_index(text: str) -> _PythonSymbolIndex:
    try:
        tree = ast.parse(text)
    except (SyntaxError, RecursionError):
        return _PythonSymbolIndex((), {}, {}, {}, syntax_error=True)

    def _outline_span(node: ast.AST) -> str:
        start = getattr(node, "lineno", 0) or 0
        end = getattr(node, "end_lineno", None)
        return f"L{start}-L{end}" if end and end > start else f"L{start}"

    def _node_span(node: ast.AST) -> tuple[int, int]:
        decs = getattr(node, "decorator_list", None) or []
        start = min([getattr(node, "lineno", 1) or 1, *(getattr(d, "lineno", 1) or 1 for d in decs)])
        end = getattr(node, "end_lineno", None) or start
        return int(start), max(int(start), int(end))

    outline: list[str] = []
    top_symbols: dict[str, list[tuple[int, int, str]]] = {}
    qualified_methods: dict[str, list[tuple[int, int, str]]] = {}
    unqualified_methods: dict[str, list[tuple[int, int, str]]] = {}

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = [
                getattr(b, "id", None) or getattr(b, "attr", None) or ""
                for b in node.bases[:2]
            ]
            base_s = f"({','.join(b for b in bases if b)})" if any(bases) else ""
            outline.append(f"class {node.name}{base_s}:{_outline_span(node)}")
            s, e = _node_span(node)
            top_symbols.setdefault(node.name, []).append((s, e, node.name))
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async " if isinstance(child, ast.AsyncFunctionDef) else ""
                    qname = f"{node.name}.{child.name}"
                    outline.append(f"  {prefix}{qname}:{_outline_span(child)}")
                    cs, ce = _node_span(child)
                    entry = (cs, ce, qname)
                    qualified_methods.setdefault(qname, []).append(entry)
                    unqualified_methods.setdefault(child.name, []).append(entry)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            outline.append(f"{prefix} {node.name}:{_outline_span(node)}")
            s, e = _node_span(node)
            top_symbols.setdefault(node.name, []).append((s, e, node.name))

    return _PythonSymbolIndex(
        outline_lines=tuple(outline),
        top_symbols=top_symbols,
        qualified_methods=qualified_methods,
        unqualified_methods=unqualified_methods,
        syntax_error=False,
    )


def _outline_python_symbols(
    text: str,
    *,
    max_syms: int = 80,
    py_index: _PythonSymbolIndex | None = None,
) -> tuple[list[str], bool]:
    idx = py_index if py_index is not None else _build_python_symbol_index(text)
    if idx.syntax_error:
        raise SyntaxError("invalid syntax")
    syms = list(idx.outline_lines)
    truncated = len(syms) > max_syms
    return syms[:max_syms], truncated


def _outline_file_symbols(
    text: str,
    ext: str,
    *,
    max_syms: int,
    py_index: _PythonSymbolIndex | None = None,
):
    ext = ext.casefold()
    if ext == ".py":
        try:
            symbols, truncated = _outline_python_symbols(text, max_syms=max_syms, py_index=py_index)
        except SyntaxError:
            return [], False, "syntax_error"
        return symbols, truncated, None
    if ext in (".md", ".markdown"):
        headings = []
        fence = ""
        for idx, line in enumerate(text.splitlines(), 1):
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if fence:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = ""
                continue
            if marker:
                fence = marker[1]
                continue
            heading = re.match(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*$", line)
            if heading:
                headings.append(f"{heading[1]} {heading[2].strip()[:80]}:L{idx}")
                if len(headings) > max_syms:
                    break
        return headings[:max_syms], len(headings) > max_syms, None

    from .multi_engine.prompt_hygiene import _REPO_MAP_CODE_EXTS, _extract_regex_symbols

    if ext not in _REPO_MAP_CODE_EXTS:
        return [], False, "unsupported_ext"
    symbols = _extract_regex_symbols(text, ext, max_syms=max_syms + 1, preserve_order=True)
    return symbols[:max_syms], len(symbols) > max_syms, None


def _read_inspect_text(path: Path, limit: int, *, hash_content: bool = True):
    from ..platform_files import open_read

    if path.suffix.casefold() in BINARY_EXTS:
        raise ValueError("binary_file")
    with os.fdopen(open_read(path), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not_found")
        if info.st_size > limit:
            raise ValueError("file_too_large")
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("file_too_large")
    if b"\0" in data[:8192]:
        raise ValueError("binary_file")
    digest = hashlib.sha256(data).hexdigest() if hash_content else None
    return data.decode("utf-8-sig", errors="replace"), digest


def _numbered_slice(lines, start, count, max_chars, *, end_line: int | None = None):
    limit = len(lines) if end_line is None else max(0, min(len(lines), end_line))
    chunks = []
    used = 0
    end = None
    for number in range(start, min(limit + 1, start + count)):
        chunk = ("\n" if chunks else "") + f"{number}: {lines[number - 1]}"
        if used + len(chunk) > max_chars:
            out_end = end if chunks else (number if max_chars > 0 else None)
            return "".join(chunks) + chunk[:max_chars - used], out_end, True
        chunks.append(chunk)
        used += len(chunk)
        end = number
    return "".join(chunks), end, end is not None and end < limit


def _locate_python_symbol(
    text: str,
    symbol: str,
    *,
    py_index: _PythonSymbolIndex | None = None,
) -> tuple[list[tuple[int, int, str]], str | None]:
    """Locate exact Python symbol line spans (supporting decorators, classes, functions, Class.method)."""
    idx = py_index if py_index is not None else _build_python_symbol_index(text)
    if idx.syntax_error:
        return [], "syntax_error"
    target = str(symbol or "").strip()
    if not target:
        return [], "empty_symbol"
    if "." in target:
        return list(idx.qualified_methods.get(target, ())), None
    exact_top = idx.top_symbols.get(target)
    if exact_top:
        return list(exact_top), None
    return list(idx.unqualified_methods.get(target, ())), None


def _locate_approx_symbol(text: str, symbol: str) -> list[tuple[int, int, str]]:
    """Approximate regex declaration fallback for non-Python files (JS/TS/Go/Rust/etc.)."""
    target = str(symbol or "").strip()
    if not target:
        return []
    leaf = target.split(".")[-1]
    escaped = re.escape(leaf)
    pattern = re.compile(
        rf"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?"
        rf"(?:function\*?|class|def|fn|func|const|let|var)\s+{escaped}\b"
        rf"|^\s*(?:async\s+)?{escaped}\s*\([^)]*\)\s*\{{",
    )
    lines = text.splitlines()
    hits: list[tuple[int, int, str]] = []
    for idx, line in enumerate(lines, 1):
        if pattern.search(line):
            end = min(len(lines), idx + 60)
            hits.append((idx, end, leaf))
            if len(hits) >= 8:
                break
    return hits


def _expand_adaptive_grep_context(
    base: Path,
    matches: list[dict[str, Any]],
    *,
    line_len: int,
    resolve_candidate,
    char_budget: int = 12_000,
    cached_read=None,
) -> list[dict[str, Any]]:
    """Expand sparse grep matches with ±5 (1-3 hits) or ±2 (4-10 hits) merged context lines."""
    hit_count = sum(1 for row in matches if isinstance(row, dict) and not row.get("context"))
    if hit_count <= 0 or hit_count > 10:
        return matches
    radius = 5 if hit_count <= 3 else 2

    hits_by_file: dict[str, dict[int, dict[str, Any]]] = {}
    file_order: list[str] = []
    for row in matches:
        if not isinstance(row, dict) or row.get("context"):
            continue
        rel = str(row.get("path") or "")
        ln = int(row.get("line") or 0)
        if not rel or ln <= 0:
            continue
        if rel not in hits_by_file:
            hits_by_file[rel] = {}
            file_order.append(rel)
        hits_by_file[rel][ln] = row

    expanded: list[dict[str, Any]] = []
    used_chars = 0
    for rel in file_order:
        hit_map = hits_by_file[rel]
        target = resolve_candidate(rel)
        if target is None:
            expanded.extend(hit_map.values())
            continue
        try:
            if cached_read is not None:
                _, _, lines = cached_read(target, 2 * 1024 * 1024)
            else:
                text, _ = _read_inspect_text(target, 2 * 1024 * 1024, hash_content=False)
                lines = text.splitlines()
        except (OSError, ValueError):
            expanded.extend(hit_map.values())
            continue
        last_emitted = 0
        for ln in sorted(hit_map):
            lo = max(1, ln - radius, last_emitted + 1)
            hi = min(len(lines), ln + radius)
            for number in range(lo, hi + 1):
                if number in hit_map:
                    row = hit_map[number]
                    used_chars += len(str(row.get("text") or "")) + 24
                    expanded.append(row)
                else:
                    if used_chars >= char_budget:
                        continue
                    snippet = lines[number - 1][:line_len]
                    used_chars += len(snippet) + 24
                    expanded.append({"path": rel, "line": number, "text": snippet, "context": True})
            last_emitted = max(last_emitted, hi)
    return expanded


_DEFAULT_READ_INSPECT_TEXT = _read_inspect_text


def _find_enclosing_symbol_span(symbols: list[str], line_num: int) -> tuple[str, int, int] | None:
    """Find the tightest ``name:start-end`` symbol containing ``line_num`` (1-indexed)."""
    best: tuple[int, str, int, int] | None = None
    for entry in symbols:
        if ":" not in entry:
            continue
        head, span = entry.rsplit(":", 1)
        if "-" not in span:
            continue
        s_str, e_str = span.split("-", 1)
        s_num, e_num = s_str.lstrip("L"), e_str.lstrip("L")
        if not (s_num.isdigit() and e_num.isdigit()):
            continue
        start_ln, end_ln = int(s_num), int(e_num)
        if start_ln <= line_num <= end_ln:
            width = end_ln - start_ln
            if best is None or width < best[0]:
                best = (width, head.strip(), start_ln, end_ln)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _attach_enclosing_symbols(
    matches: list[dict[str, Any]],
    *,
    resolve_candidate: Any,
    cached_read: Any,
    cached_outline: Any,
    max_symbol_lines: int = 120,
) -> list[dict[str, Any]]:
    """For sparse grep hits (1..3 non-context hits), attach enclosing symbol body + whole-file sha256."""
    hit_rows = [m for m in matches if isinstance(m, dict) and not m.get("context")]
    if not hit_rows or len(hit_rows) > 3:
        return matches
    for row in hit_rows:
        rel = str(row.get("path") or "")
        line_num = int(row.get("line") or 0)
        if not rel or line_num <= 0:
            continue
        target = resolve_candidate(rel)
        if target is None:
            continue
        try:
            content, digest, lines = cached_read(target, 2 * 1024 * 1024)
            symbols, _, status = cached_outline(target, content, target.suffix, 200)
        except (OSError, ValueError):
            continue
        if status or not symbols:
            continue
        found = _find_enclosing_symbol_span(symbols, line_num)
        if found is None:
            continue
        sym_name, start_ln, end_ln = found
        if end_ln - start_ln + 1 > max_symbol_lines:
            continue
        slice_lines = lines[max(0, start_ln - 1):end_ln]
        numbered = "\n".join(f"{start_ln + idx}: {ln}" for idx, ln in enumerate(slice_lines))
        row["enclosing_symbol"] = {
            "name": sym_name,
            "start_line": start_ln,
            "end_line": end_ln,
            "sha256": digest,
            "content": numbered,
        }
    return matches


def _clamp_expand_int(value: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(lo, min(hi, parsed))


def _anchor_centered_slice(
    lines: list[str],
    anchor_line: int,
    max_lines: int,
    max_chars: int,
) -> tuple[int, int | None, str, bool]:
    """Slice up to max_lines / max_chars around anchor_line, prioritizing anchor_line."""
    if not lines or max_lines <= 0 or max_chars <= 0:
        return anchor_line, None, "", False
    anchor_idx = max(1, min(len(lines), anchor_line))
    anchor_row = f"{anchor_idx}: {lines[anchor_idx - 1]}"
    if len(anchor_row) > max_chars:
        return anchor_idx, anchor_idx, anchor_row[:max_chars], True

    lo = anchor_idx
    hi = anchor_idx
    total_chars = len(anchor_row)
    rows_count = 1
    truncated = False
    can_prev = lo > 1
    can_next = hi < len(lines)
    # Expand symmetrically around anchor_line (alternating before/after) within line & char budgets.
    prefer_prev = True
    while rows_count < max_lines and (can_prev or can_next):
        order = ("prev", "next") if prefer_prev else ("next", "prev")
        prefer_prev = not prefer_prev
        progressed = False
        for side in order:
            if rows_count >= max_lines:
                break
            if side == "prev" and can_prev:
                cand_idx = lo - 1
                cand_row = f"{cand_idx}: {lines[cand_idx - 1]}"
                cost = len(cand_row) + 1  # +1 for joining newline
                if total_chars + cost <= max_chars:
                    lo = cand_idx
                    total_chars += cost
                    rows_count += 1
                    can_prev = lo > 1
                    progressed = True
                    break
                truncated = True
                can_prev = False
            elif side == "next" and can_next:
                cand_idx = hi + 1
                cand_row = f"{cand_idx}: {lines[cand_idx - 1]}"
                cost = len(cand_row) + 1
                if total_chars + cost <= max_chars:
                    hi = cand_idx
                    total_chars += cost
                    rows_count += 1
                    can_next = hi < len(lines)
                    progressed = True
                    break
                truncated = True
                can_next = False
        if not progressed:
            break

    content = "\n".join(f"{num}: {lines[num - 1]}" for num in range(lo, hi + 1))
    return lo, hi, content, truncated


def _expand_inspect_hits(
    expand_hits: dict[str, Any],
    *,
    base: Path,
    search_hits: list[str] | None,
    grep_results: dict[str, list[dict[str, Any]]] | None,
    resolve_candidate,
    cached_read,
    cached_outline,
    cached_py_symbols,
    outline_limit: int,
    max_lines_cap: int,
) -> list[dict[str, Any]]:
    limit = _clamp_expand_int(expand_hits.get("limit"), 3, 1, 6)
    raw_outline = expand_hits.get("outline", True)
    want_outline = raw_outline if isinstance(raw_outline, bool) else True
    raw_symbols = expand_hits.get("symbols")
    req_symbols: list[str] = []
    if isinstance(raw_symbols, (list, tuple)):
        seen_syms: set[str] = set()
        for raw_sym in raw_symbols:
            if not isinstance(raw_sym, str):
                continue
            sym = raw_sym.strip()
            if sym and sym not in seen_syms:
                seen_syms.add(sym)
                req_symbols.append(sym)
                if len(req_symbols) >= 8:
                    break
    fallback_lines = _clamp_expand_int(expand_hits.get("fallback_lines"), 0, 0, 200)
    max_total_chars = _clamp_expand_int(expand_hits.get("max_total_chars"), 12_000, 1_000, 32_000)

    candidates: list[str] = []
    seen_paths: set[str] = set()
    first_grep_line: dict[str, int] = {}

    if isinstance(search_hits, list):
        for raw_rel in search_hits:
            rel = str(raw_rel or "").strip()
            if rel and rel not in seen_paths:
                seen_paths.add(rel)
                candidates.append(rel)

    if isinstance(grep_results, dict):
        for rows in grep_results.values():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                rel = str(row.get("path") or "").strip()
                if not rel:
                    continue
                line_num = int(row.get("line") or 0)
                if line_num > 0 and not row.get("context") and rel not in first_grep_line:
                    first_grep_line[rel] = line_num
                if rel not in seen_paths:
                    seen_paths.add(rel)
                    candidates.append(rel)

    expanded: list[dict[str, Any]] = []
    used_chars = 0
    for rel in candidates[:limit]:
        target = resolve_candidate(rel)
        if target is None:
            continue
        rel_posix = target.relative_to(base).as_posix()
        try:
            content, digest, lines = cached_read(target, 2 * 1024 * 1024)
        except (OSError, ValueError):
            continue

        entry: dict[str, Any] = {"path": rel_posix, "sha256": digest, "total_lines": len(lines)}
        entry_truncated = False

        if want_outline:
            try:
                out_syms, out_trunc, out_status = cached_outline(target, content, target.suffix, outline_limit)
            except (RecursionError, SyntaxError, ValueError):
                out_syms, out_trunc, out_status = [], False, "parse_error"
            if not out_status:
                kept_outline: list[str] = []
                for sym_sig in out_syms:
                    cost = len(sym_sig) + 2
                    if used_chars + cost > max_total_chars:
                        entry_truncated = True
                        break
                    kept_outline.append(sym_sig)
                    used_chars += cost
                entry["outline"] = kept_outline
                if out_trunc:
                    entry_truncated = True

        matched_symbols: list[dict[str, Any]] = []
        if req_symbols:
            is_py = target.suffix.casefold() in (".py", ".pyi")
            try:
                py_idx = cached_py_symbols(target, content) if is_py else None
            except (RecursionError, SyntaxError, ValueError):
                py_idx = _PythonSymbolIndex((), {}, {}, {}, syntax_error=True)
            for sym in req_symbols:
                budget_left = max_total_chars - used_chars
                if budget_left <= 0:
                    entry_truncated = True
                    break
                approximate = False
                if is_py:
                    matches, status = _locate_python_symbol(content, sym, py_index=py_idx)
                    if status == "syntax_error":
                        matches = _locate_approx_symbol(content, sym)
                        approximate = True
                else:
                    matches = _locate_approx_symbol(content, sym)
                    approximate = True
                if not matches:
                    continue
                start, end_target, matched_name = matches[0]
                span_lines = min(max_lines_cap, max(1, end_target - start + 1))
                numbered, actual_end, sym_trunc = _numbered_slice(
                    lines, start, span_lines, budget_left, end_line=end_target,
                )
                if actual_end is not None and actual_end < end_target:
                    sym_trunc = True
                used_chars += len(numbered)
                sym_item: dict[str, Any] = {
                    "symbol": sym,
                    "matched_symbol": matched_name,
                    "start_line": start,
                    "end_line": actual_end,
                    "content": numbered,
                }
                if sym_trunc:
                    sym_item["truncated"] = True
                    entry_truncated = True
                if approximate:
                    sym_item["approximate"] = True
                matched_symbols.append(sym_item)
            if matched_symbols:
                entry["symbols"] = matched_symbols

        if fallback_lines > 0 and (not req_symbols or not matched_symbols):
            hit_line = first_grep_line.get(rel_posix) or first_grep_line.get(rel) or 0
            budget_left = max_total_chars - used_chars
            if budget_left > 0:
                if hit_line > 0:
                    start_line, actual_end, numbered, snip_trunc = _anchor_centered_slice(
                        lines, hit_line, fallback_lines, budget_left,
                    )
                else:
                    start_line = 1
                    numbered, actual_end, snip_trunc = _numbered_slice(
                        lines, start_line, fallback_lines, budget_left,
                    )
                used_chars += len(numbered)
                snippet: dict[str, Any] = {
                    "start_line": start_line,
                    "end_line": actual_end,
                    "content": numbered,
                }
                if hit_line > 0:
                    snippet["anchor_line"] = hit_line
                expected_end = min(len(lines), start_line + fallback_lines - 1)
                if snip_trunc or (actual_end is None and lines) or (hit_line <= 0 and actual_end is not None and actual_end < expected_end and used_chars >= max_total_chars):
                    snippet["truncated"] = True
                    entry_truncated = True
                entry["snippet"] = snippet
            else:
                entry_truncated = True

        if entry_truncated:
            entry["truncated"] = True
        expanded.append(entry)

    return expanded


def project_inspect_impl(
    root: Path,
    *,
    list_dirs: list[str] | None = None,
    search_query: str | None = None,
    grep_queries: list[str] | None = None,
    grep_regex: bool = False,
    grep_case_sensitive: bool = False,
    grep_glob: str | None = None,
    grep_context: int | None = None,
    grep_files_only: bool = False,
    grep_expand: str | None = None,
    outline_files: list[str] | None = None,
    read_items: list[Any] | None = None,
    read_symbols: list[Any] | None = None,
    expand_hits: dict[str, Any] | None = None,
    path_guard: Any = None,
    blocked_roots: tuple[Path, ...] = (),
    compact_limits: bool | None = None,
) -> dict[str, Any]:
    if compact_limits is None:
        from .config import is_token_saving_enabled

        compact_limits = is_token_saving_enabled("inspectCompactLimits")
    max_files = 4000 if compact_limits else 12000
    dir_limit = 120 if compact_limits else 300
    search_limit = 60 if compact_limits else 200
    grep_limit = 30 if compact_limits else 120
    file_hit_limit = 8 if compact_limits else 30
    line_len = 240 if compact_limits else 500
    outline_limit = 80 if compact_limits else 200
    default_lines = 120 if compact_limits else 250
    max_lines_cap = 300 if compact_limits else 800
    max_read_chars = 18_000 if compact_limits else 60_000

    base = Path(root).resolve()
    result: dict[str, Any] = {"ok": True, "root": str(base)}
    blocked_roots = tuple(path.resolve() for path in blocked_roots)
    prefixes = _blocked_prefixes(base, blocked_roots)
    scan_allowed = not any(base.is_relative_to(path) for path in blocked_roots)
    rg_bin = shutil.which("rg") if scan_allowed and (search_query or grep_queries) else None
    fd_bin = shutil.which("fd") if scan_allowed and search_query and not rg_bin else None

    def resolve_candidate(rel):
        target = _inspect_target(base, rel, path_guard, blocked_roots)
        return target if target is not None and target.is_file() else None

    def allowed(rel):
        return resolve_candidate(rel) is not None

    if list_dirs:
        dirs_out: dict[str, Any] = {}
        truncated_dirs: list[str] = []
        for raw in list_dirs[:8]:
            rel_key = str(raw or ".").strip() or "."
            try:
                directory = _safe_resolve_in_root(base, rel_key, path_guard=path_guard, blocked_roots=blocked_roots)
                if not directory.is_dir():
                    dirs_out[rel_key] = {"error": "not_a_directory"}
                    continue
                entries = []
                with os.scandir(directory) as iterator:
                    ordered = sorted(iterator, key=lambda ent: (not ent.is_dir(follow_symlinks=False), ent.name.casefold()))
                    for ent in ordered:
                        if ent.name.casefold() in IGNORED_DIRS:
                            continue
                        if _inspect_target(base, ent.path, path_guard, blocked_roots) is None:
                            continue
                        if len(entries) >= dir_limit:
                            truncated_dirs.append(rel_key)
                            break
                        entries.append(ent.name + ("/" if ent.is_dir(follow_symlinks=False) else ""))
                dirs_out[rel_key] = entries
            except Exception as exc:
                dirs_out[rel_key] = {"error": str(exc)}
        result["dirs"] = dirs_out
        if truncated_dirs:
            result["truncated_dirs"] = truncated_dirs

    if search_query and str(search_query).strip():
        query = str(search_query).strip()
        hits, reason, error = [], None, None
        if scan_allowed:
            fast = _search_files_fast(
                base, query, search_limit=search_limit, rg_bin=rg_bin, fd_bin=fd_bin,
                prefixes=prefixes, allowed=allowed,
            )
            if fast is not None:
                hits, reason, error = fast
            else:
                q_low = query.casefold()
                use_glob = any(ch in query for ch in "*?[")
                for path in _iter_project_files(base, max_files=max_files, blocked_roots=blocked_roots):
                    if path is None:
                        reason = "scan_limit"
                        break
                    rel = path.relative_to(base).as_posix()
                    if _filename_match(rel.casefold(), q_low, use_glob) and allowed(rel):
                        if len(hits) >= search_limit:
                            reason = "hit_limit"
                            break
                        hits.append(rel)
        result["search_hits"] = hits
        if reason:
            result.update(search_truncated=True, search_truncated_reason=reason)
        if error:
            result["search_error"] = error

    from .workspace_index import get_shared_workspace_index

    shared_index = get_shared_workspace_index()
    use_shared_index = _read_inspect_text is _DEFAULT_READ_INSPECT_TEXT
    cache_lock = threading.Lock()
    file_cache: dict[Path, tuple[str, str, list[str], int]] = {}
    py_sym_cache: dict[Path, tuple[str, _PythonSymbolIndex]] = {}

    def _cached_read(p: Path, max_bytes: int) -> tuple[str, str, list[str]]:
        if use_shared_index:
            return shared_index.get_or_read(p, max_bytes, _read_inspect_text)
        with cache_lock:
            cached = file_cache.get(p)
            if cached is not None and cached[3] <= max_bytes:
                return cached[0], cached[1], cached[2]
        content, digest = _read_inspect_text(p, max_bytes)
        lines = content.splitlines()
        with cache_lock:
            file_cache[p] = (content, digest, lines, max_bytes)
        return content, digest, lines

    def _cached_py_symbols(p: Path, text: str) -> _PythonSymbolIndex:
        if use_shared_index:
            return shared_index.get_or_py_symbols(p, text, _build_python_symbol_index)
        with cache_lock:
            cached = py_sym_cache.get(p)
            if cached is not None and cached[0] is text:
                return cached[1]
        idx = _build_python_symbol_index(text)
        with cache_lock:
            py_sym_cache[p] = (text, idx)
        return idx

    def _cached_outline(p: Path, text: str, ext: str, max_syms: int):
        if ext.casefold() == ".py":
            def _py_outliner(t: str, e: str, m: int):
                return _outline_file_symbols(t, e, max_syms=m, py_index=_cached_py_symbols(p, t))

            if use_shared_index:
                return shared_index.get_or_outline(p, text, ext, max_syms, _py_outliner)
            return _py_outliner(text, ext, max_syms)
        if use_shared_index:
            return shared_index.get_or_outline(
                p, text, ext, max_syms, lambda t, e, m: _outline_file_symbols(t, e, max_syms=m)
            )
        return _outline_file_symbols(text, ext, max_syms=max_syms)

    if grep_queries:
        clean_queries = list(dict.fromkeys(q for raw in grep_queries[:6] if (q := str(raw or "").strip())))
        auto_context = grep_context is None and not grep_files_only
        ctx_lines = 0 if auto_context else max(0, min(5, int(grep_context or 0)))
        glob_error = None
        try:
            globs = _parse_grep_globs(grep_glob)
        except ValueError as exc:
            globs, glob_error = [], str(exc)

        def run_grep(query):
            if glob_error or not scan_allowed:
                return [], None, glob_error
            options = dict(
                regex=grep_regex, max_matches=grep_limit, file_hit_limit=file_hit_limit,
                line_len=line_len, globs=globs, context_lines=ctx_lines, files_only=bool(grep_files_only),
                case_sensitive=bool(grep_case_sensitive),
            )
            try:
                fast = _grep_with_rg(base, query, **options, rg_bin=rg_bin, prefixes=prefixes, allowed=allowed)
                if fast is not None:
                    matches, reason, err = fast
                else:
                    matches, reason, err = _grep_python(
                        base, query, **options, max_files=max_files,
                        blocked_roots=blocked_roots, resolve_candidate=resolve_candidate,
                    )
                if auto_context and not err and matches:
                    matches = _expand_adaptive_grep_context(
                        base, matches, line_len=line_len, resolve_candidate=resolve_candidate,
                        cached_read=_cached_read,
                    )
                return matches, reason, err
            except (re.error, OSError, ValueError, RecursionError) as exc:
                return [], None, str(exc)

        batched_rows = None
        if (
            len(clean_queries) > 1
            and not glob_error
            and scan_allowed
            and rg_bin
            and not grep_regex
            and not grep_files_only
            and ctx_lines == 0
        ):
            batched_rows = _grep_multi_with_rg(
                base, clean_queries,
                max_matches=grep_limit, file_hit_limit=file_hit_limit,
                line_len=line_len, globs=globs, rg_bin=rg_bin,
                prefixes=prefixes, allowed=allowed, case_sensitive=bool(grep_case_sensitive),
            )
        elif (
            len(clean_queries) > 1
            and not glob_error
            and scan_allowed
            and not rg_bin
        ):
            batched_rows = _grep_multi_python(
                base, clean_queries,
                regex=grep_regex, max_matches=grep_limit, max_files=max_files,
                file_hit_limit=file_hit_limit, line_len=line_len, globs=globs,
                context_lines=ctx_lines, files_only=bool(grep_files_only),
                blocked_roots=blocked_roots, resolve_candidate=resolve_candidate,
                case_sensitive=bool(grep_case_sensitive),
            )
        if batched_rows is not None and auto_context:
            batched_rows = [
                (
                    _expand_adaptive_grep_context(
                        base, m, line_len=line_len, resolve_candidate=resolve_candidate,
                        cached_read=_cached_read,
                    ) if (not err and m) else m,
                    reason,
                    err,
                )
                for m, reason, err in batched_rows
            ]

        if batched_rows is not None:
            rows = batched_rows
        elif len(clean_queries) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(4, len(clean_queries))) as pool:
                rows = list(pool.map(run_grep, clean_queries))
        else:
            rows = [run_grep(query) for query in clean_queries]
        if str(grep_expand or "").strip().lower() == "enclosing_symbol" and not grep_files_only:
            rows = [
                (
                    _attach_enclosing_symbols(
                        m,
                        resolve_candidate=resolve_candidate,
                        cached_read=_cached_read,
                        cached_outline=_cached_outline,
                    ) if (not err and m) else m,
                    reason,
                    err,
                )
                for m, reason, err in rows
            ]
        grep = {query: matches for query, (matches, _, _) in zip(clean_queries, rows)}
        result["grep"] = grep
        reasons = {query: reason for query, (_, reason, _) in zip(clean_queries, rows) if reason}
        errors = {query: error for query, (_, _, error) in zip(clean_queries, rows) if error}
        if reasons:
            result.update(grep_truncated=list(reasons), grep_truncated_reasons=reasons)
        if errors:
            result["grep_errors"] = errors

    if outline_files:
        outlines = []
        for raw in outline_files[:8]:
            rel = str(raw or "").strip()
            if not rel:
                continue
            try:
                path = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
                if not path.is_file():
                    raise ValueError("not_found")
                content, digest, lines = _cached_read(path, 2 * 1024 * 1024)
                symbols, truncated, status = _cached_outline(path, content, path.suffix, outline_limit)
                entry = {
                    "path": path.relative_to(base).as_posix(), "sha256": digest,
                    "total_lines": len(lines), "symbols": symbols,
                }
                if truncated:
                    entry["truncated"] = True
                if status:
                    entry[status] = True
                outlines.append(entry)
            except Exception as exc:
                outlines.append({"path": rel, "error": str(exc)})
        result["outlines"] = outlines

    if read_items:
        reads = []
        for item in read_items[:8]:
            rel = ""
            try:
                if not isinstance(item, dict):
                    raise ValueError("read item must be an object")
                rel = str(item.get("path") or "").strip()
                start = max(1, int(item.get("start_line") or 1))
                count = max(1, min(max_lines_cap, int(item.get("max_lines") or default_lines)))
                path = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
                if not path.is_file():
                    raise ValueError("not_found")
                _, digest, lines = _cached_read(path, 4 * 1024 * 1024)
                numbered, end, truncated = _numbered_slice(lines, start, count, max_read_chars)
                entry = {
                    "path": path.relative_to(base).as_posix(), "sha256": digest,
                    "total_lines": len(lines), "start_line": start, "end_line": end, "content": numbered,
                }
                if truncated:
                    entry["truncated"] = True
                reads.append(entry)
            except Exception as exc:
                reads.append({"path": rel, "error": str(exc)})
        result["reads"] = reads

    if read_symbols:
        sym_reads = []
        for item in read_symbols[:8]:
            rel = ""
            sym = ""
            try:
                if not isinstance(item, dict):
                    raise ValueError("read_symbols item must be an object with path and symbol")
                rel = str(item.get("path") or "").strip()
                sym = str(item.get("symbol") or "").strip()
                if not rel or not sym:
                    raise ValueError("read_symbols item requires non-empty path and symbol")
                req_max = item.get("max_lines")
                cap_lines = max(1, min(max_lines_cap, int(req_max))) if req_max not in (None, "") else max_lines_cap
                path = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
                if not path.is_file():
                    raise ValueError("not_found")
                content, digest, lines = _cached_read(path, 4 * 1024 * 1024)
                rel_posix = path.relative_to(base).as_posix()
                approximate = False
                if path.suffix.casefold() in (".py", ".pyi"):
                    matches, status = _locate_python_symbol(
                        content, sym, py_index=_cached_py_symbols(path, content),
                    )
                    if status == "syntax_error":
                        matches = _locate_approx_symbol(content, sym)
                        approximate = True
                else:
                    matches = _locate_approx_symbol(content, sym)
                    approximate = True
                if not matches:
                    sym_reads.append({"path": rel_posix, "symbol": sym, "sha256": digest, "error": "symbol_not_found"})
                    continue
                if len(matches) > 1:
                    sym_reads.append({
                        "path": rel_posix,
                        "symbol": sym,
                        "sha256": digest,
                        "error": "ambiguous_symbol",
                        "candidates": [{"symbol": name, "start_line": s, "end_line": e} for s, e, name in matches[:8]],
                    })
                    continue
                start, end_target, matched_name = matches[0]
                span_lines = min(cap_lines, max(1, end_target - start + 1))
                numbered, actual_end, truncated = _numbered_slice(
                    lines, start, span_lines, max_read_chars, end_line=end_target,
                )
                if actual_end is not None and actual_end < end_target:
                    truncated = True
                entry: dict[str, Any] = {
                    "path": rel_posix,
                    "symbol": sym,
                    "matched_symbol": matched_name,
                    "sha256": digest,
                    "total_lines": len(lines),
                    "start_line": start,
                    "end_line": actual_end,
                    "content": numbered,
                }
                if truncated:
                    entry["truncated"] = True
                if approximate:
                    entry["approximate"] = True
                sym_reads.append(entry)
            except Exception as exc:
                sym_reads.append({"path": rel, "symbol": sym, "error": str(exc)})
        result["symbols"] = sym_reads

    if isinstance(expand_hits, dict):
        result["expanded_hits"] = _expand_inspect_hits(
            expand_hits,
            base=base,
            search_hits=result.get("search_hits"),
            grep_results=result.get("grep"),
            resolve_candidate=resolve_candidate,
            cached_read=_cached_read,
            cached_outline=_cached_outline,
            cached_py_symbols=_cached_py_symbols,
            outline_limit=outline_limit,
            max_lines_cap=max_lines_cap,
        )

    return result


# ---------------------------------------------------------------------------
# 2. parse_doc: local Office & PDF text extraction (.pdf/.docx/.xlsx/.pptx)
# ---------------------------------------------------------------------------

_PDF_OCR_MIN_IMG_SIDE = 80
_PDF_OCR_MIN_IMG_AREA = 10_000
_PDF_OCR_MAX_IMG_PIXELS = 25_000_000
_PDF_OCR_MAX_UNITS = 32
_PDF_OCR_TIME_BUDGET_SEC = 22.0
_PDF_OCR_SCAN_TEXT_THRESHOLD = 20
_PDF_OCR_SCAN_DPI = 150
_PDF_OCR_SCAN_MAX_DIM = 1800
_PDF_OCR_MAX_IMG_BYTES = 16 * 1024 * 1024
_PDF_OCR_MIN_SCORE = 0.4
_PDF_VISUAL_LOW_OCR_SCORE = 0.75
_PDF_VISUAL_LOW_TEXT_LEN = 120
_PDF_VISUAL_DENSE_DRAWINGS = 80
_PDF_VISUAL_AUTO_MAX_PAGES = 4
_PDF_VISUAL_EXPLICIT_MAX_PAGES = 6
_PDF_VISUAL_DPI = 150
_PDF_VISUAL_MAX_DIM = 1600
_PDF_VISUAL_JPEG_QUALITY = 88
_PDF_VISUAL_SINGLE_MAX_BYTES = 1536 * 1024  # 1.5 MiB per page
_PDF_VISUAL_AUTO_MAX_BYTES = 4 * 1024 * 1024  # 4 MiB total for auto-attached pages
_PDF_VISUAL_EXPLICIT_MAX_BYTES = 5 * 1024 * 1024  # 5 MiB total for explicit pages

_RAPIDOCR_LOCK = threading.Lock()
_RAPIDOCR_CALL_LOCK = threading.Lock()
_RAPIDOCR_ENGINE: Any = None
_RAPIDOCR_LOAD_ERROR: str | None = None
_RAPIDOCR_PROVIDER: str | None = None
_PDF_OCR_CACHE_LOCK = threading.Lock()
_PDF_OCR_CACHE_MAX = 512
_PDF_OCR_CACHE: OrderedDict[tuple[Any, ...], tuple[str, float | None]] = OrderedDict()
_PDF_OCR_CLS_RETRY_THRESHOLD = 0.65


def _ocr_cache_get(key: tuple[Any, ...]) -> tuple[bool, tuple[str, float | None]]:
    with _PDF_OCR_CACHE_LOCK:
        val = _PDF_OCR_CACHE.get(key)
        if val is None:
            return False, ("", None)
        _PDF_OCR_CACHE.move_to_end(key)
        return True, val


def _ocr_cache_put(key: tuple[Any, ...], val: tuple[str, float | None]) -> None:
    with _PDF_OCR_CACHE_LOCK:
        _PDF_OCR_CACHE[key] = val
        _PDF_OCR_CACHE.move_to_end(key)
        while len(_PDF_OCR_CACHE) > _PDF_OCR_CACHE_MAX:
            _PDF_OCR_CACHE.popitem(last=False)


def _pixmap_to_ocr_input(pix: Any) -> Any:
    try:
        import numpy as np

        if getattr(pix, "n", 0) == 3 and pix.width > 0 and pix.height > 0:
            arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
            return np.ascontiguousarray(arr[:, :, ::-1])
    except Exception:
        pass
    return pix.tobytes("png")


def _has_dml_provider() -> bool:
    try:
        import onnxruntime as ort

        return "DmlExecutionProvider" in (ort.get_available_providers() or ())
    except Exception:
        return False


def _get_rapidocr() -> tuple[Any, str | None]:
    global _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR, _RAPIDOCR_PROVIDER
    if _RAPIDOCR_ENGINE is not None or _RAPIDOCR_LOAD_ERROR is not None:
        return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR
    with _RAPIDOCR_LOCK:
        if _RAPIDOCR_ENGINE is not None or _RAPIDOCR_LOAD_ERROR is not None:
            return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR
        try:
            from rapidocr_onnxruntime import RapidOCR

            if _has_dml_provider():
                try:
                    _RAPIDOCR_ENGINE = RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
                    _RAPIDOCR_PROVIDER = "directml"
                except Exception:
                    _RAPIDOCR_ENGINE = RapidOCR()
                    _RAPIDOCR_PROVIDER = "cpu"
            else:
                _RAPIDOCR_ENGINE = RapidOCR()
                _RAPIDOCR_PROVIDER = "cpu"
        except Exception as exc:
            _RAPIDOCR_LOAD_ERROR = str(exc)
    return _RAPIDOCR_ENGINE, _RAPIDOCR_LOAD_ERROR


def _run_rapidocr(ocr_engine: Any, img_input: Any, *, use_cls: bool = False) -> tuple[str, float | None]:
    if img_input is None:
        return "", None
    if isinstance(img_input, (bytes, bytearray, memoryview)):
        if not img_input or len(img_input) > _PDF_OCR_MAX_IMG_BYTES:
            return "", None
    else:
        nbytes = getattr(img_input, "nbytes", 0)
        if nbytes <= 0 or nbytes > (_PDF_OCR_MAX_IMG_BYTES * 4):
            return "", None
    with _RAPIDOCR_CALL_LOCK:
        try:
            result, _ = ocr_engine(img_input, use_cls=use_cls)
        except TypeError:
            result, _ = ocr_engine(img_input)
    if not result:
        return "", None
    lines: list[str] = []
    scores: list[float] = []
    for item in result:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        text = str(item[1] or "").strip()
        if not text:
            continue
        score_val: float | None = None
        if len(item) >= 3 and item[2] is not None:
            try:
                score_val = float(item[2])
            except (TypeError, ValueError):
                score_val = None
        if score_val is not None:
            scores.append(score_val)
            if score_val < _PDF_OCR_MIN_SCORE:
                continue
        lines.append(text)
    avg_score = (sum(scores) / len(scores)) if scores else None
    return "\n".join(lines).strip(), avg_score


def _flatten_alpha_to_white_png(png_bytes: bytes) -> bytes:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as im:
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[-1])
                out = io.BytesIO()
                bg.save(out, format="PNG")
                return out.getvalue()
    except Exception:
        pass
    return png_bytes


def _extract_embedded_image_bytes(fitz_mod: Any, doc: Any, xref: int) -> bytes | None:
    try:
        info = doc.extract_image(xref)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    w = int(info.get("width") or 0)
    h = int(info.get("height") or 0)
    if (
        w < _PDF_OCR_MIN_IMG_SIDE
        or h < _PDF_OCR_MIN_IMG_SIDE
        or (w * h) < _PDF_OCR_MIN_IMG_AREA
        or (w * h) > _PDF_OCR_MAX_IMG_PIXELS
    ):
        return None
    ext = str(info.get("ext") or "").lower()
    cs = int(info.get("colorspace") or 0)
    smask = int(info.get("smask") or 0)
    raw = info.get("image")
    # Only pass raw bytes directly for opaque Gray/RGB non-alpha formats without external SMask.
    if (
        ext in ("jpg", "jpeg", "bmp", "webp")
        and cs in (1, 3)
        and smask == 0
        and isinstance(raw, (bytes, bytearray))
    ):
        if 0 < len(raw) <= _PDF_OCR_MAX_IMG_BYTES:
            return bytes(raw)
        return None
    pix = None
    mask_pix = None
    merged = None
    rgb = None
    try:
        pix = fitz_mod.Pixmap(doc, xref)
        if smask > 0:
            try:
                mask_pix = fitz_mod.Pixmap(doc, smask)
                if mask_pix.width == pix.width and mask_pix.height == pix.height:
                    merged = fitz_mod.Pixmap(pix, mask_pix)
                    pix = merged
            except Exception:
                pass
        if pix.n - pix.alpha > 3:
            rgb = fitz_mod.Pixmap(fitz_mod.csRGB, pix)
            pix = rgb
        if pix.alpha:
            data = _flatten_alpha_to_white_png(pix.tobytes("png"))
        else:
            data = pix.tobytes("png")
        return data if 0 < len(data) <= _PDF_OCR_MAX_IMG_BYTES else None
    except Exception:
        return None
    finally:
        rgb = None
        merged = None
        mask_pix = None
        pix = None


def _resolve_page_range(total: int, start_page: int, end_page: int | None, max_pages: int) -> tuple[int, int]:
    first = max(1, int(start_page))
    cap = max(1, int(max_pages))
    if end_page is not None:
        req_end = int(end_page)
        if req_end < first:
            raise ValueError(f"end_page ({req_end}) cannot be less than start_page ({first}).")
    else:
        req_end = first + cap - 1
    if total <= 0 or first > total:
        return first, first - 1
    last = min(total, req_end, first + cap - 1)
    return first, last


def _extract_pdf_pypdf(
    path: Path,
    max_pages: int,
    *,
    ocr: bool,
    start_page: int = 1,
    end_page: int | None = None,
) -> tuple[str, dict[str, Any]]:
    try:
        from pypdf import PdfReader
    except Exception as exc:
        raise RuntimeError(
            f"PDF 解析需要 pymupdf 或 pypdf（当前环境均未安装）：{exc}。可执行 uv pip install pymupdf rapidocr-onnxruntime。"
        ) from exc
    reader = PdfReader(str(path))
    if reader.is_encrypted:
        try:
            decrypted = reader.decrypt("")
        except Exception as exc:
            raise ValueError("PDF is password-protected and cannot be parsed.") from exc
        if not decrypted:
            raise ValueError("PDF is password-protected and cannot be parsed.")
    total = len(reader.pages)
    first_page, last_page = _resolve_page_range(total, start_page, end_page, max_pages)
    parts: list[str] = []
    for page_num in range(first_page, last_page + 1):
        try:
            txt = (reader.pages[page_num - 1].extract_text() or "").strip()
        except Exception:
            txt = ""
        if txt:
            parts.append(f"--- Page {page_num}/{total} ---\n{txt}")
    parsed_count = max(0, last_page - first_page + 1)
    return "\n\n".join(parts), {
        "doc_type": "pdf",
        "engine": "pypdf",
        "total_pages": total,
        "start_page": first_page,
        "end_page": last_page if parsed_count > 0 else None,
        "parsed_pages": parsed_count,
        "next_page": (last_page + 1) if parsed_count > 0 and last_page < total else None,
        "ocr_enabled": bool(ocr),
        "ocr_available": False,
        "ocr_pages": 0,
        "ocr_images": 0,
        "ocr_truncated": False,
        "ocr_next_page": None,
    }


def _encode_pdf_visual_page(fitz_mod: Any, page: Any) -> tuple[bytes, int, int]:
    rect = page.rect
    max_side = max(float(rect.width or 0.0), float(rect.height or 0.0), 1.0)
    base_scale = min(_PDF_VISUAL_DPI / 72.0, _PDF_VISUAL_MAX_DIM / max_side)
    data = b""
    width = 0
    height = 0
    for attempt in range(2):
        pix = None
        try:
            scale = base_scale if attempt == 0 else base_scale * 0.75
            quality = _PDF_VISUAL_JPEG_QUALITY if attempt == 0 else 78
            pix = page.get_pixmap(
                matrix=fitz_mod.Matrix(scale, scale),
                colorspace=fitz_mod.csRGB,
                alpha=False,
            )
            width = int(pix.width)
            height = int(pix.height)
            data = pix.tobytes("jpeg", jpg_quality=quality)
        finally:
            pix = None
        if data and len(data) <= _PDF_VISUAL_SINGLE_MAX_BYTES:
            break
    return data, width, height


def _collect_visual_pdf_pages(
    fitz_mod: Any,
    doc: Any,
    selected: list[tuple[int, str]],
    *,
    max_pages: int,
    max_total_bytes: int,
    collect_images: list[dict[str, Any]],
) -> tuple[list[int], list[int], list[dict[str, Any]]]:
    attached: list[int] = []
    remaining: list[int] = []
    skipped: list[dict[str, Any]] = []
    total_bytes = 0
    for page_num, reason in selected:
        if len(attached) >= max_pages:
            remaining.append(page_num)
            continue
        try:
            data, width, height = _encode_pdf_visual_page(fitz_mod, doc[page_num - 1])
        except Exception as exc:
            skipped.append({"page": page_num, "reason": "render_error", "detail": str(exc)[:160]})
            continue
        if not data or len(data) > _PDF_VISUAL_SINGLE_MAX_BYTES:
            skipped.append({"page": page_num, "reason": "exceeds_single_page_limit", "bytes": len(data)})
            continue
        if (total_bytes + len(data)) > max_total_bytes:
            remaining.append(page_num)
            continue
        total_bytes += len(data)
        attached.append(page_num)
        collect_images.append({
            "page": page_num,
            "reason": reason,
            "mime_type": "image/jpeg",
            "width": width,
            "height": height,
            "bytes": len(data),
            "data": data,
        })
    return attached, remaining, skipped


@dataclass
class OcrBudget:
    max_units: int
    time_budget_sec: float
    units: int = 0
    truncated: bool = False
    started_at: float | None = None

    def ok(self) -> bool:
        if self.units >= self.max_units or (
            self.started_at is not None and time.monotonic() - self.started_at >= self.time_budget_sec
        ):
            self.truncated = True
        return not self.truncated

    def run_with_cls_retry(
        self, engine: Any, ocr_input: Any, *, run_fn=_run_rapidocr,
        threshold: float = _PDF_OCR_CLS_RETRY_THRESHOLD,
    ) -> tuple[str, float | None, bool]:
        """Return text, confidence and whether the first pass completed."""
        if not self.ok():
            return "", None, False
        if self.started_at is None:
            self.started_at = time.monotonic()
        try:
            text, score = run_fn(engine, ocr_input, use_cls=False)
        except Exception:
            return "", None, False
        finally:
            self.units += 1

        if score is not None and score < threshold and self.ok():
            try:
                retry_text, retry_score = run_fn(engine, ocr_input, use_cls=True)
            except Exception:
                return text, score, True
            finally:
                self.units += 1
            if retry_text and retry_score is not None and retry_score > score:
                return retry_text, retry_score, True
        return text, score, True


def _extract_pdf(
    path: Path,
    max_pages: int,
    *,
    ocr: bool = True,
    start_page: int = 1,
    end_page: int | None = None,
    visual_pages: list[int] | None = None,
    collect_images: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    try:
        import fitz  # PyMuPDF
    except Exception:
        if visual_pages:
            raise RuntimeError(
                "PDF 页面视觉直读需要 pymupdf（当前环境未安装）。可执行 uv pip install pymupdf rapidocr-onnxruntime。"
            )
        return _extract_pdf_pypdf(
            path,
            max_pages=max_pages,
            ocr=ocr,
            start_page=start_page,
            end_page=end_page,
        )

    ocr_engine: Any = None
    ocr_available = False
    ocr_err: str | None = None
    ocr_checked = False

    def _ensure_ocr() -> Any:
        nonlocal ocr_engine, ocr_available, ocr_err, ocr_checked
        if not ocr:
            return None
        if not ocr_checked:
            ocr_checked = True
            ocr_engine, ocr_err = _get_rapidocr()
            ocr_available = ocr_engine is not None
        return ocr_engine

    parts: list[str] = []
    image_pages: list[int] = []
    visual_candidates: list[tuple[int, int, str]] = []  # (priority, page_num, reason)
    ocr_pages = 0
    ocr_images = 0
    budget = OcrBudget(_PDF_OCR_MAX_UNITS, _PDF_OCR_TIME_BUDGET_SEC)
    ocr_next_page: int | None = None
    seen_xrefs: set[int] = set()

    try:
        st = path.stat()
        file_sig = (str(path.resolve()), int(st.st_size), int(st.st_mtime_ns))
    except OSError:
        file_sig = (str(path), 0, 0)
    ocr_cache_hits = 0

    with fitz.open(str(path)) as doc:
        if doc.is_encrypted and not doc.authenticate(""):
            raise ValueError("PDF is password-protected and cannot be parsed.")
        total = len(doc)
        first_page, last_page = _resolve_page_range(total, start_page, end_page, max_pages)
        parsed_count = max(0, last_page - first_page + 1)
        base_scale = _PDF_OCR_SCAN_DPI / 72.0

        for page_num in range(first_page, last_page + 1):
            i = page_num - 1
            page = doc[i]
            try:
                native_txt = (page.get_text("text") or "").strip()
            except Exception:
                native_txt = ""

            page_sections: list[str] = []
            if native_txt:
                page_sections.append(native_txt)

            try:
                page_imgs = page.get_images(full=True) or []
            except Exception:
                page_imgs = []
            drawing_count = 0
            if len(native_txt) < 400:
                try:
                    drawing_count = len(page.get_drawings() or ())
                except Exception:
                    drawing_count = 0
            has_drawings = drawing_count > 0
            is_scan_page = len(native_txt) < _PDF_OCR_SCAN_TEXT_THRESHOLD and (
                bool(page_imgs) or has_drawings
            )
            if page_imgs or is_scan_page or drawing_count >= _PDF_VISUAL_DENSE_DRAWINGS:
                image_pages.append(i + 1)

            page_ocr_scores: list[float] = []
            page_ocr_chars = 0
            if ocr:
                if budget.truncated:
                    if (is_scan_page or page_imgs) and ocr_next_page is None:
                        ocr_next_page = page_num
                elif is_scan_page:
                    engine = _ensure_ocr()
                    if engine is not None:
                        use_cache = engine is _RAPIDOCR_ENGINE
                        cache_key = (
                            "scan",
                            file_sig,
                            page_num,
                            _PDF_OCR_SCAN_DPI,
                            _PDF_OCR_SCAN_MAX_DIM,
                            _RAPIDOCR_PROVIDER or "cpu",
                        )
                        hit, cached_val = _ocr_cache_get(cache_key) if use_cache else (False, ("", None))
                        completed = hit
                        if hit:
                            scan_txt, scan_score = cached_val
                            ocr_cache_hits += 1
                        elif budget.ok():
                            pix = None
                            try:
                                rect = page.rect
                                max_side = max(float(rect.width or 0.0), float(rect.height or 0.0), 1.0)
                                scale = min(base_scale, _PDF_OCR_SCAN_MAX_DIM / max_side)
                                pix = page.get_pixmap(
                                    matrix=fitz.Matrix(scale, scale),
                                    colorspace=fitz.csRGB,
                                    alpha=False,
                                )
                                ocr_input = _pixmap_to_ocr_input(pix)
                                scan_txt, scan_score, completed = budget.run_with_cls_retry(
                                    engine, ocr_input, run_fn=_run_rapidocr
                                )
                                if completed and use_cache:
                                    _ocr_cache_put(cache_key, (scan_txt, scan_score))
                            except Exception:
                                pass
                            finally:
                                pix = None
                        if completed:
                            ocr_pages += 1
                            if scan_score is not None:
                                page_ocr_scores.append(scan_score)
                            if scan_txt:
                                page_ocr_chars += len(scan_txt)
                                page_sections.append(f"[OCR · Page {i + 1}]\n{scan_txt}")
                        elif budget.truncated and ocr_next_page is None:
                            ocr_next_page = page_num
                elif page_imgs:
                    engine = _ensure_ocr()
                    if engine is not None:
                        use_cache = engine is _RAPIDOCR_ENGINE
                        img_idx = 0
                        for img_info in page_imgs:
                            xref = int(img_info[0]) if img_info else 0
                            if xref <= 0 or xref in seen_xrefs:
                                continue
                            seen_xrefs.add(xref)
                            img_bytes = _extract_embedded_image_bytes(fitz, doc, xref)
                            if not img_bytes:
                                continue
                            img_cache_key = (
                                "img",
                                hashlib.blake2b(img_bytes, digest_size=16).hexdigest(),
                                _RAPIDOCR_PROVIDER or "cpu",
                            )
                            hit, cached_val = _ocr_cache_get(img_cache_key) if use_cache else (False, ("", None))
                            if hit:
                                img_txt, img_score = cached_val
                                ocr_cache_hits += 1
                            else:
                                img_txt, img_score, completed = budget.run_with_cls_retry(
                                    engine, img_bytes, run_fn=_run_rapidocr
                                )
                                if not completed:
                                    if budget.truncated:
                                        if ocr_next_page is None:
                                            ocr_next_page = page_num
                                        break
                                    continue
                                if use_cache:
                                    _ocr_cache_put(img_cache_key, (img_txt, img_score))
                            ocr_images += 1
                            if img_score is not None:
                                page_ocr_scores.append(img_score)
                            if img_txt:
                                page_ocr_chars += len(img_txt)
                                img_idx += 1
                                page_sections.append(f"[OCR · Page {i + 1} · Image {img_idx}]\n{img_txt}")

            # Score whether this page likely needs direct multimodal vision inspection
            total_page_chars = len(native_txt) + page_ocr_chars
            avg_ocr_score = (sum(page_ocr_scores) / len(page_ocr_scores)) if page_ocr_scores else None
            if avg_ocr_score is not None and avg_ocr_score < _PDF_VISUAL_LOW_OCR_SCORE:
                visual_candidates.append((3, i + 1, "low_ocr_confidence"))
            elif (is_scan_page or page_imgs) and total_page_chars < _PDF_VISUAL_LOW_TEXT_LEN:
                visual_candidates.append((2, i + 1, "image_heavy_low_text"))
            elif drawing_count >= _PDF_VISUAL_DENSE_DRAWINGS:
                visual_candidates.append((1, i + 1, "dense_vector_diagram"))

            if page_sections:
                parts.append(f"--- Page {i + 1}/{total} ---\n" + "\n\n".join(page_sections))

        visual_candidates.sort(key=lambda item: (-item[0], item[1]))
        suggested_pages = [p for _, p, _ in visual_candidates]
        visual_attached: list[int] = []
        visual_remaining: list[int] = []
        visual_skipped: list[dict[str, Any]] = []

        if collect_images is not None:
            if visual_pages is None:
                # Auto mode: attach top hard/visual pages directly in memory
                selected = [(p, reason) for _, p, reason in visual_candidates]
                visual_attached, visual_remaining, visual_skipped = _collect_visual_pdf_pages(
                    fitz,
                    doc,
                    selected,
                    max_pages=_PDF_VISUAL_AUTO_MAX_PAGES,
                    max_total_bytes=_PDF_VISUAL_AUTO_MAX_BYTES,
                    collect_images=collect_images,
                )
            elif len(visual_pages) > 0:
                # Explicit mode: render caller-specified pages
                seen_vp: set[int] = set()
                explicit_selected: list[tuple[int, str]] = []
                for raw_p in visual_pages:
                    try:
                        p = int(raw_p)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= p <= total and p not in seen_vp:
                        seen_vp.add(p)
                        explicit_selected.append((p, "explicit_request"))
                visual_attached, visual_remaining, visual_skipped = _collect_visual_pdf_pages(
                    fitz,
                    doc,
                    explicit_selected,
                    max_pages=_PDF_VISUAL_EXPLICIT_MAX_PAGES,
                    max_total_bytes=_PDF_VISUAL_EXPLICIT_MAX_BYTES,
                    collect_images=collect_images,
                )
            else:
                # visual_pages=[] -> text-only mode, report suggested pages as remaining
                visual_remaining = suggested_pages
        else:
            visual_remaining = suggested_pages

    meta: dict[str, Any] = {
        "doc_type": "pdf",
        "engine": "pymupdf",
        "total_pages": total,
        "start_page": first_page,
        "end_page": last_page if parsed_count > 0 else None,
        "parsed_pages": parsed_count,
        "next_page": (last_page + 1) if parsed_count > 0 and last_page < total else None,
        "image_pages": image_pages,
        "ocr_enabled": bool(ocr),
        "ocr_available": ocr_available if ocr_checked else None,
        "ocr_provider": _RAPIDOCR_PROVIDER if (ocr_checked and ocr_available) else None,
        "ocr_pages": ocr_pages,
        "ocr_images": ocr_images,
        "ocr_cache_hits": ocr_cache_hits,
        "ocr_truncated": budget.truncated,
        "ocr_next_page": ocr_next_page,
        "visual_pages_suggested": suggested_pages,
        "visual_pages_attached": visual_attached,
        "visual_pages_remaining": visual_remaining,
    }
    if visual_skipped:
        meta["visual_pages_skipped"] = visual_skipped
    if ocr_err:
        meta["ocr_note"] = f"RapidOCR unavailable: {ocr_err}"
    return "\n\n".join(parts), meta


def _extract_docx(path: Path) -> tuple[str, dict[str, Any]]:
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    blocks: list[str] = []
    para_count = 0
    table_count = 0
    with zipfile.ZipFile(path, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid .docx archive: missing word/document.xml")
        root = ET.fromstring(zf.read("word/document.xml"))
    body = root.find(f"{w_ns}body")
    if body is None:
        return "", {"doc_type": "docx", "paragraphs": 0, "tables": 0}

    def _collect(elem: ET.Element) -> str:
        out: list[str] = []
        for node in elem.iter():
            if node.tag == f"{w_ns}t" and node.text:
                out.append(node.text)
            elif node.tag == f"{w_ns}tab":
                out.append("\t")
            elif node.tag in (f"{w_ns}br", f"{w_ns}cr"):
                out.append("\n")
        return "".join(out).strip()

    for child in body:
        if child.tag == f"{w_ns}p":
            txt = _collect(child)
            if txt:
                para_count += 1
                blocks.append(txt)
        elif child.tag == f"{w_ns}tbl":
            table_count += 1
            rows_md: list[str] = []
            for r_idx, tr in enumerate(child.findall(f"{w_ns}tr")):
                cells = [" ".join(_collect(tc).split()).replace("|", "\\|") for tc in tr.findall(f"{w_ns}tc")]
                if cells:
                    rows_md.append("| " + " | ".join(cells) + " |")
                    if r_idx == 0:
                        rows_md.append("| " + " | ".join("---" for _ in cells) + " |")
            if rows_md:
                blocks.append("\n".join(rows_md))
    return "\n\n".join(blocks), {"doc_type": "docx", "paragraphs": para_count, "tables": table_count}


def _col_letters_to_idx(ref: str) -> int:
    m = re.match(r"^([A-Za-z]+)", ref or "")
    if not m:
        return 0
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_xlsx(path: Path, max_sheets: int = 12, max_rows: int = 300) -> tuple[str, dict[str, Any]]:
    s_ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    r_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst.findall(f"{s_ns}si"):
                shared.append("".join(t.text or "" for t in si.iter(f"{s_ns}t")))
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            for rel in ET.fromstring(zf.read("xl/_rels/workbook.xml.rels")):
                rid = rel.attrib.get("Id", "")
                tgt = rel.attrib.get("Target", "").lstrip("/")
                if rid and tgt:
                    rel_map[rid] = tgt if tgt.startswith("xl/") else f"xl/{tgt}"
        sheets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            for sh in ET.fromstring(zf.read("xl/workbook.xml")).iter(f"{s_ns}sheet"):
                title = sh.attrib.get("name", "Sheet")
                target = rel_map.get(sh.attrib.get(f"{r_ns}id", ""), "")
                if target in names:
                    sheets.append((title, target))
        if not sheets:
            for nm in sorted(names):
                if re.match(r"^xl/worksheets/sheet\d+\.xml$", nm):
                    sheets.append((Path(nm).stem, nm))
        sections: list[str] = []
        for title, target in sheets[:max_sheets]:
            root = ET.fromstring(zf.read(target))
            rows_lines: list[str] = []
            for r_num, row in enumerate(root.iter(f"{s_ns}row"), 1):
                if r_num > max_rows:
                    rows_lines.append(f"…（仅展示前 {max_rows} 行）")
                    break
                cells: dict[int, str] = {}
                max_col = -1
                for c in row.findall(f"{s_ns}c"):
                    col_i = _col_letters_to_idx(c.attrib.get("r", ""))
                    ctype = c.attrib.get("t", "")
                    val = ""
                    if ctype == "s":
                        v = c.find(f"{s_ns}v")
                        if v is not None and v.text is not None:
                            try:
                                val = shared[int(v.text)]
                            except (ValueError, IndexError):
                                val = v.text
                    elif ctype == "inlineStr":
                        val = "".join(t.text or "" for t in c.iter(f"{s_ns}t"))
                    else:
                        v = c.find(f"{s_ns}v")
                        if v is not None and v.text is not None:
                            val = v.text
                    val = " ".join(val.split()).replace("|", "\\|")
                    if val:
                        cells[col_i] = val
                        if col_i > max_col:
                            max_col = col_i
                if max_col >= 0:
                    w = min(max_col + 1, 24)
                    rows_lines.append("| " + " | ".join(cells.get(i, "") for i in range(w)) + " |")
                    if len(rows_lines) == 1:
                        rows_lines.append("| " + " | ".join("---" for _ in range(w)) + " |")
            if rows_lines:
                sections.append(f"### Sheet: {title}\n" + "\n".join(rows_lines))
    return "\n\n".join(sections), {
        "doc_type": "xlsx",
        "total_sheets": len(sheets),
        "parsed_sheets": min(len(sheets), max_sheets),
    }


def _extract_pptx(
    path: Path,
    max_slides: int = 80,
    *,
    start_page: int = 1,
    end_page: int | None = None,
) -> tuple[str, dict[str, Any]]:
    a_ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        slides = []
        for nm in zf.namelist():
            m = re.match(r"^ppt/slides/slide(\d+)\.xml$", nm)
            if m:
                slides.append((int(m.group(1)), nm))
        slides.sort(key=lambda x: x[0])
        total = len(slides)
        first_slide, last_slide = _resolve_page_range(total, start_page, end_page, max_slides)
        parsed_count = max(0, last_slide - first_slide + 1)
        parts: list[str] = []
        for idx, nm in slides[first_slide - 1 : last_slide] if parsed_count > 0 else []:
            root = ET.fromstring(zf.read(nm))
            paras = [
                "".join(t.text or "" for t in p.iter(f"{a_ns}t")).strip()
                for p in root.iter(f"{a_ns}p")
            ]
            paras = [p for p in paras if p]
            if paras:
                parts.append(f"--- Slide {idx}/{total} ---\n" + "\n".join(paras))
    return "\n\n".join(parts), {
        "doc_type": "pptx",
        "total_slides": total,
        "start_page": first_slide,
        "end_page": last_slide if parsed_count > 0 else None,
        "parsed_slides": parsed_count,
        "next_page": (last_slide + 1) if parsed_count > 0 and last_slide < total else None,
    }


def parse_doc_impl(
    raw_path: str,
    *,
    project_root: Path | None = None,
    blocked_roots: tuple[Path, ...] = (),
    path_guard: Any = None,
    start_char: int = 0,
    max_chars: int = 24_000,
    start_page: int = 1,
    end_page: int | None = None,
    max_pages: int = 40,
    ocr: bool = True,
    visual_pages: list[int] | None = None,
    collect_images: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw = str(raw_path or "").strip()
    if not raw:
        raise ValueError("Document path cannot be empty.")
    if project_root is not None:
        target = _safe_resolve_in_root(
            project_root,
            raw,
            path_guard=path_guard,
            blocked_roots=blocked_roots,
        )
    else:
        p = Path(raw)
        if any(part.casefold() == ".git" for part in p.parts):
            raise PermissionError("Git metadata is not a project document.")
        target = p.resolve()
        if _is_blocked_path(target, blocked_roots):
            raise PermissionError("Refused: cannot read documents inside Gemini Bridge internal state directory.")
    if not target.is_file():
        raise FileNotFoundError(f"Document not found: {target}")
    ext = target.suffix.casefold()
    if ext not in SUPPORTED_DOC_EXTS:
        raise ValueError(
            f"Unsupported document format {ext!r}. Supported: {', '.join(sorted(SUPPORTED_DOC_EXTS))}."
        )
    fsize = target.stat().st_size
    if fsize > MAX_DOC_BYTES:
        raise ValueError(f"Document exceeds {MAX_DOC_BYTES // (1024 * 1024)} MiB limit.")

    offset = max(0, int(start_char))
    effective_visual_pages = [] if (offset > 0 and visual_pages is None) else visual_pages
    if ext == ".pdf":
        full_text, meta = _extract_pdf(
            target,
            max_pages=max_pages,
            ocr=ocr,
            start_page=start_page,
            end_page=end_page,
            visual_pages=effective_visual_pages,
            collect_images=collect_images,
        )
    elif ext == ".docx":
        full_text, meta = _extract_docx(target)
    elif ext == ".xlsx":
        full_text, meta = _extract_xlsx(target)
    else:
        full_text, meta = _extract_pptx(target, max_slides=max_pages, start_page=start_page, end_page=end_page)

    limit = max(1000, min(int(max_chars), 60_000))
    chunk = full_text[offset : offset + limit]
    has_more = (offset + len(chunk)) < len(full_text)
    return {
        "ok": True,
        "path": str(target),
        "bytes": fsize,
        **meta,
        "total_chars": len(full_text),
        "start_char": offset,
        "returned_chars": len(chunk),
        "next_char": (offset + len(chunk)) if has_more else None,
        "content": chunk,
    }
