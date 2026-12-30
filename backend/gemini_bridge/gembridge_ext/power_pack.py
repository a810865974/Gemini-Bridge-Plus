"""Project inspection and document extraction tools for Gemini Bridge Plus (MIT):
- project_inspect: 1-step compound read-only probe (dirs + filename search + grep + read slices)
- parse_doc: local Office & PDF document text extraction (.pdf, .docx, .xlsx, .pptx)
"""
from __future__ import annotations

import ast
import base64
from dataclasses import dataclass
import fnmatch
import hashlib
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

from ..platform_files import validate_windows_path
from ..project_tree import MAX_REGEX_LINE_CHARS, REGEX_SEARCH_TIMEOUT, compile_search_pattern
from .doc_parser import (
    OcrBudget as OcrBudget,
    parse_doc_impl as parse_doc_impl,
)
from .hud_support import BINARY_EXTS, IGNORED_DIRS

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
        if os.name == "nt":
            validate_windows_path(raw)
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
    pattern = compile_search_pattern(query, regex=True, case_sensitive=case_sensitive) if regex else None
    deadline = (time.monotonic() + REGEX_SEARCH_TIMEOUT) if pattern is not None else None
    q_low = query if case_sensitive else query.casefold()
    matches = []
    match_count = 0
    reason = None
    for path in _iter_project_files(base, max_files=max_files, blocked_roots=blocked_roots):
        if deadline is not None and time.monotonic() > deadline:
            raise ValueError("Regex search timed out; narrow the pattern, under path, or glob.")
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
            if deadline is not None and (idx & 511 == 0) and time.monotonic() > deadline:
                raise ValueError("Regex search timed out; narrow the pattern, under path, or glob.")
            if pattern:
                if len(line) > MAX_REGEX_LINE_CHARS:
                    continue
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
                pat = compile_search_pattern(query, regex=True, case_sensitive=case_sensitive)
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
    deadline = (time.monotonic() + REGEX_SEARCH_TIMEOUT) if regex else None
    timed_out = False
    for path in _iter_project_files(base, max_files=max_files, blocked_roots=blocked_roots):
        if deadline is not None and time.monotonic() > deadline:
            for st in active_states:
                st.error = "Regex search timed out; narrow the pattern, under path, or glob."
            break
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
            if deadline is not None and (idx & 511 == 0) and time.monotonic() > deadline:
                for st in active_states:
                    st.error = "Regex search timed out; narrow the pattern, under path, or glob."
                    st.file_hits.clear()
                timed_out = True
                break
            if not file_active:
                break
            folded = line.casefold() if need_casefold else ""
            next_file_active: list[_PyGrepState] = []
            for st in file_active:
                if st.pattern is not None:
                    if len(line) > MAX_REGEX_LINE_CHARS:
                        next_file_active.append(st)
                        continue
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
        if timed_out:
            break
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
            from .symbol_outline import _format_py_class_bases

            outline.append(f"class {node.name}{_format_py_class_bases(node)}:{_outline_span(node)}")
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

    from .symbol_outline import _REPO_MAP_CODE_EXTS, _extract_regex_symbols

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


_EXPAND_HITS_LIMIT = 12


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
    limit = _clamp_expand_int(expand_hits.get("limit"), 3, 1, _EXPAND_HITS_LIMIT)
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


_INSPECT_BATCH_LIMIT = 24
_INSPECT_GREP_BATCH_LIMIT = 12


def _cap_inspect_batch(items: list[Any], limit: int, *, field: str, result: dict[str, Any]) -> list[Any]:
    if len(items) > limit:
        omitted = len(items) - limit
        result["truncated"] = True
        result[f"{field}_truncated"] = True
        result[f"omitted_{field}"] = omitted
        result.setdefault("omitted_items", {})[field] = omitted
    return items[:limit]


def _inspect_outline_files(
    outline_files: list[str],
    *,
    base: Path,
    path_guard: Any,
    blocked_roots: tuple[Path, ...],
    cached_read: Any,
    cached_outline: Any,
    outline_limit: int,
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    outlines: list[dict[str, Any]] = []
    for raw in _cap_inspect_batch(outline_files, _INSPECT_BATCH_LIMIT, field="outline_files", result=result):
        rel = str(raw or "").strip()
        if not rel:
            continue
        try:
            path = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
            if not path.is_file():
                raise ValueError("not_found")
            content, digest, lines = cached_read(path, 2 * 1024 * 1024)
            symbols, truncated, status = cached_outline(path, content, path.suffix, outline_limit)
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
    return outlines


def _inspect_read_items(
    read_items: list[Any],
    *,
    base: Path,
    path_guard: Any,
    blocked_roots: tuple[Path, ...],
    cached_read: Any,
    default_lines: int,
    max_lines_cap: int,
    max_read_chars: int,
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    reads: list[dict[str, Any]] = []
    for item in _cap_inspect_batch(read_items, _INSPECT_BATCH_LIMIT, field="read_items", result=result):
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
            _, digest, lines = cached_read(path, 4 * 1024 * 1024)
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
    return reads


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
        for raw in _cap_inspect_batch(list_dirs, _INSPECT_BATCH_LIMIT, field="list_dirs", result=result):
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
        all_clean_queries = list(dict.fromkeys(q for raw in grep_queries if (q := str(raw or "").strip())))
        clean_queries = _cap_inspect_batch(
            all_clean_queries, _INSPECT_GREP_BATCH_LIMIT, field="grep_queries", result=result
        )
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
                    matches = _expand_adaptive_grep_context(matches, line_len=line_len, resolve_candidate=resolve_candidate, cached_read=_cached_read)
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
                    _expand_adaptive_grep_context(m, line_len=line_len, resolve_candidate=resolve_candidate, cached_read=_cached_read) if (not err and m) else m,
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
        result["outlines"] = _inspect_outline_files(
            outline_files, base=base, path_guard=path_guard, blocked_roots=blocked_roots,
            cached_read=_cached_read, cached_outline=_cached_outline, outline_limit=outline_limit, result=result,
        )

    if read_items:
        result["reads"] = _inspect_read_items(
            read_items, base=base, path_guard=path_guard, blocked_roots=blocked_roots,
            cached_read=_cached_read, default_lines=default_lines, max_lines_cap=max_lines_cap,
            max_read_chars=max_read_chars, result=result,
        )

    if read_symbols:
        sym_reads = []
        for item in _cap_inspect_batch(read_symbols, _INSPECT_BATCH_LIMIT, field="read_symbols", result=result):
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
