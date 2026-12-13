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

def _iter_project_files(base: Path, *, max_files: int = 4000):
    count = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in IGNORED_DIRS and not d.endswith(".egg-info")
        )
        for fn in sorted(filenames):
            if count >= max_files:
                return
            p = Path(dirpath) / fn
            count += 1
            yield p


def _normalize_rel_path(raw: str) -> str:
    rel = raw.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    return rel


def _parse_grep_globs(grep_glob: str | None) -> list[str]:
    if not grep_glob or not str(grep_glob).strip():
        return []
    return [g.strip() for g in str(grep_glob).split(",") if g.strip()]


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


def _search_files_fast(
    base: Path,
    query: str,
    *,
    search_limit: int,
) -> tuple[list[str], bool] | None:
    rg = shutil.which("rg")
    fd = None if rg else shutil.which("fd")
    if rg:
        cmd = [rg, "--files", "--color", "never"]
    elif fd:
        cmd = [fd, "--type", "f", "--color", "never"]
    else:
        return None
    q_low = query.casefold()
    use_glob = any(ch in query for ch in "*?[")
    from concurrent.futures import ThreadPoolExecutor

    def _collect(stream) -> tuple[list[str], bool]:
        hits: list[str] = []
        truncated = False
        for raw_line in stream:
            rel = _normalize_rel_path(raw_line.strip())
            if not rel:
                continue
            parts = rel.split("/")
            if any(pt in IGNORED_DIRS or pt.casefold() == ".git" or pt.endswith(".egg-info") for pt in parts[:-1]):
                continue
            name = parts[-1]
            matched = (
                fnmatch.fnmatch(rel.casefold(), q_low) or fnmatch.fnmatch(name.casefold(), q_low)
                if use_glob
                else (q_low in rel.casefold())
            )
            if matched:
                if len(hits) >= search_limit:
                    truncated = True
                    break
                hits.append(rel)
        return hits, truncated

    try:
        extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
        with subprocess.Popen(
            cmd,
            cwd=str(base),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            **extra,
        ) as proc, ThreadPoolExecutor(max_workers=1) as reader:
            fut = reader.submit(_collect, proc.stdout)
            try:
                return fut.result(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except Exception:
        return None


def _grep_with_rg(
    base: Path,
    query: str,
    *,
    regex: bool,
    max_matches: int,
    file_hit_limit: int = 8,
    line_len: int = 240,
    globs: list[str] | None = None,
    context_lines: int = 0,
    files_only: bool = False,
) -> tuple[list[Any], bool] | None:
    rg = shutil.which("rg")
    if not rg:
        return None
    if files_only:
        cmd = [rg, "--files-with-matches", "--color", "never", "--max-filesize", "2M"]
    else:
        cmd = [rg, "--json", "--max-count", str(max(1, int(file_hit_limit))), "--max-filesize", "2M", "-n"]
        if context_lines > 0:
            cmd.extend(["-C", str(context_lines)])
    if not regex:
        cmd.append("-F")
    cmd.extend(["-g", "!.git/**"])
    for g in (globs or []):
        cmd.extend(["-g", g])
    cmd.extend(["-i", "--", query, "."])
    from concurrent.futures import ThreadPoolExecutor
    try:
        extra = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if sys.platform == "win32" else {}
        with subprocess.Popen(
            cmd,
            cwd=str(base),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            errors="replace",
            **extra,
        ) as proc, ThreadPoolExecutor(max_workers=1) as reader:
            if files_only:
                result = reader.submit(_rg_files_only, proc.stdout, max_matches)
            else:
                result = reader.submit(_rg_matches, proc.stdout, max_matches, line_len, context_lines > 0)
            try:
                return result.result(timeout=10)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except Exception:
        return None


def _rg_files_only(stream, max_matches: int) -> tuple[list[str], bool]:
    files: list[str] = []
    truncated = False
    for raw_line in stream:
        rel = _normalize_rel_path(raw_line.strip())
        if not rel:
            continue
        if len(files) >= max_matches:
            truncated = True
            break
        files.append(rel)
    return files, truncated


def _rg_matches(stream, max_matches: int, line_len: int = 240, include_context: bool = False):
    matches: list[dict[str, Any]] = []
    match_count = 0
    truncated = False
    for line in stream:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev_type = ev.get("type")
        if ev_type != "match" and not (include_context and ev_type == "context"):
            continue
        if ev_type == "match":
            if match_count >= max_matches:
                truncated = True
                break
            match_count += 1
        data = ev.get("data") or {}
        fpath = (data.get("path") or {}).get("text") or ""
        rel = _normalize_rel_path(fpath)
        item: dict[str, Any] = {
            "path": rel,
            "line": int(data.get("line_number") or 0),
            "text": ((data.get("lines") or {}).get("text") or "").rstrip("\r\n")[:line_len],
        }
        if ev_type == "context":
            item["context"] = True
        matches.append(item)
    return matches, truncated


def _grep_python(
    base: Path,
    query: str,
    *,
    regex: bool,
    max_matches: int,
    max_files: int = 4000,
    file_hit_limit: int = 8,
    line_len: int = 240,
    globs: list[str] | None = None,
    context_lines: int = 0,
    files_only: bool = False,
) -> tuple[list[Any], bool]:
    pattern = re.compile(query, re.IGNORECASE) if regex else None
    q_low = query.casefold()
    base_resolved = base.resolve()
    matches: list[Any] = []
    match_count = 0
    truncated = False
    for p in _iter_project_files(base, max_files=max_files):
        if match_count >= max_matches:
            truncated = True
            break
        if p.suffix.casefold() in BINARY_EXTS:
            continue
        rel = str(p.relative_to(base)).replace("\\", "/")
        if globs and not _matches_globs(rel, p.name, globs):
            continue
        try:
            resolved_p = p.resolve()
            if not resolved_p.is_relative_to(base_resolved):
                continue
            rel_parts = resolved_p.relative_to(base_resolved).parts
            if any(part.casefold() == ".git" for part in rel_parts):
                continue
            if resolved_p.stat().st_size > 2 * 1024 * 1024:
                continue
            text = resolved_p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lines = text.splitlines()
        file_hits = 0
        hit_indices: list[int] = []
        for idx, line in enumerate(lines, 1):
            hit = bool(pattern.search(line)) if pattern else (q_low in line.casefold())
            if hit:
                if match_count >= max_matches:
                    truncated = True
                    break
                if files_only:
                    matches.append(rel)
                    match_count += 1
                    break
                hit_indices.append(idx)
                match_count += 1
                file_hits += 1
                if file_hits >= file_hit_limit:
                    break
        if files_only or not hit_indices:
            continue
        if context_lines > 0:
            hit_set = set(hit_indices)
            emitted: set[int] = set()
            for hi in hit_indices:
                lo = max(1, hi - context_lines)
                up = min(len(lines), hi + context_lines)
                for ln in range(lo, up + 1):
                    if ln in emitted:
                        continue
                    emitted.add(ln)
                    item: dict[str, Any] = {"path": rel, "line": ln, "text": lines[ln - 1][:line_len]}
                    if ln not in hit_set:
                        item["context"] = True
                    matches.append(item)
        else:
            for hi in hit_indices:
                matches.append({"path": rel, "line": hi, "text": lines[hi - 1][:line_len]})
    return matches, truncated


def _outline_python_symbols(text: str, *, max_syms: int = 80) -> tuple[list[str], bool]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [], False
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


def _outline_file_symbols(text: str, ext: str, *, max_syms: int = 80) -> tuple[list[str], bool]:
    ext_low = ext.casefold()
    if ext_low == ".py":
        return _outline_python_symbols(text, max_syms=max_syms)
    if ext_low in (".md", ".markdown"):
        headings: list[str] = []
        for idx, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^(#{1,4})\s+(.+?)\s*#*$", line)
            if m:
                headings.append(f"{m.group(1)} {m.group(2).strip()[:80]}:L{idx}")
        return headings[:max_syms], len(headings) > max_syms
    from .multi_engine.prompt_hygiene import _extract_regex_symbols

    syms = _extract_regex_symbols(text, ext_low, max_syms=max_syms + 1)
    truncated = len(syms) > max_syms
    return syms[:max_syms], truncated


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _numbered_slice(path, start, count, max_chars: int = 18000):
    # TextIO translates CRLF/CR. Preserve splitlines() semantics for Unicode separators.
    total = used = 0
    chunks = []
    with path.open(encoding="utf-8", errors="replace") as stream:
        for physical in stream:
            for line in physical.splitlines():
                total += 1
                if start <= total < start + count and used < max_chars:
                    chunk = (("\n" if chunks else "") + f"{total}: {line}")[:max_chars - used]
                    chunks.append(chunk)
                    used += len(chunk)
    return total, "".join(chunks)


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
    read_items: list[dict[str, Any]] | None = None,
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

    if list_dirs:
        dirs_out: dict[str, Any] = {}
        truncated_dirs: list[str] = []
        for raw in list_dirs[:8]:
            rel_key = str(raw or ".").strip() or "."
            try:
                d = _safe_resolve_in_root(base, rel_key, path_guard=path_guard, blocked_roots=blocked_roots)
                if not d.is_dir():
                    dirs_out[rel_key] = {"error": "not_a_directory"}
                    continue
                entries = []
                for ent in sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower())):
                    if ent.name in IGNORED_DIRS:
                        continue
                    if len(entries) >= dir_limit:
                        truncated_dirs.append(rel_key)
                        break
                    is_d = ent.is_dir(follow_symlinks=False)
                    entries.append(ent.name + ("/" if is_d else ""))
                dirs_out[rel_key] = entries
            except Exception as exc:
                dirs_out[rel_key] = {"error": str(exc)}
        result["dirs"] = dirs_out
        if truncated_dirs:
            result["truncated_dirs"] = truncated_dirs

    if search_query and str(search_query).strip():
        q = str(search_query).strip()
        fast_res = _search_files_fast(base, q, search_limit=search_limit)
        if fast_res is not None:
            hits, search_truncated = fast_res
        else:
            q_low = q.casefold()
            use_glob = any(ch in q for ch in "*?[")
            hits = []
            search_truncated = False
            for p in _iter_project_files(base, max_files=max_files):
                rel = str(p.relative_to(base)).replace("\\", "/")
                matched = (
                    fnmatch.fnmatch(rel.casefold(), q_low) or fnmatch.fnmatch(p.name.casefold(), q_low)
                    if use_glob
                    else (q_low in rel.casefold())
                )
                if matched:
                    if len(hits) >= search_limit:
                        search_truncated = True
                        break
                    hits.append(rel)
        result["search_hits"] = hits
        if search_truncated:
            result["search_truncated"] = True

    if grep_queries:
        clean_queries = [str(raw_q or "").strip() for raw_q in grep_queries[:6]]
        clean_queries = [q for q in clean_queries if q]
        globs = _parse_grep_globs(grep_glob)
        ctx_lines = max(0, min(5, int(grep_context or 0)))

        def _run_one_grep(q: str) -> tuple[str, list[Any], bool]:
            rg_res = _grep_with_rg(
                base,
                q,
                regex=grep_regex,
                max_matches=grep_limit,
                file_hit_limit=file_hit_limit,
                line_len=line_len,
                globs=globs,
                context_lines=ctx_lines,
                files_only=bool(grep_files_only),
            )
            if rg_res is not None:
                matches, trunc = rg_res
            else:
                matches, trunc = _grep_python(
                    base,
                    q,
                    regex=grep_regex,
                    max_matches=grep_limit,
                    max_files=max_files,
                    file_hit_limit=file_hit_limit,
                    line_len=line_len,
                    globs=globs,
                    context_lines=ctx_lines,
                    files_only=bool(grep_files_only),
                )
            return q, matches, trunc

        grep_out: dict[str, list[Any]] = {}
        grep_truncated: list[str] = []
        if len(clean_queries) > 1:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=min(4, len(clean_queries))) as pool:
                rows = list(pool.map(_run_one_grep, clean_queries))
        else:
            rows = [_run_one_grep(q) for q in clean_queries]
        for q, matches, trunc in rows:
            grep_out[q] = matches
            if trunc:
                grep_truncated.append(q)
        result["grep"] = grep_out
        if grep_truncated:
            result["grep_truncated"] = grep_truncated

    if outline_files:
        outlines_out: list[dict[str, Any]] = []
        for raw in outline_files[:8]:
            rel = str(raw or "").strip()
            if not rel:
                continue
            try:
                p = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
                if not p.is_file():
                    outlines_out.append({"path": rel, "error": "not_found"})
                    continue
                if p.suffix.casefold() in BINARY_EXTS:
                    outlines_out.append({"path": rel, "error": "binary_file"})
                    continue
                if p.stat().st_size > 2 * 1024 * 1024:
                    outlines_out.append({"path": rel, "error": "file_too_large"})
                    continue
                text = p.read_text(encoding="utf-8", errors="replace")
                syms, sym_trunc = _outline_file_symbols(text, p.suffix, max_syms=outline_limit)
                entry: dict[str, Any] = {
                    "path": str(p.relative_to(base)).replace("\\", "/"),
                    "sha256": _file_sha256(p),
                    "total_lines": len(text.splitlines()),
                    "symbols": syms,
                }
                if sym_trunc:
                    entry["truncated"] = True
                outlines_out.append(entry)
            except Exception as exc:
                outlines_out.append({"path": rel, "error": str(exc)})
        result["outlines"] = outlines_out

    if read_items:
        reads_out: list[dict[str, Any]] = []
        for item in read_items[:8]:
            rel = str(item.get("path") or "").strip()
            start_line = max(1, int(item.get("start_line") or 1))
            max_lines = max(1, min(max_lines_cap, int(item.get("max_lines") or default_lines)))
            try:
                p = _safe_resolve_in_root(base, rel, path_guard=path_guard, blocked_roots=blocked_roots)
                if not p.is_file():
                    reads_out.append({"path": rel, "error": "not_found"})
                    continue
                if p.suffix.casefold() in BINARY_EXTS:
                    reads_out.append({"path": rel, "error": "binary_file"})
                    continue
                total, numbered = _numbered_slice(p, start_line, max_lines, max_chars=max_read_chars)
                end_idx = min(total, start_line - 1 + max_lines)
                entry: dict[str, Any] = {
                    "path": str(p.relative_to(base)).replace("\\", "/"),
                    "sha256": _file_sha256(p),
                    "total_lines": total,
                    "start_line": start_line,
                    "end_line": end_idx,
                    "content": numbered[:max_read_chars],
                }
                if len(numbered) >= max_read_chars or end_idx < total:
                    entry["truncated"] = True
                reads_out.append(entry)
            except Exception as exc:
                reads_out.append({"path": rel, "error": str(exc)})
        result["reads"] = reads_out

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
    edit_summary: list[dict[str, Any]] = []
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
            current = target.read_text(encoding="utf-8")
        count = current.count(old_text)
        if count == 0:
            return {
                "ok": False,
                "stage": "preflight",
                "error": f"old_text not found in {rel} (zero files written).",
                "closest_context": _closest_snippet(current, old_text),
            }
        if count > 1 and not replace_all:
            return {
                "ok": False,
                "stage": "preflight",
                "error": f"old_text matched {count} times in {rel}; set replace_all=true or provide more context (zero files written).",
            }
        staged[target] = current.replace(old_text, new_text) if replace_all else current.replace(old_text, new_text, 1)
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
    if staged:
        originals: dict[Path, bytes] = {p: p.read_bytes() for p in staged}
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
                tmp_path: str | None = None
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="w",
                        encoding="utf-8",
                        newline="",
                        dir=str(path_obj.parent),
                        prefix=f".{path_obj.name}.",
                        suffix=".tmp",
                        delete=False,
                    ) as tf:
                        tmp_path = tf.name
                        tf.write(content)
                        tf.flush()
                        os.fsync(tf.fileno())
                    os.replace(tmp_path, path_obj)
                    written_paths.append(path_obj)
                    tmp_path = None
                finally:
                    if tmp_path:
                        try:
                            os.unlink(tmp_path)
                        except OSError:
                            pass
        except Exception as exc:
            residual: list[str] = []
            for rb_path in reversed(written_paths):
                try:
                    rb_tmp: str | None = None
                    try:
                        with tempfile.NamedTemporaryFile(
                            mode="wb",
                            dir=str(rb_path.parent),
                            prefix=f".{rb_path.name}.rb_",
                            suffix=".tmp",
                            delete=False,
                        ) as rtf:
                            rb_tmp = rtf.name
                            rtf.write(originals[rb_path])
                            rtf.flush()
                            os.fsync(rtf.fileno())
                        os.replace(rb_tmp, rb_path)
                        rb_tmp = None
                    finally:
                        if rb_tmp:
                            try:
                                os.unlink(rb_tmp)
                            except OSError:
                                pass
                except OSError as rb_exc:
                    residual.append(f"{rb_path}: {rb_exc}")
            if residual:
                raise RuntimeError(
                    f"Atomic write failed ({exc}); rollback incomplete, residual files: {residual}"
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
    for cmd_str, sub_cwd, timeout_s, name in validated_cmds:
        t0 = time.monotonic()
        try:
            if sys.platform == "win32":
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd_str],
                    cwd=str(sub_cwd),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                proc = subprocess.run(
                    cmd_str,
                    shell=True,
                    cwd=str(sub_cwd),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                )
            rc = int(proc.returncode)
            out_tail = (proc.stdout or "")[-4000:]
            err_tail = (proc.stderr or "")[-4000:]
            timed_out = False
        except subprocess.TimeoutExpired as exc:
            rc = -1
            out_tail = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))[-4000:]
            err_tail = f"Timed out after {timeout_s:.1f}s"
            timed_out = True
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

    if task_store is not None:
        try:
            msg = f"project_pipeline: 修改 {len(staged)} 个文件，执行 {len(cmd_results)} 条命令"
            task_store.report_progress(msg, phase="pipeline", project=project_id)
        except Exception:
            pass

    return {
        "ok": all_cmd_ok,
        "checkpoint_id": cp_id,
        "edited_files": edit_summary,
        "commands": cmd_results,
    }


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
