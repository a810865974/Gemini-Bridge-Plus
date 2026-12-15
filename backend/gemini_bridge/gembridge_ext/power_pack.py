"""Zero-overlap power tools for Gemini Bridge Plus (MIT):
- project_inspect: 1-step compound read-only probe (dirs + filename search + grep + read slices)
- project_pipeline: 1-step atomic multi-file edit (with Checkpoint snapshot) + bounded shell commands
- parse_doc: local Office & PDF document text extraction (.pdf, .docx, .xlsx, .pptx)
- web_audit: pure-stdlib Chrome/Edge CDP frontend auditor (console/network errors, blank screen, overflow, broken images)
"""
from __future__ import annotations

import ast
import base64
import difflib
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time
from typing import Any
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile

from .hud_support import BINARY_EXTS, IGNORED_DIRS

MAX_DOC_BYTES = 64 * 1024 * 1024  # 64 MiB
SUPPORTED_DOC_EXTS = frozenset({".pdf", ".docx", ".xlsx", ".pptx"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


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
    cmd.extend(["-g", "!**/.git/**", "-g", "!**/.git", *_rg_exclusions(prefixes), "-i", "--", query, "."])

    def collect(stream):
        if files_only:
            return _collect_paths(stream, max_matches, allowed)
        return _rg_matches(stream, max_matches, line_len, context_lines, allowed)

    return _run_inspect_process(cmd, base, collect, no_match_code=1)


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


def _grep_python(
    base, query, *, regex, max_matches, max_files, file_hit_limit, line_len,
    globs, context_lines, files_only, blocked_roots, resolve_candidate,
):
    pattern = re.compile(query, re.IGNORECASE) if regex else None
    q_low = query.casefold()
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
            else:
                folded = line.casefold()
                offset = folded.find(q_low)
                if offset >= 0 and len(folded) != len(line):
                    folded_offset = offset
                    offset = 0
                    for char in line:
                        folded_offset -= len(char.casefold())
                        if folded_offset < 0:
                            break
                        offset += 1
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
                    matches.append(row)
                last_emitted = hi
        if reason:
            break
    return matches, reason, None


def _outline_python_symbols(text: str, *, max_syms: int = 80) -> tuple[list[str], bool]:
    tree = ast.parse(text)
    syms: list[str] = []

    def _span(node: ast.AST) -> str:
        start = getattr(node, "lineno", 0) or 0
        end = getattr(node, "end_lineno", None)
        return f"L{start}-L{end}" if end and end > start else f"L{start}"

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = [
                getattr(b, "id", None) or getattr(b, "attr", None) or ""
                for b in node.bases[:2]
            ]
            base_s = f"({','.join(b for b in bases if b)})" if any(bases) else ""
            syms.append(f"class {node.name}{base_s}:{_span(node)}")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    prefix = "async " if isinstance(child, ast.AsyncFunctionDef) else ""
                    syms.append(f"  {prefix}{node.name}.{child.name}:{_span(child)}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            syms.append(f"{prefix} {node.name}:{_span(node)}")
    truncated = len(syms) > max_syms
    return syms[:max_syms], truncated


def _outline_file_symbols(text: str, ext: str, *, max_syms: int):
    ext = ext.casefold()
    if ext == ".py":
        try:
            symbols, truncated = _outline_python_symbols(text, max_syms=max_syms)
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


def _numbered_slice(lines, start, count, max_chars):
    chunks = []
    used = 0
    end = None
    for number in range(start, min(len(lines) + 1, start + count)):
        chunk = ("\n" if chunks else "") + f"{number}: {lines[number - 1]}"
        if used + len(chunk) > max_chars:
            out_end = end if chunks else (number if max_chars > 0 else None)
            return "".join(chunks) + chunk[:max_chars - used], out_end, True
        chunks.append(chunk)
        used += len(chunk)
        end = number
    return "".join(chunks), end, end is not None and end < len(lines)


def project_inspect_impl(
    root: Path,
    *,
    list_dirs: list[str] | None = None,
    search_query: str | None = None,
    grep_queries: list[str] | None = None,
    grep_regex: bool = False,
    grep_glob: str | None = None,
    grep_context: int = 0,
    grep_files_only: bool = False,
    outline_files: list[str] | None = None,
    read_items: list[Any] | None = None,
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

    if grep_queries:
        clean_queries = list(dict.fromkeys(q for raw in grep_queries[:6] if (q := str(raw or "").strip())))
        ctx_lines = max(0, min(5, int(grep_context or 0)))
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
            )
            try:
                fast = _grep_with_rg(base, query, **options, rg_bin=rg_bin, prefixes=prefixes, allowed=allowed)
                if fast is not None:
                    return fast
                return _grep_python(
                    base, query, **options, max_files=max_files,
                    blocked_roots=blocked_roots, resolve_candidate=resolve_candidate,
                )
            except (re.error, OSError, ValueError, RecursionError) as exc:
                return [], None, str(exc)

        if len(clean_queries) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(4, len(clean_queries))) as pool:
                rows = list(pool.map(run_grep, clean_queries))
        else:
            rows = [run_grep(query) for query in clean_queries]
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
                content, digest = _read_inspect_text(path, 2 * 1024 * 1024)
                symbols, truncated, status = _outline_file_symbols(content, path.suffix, max_syms=outline_limit)
                entry = {
                    "path": path.relative_to(base).as_posix(), "sha256": digest,
                    "total_lines": len(content.splitlines()), "symbols": symbols,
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
                content, digest = _read_inspect_text(path, 4 * 1024 * 1024)
                lines = content.splitlines()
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

    return result


# ---------------------------------------------------------------------------
# 2. project_pipeline: atomic multi-file edit + checkpoint + bounded commands
# ---------------------------------------------------------------------------

def _closest_snippet(text: str, needle: str, *, context: int = 3) -> str:
    lines = text.splitlines()
    first = (needle.splitlines()[0] if needle.splitlines() else needle).strip()
    if not first or not lines:
        return ""
    best_idx = 0
    best_score = 0.0
    for idx, line in enumerate(lines):
        score = difflib.SequenceMatcher(None, first.casefold(), line.strip().casefold()).ratio()
        if score > best_score:
            best_score = score
            best_idx = idx
    if best_score < 0.35:
        return ""
    lo = max(0, best_idx - context)
    hi = min(len(lines), best_idx + context + 1)
    return "\n".join(f"{i + 1}: {lines[i]}" for i in range(lo, hi))


def project_pipeline_impl(
    root: Path,
    *,
    edits: list[dict[str, Any]] | None = None,
    commands: list[dict[str, Any]] | None = None,
    stop_on_error: bool = True,
    rollback_on_verify_fail: bool = False,
    cp_store: Any = None,
    task_store: Any = None,
    project_id: str = "",
    path_guard: Any = None,
    blocked_roots: tuple[Path, ...] = (),
) -> dict[str, Any]:
    base = Path(root).resolve()
    edit_list = list(edits or [])[:16]
    cmd_list = list(commands or [])[:4]
    if not edit_list and not cmd_list:
        raise ValueError("Provide at least one item in edits or commands.")

    # Phase 1: Atomic in-memory preflight for all edits
    staged: dict[Path, str] = {}
    staged_rel: dict[Path, str] = {}
    staged_crlf: dict[Path, bool] = {}
    preflight_hashes: dict[Path, str] = {}
    edit_summary: list[dict[str, Any]] = []
    import hashlib
    for idx, ed in enumerate(edit_list):
        rel = str(ed.get("path") or "").strip()
        old_text = str(ed.get("old_text") or "")
        new_text = str(ed.get("new_text") or "")
        replace_all = bool(ed.get("replace_all", False))
        if not old_text:
            return {"ok": False, "stage": "preflight", "error": f"Edit #{idx + 1} has empty old_text."}
        target = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
        if not target.is_file():
            return {"ok": False, "stage": "preflight", "error": f"File not found: {rel}"}
        current = staged.get(target)
        if current is None:
            raw_bytes = target.read_bytes()
            preflight_hashes[target] = hashlib.sha256(raw_bytes).hexdigest()
            staged_rel[target] = rel
            raw_text = raw_bytes.decode("utf-8")
            staged_crlf[target] = ("\r\n" in raw_text) and ("\n" not in raw_text.replace("\r\n", ""))
            current = raw_text.replace("\r\n", "\n")
        norm_old = old_text.replace("\r\n", "\n")
        norm_new = new_text.replace("\r\n", "\n")
        count = current.count(norm_old)
        if count == 0:
            return {
                "ok": False,
                "stage": "preflight",
                "error": f"old_text not found in {rel} (zero files written).",
                "closest_context": _closest_snippet(current, norm_old),
            }
        if count > 1 and not replace_all:
            return {
                "ok": False,
                "stage": "preflight",
                "error": f"old_text matched {count} times in {rel}; set replace_all=true or provide more context (zero files written).",
            }
        staged[target] = current.replace(norm_old, norm_new) if replace_all else current.replace(norm_old, norm_new, 1)
        edit_summary.append({
            "path": str(target.relative_to(base)).replace("\\", "/"),
            "replacements": count if replace_all else 1,
        })

    # Phase 1b: Validate all commands & cwds BEFORE mutating any disk files
    from ..command_policy import command_prefix
    validated_cmds: list[tuple[str, Path, float, str]] = []
    for item in cmd_list:
        cmd_str = str(item.get("command") or "").strip()
        if not cmd_str or "\0" in cmd_str:
            raise ValueError("Pipeline command must be non-empty without NUL characters.")
        if command_prefix(cmd_str) is None:
            raise PermissionError(
                f"Pipeline command rejected by command policy (high-risk executable or shell metacharacters): {cmd_str[:80]}. "
                "Use run_command with explicit approval for complex or privileged commands."
            )
        sub_cwd = (
            _safe_resolve_in_root(base, item["cwd"], path_guard=path_guard, blocked_roots=blocked_roots)
            if item.get("cwd")
            else base
        )
        if not sub_cwd.is_dir():
            raise ValueError(f"Command cwd does not exist: {sub_cwd}")
        timeout_s = max(2.0, min(25.0, float(item.get("timeout_seconds") or 20.0)))
        name = str(item.get("name") or cmd_str[:48])
        validated_cmds.append((cmd_str, sub_cwd, timeout_s, name))

    # Phase 2: Capture pre-mutation Checkpoint + in-memory backup, then commit atomically
    cp_id: str | None = None
    originals: dict[Path, bytes] = {}
    post_write_hashes: dict[Path, str] = {}

    class _RollbackConflictError(RuntimeError):
        pass

    def _safe_atomic_restore_file(
        rb_path: Path,
        orig_bytes: bytes,
        prefix_tag: str,
        *,
        expected_hash: str | None = None,
    ) -> Path:
        live_rb = _safe_resolve_in_root(
            base,
            staged_rel[rb_path],
            path_guard=path_guard,
            blocked_roots=blocked_roots,
        )
        if os.path.normcase(str(live_rb)) != os.path.normcase(str(rb_path)):
            raise PermissionError(
                f"Target path identity changed before restore: {staged_rel[rb_path]} ({live_rb} != {rb_path})"
            )
        if expected_hash is not None:
            cur_hash = hashlib.sha256(live_rb.read_bytes()).hexdigest() if live_rb.is_file() else None
            if cur_hash != expected_hash:
                raise _RollbackConflictError(str(live_rb))
        import tempfile
        rb_tmp: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(live_rb.parent),
                prefix=f".{live_rb.name}.{prefix_tag}_",
                suffix=".tmp",
                delete=False,
            ) as rtf:
                rb_tmp = rtf.name
                rtf.write(orig_bytes)
                rtf.flush()
                os.fsync(rtf.fileno())
            # Re-check canonical target & hash immediately prior to atomic replace
            live_rb_2 = _safe_resolve_in_root(
                base,
                staged_rel[rb_path],
                path_guard=path_guard,
                blocked_roots=blocked_roots,
            )
            if os.path.normcase(str(live_rb_2)) != os.path.normcase(str(rb_path)):
                raise PermissionError(
                    f"Target path identity changed during restore: {staged_rel[rb_path]} ({live_rb_2} != {rb_path})"
                )
            if expected_hash is not None:
                cur_hash_2 = hashlib.sha256(live_rb_2.read_bytes()).hexdigest() if live_rb_2.is_file() else None
                if cur_hash_2 != expected_hash:
                    raise _RollbackConflictError(str(live_rb_2))
            os.replace(rb_tmp, live_rb_2)
            rb_tmp = None
        finally:
            if rb_tmp:
                try:
                    os.unlink(rb_tmp)
                except OSError:
                    pass
        return live_rb

    if staged:
        for p in staged:
            live_p = _safe_resolve_in_root(
                base,
                staged_rel[p],
                path_guard=path_guard,
                blocked_roots=blocked_roots,
            )
            if os.path.normcase(str(live_p)) != os.path.normcase(str(p)):
                return {
                    "ok": False,
                    "stage": "preflight",
                    "error": f"Target path identity changed before commit: {staged_rel[p]} (zero files written).",
                }
            raw_now = live_p.read_bytes()
            if hashlib.sha256(raw_now).hexdigest() != preflight_hashes[p]:
                return {
                    "ok": False,
                    "stage": "preflight",
                    "error": f"Concurrent modification detected before commit: {staged_rel[p]} (zero files written).",
                }
            originals[p] = raw_now
        if cp_store is not None:
            try:
                cp_id = cp_store.capture(
                    list(staged.keys()),
                    action="project_pipeline",
                    project=project_id,
                )
            except Exception:
                cp_id = None
        import tempfile
        written_paths: list[Path] = []
        try:
            for path_obj, content in staged.items():
                live_target = _safe_resolve_in_root(
                    base,
                    staged_rel[path_obj],
                    path_guard=path_guard,
                    blocked_roots=blocked_roots,
                )
                if os.path.normcase(str(live_target)) != os.path.normcase(str(path_obj)):
                    raise PermissionError(
                        f"Target path identity changed before write: {staged_rel[path_obj]}"
                    )
                cur_pre_hash = hashlib.sha256(live_target.read_bytes()).hexdigest()
                if cur_pre_hash != preflight_hashes[path_obj]:
                    raise RuntimeError(
                        f"Concurrent modification detected before write: {staged_rel[path_obj]}"
                    )
                disk_text = content.replace("\n", "\r\n") if staged_crlf.get(path_obj) else content
                disk_bytes = disk_text.encode("utf-8")
                tmp_path: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=str(live_target.parent),
                        prefix=f".{live_target.name}.",
                        suffix=".tmp",
                        delete=False,
                    ) as tf:
                        tmp_path = tf.name
                        tf.write(disk_bytes)
                        tf.flush()
                        os.fsync(tf.fileno())
                    # Re-check canonical target & hash immediately prior to atomic replace
                    live_target_2 = _safe_resolve_in_root(
                        base,
                        staged_rel[path_obj],
                        path_guard=path_guard,
                        blocked_roots=blocked_roots,
                    )
                    if os.path.normcase(str(live_target_2)) != os.path.normcase(str(path_obj)):
                        raise PermissionError(
                            f"Target path identity changed before replace: {staged_rel[path_obj]}"
                        )
                    if hashlib.sha256(live_target_2.read_bytes()).hexdigest() != preflight_hashes[path_obj]:
                        raise RuntimeError(
                            f"Concurrent modification detected before replace: {staged_rel[path_obj]}"
                        )
                    os.replace(tmp_path, live_target_2)
                    written_paths.append(path_obj)
                    post_write_hashes[path_obj] = hashlib.sha256(disk_bytes).hexdigest()
                    tmp_path = None
                finally:
                    if tmp_path:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
        except Exception as exc:
            residual: list[str] = []
            phase2_conflicts: list[str] = []
            for rb_path in reversed(written_paths):
                try:
                    _safe_atomic_restore_file(
                        rb_path,
                        originals[rb_path],
                        "rb",
                        expected_hash=post_write_hashes.get(rb_path),
                    )
                except _RollbackConflictError as conf_exc:
                    phase2_conflicts.append(str(conf_exc))
                except Exception as rb_exc:
                    residual.append(f"{rb_path}: {rb_exc}")
            if residual or phase2_conflicts:
                detail_parts: list[str] = []
                if phase2_conflicts:
                    detail_parts.append(f"concurrent modification conflicts preserved: {phase2_conflicts}")
                if residual:
                    detail_parts.append(f"residual files: {residual}")
                raise RuntimeError(
                    f"Atomic write failed ({exc}); rollback incomplete ({'; '.join(detail_parts)})"
                ) from exc
            raise RuntimeError(f"Atomic write failed and verified rolled back: {exc}") from exc
        if cp_store is not None and cp_id:
            try:
                cp_store.record_after_edit(cp_id)
            except Exception:
                pass

    # Phase 3: Run bounded verification/build commands (capped at 25s each)
    cmd_results: list[dict[str, Any]] = []
    all_cmd_ok = True
    verification_error: str | None = None
    try:
        for cmd_str, sub_cwd, timeout_s, name in validated_cmds:
            t0 = time.monotonic()
            if sys.platform == "win32":
                from .. import windows_jobs

                win_job, argv = windows_jobs.powershell_job(cmd_str)
                proc = None
                try:
                    proc = subprocess.Popen(
                        argv,
                        cwd=str(sub_cwd),
                        env=windows_jobs.environment(),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=(
                            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                        ),
                    )
                    try:
                        out_raw, err_raw = proc.communicate(timeout=timeout_s)
                        rc = int(proc.returncode if proc.returncode is not None else 0)
                        out_tail = (out_raw or "")[-4000:]
                        err_tail = (err_raw or "")[-4000:]
                        timed_out = False
                    except subprocess.TimeoutExpired as exc:
                        timed_out = True
                        rc = -1
                        try:
                            win_job.terminate()
                        except Exception:
                            pass
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        try:
                            out_rest, _ = proc.communicate(timeout=2.0)
                        except Exception:
                            out_rest = ""
                        part_out = (
                            exc.stdout.decode("utf-8", errors="replace")
                            if isinstance(exc.stdout, bytes)
                            else (exc.stdout or "")
                        )
                        out_tail = f"{part_out}{out_rest or ''}"[-4000:]
                        err_tail = f"Timed out after {timeout_s:.1f}s"
                finally:
                    try:
                        win_job.terminate()
                    except Exception:
                        pass
                    try:
                        win_job.close()
                    except Exception:
                        pass
            else:
                import signal

                proc = subprocess.Popen(
                    cmd_str,
                    shell=True,
                    cwd=str(sub_cwd),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
                try:
                    out_raw, err_raw = proc.communicate(timeout=timeout_s)
                    rc = int(proc.returncode if proc.returncode is not None else 0)
                    out_tail = (out_raw or "")[-4000:]
                    err_tail = (err_raw or "")[-4000:]
                    timed_out = False
                except subprocess.TimeoutExpired as exc:
                    timed_out = True
                    rc = -1
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    try:
                        out_rest, _ = proc.communicate(timeout=2.0)
                    except Exception:
                        out_rest = ""
                    part_out = (
                        exc.stdout.decode("utf-8", errors="replace")
                        if isinstance(exc.stdout, bytes)
                        else (exc.stdout or "")
                    )
                    out_tail = f"{part_out}{out_rest or ''}"[-4000:]
                    err_tail = f"Timed out after {timeout_s:.1f}s"
            elapsed = round(time.monotonic() - t0, 2)
            cmd_results.append({
                "name": name,
                "exit_code": rc,
                "timed_out": timed_out,
                "elapsed_seconds": elapsed,
                "stdout_tail": out_tail,
                "stderr_tail": err_tail,
            })
            if rc != 0:
                all_cmd_ok = False
                if stop_on_error:
                    break
    except Exception as exc:
        all_cmd_ok = False
        verification_error = str(exc)
        cmd_results.append({
            "name": name if "name" in locals() else "verification",
            "exit_code": -1,
            "timed_out": False,
            "elapsed_seconds": round(time.monotonic() - t0, 2) if "t0" in locals() else 0.0,
            "stdout_tail": "",
            "stderr_tail": f"Verification error: {exc}",
        })

    rolled_back = False
    rollback_method: str | None = None
    checkpoint_restore_error: str | None = None
    rollback_error: str | None = None
    rollback_conflicts: list[str] = []
    rollback_residuals: list[str] = []
    if rollback_on_verify_fail and not all_cmd_ok and staged:
        restored_via_cp = False
        allow_originals_fallback = True
        if cp_store is not None and cp_id:
            try:
                res = cp_store.restore_checkpoint(cp_id, force=False, allowed_root=base)
                if isinstance(res, dict) and bool(res.get("ok")):
                    restored_via_cp = True
                    rolled_back = True
                    rollback_method = "checkpoint"
                elif isinstance(res, dict) and res.get("conflict"):
                    rollback_conflicts = [str(p) for p in (res.get("conflicted_files") or [])]
                    checkpoint_restore_error = str(
                        res.get("message") or res.get("error") or "Concurrent modification conflict during rollback"
                    )
                    rollback_error = checkpoint_restore_error
                    allow_originals_fallback = False
                else:
                    checkpoint_restore_error = (
                        str(res.get("error") or res.get("message") or "Checkpoint restore returned ok=False")
                        if isinstance(res, dict)
                        else "Checkpoint restore returned invalid response"
                    )
                    rollback_error = checkpoint_restore_error
            except PermissionError as exc:
                checkpoint_restore_error = str(exc)
                rollback_error = str(exc)
                allow_originals_fallback = False
            except Exception as exc:
                checkpoint_restore_error = str(exc)
                rollback_error = str(exc)
        if not restored_via_cp and allow_originals_fallback and originals:
            for rb_path, orig_bytes in originals.items():
                try:
                    _safe_atomic_restore_file(
                        rb_path,
                        orig_bytes,
                        "vrb",
                        expected_hash=post_write_hashes.get(rb_path),
                    )
                except _RollbackConflictError as conf_exc:
                    rollback_conflicts.append(str(conf_exc))
                except Exception as rb_exc:
                    rollback_residuals.append(f"{rb_path}: {rb_exc}")
            if not rollback_residuals and not rollback_conflicts:
                rolled_back = True
                rollback_method = "originals"
                rollback_error = None
            else:
                parts: list[str] = []
                if rollback_conflicts:
                    parts.append(f"concurrent modification conflicts: {rollback_conflicts}")
                if rollback_residuals:
                    parts.append(f"fallback rollback residual: {rollback_residuals}")
                rollback_error = "; ".join(parts)

    if task_store is not None:
        try:
            rb_note = "（校验失败已自动回滚）" if rolled_back else ""
            msg = f"project_pipeline: 修改 {len(staged)} 个文件，执行 {len(cmd_results)} 条命令{rb_note}"
            task_store.report_progress(msg, phase="pipeline", project=project_id)
        except Exception:
            pass

    result_payload: dict[str, Any] = {
        "ok": all_cmd_ok,
        "checkpoint_id": cp_id,
        "edited_files": edit_summary,
        "commands": cmd_results,
    }
    if verification_error:
        result_payload["verification_error"] = verification_error
    if rollback_on_verify_fail:
        result_payload["rolled_back"] = rolled_back
        if rollback_method:
            result_payload["rollback_method"] = rollback_method
        if checkpoint_restore_error:
            result_payload["checkpoint_restore_error"] = checkpoint_restore_error
        if rollback_conflicts:
            result_payload["rollback_conflicts"] = rollback_conflicts
        if rollback_residuals:
            result_payload["rollback_residuals"] = rollback_residuals
        if rollback_error:
            result_payload["rollback_error"] = rollback_error
    return result_payload


# ---------------------------------------------------------------------------
# 3. parse_doc: local Office & PDF text extraction (.pdf/.docx/.xlsx/.pptx)
# ---------------------------------------------------------------------------

def _extract_pdf(path: Path, max_pages: int) -> tuple[str, dict[str, Any]]:
    try:
        from pypdf import PdfReader
    except Exception as exc:
        raise RuntimeError(
            f"PDF 解析需要 pypdf（当前环境未安装）：{exc}。可在虚拟环境执行 pip install pypdf。"
        ) from exc
    reader = PdfReader(str(path))
    total = len(reader.pages)
    limit = min(total, max(1, max_pages))
    parts: list[str] = []
    for i in range(limit):
        try:
            txt = (reader.pages[i].extract_text() or "").strip()
        except Exception:
            txt = ""
        if txt:
            parts.append(f"--- Page {i + 1}/{total} ---\n{txt}")
    return "\n\n".join(parts), {"doc_type": "pdf", "total_pages": total, "parsed_pages": limit}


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


def _extract_pptx(path: Path, max_slides: int = 80) -> tuple[str, dict[str, Any]]:
    a_ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    with zipfile.ZipFile(path, "r") as zf:
        slides = []
        for nm in zf.namelist():
            m = re.match(r"^ppt/slides/slide(\d+)\.xml$", nm)
            if m:
                slides.append((int(m.group(1)), nm))
        slides.sort(key=lambda x: x[0])
        parts: list[str] = []
        for idx, nm in slides[:max_slides]:
            root = ET.fromstring(zf.read(nm))
            paras = [
                "".join(t.text or "" for t in p.iter(f"{a_ns}t")).strip()
                for p in root.iter(f"{a_ns}p")
            ]
            paras = [p for p in paras if p]
            if paras:
                parts.append(f"--- Slide {idx}/{len(slides)} ---\n" + "\n".join(paras))
    return "\n\n".join(parts), {
        "doc_type": "pptx",
        "total_slides": len(slides),
        "parsed_slides": min(len(slides), max_slides),
    }


def parse_doc_impl(
    raw_path: str,
    *,
    project_root: Path | None = None,
    blocked_roots: tuple[Path, ...] = (),
    path_guard: Any = None,
    start_char: int = 0,
    max_chars: int = 24_000,
    max_pages: int = 40,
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

    if ext == ".pdf":
        full_text, meta = _extract_pdf(target, max_pages=max_pages)
    elif ext == ".docx":
        full_text, meta = _extract_docx(target)
    elif ext == ".xlsx":
        full_text, meta = _extract_xlsx(target)
    else:
        full_text, meta = _extract_pptx(target, max_slides=max_pages)

    offset = max(0, int(start_char))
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


# ---------------------------------------------------------------------------
# 4. web_audit: zero-dependency Chrome/Edge CDP local frontend auditor
# ---------------------------------------------------------------------------

def _find_local_browser() -> str | None:
    env_bin = os.environ.get("GEMINI_BRIDGE_WEB_BROWSER_BIN", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    candidates: list[str] = []
    if sys.platform == "win32":
        candidates.extend([
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ])
    else:
        for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(name)
            if found:
                candidates.append(found)
    for c in candidates:
        if Path(c).is_file():
            return c
    return None


class _MiniCdpClient:
    """Minimal pure-stdlib RFC 6455 WebSocket client for local Chrome DevTools Protocol."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urllib.parse.urlsplit(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self._sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake closed unexpectedly.")
            buf += chunk
        header_end = buf.index(b"\r\n\r\n") + 4
        status_line = buf[:header_end].split(b"\r\n", 1)[0].decode("ascii", errors="replace")
        if "101" not in status_line:
            raise RuntimeError(f"CDP WebSocket handshake failed: {status_line}")
        self._buf = bytearray(buf[header_end:])
        self._next_id = 1
        self.events: list[dict[str, Any]] = []

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise EOFError("CDP WebSocket closed.")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_text(self, payload: str) -> None:
        data = payload.encode("utf-8")
        mask = os.urandom(4)
        length = len(data)
        header = bytearray([0x81])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> dict[str, Any] | None:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._read_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length)
            if masked:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if opcode == 0x8:  # close
                return None
            if opcode == 0x9:  # ping -> pong
                self._sock.sendall(b"\x8a\x80" + os.urandom(4))
                continue
            if opcode == 0xA:  # pong
                continue
            fragments.append(data)
            if fin:
                raw = b"".join(fragments).decode("utf-8", errors="replace")
                return json.loads(raw)

    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 10.0) -> dict[str, Any]:
        cid = self._next_id
        self._next_id += 1
        self._send_text(json.dumps({"id": cid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._sock.settimeout(max(0.2, deadline - time.monotonic()))
            msg = self._recv_message()
            if msg is None:
                break
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP {method} error: {msg['error']}")
                return msg.get("result") or {}
            if "method" in msg:
                self.events.append(msg)
        raise TimeoutError(f"CDP call {method} timed out.")

    def drain_events(self, duration_seconds: float) -> None:
        deadline = time.monotonic() + max(0.05, duration_seconds)
        while time.monotonic() < deadline:
            rem = deadline - time.monotonic()
            if rem <= 0:
                break
            self._sock.settimeout(min(0.25, rem))
            try:
                msg = self._recv_message()
                if msg is None:
                    break
                if "method" in msg:
                    self.events.append(msg)
            except socket.timeout:
                continue


_DOM_AUDIT_JS = r"""(() => {
  const vw = window.innerWidth || 0;
  const vh = window.innerHeight || 0;
  const docEl = document.documentElement;
  const body = document.body;
  const rawText = (body && body.innerText ? body.innerText : '').trim();
  const overflowing = [];
  const brokenImages = [];
  const headings = [];
  const controls = [];
  let visibleCount = 0;

  for (const el of document.querySelectorAll('body *')) {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') === 0) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 && rect.height <= 0) continue;
    visibleCount++;
    if (overflowing.length < 12 && (rect.right > vw + 2 || rect.left < -2)) {
      overflowing.push({
        tag: el.tagName.toLowerCase(),
        id: el.id || null,
        cls: typeof el.className === 'string' ? el.className.trim().slice(0, 80) : '',
        text: (el.innerText || '').trim().slice(0, 60),
        left: Math.round(rect.left),
        right: Math.round(rect.right),
        width: Math.round(rect.width),
      });
    }
  }

  for (const img of document.querySelectorAll('img')) {
    if (brokenImages.length >= 16) break;
    if (!img.getAttribute('src') || (img.complete && img.naturalWidth === 0)) {
      brokenImages.push({
        src: (img.getAttribute('src') || '').slice(0, 200),
        alt: (img.getAttribute('alt') || '').slice(0, 80),
      });
    }
  }

  for (const h of document.querySelectorAll('h1, h2, h3')) {
    if (headings.length >= 16) break;
    const txt = (h.innerText || '').trim();
    if (txt) headings.push({ tag: h.tagName.toLowerCase(), text: txt.slice(0, 120) });
  }

  const sel = 'a, button, input, textarea, select, [role="button"], [role="tab"], [role="link"]';
  for (const el of document.querySelectorAll(sel)) {
    if (controls.length >= 30) break;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    controls.push({
      tag: el.tagName.toLowerCase(),
      id: el.id || null,
      text: (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.value || '').trim().slice(0, 60),
      disabled: Boolean(el.disabled),
    });
  }

  return {
    title: (document.title || '').slice(0, 240),
    final_url: window.location.href,
    viewport_inner: { width: vw, height: vh },
    scroll_size: { width: docEl ? docEl.scrollWidth : 0, height: docEl ? docEl.scrollHeight : 0 },
    horizontal_overflow_px: Math.max(0, (docEl ? docEl.scrollWidth : 0) - vw),
    visible_element_count: visibleCount,
    body_text_length: rawText.length,
    is_likely_blank: visibleCount === 0 || (rawText.length === 0 && document.querySelectorAll('canvas, svg, img, video').length === 0),
    body_text_preview: rawText.slice(0, 1200),
    headings,
    broken_images: brokenImages,
    overflowing_elements: overflowing,
    interactive_controls_count: controls.length,
    interactive_controls: controls,
  };
})()"""


def web_audit_impl(
    url: str,
    *,
    width: int = 1280,
    height: int = 800,
    wait_ms: int = 900,
    capture_screenshot: bool = False,
    screenshot_dir: Path | None = None,
) -> dict[str, Any]:
    raw_url = str(url or "").strip()
    parsed = urllib.parse.urlsplit(raw_url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("web_audit only accepts http:// or https:// URLs.")
    host = (parsed.hostname or "").casefold()
    if host not in _LOOPBACK_HOSTS:
        raise PermissionError(
            f"web_audit only audits local loopback servers (localhost / 127.0.0.1 / ::1), got {host!r}."
        )

    browser_bin = _find_local_browser()
    if not browser_bin:
        raise RuntimeError(
            "未检测到本机 Chrome 或 Edge 浏览器。可通过环境变量 GEMINI_BRIDGE_WEB_BROWSER_BIN 指定路径。"
        )

    w = max(320, min(2560, int(width)))
    h = max(320, min(2000, int(height)))
    wait_s = max(0.2, min(8.0, int(wait_ms) / 1000.0))
    profile_dir = Path(tempfile.mkdtemp(prefix="gbp_audit_"))
    proc: subprocess.Popen[Any] | None = None
    client: _MiniCdpClient | None = None

    try:
        args = [
            browser_bin,
            "--headless=new",
            "--remote-debugging-port=0",
            f"--user-data-dir={profile_dir}",
            f"--window-size={w},{h}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            "--disable-extensions",
            "--remote-allow-origins=*",
            "about:blank",
        ]
        creationflags = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )

        # Read dynamically assigned port from profile_dir/DevToolsActivePort to avoid port race
        debug_port = 0
        ws_url = ""
        port_file = profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if debug_port <= 0 and port_file.is_file():
                try:
                    port_lines = port_file.read_text(encoding="utf-8", errors="replace").splitlines()
                    if port_lines and port_lines[0].strip().isdigit():
                        debug_port = int(port_lines[0].strip())
                except Exception:
                    pass
            if debug_port > 0:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json/list", timeout=1.0) as resp:
                        targets = json.loads(resp.read().decode("utf-8", errors="replace"))
                        for t in targets:
                            if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                                ws_url = str(t["webSocketDebuggerUrl"])
                                break
                    if ws_url:
                        break
                except Exception:
                    pass
            time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("Headless Chrome/Edge failed to expose DevTools port in time.")

        client = _MiniCdpClient(ws_url, timeout=10.0)
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Log.enable")
        client.call("Network.enable")
        client.call(
            "Emulation.setDeviceMetricsOverride",
            {"width": w, "height": h, "deviceScaleFactor": 1, "mobile": False},
        )
        client.call("Page.navigate", {"url": raw_url})
        client.drain_events(wait_s)

        eval_res = client.call(
            "Runtime.evaluate",
            {"expression": _DOM_AUDIT_JS, "returnByValue": True},
            timeout=8.0,
        )
        dom_audit = ((eval_res.get("result") or {}).get("value")) or {}

        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_requests: list[dict[str, Any]] = []
        main_status: int | None = None

        for ev in client.events:
            m = ev.get("method")
            p = ev.get("params") or {}
            if m == "Runtime.consoleAPICalled" and p.get("type") == "error":
                parts = [str(a.get("value", a.get("description", ""))) for a in (p.get("args") or [])]
                console_errors.append(" ".join(parts)[:400])
            elif m == "Runtime.exceptionThrown":
                det = p.get("exceptionDetails") or {}
                exc_obj = det.get("exception") or {}
                txt = str(exc_obj.get("description") or det.get("text") or "Uncaught exception")
                page_errors.append(txt[:400])
            elif m == "Log.entryAdded":
                entry = p.get("entry") or {}
                if entry.get("level") == "error":
                    console_errors.append(str(entry.get("text") or "")[:400])
            elif m == "Network.responseReceived":
                resp_obj = p.get("response") or {}
                st = int(resp_obj.get("status") or 0)
                if p.get("type") == "Document" and main_status is None:
                    main_status = st
                if st >= 400:
                    failed_requests.append({
                        "url": str(resp_obj.get("url") or "")[:300],
                        "status": st,
                    })
            elif m == "Network.loadingFailed":
                if not p.get("canceled"):
                    failed_requests.append({
                        "url": str(p.get("blockedReason") or p.get("requestId") or ""),
                        "error": str(p.get("errorText") or "loading_failed")[:200],
                    })

        screenshot_path: str | None = None
        if capture_screenshot:
            shot = client.call("Page.captureScreenshot", {"format": "png"}, timeout=8.0)
            b64 = shot.get("data") or ""
            if b64:
                out_dir = screenshot_dir if screenshot_dir is not None else Path(tempfile.gettempdir())
                out_dir.mkdir(parents=True, exist_ok=True)
                shot_file = out_dir / f"web_audit_{int(time.time() * 1000)}.png"
                shot_file.write_bytes(base64.b64decode(b64))
                screenshot_path = str(shot_file)

        out: dict[str, Any] = {
            "ok": True,
            "browser": Path(browser_bin).name,
            "status": main_status,
            "title": dom_audit.get("title", ""),
            "final_url": dom_audit.get("final_url", raw_url),
            "viewport": {"width": w, "height": h},
            "console_errors": console_errors[:24],
            "page_errors": page_errors[:24],
            "failed_requests": failed_requests[:24],
            "dom_audit": dom_audit,
        }
        if screenshot_path:
            out["screenshot_path"] = screenshot_path
        return out
    finally:
        if client is not None:
            client.close()
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    if sys.platform == "win32":
                        subprocess.run(
                            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            creationflags=0x08000000,
                            timeout=4,
                        )
                    else:
                        proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=3)
                except Exception:
                    pass
        shutil.rmtree(profile_dir, ignore_errors=True)
