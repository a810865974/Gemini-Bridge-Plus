import ast
import asyncio
import bisect
import difflib
import hashlib
import json
import os
import re
import stat
import tempfile
import threading
import warnings
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.types import ToolAnnotations
from pydantic import AfterValidator, BaseModel, Field

from .platform_files import open_read, set_file_mode, pin_parents
from .files import before_publish, commit_temp_file, prepare_write_target, write_bytes_atomic


MAX_FILE = 8 * 1024 * 1024
RESPONSE_LIMIT = 48_000
WRITE_FILE_LIMIT = 96 * 1024
WRITE_BATCH_LIMIT = 256 * 1024
_writers = threading.Lock()


def read_text(path):
    fd = open_read(path)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Only regular UTF-8 text files are supported.")
        raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE or b"\x00" in raw:
        raise ValueError("Use read_file for binary files or files above 8 MiB.")
    return hashlib.sha256(raw).hexdigest(), raw.decode("utf-8")


_EXPECTED_SHA256_RE = re.compile(r"^[0-9a-f]{12,64}$")


def normalize_expected_sha256(val: str | None) -> str | None:
    if val is None or val == "":
        return None
    if not isinstance(val, str):
        raise ValueError("expected_sha256 must be a string of 12–64 hexadecimal characters.")
    norm = val.strip().lower()
    if not _EXPECTED_SHA256_RE.fullmatch(norm):
        raise ValueError("expected_sha256 must be 12–64 hexadecimal characters.")
    return norm


def matches_expected_sha256(actual_sha: str, expected_sha: str | None) -> bool:
    norm = normalize_expected_sha256(expected_sha)
    return norm is None or actual_sha.startswith(norm)


class Edit(BaseModel, extra="forbid"):
    old_text: Annotated[str, Field(min_length=1, max_length=96_000)]
    new_text: Annotated[str, Field(max_length=96_000)]
    start_line: Annotated[int | None, Field(ge=1)] = None


class FilePage(BaseModel, extra="forbid"):
    path: str
    start_line: Annotated[int, Field(ge=1)] = 1
    max_lines: Annotated[int, Field(ge=1, le=400)] = 100


class PatchFile(BaseModel, extra="forbid"):
    path: str
    expected_sha256: Annotated[str | None, AfterValidator(normalize_expected_sha256)] = None
    edits: Annotated[list[Edit], Field(min_length=1, max_length=12)]


class WriteFile(BaseModel, extra="forbid"):
    path: str
    content: str
    overwrite: bool = False


def _limit_batch_edits(files):
    if sum(len(item.edits) for item in files) > 36:
        raise ValueError("A patch batch may contain at most 36 edits.")
    return files


def _limit_batch_bytes(files):
    if sum(len(item.content.encode("utf-8")) for item in files) > WRITE_BATCH_LIMIT:
        raise ValueError("A write batch may contain at most 256 KiB of UTF-8 text.")
    return files


def batch_paths(projects, checkout, values):
    paths = [projects.path(checkout, value) for value in values]
    if len(set(paths)) != len(paths):
        raise ValueError("Duplicate path in batch; each file may appear only once.")
    return paths


def lines_at(path, start, count):
    sha, content = read_text(path)
    # Source-file line numbers use LF/CRLF, not Unicode paragraph separators.
    lines = re.findall(r"[^\n]*\n|[^\n]+$", content)
    if start > len(lines) + 1:
        raise ValueError(f"File has {len(lines)} lines; first line is 1.")
    page = []
    size = 0
    for line in lines[start-1:start-1+count]:
        if size + len(line) > RESPONSE_LIMIT:
            if not page:
                raise ValueError("Line exceeds response limit; use read_file with byte offsets.")
            break
        page.append(line)
        size += len(line)
    following = start + len(page)
    return {"path": str(path), "sha256": sha, "start_line": start, "total_lines": len(lines),
            "text": "".join(page), "next_line": following if following <= len(lines) else None}


def _trailing_ws_pattern(needle):
    if not needle.strip():
        return None
    parts = needle.split("\n")
    pieces = []
    for idx, part in enumerate(parts):
        trimmed = part.rstrip(" \t")
        if idx < len(parts) - 1:
            pieces.append(re.escape(trimmed) + r"[ \t]*\r?\n")
        elif trimmed:
            # Only tolerate trailing horizontal whitespace on the last line at a line boundary.
            pieces.append(re.escape(trimmed) + r"[ \t]*(?=\r?\n|$)")
        elif part:
            pieces.append(r"[ \t]*(?=\r?\n|$)")
    return re.compile("".join(pieces))


def _match_line_numbers(pattern, original, offsets, beg=0, end=None, *, limit=5):
    found = []
    pos = beg
    while len(found) < limit:
        hit = pattern.search(original, pos)
        if not hit or (end is not None and hit.start() >= end):
            break
        line_no = bisect.bisect_right(offsets, hit.start())
        if not found or found[-1] != line_no:
            found.append(line_no)
        pos = hit.start() + 1
    return found


def _format_line_snippet(lines, start_idx, end_idx, *, max_lines=6, max_chars=400):
    end_idx = min(len(lines), start_idx + max_lines, end_idx)
    rendered = []
    total = 0
    for idx in range(start_idx, end_idx):
        text = lines[idx].rstrip("\r\n")
        if len(text) > 120:
            text = text[:117] + "..."
        row = f"  {idx + 1} | {text}"
        if rendered and total + len(row) + 1 > max_chars:
            break
        rendered.append(row)
        total += len(row) + 1
    if not rendered:
        return ""
    first_no = start_idx + 1
    last_no = start_idx + len(rendered)
    span = f"L{first_no}" if first_no == last_no else f"L{first_no}-L{last_no}"
    return f" Closest lines ({span}):\n" + "\n".join(rendered)


def _leading_ws(line):
    return line[:len(line) - len(line.lstrip(" \t"))]


def _find_indented_block_matches(original, offsets, needle, start_line=None, *, limit=None):
    if not needle.strip():
        return []
    has_trailing_nl = needle.endswith("\n")
    needle_lines = (needle[:-1] if has_trailing_nl else needle).split("\n")
    win = len(needle_lines)
    if win == 0:
        return []
    lines = re.findall(r"[^\n]*\n|[^\n]+$", original)
    if win > len(lines):
        return []

    needle_specs = [(ln.strip(" \t"), _leading_ws(ln)) for ln in needle_lines]
    needle_indents = [ws for core, ws in needle_specs if core]
    if not needle_indents:
        return []
    needle_base = min(needle_indents, key=len)
    if any(not ws.startswith(needle_base) for ws in needle_indents):
        return []
    needle_rel = [ws[len(needle_base):] for ws in needle_indents]

    if start_line is not None:
        if start_line < 1 or start_line - 1 > len(lines) - win:
            return []
        idx_range = (start_line - 1,)
    else:
        idx_range = range(0, len(lines) - win + 1)

    found = []
    for idx in idx_range:
        last_idx = idx + win - 1
        if has_trailing_nl and not lines[last_idx].endswith("\n"):
            continue
        cand_indents = []
        matched = True
        for k, (needle_core, _) in enumerate(needle_specs):
            cand_no_nl = lines[idx + k].rstrip("\r\n")
            cand_core = cand_no_nl.strip(" \t")
            if not needle_core:
                if cand_core:
                    matched = False
                    break
            else:
                if cand_core != needle_core:
                    matched = False
                    break
                cand_indents.append(_leading_ws(cand_no_nl))
        if not matched:
            continue
        cand_base = min(cand_indents, key=len)
        if any(not ws.startswith(cand_base) for ws in cand_indents):
            continue
        if [ws[len(cand_base):] for ws in cand_indents] != needle_rel:
            continue
        span_start = offsets[idx]
        last_raw = lines[last_idx]
        span_end = offsets[last_idx] + (len(last_raw) if has_trailing_nl else len(last_raw.rstrip("\r\n")))
        found.append((span_start, span_end, idx + 1, needle_base, cand_base))
        if limit is not None and len(found) >= limit:
            break
    return found


def _reindent_replacement(new_text, needle_base, cand_base):
    normalized = new_text.replace("\r\n", "\n")
    if not normalized or needle_base == cand_base:
        return normalized
    parts = normalized.split("\n")
    non_empty = [p for p in parts if p.strip(" \t")]
    if not non_empty:
        return normalized
    if all(p.startswith(needle_base) for p in non_empty):
        return "\n".join(
            (cand_base + p[len(needle_base):]) if p.strip(" \t") else p
            for p in parts
        )
    if cand_base.startswith(needle_base):
        extra = cand_base[len(needle_base):]
        return "\n".join((extra + p) if p.strip(" \t") else p for p in parts)
    if needle_base.startswith(cand_base):
        drop = needle_base[len(cand_base):]
        if all(p.startswith(drop) for p in non_empty):
            return "\n".join(p[len(drop):] if p.strip(" \t") else p for p in parts)
    return None


_UNSEEN_RE = re.compile(
    r"[\t\r\u0000-\u0008\u000b-\u001f\u007f-\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f-\u2064\u3000\ufeff]"
)


def _escape_unseen(text: str) -> str:
    def _repl(match: re.Match[str]) -> str:
        ch = match.group(0)
        if ch == "\t":
            return "\\t"
        if ch == "\r":
            return "\\r"
        return f"\\u{ord(ch):04x}"

    return f'"{_UNSEEN_RE.sub(_repl, text)}"'


def _slice_around(text: str, pos: int, radius: int = 60) -> str:
    lo = max(0, pos - radius)
    hi = min(len(text), pos + radius)
    prefix = "..." if lo > 0 else ""
    suffix = "..." if hi < len(text) else ""
    return f"{prefix}{text[lo:hi]}{suffix}"


def _first_diverging_line_hint(lines, start_idx, needle_lines) -> str:
    if not needle_lines or start_idx < 0 or start_idx >= len(lines):
        return ""
    total = len(needle_lines)
    for j, raw_want in enumerate(needle_lines):
        want = raw_want.rstrip("\r")
        if start_idx + j >= len(lines):
            return (
                f" First mismatch at L{start_idx + j + 1}: "
                f"file ends at L{len(lines)} (missing {total - j} trailing line(s))."
            )
        actual = lines[start_idx + j].rstrip("\r\n")
        if total == 1:
            same = want in actual
        elif j == 0:
            same = actual.endswith(want)
        elif j == total - 1:
            same = actual.startswith(want)
        else:
            same = actual == want
        if same:
            continue
        offset = 0
        if j == 0 and total > 1 and want:
            hit = actual.find(want[:8])
            if hit > 0:
                offset = hit
        d = 0
        while d < len(want) and offset + d < len(actual) and actual[offset + d] == want[d]:
            d += 1
        return (
            f" First mismatch at L{start_idx + j + 1}: "
            f"expected {_escape_unseen(_slice_around(want, d))} "
            f"vs actual {_escape_unseen(_slice_around(actual, offset + d))}."
        )
    return ""


def _search_closest_window(lines, norm_needle, win, lo, hi):
    best_score = 0.0
    best_offset = 0
    if not norm_needle or lo >= hi:
        return best_score, best_offset
    norm_lines = [line.strip() for line in lines[lo:hi]]
    window_count = max(1, len(norm_lines) - win + 1)
    for offset in range(window_count):
        candidate = "\n".join(norm_lines[offset:offset + win])
        matcher = difflib.SequenceMatcher(None, norm_needle, candidate)
        if matcher.quick_ratio() <= best_score:
            continue
        score = matcher.ratio()
        if score > best_score:
            best_score = score
            best_offset = offset
    return best_score, lo + best_offset


def _closest_lines_hint(original, offsets, needle, exact_pattern, fallback_pattern, start_line=None):
    if "\n" not in needle and "\\n" in needle:
        unescaped = needle.replace("\\r\\n", "\n").replace("\\n", "\n")
        unescaped_pat = re.compile(r"\r?\n".join(re.escape(s) for s in unescaped.split("\n")))
        hits = _match_line_numbers(unescaped_pat, original, offsets)
        if not hits:
            fb = _trailing_ws_pattern(unescaped)
            if fb is not None:
                hits = _match_line_numbers(fb, original, offsets)
        if not hits:
            hits = [item[2] for item in _find_indented_block_matches(original, offsets, unescaped, limit=5)]
        if hits:
            locs = ", ".join(str(n) for n in hits)
            return f' old_text contains literal "\\n" escapes instead of real newlines (unescaped match at line(s) {locs}).'
    if start_line is not None:
        other = _match_line_numbers(exact_pattern, original, offsets)
        if not other and fallback_pattern is not None:
            other = _match_line_numbers(fallback_pattern, original, offsets)
        if not other:
            indented = _find_indented_block_matches(original, offsets, needle, limit=5)
            other = [item[2] for item in indented]
        if other:
            locs = ", ".join(str(n) for n in other)
            return f" Found match at line(s) {locs} instead of start_line {start_line}."
    lines = re.findall(r"[^\n]*\n|[^\n]+$", original)
    if not lines:
        return ""
    needle_lines = needle.splitlines() or [needle]
    win = max(1, min(len(needle_lines), 12))
    norm_needle = "\n".join(line.strip() for line in needle_lines[:win])
    full_hi = min(len(lines), 2000)
    if start_line is not None:
        lo = max(0, start_line - 1 - 40)
        hi = min(len(lines), start_line - 1 + 40 + win)
        best_score, best_start = _search_closest_window(lines, norm_needle, win, lo, hi)
        if best_score < 0.45 and (lo > 0 or hi < full_hi):
            best_score, best_start = _search_closest_window(lines, norm_needle, win, 0, full_hi)
    else:
        best_score, best_start = _search_closest_window(lines, norm_needle, win, 0, full_hi)
    if best_score >= 0.45:
        div = _first_diverging_line_hint(lines, best_start, needle_lines)
        return div + _format_line_snippet(lines, best_start, best_start + win)
    if start_line is not None and 1 <= start_line <= len(lines):
        div = _first_diverging_line_hint(lines, start_line - 1, needle_lines)
        return div + _format_line_snippet(lines, start_line - 1, start_line - 1 + win)
    return ""


def make_edit(original, edits, *, include_hints=True, notes: list[str] | None = None):
    offsets = [0] + [m.end() for m in re.finditer("\n", original)]
    spans = []
    for i, edit in enumerate(edits, 1):
        needle = edit.old_text.replace("\r\n", "\n")
        pattern = re.compile(r"\r?\n".join(re.escape(s) for s in needle.split("\n")))
        fallback = None
        beg, end = 0, len(original)
        if edit.start_line is not None and edit.start_line <= len(offsets):
            beg = offsets[edit.start_line - 1]
            end = offsets[edit.start_line] if edit.start_line < len(offsets) else len(original)
        elif edit.start_line is not None:
            beg = end
        active_pattern = pattern
        match = pattern.search(original, beg)
        if not match or (edit.start_line is not None and match.start() >= end):
            fallback = _trailing_ws_pattern(needle)
            if fallback is not None:
                fb_match = fallback.search(original, beg)
                if fb_match and (edit.start_line is None or fb_match.start() < end):
                    active_pattern = fallback
                    match = fb_match
        span_start = span_end = None
        indented_mismatch_line = None
        replacement_text = edit.new_text.replace("\r\n", "\n")
        reason = None
        unique_in_file = False
        if edit.start_line is not None and (not match or match.start() >= end):
            # Retry globally, narrowing repeated matches by their starting line only.
            active_pattern = pattern
            match = pattern.search(original)
            if not match and fallback is not None:
                active_pattern = fallback
                match = fallback.search(original)
            if match:
                beg, end = 0, len(original)
                unique_in_file = active_pattern.search(original, match.start() + 1) is None
                if unique_in_file:
                    reason = "unique match in file"
                else:
                    lo = max(0, edit.start_line - 1 - 3)
                    hi = edit.start_line + 3
                    beg = offsets[lo] if lo < len(offsets) else len(original)
                    end = offsets[hi] if hi < len(offsets) else len(original)
                    match = active_pattern.search(original, beg)
                    if not match or match.start() >= end:
                        hint = ""
                        if include_hints:
                            lines = _match_line_numbers(active_pattern, original, offsets)
                            locs = ", ".join(map(str, lines))
                            hint = f" Found match at line(s) {locs} instead of start_line {edit.start_line}."
                        raise ValueError(f"Edit {i}: old_text does not match; re-read via project_inspect(read_items=...) or read_lines.{hint}")
                    reason = "unique match within ±3 lines"
        if match:
            second = None if unique_in_file else active_pattern.search(original, match.start() + 1)
            if second and (edit.start_line is None or second.start() < end):
                if include_hints:
                    line_nums = _match_line_numbers(
                        active_pattern, original, offsets, beg, end if edit.start_line is not None else None
                    )
                    if len(line_nums) == 1:
                        locs = f" (multiple matches on line {line_nums[0]})"
                    elif line_nums:
                        locs = f" (matches lines {', '.join(str(n) for n in line_nums)})"
                    else:
                        locs = ""
                else:
                    locs = ""
                raise ValueError(f"Edit {i}: old_text is ambiguous{locs}; include context or a start_line.")
            span_start, span_end = match.start(), match.end()
            if notes is not None and reason:
                actual_line = bisect.bisect_right(offsets, span_start)
                notes.append(f"Edit {i}: start_line {edit.start_line} auto-adjusted to line {actual_line} ({reason}).")
        else:
            # Tier 3: indentation tolerance only on exact start_line or whole-file unique when start_line is omitted.
            indented = _find_indented_block_matches(
                original, offsets, needle, edit.start_line, limit=5
            )
            if len(indented) > 1:
                if include_hints:
                    locs = f" (matches lines {', '.join(str(item[2]) for item in indented)})"
                else:
                    locs = ""
                raise ValueError(f"Edit {i}: old_text is ambiguous{locs}; include context or a start_line.")
            if len(indented) == 1:
                cand_start, cand_end, cand_line, needle_base, cand_base = indented[0]
                reindented = _reindent_replacement(edit.new_text, needle_base, cand_base)
                if reindented is not None:
                    span_start, span_end = cand_start, cand_end
                    replacement_text = reindented
                else:
                    indented_mismatch_line = cand_line
        if span_start is None:
            if indented_mismatch_line is not None:
                hint = (
                    f" Matched block at line {indented_mismatch_line} with different indentation, "
                    "but new_text uses incompatible indentation (e.g. mixed tabs/spaces)."
                    if include_hints else ""
                )
            else:
                hint = (
                    _closest_lines_hint(original, offsets, needle, pattern, fallback, edit.start_line)
                    if include_hints else ""
                )
            raise ValueError(f"Edit {i}: old_text does not match; re-read via project_inspect(read_items=...) or read_lines.{hint}")
        # Preserve the local newline convention even when the client supplied LF.
        line_idx = bisect.bisect_right(offsets, span_start) - 1
        nearby = original[offsets[line_idx]:offsets[line_idx+1]] if line_idx+1 < len(offsets) else original
        matched_text = original[span_start:span_end]
        sample = matched_text if "\n" in matched_text else nearby
        first_nl = sample.find("\n")
        sep = "\r\n" if first_nl > 0 and sample[first_nl-1] == "\r" else "\n"
        spans.append((span_start, span_end, replacement_text.replace("\n", sep)))
    parts, last = [], 0
    for a, b, value in sorted(spans):
        if a < last:
            raise ValueError("Overlapping edits; nothing was written.")
        parts.extend([original[last:a], value])
        last = b
    return "".join([*parts, original[last:]])


def unified(before, after, name):
    pieces = []
    for line in difflib.unified_diff(before.splitlines(keepends=True), after.splitlines(keepends=True),
                                     fromfile=f"a/{name}", tofile=f"b/{name}"):
        pieces.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(pieces)


def _format_candidate_context(
    text: str,
    line_no: int,
    radius: int = 5,
    *,
    col_no: int = 0,
    max_line_chars: int = 240,
    max_total_chars: int = 2400,
) -> str:
    lines = text.splitlines()
    if not lines:
        return ""
    center = max(1, min(len(lines), int(line_no or 1)))
    lo = max(1, center - radius)
    hi = min(len(lines), center + radius)
    out: list[str] = []
    used = 0
    for idx in range(lo, hi + 1):
        raw = lines[idx - 1]
        if len(raw) > max_line_chars:
            if idx == center and col_no > 0:
                start = max(0, min(col_no - max_line_chars // 2, len(raw) - max_line_chars))
                prefix = "..." if start > 0 else ""
                suffix = "..." if start + max_line_chars < len(raw) else ""
                raw = prefix + raw[start:start + max_line_chars] + suffix
            else:
                raw = raw[:max_line_chars] + "..."
        row = f"{idx}: {raw}"
        if used + len(row) + (1 if out else 0) > max_total_chars:
            rem = max_total_chars - used - (1 if out else 0)
            if rem > 3:
                out.append(row[:rem - 3] + "...")
            break
        out.append(row)
        used += len(row) + (1 if len(out) > 1 else 0)
    return "\n".join(out)


def check_syntax_in_memory(path: Path, text: str) -> dict[str, Any]:
    """Zero-subprocess, zero-disk-I/O in-memory syntax pre-check for Python and JSON."""
    ext = path.suffix.casefold()
    if ext in (".py", ".pyi"):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                ast.parse(text, filename=str(path))
            return {"status": "ok", "language": "python"}
        except SyntaxError as exc:
            line = int(exc.lineno or 1)
            col = int(exc.offset or 0)
            msg = str(exc.msg or exc)
            return {
                "status": "failed",
                "language": "python",
                "path": str(path),
                "line": line,
                "column": col,
                "message": msg,
                "candidate_context": _format_candidate_context(text, line, radius=5, col_no=col),
            }
    if ext == ".json":
        try:
            json.loads(text)
            return {"status": "ok", "language": "json"}
        except json.JSONDecodeError as exc:
            line = int(exc.lineno or 1)
            col = int(exc.colno or 0)
            msg = str(exc.msg or exc)
            return {
                "status": "failed",
                "language": "json",
                "path": str(path),
                "line": line,
                "column": col,
                "message": msg,
                "candidate_context": _format_candidate_context(text, line, radius=5, col_no=col),
            }
    return {"status": "skipped", "language": ext or "unknown"}


def _normalize_syntax_mode(mode: str | None) -> str:
    m = str(mode or "warn").strip().lower()
    if m not in ("off", "warn", "strict"):
        raise ValueError("syntax_check must be one of: off, warn, strict.")
    return m


def patch_at(
    path,
    name,
    expected,
    edits,
    dry_run,
    *,
    project: str = "",
    directory: Path | None = None,
    syntax_check: str = "warn",
):
    mode_check = _normalize_syntax_mode(syntax_check)
    notes: list[str] = []
    syntax_diag: dict[str, Any] | None = None
    with _writers, pin_parents(path):
        sha, before = read_text(path)
        if not matches_expected_sha256(sha, expected):
            raise ValueError(f"Stale sha256. Current sha256={sha}; re-read before editing.")
        after = make_edit(before, edits, notes=notes)
        data = after.encode("utf-8")
        if len(data) > MAX_FILE:
            raise ValueError("Result would exceed the 8 MiB project text limit.")
        if b"\x00" in data:
            raise ValueError("A text patch cannot contain NUL bytes.")
        diff = unified(before, after, name)
        changed = before != after
        if changed and mode_check != "off":
            diag = check_syntax_in_memory(path, after)
            if diag.get("status") == "failed":
                syntax_diag = diag
                if mode_check == "strict":
                    raise ValueError(
                        f"Syntax check failed (nothing written): {name}:{diag['line']}:{diag['column']}: "
                        f"{diag['message']}\nCandidate context:\n{diag['candidate_context']}"
                    )
        if changed and not dry_run:
            from .gembridge_ext.checkpoints import record_before_edit

            record_before_edit([path], action="apply_patch", project=project, directory=directory)
            _, mode = prepare_write_target(path, overwrite=True)
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".bridge-edit-")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    set_file_mode(f.fileno(), mode)
                if read_text(path)[0] != sha:
                    raise ValueError("File changed while staging this edit; nothing was written.")
                commit_temp_file(tmp, path, exists=True, overwrite=True)
            finally:
                Path(tmp).unlink(missing_ok=True)
    result = {"path": str(path), "before_sha256": sha, "after_sha256": hashlib.sha256(data).hexdigest(),
              "changed": changed, "written": changed and not dry_run,
              "diff": diff[:RESPONSE_LIMIT], "diff_truncated": len(diff) > RESPONSE_LIMIT}
    if notes:
        result["notes"] = notes
    if syntax_diag is not None:
        result["syntax"] = syntax_diag
    return result


@dataclass
class PlannedPatch:
    path: Path
    before: str
    after: str
    before_sha256: str
    after_sha256: str
    mode: int | None
    notes: list[str] = field(default_factory=list)
    syntax: dict[str, Any] | None = None


def plan_patches(paths, files, dry_run, *, include_hints=True, syntax_check: str = "warn"):
    mode_check = _normalize_syntax_mode(syntax_check)
    plans, errors = [], []
    for path, item in zip(paths, files):
        try:
            sha, before = read_text(path)
            if not matches_expected_sha256(sha, item.expected_sha256):
                if include_hints:
                    raise ValueError(f"Stale sha256. Current sha256={sha}; re-read before editing.")
                raise ValueError("Stale sha256; re-read before editing.")
            notes: list[str] = []
            after = make_edit(before, item.edits, include_hints=include_hints, notes=notes)
            data = after.encode("utf-8")
            if len(data) > MAX_FILE:
                raise ValueError("Result would exceed the 8 MiB project text limit.")
            if b"\x00" in data:
                raise ValueError("A text patch cannot contain NUL bytes.")
            syntax_diag: dict[str, Any] | None = None
            if after != before and mode_check != "off":
                diag = check_syntax_in_memory(path, after)
                if diag.get("status") == "failed":
                    syntax_diag = diag
                    if mode_check == "strict":
                        raise ValueError(
                            f"Syntax check failed at L{diag['line']}:{diag['column']}: {diag['message']}\n"
                            f"Candidate context:\n{diag['candidate_context']}"
                        )
            mode = None
            if after != before and not dry_run:
                _, mode = prepare_write_target(path, overwrite=True)
            plans.append(PlannedPatch(
                path, before, after, sha, hashlib.sha256(data).hexdigest(), mode, notes, syntax_diag,
            ))
        except (OSError, ValueError) as exc:
            errors.append(f"{item.path}: {exc}")
    if errors:
        raise ValueError("Batch patch validation failed; nothing was written:\n" + "\n".join(errors))
    return plans


def _stage_text(stack, path, data, mode):
    stack.enter_context(pin_parents(path))
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".bridge-edit-")
    stack.callback(Path(tmp).unlink, missing_ok=True)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        set_file_mode(stream.fileno(), mode)
    return tmp


def _restore_patch(plan, written_file):
    def unchanged(path):
        if (path.resolve() != path or not os.path.samestat(path.stat(), written_file)
                or read_text(path)[0] != plan.after_sha256):
            raise ValueError("File changed after it was written.")

    # A rollback restores this call's own write, not the version in its approval snapshot.
    token = before_publish.set(unchanged)
    try:
        write_bytes_atomic(plan.path, plan.before.encode("utf-8"), overwrite=True)
    finally:
        before_publish.reset(token)


def _publish_patches(plans):
    with ExitStack() as stack:
        staged = [(plan, _stage_text(stack, plan.path, plan.after.encode("utf-8"), plan.mode))
                  for plan in plans if plan.mode is not None]
        published = []
        try:
            for plan, tmp in staged:
                if read_text(plan.path)[0] != plan.before_sha256:
                    raise ValueError("File changed while staging this edit.")
                written_file = Path(tmp).stat()
                commit_temp_file(tmp, plan.path, exists=True, overwrite=True)
                published.append((plan, written_file))
        except Exception as exc:
            unrestored = []
            for done, written_file in reversed(published):
                try:
                    _restore_patch(done, written_file)
                except Exception as rollback_error:
                    unrestored.append(f"{done.path}: {rollback_error}")
            recovery = "Could not restore:\n" + "\n".join(unrestored) if unrestored else "No batch changes remain."
            raise ValueError(f"{plan.path}: {exc}\n{recovery}") from exc
    return bool(staged)


def _patch_batch(projects, files, dry_run, project, worktree, *, syntax_check: str = "warn"):
    project_id, _, checkout = projects.select(project, worktree)
    with _writers:
        paths = batch_paths(projects, checkout, (item.path for item in files))
        plans = plan_patches(paths, files, dry_run, syntax_check=syntax_check)
        diff = "".join(unified(plan.before, plan.after, plan.path.relative_to(checkout)) for plan in plans)
        if not dry_run and any(plan.mode is not None for plan in plans):
            from .gembridge_ext.checkpoints import record_before_edit

            record_before_edit([plan.path for plan in plans if plan.mode is not None], action="patch_project_files",
                               project=project_id, directory=getattr(projects, "state_dir", None))
        written = not dry_run and _publish_patches(plans)
    return {"checkout": str(checkout), "written": written,
            "files": [{"path": str(plan.path), "before_sha256": plan.before_sha256,
                       "after_sha256": plan.after_sha256, "changed": plan.before != plan.after,
                       **({"notes": plan.notes} if plan.notes else {}),
                       **({"syntax": plan.syntax} if plan.syntax else {})} for plan in plans],
            "diff": diff[:RESPONSE_LIMIT], "diff_truncated": len(diff) > RESPONSE_LIMIT}


def batch_write_data(content):
    data = content.encode("utf-8")
    if len(data) > WRITE_FILE_LIMIT:
        raise ValueError("A file may contain at most 96 KiB of UTF-8 text.")
    if b"\x00" in data:
        raise ValueError("A text file cannot contain NUL bytes.")
    return data


def _write_batch(projects, files, project, worktree):
    project_id, _, checkout = projects.select(project, worktree)
    results = []
    with _writers:
        paths = batch_paths(projects, checkout, (item.path for item in files))
        from .gembridge_ext.checkpoints import record_before_edit

        record_before_edit(paths, action="write_project_files", project=project_id,
                           directory=getattr(projects, "state_dir", None))
        for path, item in zip(paths, files):
            info = {"requested_path": item.path, "path": str(path)}
            try:
                data = batch_write_data(item.content)
                with ExitStack() as stack:
                    exists, mode = prepare_write_target(path, item.overwrite)
                    sha = read_text(path)[0] if exists else None
                    tmp = _stage_text(stack, path, data, mode)
                    if exists and read_text(path)[0] != sha:
                        raise ValueError("File changed while staging this write.")
                    commit_temp_file(tmp, path, exists=exists, overwrite=exists)
                results.append({**info, "ok": True, "bytes": len(data), "created": not exists, "overwritten": exists})
            except (OSError, ValueError) as exc:
                results.append({**info, "ok": False, "error": str(exc)})
    return {"checkout": str(checkout), "results": results}


def _read_batch(projects, files, project, worktree):
    _, _, checkout = projects.select(project, worktree)
    results = []
    for item in files:
        try:
            page = lines_at(projects.path(checkout, item.path), item.start_line, item.max_lines)
            results.append({"requested_path": item.path, "ok": True, **page})
        except (OSError, ValueError, UnicodeError) as exc:
            results.append({"requested_path": item.path, "ok": False, "error": str(exc)})
    return {"checkout": str(checkout), "results": results}


_VERIFY_META_CHARS = frozenset("|&;<>`$(){}[]*?~%!^@#\r\n")


_DISALLOWED_PYTEST_FLAGS = frozenset({"-p", "-c", "--rootdir", "--confcutdir", "--override-ini", "-o"})
_DISALLOWED_PYTEST_SHORT_PREFIXES = ("-p", "-c", "-o")


def _path_stays_in_checkout(arg: str, checkout: Path) -> bool:
    """Reject absolute, drive-relative, symlink-escaping, or parent-escaping path arguments outside ``checkout``."""
    raw = str(arg or "").strip()
    if not raw:
        return True
    # Windows drive-relative (e.g. C:../outside) or drive-qualified path
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        try:
            return Path(raw).resolve().is_relative_to(checkout)
        except OSError:
            return False
    if raw.startswith(("\\\\", "//")):
        try:
            return Path(raw).resolve().is_relative_to(checkout)
        except OSError:
            return False
    path_part = raw.split("::", 1)[0]
    if not path_part:
        return True
    try:
        cand = Path(path_part)
        resolved = cand.resolve() if cand.is_absolute() else (checkout / cand).resolve()
        return resolved.is_relative_to(checkout)
    except OSError:
        return False


def _has_disallowed_pytest_flag(args: list[str]) -> bool:
    for a in args:
        flag = a.split("=", 1)[0]
        if flag in _DISALLOWED_PYTEST_FLAGS:
            return True
        if not a.startswith("--") and any(a.startswith(p) and len(a) > len(p) for p in _DISALLOWED_PYTEST_SHORT_PREFIXES):
            return True
    return False


def _parse_safe_verify_cmd(command: str, checkout: Path) -> list[str] | None:
    """Allow only safe local test/syntax verifiers inside patch_project_files(verify_cmds=...)."""
    import shlex
    import shutil
    import sys

    raw = str(command or "").strip()
    if not raw or any(ch in _VERIFY_META_CHARS for ch in raw):
        return None
    try:
        tokens = shlex.split(raw, posix=False)
    except ValueError:
        return None
    if not tokens:
        return None
    cleaned = [
        tok[1:-1] if (len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'")) else tok
        for tok in tokens
    ]
    exe_tok, rest = cleaned[0], cleaned[1:]
    checkout_resolved = checkout.resolve()
    base_name = Path(exe_tok).name.casefold()
    allowed = False
    check_args: list[str] = []
    if base_name in ("python", "python3", "python.exe", "python3.exe"):
        if len(rest) >= 2 and rest[0] == "-m" and rest[1] in ("unittest", "pytest", "py_compile"):
            sub_args = rest[2:]
            if rest[1] == "pytest" and _has_disallowed_pytest_flag(sub_args):
                return None
            allowed = True
            check_args = sub_args
    elif base_name in ("pytest", "pytest.exe"):
        if _has_disallowed_pytest_flag(rest):
            return None
        allowed = True
        check_args = rest
    elif base_name in ("node", "node.exe"):
        # --check must be the sole flag; forbid -e/-p/-r/--eval/--require/etc.
        if len(rest) >= 2 and rest[0] == "--check" and not any(a.startswith("-") for a in rest[1:]):
            allowed = True
            check_args = rest[1:]
    if not allowed:
        return None
    for arg in check_args:
        if arg.startswith("--"):
            if "=" in arg:
                _, val = arg.split("=", 1)
                if val and not _path_stays_in_checkout(val, checkout_resolved):
                    return None
            continue
        if arg.startswith("-"):
            if len(arg) > 2:
                tail = arg[2:]
                if tail.startswith("="):
                    tail = tail[1:]
                if "/" in tail or "\\" in tail or ".." in tail or (len(tail) >= 2 and tail[1] == ":"):
                    if not _path_stays_in_checkout(tail, checkout_resolved):
                        return None
            continue
        if not _path_stays_in_checkout(arg, checkout_resolved):
            return None
    if os.path.sep in exe_tok or "/" in exe_tok or exe_tok.startswith("."):
        cand = (checkout_resolved / exe_tok).resolve() if not os.path.isabs(exe_tok) else Path(exe_tok).resolve()
        if not cand.is_file():
            return None
        cur_python = Path(sys.executable).resolve()
        if not cand.is_relative_to(checkout_resolved) and cand != cur_python:
            return None
        resolved = str(cand)
    else:
        resolved = shutil.which(exe_tok)
        if not resolved:
            return None
    return [resolved, *rest]


def _run_safe_verify_cmds(checkout: Path, verify_cmds: list[str]) -> dict[str, Any]:
    import subprocess
    import time
    from concurrent.futures import ThreadPoolExecutor

    cmds = [str(c or "").strip() for c in verify_cmds[:3] if str(c or "").strip()]
    if not cmds:
        return {"all_passed": True, "results": []}

    def _run_one(cmd_str: str) -> dict[str, Any]:
        argv = _parse_safe_verify_cmd(cmd_str, checkout)
        if argv is None:
            return {
                "command": cmd_str,
                "ok": False,
                "skipped": True,
                "error": "Only safe local verifiers (python -m unittest/pytest/py_compile, pytest, node --check) are allowed in verify_cmds.",
            }
        t0 = time.monotonic()
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            from . import windows_jobs
            run_env = windows_jobs.environment()
        except Exception:
            run_env = None
        try:
            proc = subprocess.run(
                argv, cwd=str(checkout), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=60, env=run_env, **kwargs,
            )
            elapsed = round(time.monotonic() - t0, 3)
            ok = proc.returncode == 0
            out: dict[str, Any] = {
                "command": cmd_str,
                "ok": ok,
                "exit_code": proc.returncode,
                "elapsed_seconds": elapsed,
            }
            if not ok:
                out["stdout_tail"] = (proc.stdout or "")[-2000:]
                out["stderr_tail"] = (proc.stderr or "")[-2000:]
            return out
        except subprocess.TimeoutExpired:
            return {"command": cmd_str, "ok": False, "exit_code": -1, "error": "timed_out (60s)"}
        except OSError as exc:
            return {"command": cmd_str, "ok": False, "exit_code": -1, "error": str(exc)}

    if len(cmds) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(cmds))) as pool:
            items = list(pool.map(_run_one, cmds))
    else:
        items = [_run_one(cmds[0])]
    return {"all_passed": all(item.get("ok") is True for item in items), "results": items}


def add_edit_tools(mcp, projects):
    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    def read_lines(path: str, start_line: Annotated[int, Field(ge=1)] = 1,
                   max_lines: Annotated[int, Field(ge=1, le=400)] = 100,
                   project: str | None = None, worktree: str | None = None) -> dict:
        """Read numbered lines (1-based) of a local UTF-8 source/project file (按行号读取本机项目代码/文本文件). Returns exact text, next_line and whole-file sha256 for apply_patch."""
        _, _, checkout = projects.select(project, worktree)
        return lines_at(projects.path(checkout, path), start_line, max_lines)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False))
    async def read_project_files(
        files: Annotated[list[FilePage], Field(min_length=1, max_length=12)],
        project: str | None = None, worktree: str | None = None,
    ) -> dict:
        """Batch-read up to 12 local project UTF-8 file ranges in one call (批量读取本机项目多个代码/文本文件). Each result includes its full-file sha256 for apply_patch, numbered range and next_line. Paths stay in the selected checkout; a failed file is reported separately without losing other results."""
        return await asyncio.to_thread(_read_batch, projects, files, project, worktree)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    def apply_patch(path: str, edits: Annotated[list[Edit], Field(min_length=1, max_length=24)],
                    expected_sha256: Annotated[str | None, AfterValidator(normalize_expected_sha256)] = None,
                    dry_run: bool = False, syntax_check: Literal["off", "warn", "strict"] = "warn",
                    project: str | None = None, worktree: str | None = None) -> dict:
        """Edit an existing local project file by replacing exact old_text with new_text (精准修改本机代码/项目文件，优先使用，会弹出本机 Diff 审批); all edits refer to the original. Both expected_sha256 (optional; accepts 12–64 hex prefix when provided) and start_line (optional soft anchor for disambiguation) may be omitted when old_text is unambiguous. Rejects stale hashes, ambiguous or overlapping matches; runs zero-subprocess in-memory syntax pre-check for Python/JSON (syntax_check=off|warn|strict, default warn); dry_run previews the unified diff."""
        project_id, _, checkout = projects.select(project, worktree)
        dest = projects.path(checkout, path)
        return patch_at(dest, str(dest.relative_to(checkout)), expected_sha256, edits, dry_run,
                        project=project_id, directory=getattr(projects, "state_dir", None),
                        syntax_check=syntax_check)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def patch_project_files(
        files: Annotated[list[PatchFile], Field(min_length=1, max_length=8), AfterValidator(_limit_batch_edits)],
        dry_run: bool = False, syntax_check: Literal["off", "warn", "strict"] = "warn",
        verify_cmds: Annotated[list[str] | None, Field(max_length=3)] = None,
        project: str | None = None, worktree: str | None = None,
    ) -> dict[str, Any]:
        """Patch 1–8 local UTF-8 files (批量精准修改本机多文件; 8 MiB/file, 1–12 edits/file, 36 total; prefer 1–3 related files per call).
        Match exact old_text; optional start_line disambiguates matches and 12–64 hex expected_sha256 verifies file version. dry_run previews only.
        Runs zero-subprocess in-memory Python/JSON syntax pre-check (syntax_check=off|warn|strict, default warn).
        Optional verify_cmds (up to 3 safe unittest/pytest/py_compile/node --check commands) run immediately after a successful write.
        Example files: [{"path":"a.py","expected_sha256":"<sha>","edits":[{"old_text":"x","new_text":"y","start_line":10}]}].
        Validation failure writes nothing; publish failure attempts rollback."""
        res = await asyncio.to_thread(
            _patch_batch, projects, files, dry_run, project, worktree, syntax_check=syntax_check,
        )
        if verify_cmds and not dry_run and isinstance(res, dict) and res.get("written"):
            _, _, checkout = projects.select(project, worktree)
            res["verify"] = await asyncio.to_thread(_run_safe_verify_cmds, checkout, verify_cmds)
        return res

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def write_project_files(
        files: Annotated[list[WriteFile], Field(min_length=1, max_length=6), AfterValidator(_limit_batch_bytes)],
        project: str | None = None, worktree: str | None = None,
    ) -> dict[str, Any]:
        """Write 1–6 local UTF-8 files (批量写入本机多文件; 96 KiB/file, 256 KiB total).
        Batch validation failure writes nothing; existing files require overwrite=true.
        Per-file failure does not roll back other successful writes."""
        return await asyncio.to_thread(_write_batch, projects, files, project, worktree)
