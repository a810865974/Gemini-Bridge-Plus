"""Framework-aware smart test/build log compactor ported from GemBridge v0.8.0.

Zero external dependencies (Python 3.11+ stdlib only).
"""
from __future__ import annotations

import html
from pathlib import Path
import os
import re
import threading
import time
from typing import Any
import uuid

from ..settings import state_dir

MAX_COMPACT_OUTPUT_CHARS = 4000
AUTO_COMPACT_THRESHOLD = 8000
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_AUTO_COMPACT_EXEMPT_RE = re.compile(r"(?:^|[;&|]\s*)git\s+(?:-\S+\s+)*(?:diff|show)\b", re.I)
_CLIXML_HEADER_RE = re.compile(r"^[ \t]*#<\s*CLIXML\b", re.I | re.M)
_CLIXML_BLOCK_RE = re.compile(
    r"^[ \t]*#<\s*CLIXML\b[^\n]*(?:\r?\n)?.*?(?:</Objs>|(?=\r?\n[ \t]*#<\s*CLIXML\b)|\Z)",
    re.I | re.S | re.M,
)
_CLIXML_STREAM_RE = re.compile(
    r'<S\s+[^>]*\bS=["\'](Error|Warning|Verbose)["\'][^>]*>(.*?)(?:</S>|(?=<(?:S|Obj|Objs)\b)|$)',
    re.I | re.S,
)
_CLIXML_XML_TAG_RE = re.compile(r"</?(?:Objs|Obj|S|PR|ToString|Props|MS|TN|B|I32|I64|N)\b", re.I)
_CLIXML_HEX_ESCAPE_RE = re.compile(r"_x([0-9A-Fa-f]{4})_")
_CLIXML_DANGLING_CLOSE_RE = re.compile(r"</S?$", re.I)
_REDACT_TOKEN_RE = re.compile(r"\[REDACTED(?:_SECRET)?\]")

_PS_HINT_PRESENT_RE = re.compile(
    r"\[Hint\][^\n]*PowerShell|Host shell is Windows PowerShell|PowerShell\s+(?:5\.1|7)[^\n]*hint",
    re.I,
)
_MISSING_PYTEST_RE = re.compile(
    r"(?:No module named\s+['\"]?pytest(?![\w.])['\"]?"
    r"|The term ['\"]?pytest['\"]? is not recognized"
    r"|['\"]?pytest['\"]?\s+is not recognized as an internal or external command"
    r"|(?:^|\s)pytest:\s*(?:command )?not found\b)",
    re.I | re.M,
)
_MISSING_LINTER_RE = re.compile(
    r"(?:No module named\s+['\"]?(?P<m1>ruff|mypy|flake8)(?![\w.])['\"]?"
    r"|The term ['\"]?(?P<m2>ruff|mypy|flake8)['\"]? is not recognized"
    r"|['\"]?(?P<m3>ruff|mypy|flake8)['\"]?\s+is not recognized as an internal or external command"
    r"|(?:^|\s)(?P<m4>ruff|mypy|flake8):\s*(?:command )?not found\b)",
    re.I | re.M,
)


def auto_compact_threshold() -> int:
    raw = os.environ.get("GEMINI_BRIDGE_AUTO_COMPACT_CHARS", "").strip()
    if not raw:
        return AUTO_COMPACT_THRESHOLD
    try:
        return max(0, int(raw))
    except ValueError:
        return AUTO_COMPACT_THRESHOLD


def should_auto_compact(command: str, output_len: int) -> bool:
    """Return True when verbose command output should be auto-compacted (exempts git diff/show)."""
    threshold = auto_compact_threshold()
    if threshold <= 0 or output_len < threshold:
        return False
    if command and _AUTO_COMPACT_EXEMPT_RE.search(command):
        return False
    return True


def _decode_clixml_text(raw: str) -> str:
    text = _CLIXML_DANGLING_CLOSE_RE.sub("", raw)
    text = html.unescape(text)
    text = text.replace("_x000D__x000A_", "\n").replace("_x000d__x000a_", "\n")

    def _replace_hex(match: re.Match[str]) -> str:
        code = int(match.group(1), 16)
        if code == 0:
            return ""
        if code in (0x0A, 0x0D):
            return "\n"
        if code == 0x09:
            return "\t"
        return chr(code)

    text = _CLIXML_HEX_ESCAPE_RE.sub(_replace_hex, text)
    return _ANSI_RE.sub("", text)


def _clean_clixml_block(block: str) -> str:
    xml_part = block
    trailing_plain = ""
    if "</objs>" not in block.lower():
        first_nl = block.find("\n")
        body = block[first_nl + 1 :] if first_nl != -1 else ""
        if not body or not _CLIXML_XML_TAG_RE.search(body):
            return body.rstrip("\r\n")
        body_lines = body.splitlines()
        last_xml_idx = -1
        for i, ln in enumerate(body_lines):
            if _CLIXML_XML_TAG_RE.search(ln):
                last_xml_idx = i
        if last_xml_idx >= 0 and last_xml_idx + 1 < len(body_lines):
            xml_part = "\n".join(body_lines[: last_xml_idx + 1])
            trailing_plain = "\n".join(body_lines[last_xml_idx + 1 :]).rstrip("\r\n")
    parts: list[str] = []
    for match in _CLIXML_STREAM_RE.finditer(xml_part):
        seg = _decode_clixml_text(match.group(2))
        if not seg:
            continue
        if parts and not parts[-1].endswith("\n") and not seg.startswith("\n"):
            parts.append("\n")
        parts.append(seg)
    extracted = "".join(parts).rstrip("\r\n")
    if extracted and trailing_plain:
        return f"{extracted}\n{trailing_plain}"
    return extracted or trailing_plain


def clean_terminal_output(raw: str) -> str:
    if not raw:
        return ""
    cleaned = _ANSI_RE.sub("", raw)
    if not _CLIXML_HEADER_RE.search(cleaned):
        return cleaned
    return _CLIXML_BLOCK_RE.sub(lambda m: _clean_clixml_block(m.group(0)), cleaned)


def _clean_lines(raw: str) -> list[str]:
    if not raw:
        return []
    cleaned = clean_terminal_output(raw)
    return [ln.rstrip() for ln in cleaned.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def _detect_framework(tool: str, combined: str) -> str:
    t = (tool or "").strip().lower()
    if t == "pytest" or "=== test session starts ===" in combined or re.search(r"(?m)^=+ .*passed.* in [0-9.]+s =+$", combined):
        return "pytest"
    if t == "go_test" or re.search(r"(?m)^(ok|\?|FAIL)\s+\S+\s+([0-9.]+s|\(cached\))", combined) or "--- FAIL:" in combined:
        return "go_test"
    if t == "cargo_check" or re.search(r"(?m)^\s*(Compiling|Checking|Finished)\s+\S+", combined) or re.search(r"(?m)^error(\[E\d+\])?:", combined):
        return "cargo"
    if re.search(r"(?m)^Ran \d+ tests? in [0-9.]+s$", combined):
        return "unittest"
    if re.search(r"(?m)error TS\d+:", combined):
        return "tsc"
    if t in ("npm_test", "bun_test") or re.search(r"(?m)^\s*(FAIL|PASS)\s+\S+", combined):
        return "npm"
    return "generic"


def _safe_prefix_cut(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = limit
    for m in _REDACT_TOKEN_RE.finditer(text):
        if m.start() < cut < m.end():
            cut = m.start()
            break
        if m.start() >= cut:
            break
    return text[:cut]


def _safe_suffix_cut(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    start = len(text) - limit
    for m in _REDACT_TOKEN_RE.finditer(text):
        if m.start() < start < m.end():
            start = m.end()
            break
        if m.start() >= start:
            break
    return text[start:]


def _cap_line(line: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(line) <= max_chars:
        return line
    suffix = "... [compacted]" if max_chars >= 40 else "..."
    if max_chars <= len(suffix):
        return _safe_prefix_cut(line, max_chars)
    avail = max_chars - len(suffix)
    return _safe_prefix_cut(line, avail) + suffix


def _cap_tail_line(line: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(line) <= max_chars:
        return line
    prefix = "... [compacted] " if max_chars >= 40 else "..."
    if max_chars <= len(prefix):
        return _safe_suffix_cut(line, max_chars)
    avail = max_chars - len(prefix)
    return prefix + _safe_suffix_cut(line, avail)


def _cap_head_tail_line(line: str, max_chars: int, *, head_ratio: float = 0.35) -> str:
    if max_chars <= 0:
        return ""
    if len(line) <= max_chars:
        return line
    marker = " ... [compacted] ... " if max_chars >= 60 else " ... "
    if max_chars <= len(marker) + 8:
        return _cap_tail_line(line, max_chars)
    avail = max_chars - len(marker)
    head_len = int(avail * max(0.0, min(0.8, float(head_ratio))))
    tail_len = avail - head_len
    head = _safe_prefix_cut(line, head_len)
    tail = _safe_suffix_cut(line, tail_len)
    return f"{head}{marker}{tail}"


def _join_head_tail_bounded(
    lines: list[str],
    max_chars: int,
    *,
    head_ratio: float = 0.35,
) -> str:
    if not lines or max_chars <= 0:
        return ""
    full = "\n".join(lines).strip()
    if len(full) <= max_chars:
        return full
    if len(lines) == 1:
        return _cap_head_tail_line(lines[0], max_chars, head_ratio=head_ratio).strip()

    marker_reserve = 36
    if max_chars <= marker_reserve + 16:
        return _cap_tail_line(lines[-1], max_chars).strip()

    avail = max_chars - marker_reserve
    ratio = max(0.0, min(0.8, float(head_ratio)))
    head_budget = int(avail * ratio)
    tail_budget = avail - head_budget

    tail: list[str] = []
    tail_used = 0
    tail_start_idx = len(lines)
    for idx in range(len(lines) - 1, -1, -1):
        ln = lines[idx]
        add = len(ln) + (1 if tail else 0)
        if tail_used + add <= tail_budget:
            tail.append(ln)
            tail_used += add
            tail_start_idx = idx
        else:
            if not tail and tail_budget > 0:
                capped = _cap_tail_line(ln, tail_budget)
                if capped:
                    tail.append(capped)
                    tail_used += len(capped)
                    tail_start_idx = idx
            break
    tail.reverse()

    head: list[str] = []
    head_used = 0
    head_end_idx = 0
    effective_head_budget = max(0, avail - tail_used)
    for idx in range(0, tail_start_idx):
        ln = lines[idx]
        add = len(ln) + (1 if head else 0)
        if head_used + add <= effective_head_budget:
            head.append(ln)
            head_used += add
            head_end_idx = idx + 1
        else:
            if not head and effective_head_budget >= 20:
                capped = _cap_line(ln, effective_head_budget)
                if capped:
                    head.append(capped)
                    head_used += len(capped)
                    head_end_idx = idx + 1
            break

    omitted = max(0, tail_start_idx - head_end_idx)
    parts: list[str] = []
    if head:
        parts.append("\n".join(head))
    if omitted > 0:
        parts.append(f"... ({omitted} lines omitted) ...")
    if tail:
        parts.append("\n".join(tail))
    result = "\n".join(parts).strip()
    if len(result) > max_chars:
        result = _safe_suffix_cut(result, max_chars).strip()
    return result


def _join_bounded(lines: list[str], max_chars: int) -> str:
    return _join_head_tail_bounded(lines, max_chars)


def infer_exec_failure_hint(
    text: str,
    exit_code: int = 1,
    *,
    existing_hint: str = "",
) -> str:
    """Return a zero-cost one-line hint when a command fails due to a missing runner."""
    if not exit_code or not text:
        return ""
    haystack = f"{text}\n{existing_hint}" if existing_hint else text
    if _PS_HINT_PRESENT_RE.search(haystack):
        return ""
    hint_lines = "\n".join(
        line for line in haystack.splitlines() if "[hint]" in line.lower()
    ).lower()

    if _MISSING_PYTEST_RE.search(text):
        hint = "[Hint] pytest is unavailable in this environment; retry with 'python -m unittest' instead."
        if "python -m unittest" in hint_lines or hint in haystack:
            return ""
        return hint

    m = _MISSING_LINTER_RE.search(text)
    if m:
        tool_name = (m.group("m1") or m.group("m2") or m.group("m3") or m.group("m4") or "linter").lower()
        hint = (
            f"[Hint] {tool_name} is unavailable in this environment; "
            "use 'python -m py_compile' or 'ast.parse' for syntax checks."
        )
        if "python -m py_compile" in hint_lines or "ast.parse" in hint_lines or hint in haystack:
            return ""
        return hint

    return ""


def _compact_pytest(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        kept = [
            ln for ln in non_empty
            if re.search(r"\b(passed|skipped|xfailed|xpassed|warnings? summary|no tests ran)\b", ln, re.I)
            and not ln.startswith("collecting ")
        ]
        return _join_bounded((kept or non_empty[-4:])[-6:], max_chars)

    kept: list[str] = []
    in_short_summary = False
    for ln in non_empty:
        s = ln.strip()
        if "short test summary info" in s.lower():
            in_short_summary = True
            kept.append(ln)
            continue
        if in_short_summary:
            kept.append(ln)
            continue
        if (
            s.startswith(("FAILED ", "ERROR ", "E   ", "AssertionError", ">       "))
            or re.match(r"^_{3,}\s+.+\s+_{3,}$", s)
            or (re.search(r"\.py:\d+:", s) and "site-packages" not in s and "_pytest" not in s)
            or re.match(r"^=+ .*(failed|error|passed).* =+$", s, re.I)
        ):
            kept.append(ln)
    return _join_bounded(kept or non_empty[-30:], max_chars)


def _compact_unittest(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        kept = [ln for ln in non_empty if re.match(r"^(Ran \d+ tests?|OK\b)", ln.strip())]
        return _join_bounded(kept or non_empty[-4:], max_chars)
    kept = []
    for ln in non_empty:
        s = ln.strip()
        if (
            s.startswith(("FAIL:", "ERROR:", "FAILED ", "AssertionError", "ValueError", "TypeError", "RuntimeError", "Ran "))
            or (s.startswith('File "') and "unittest" not in s and "site-packages" not in s)
            or re.match(r"^[A-Za-z_][A-Za-z0-9_]*Error:", s)
        ):
            kept.append(ln)
    return _join_bounded(kept or non_empty[-30:], max_chars)


def _compact_go_test(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        kept = [ln for ln in non_empty if ln.startswith(("ok", "PASS", "?"))]
        return _join_bounded(kept or non_empty[-6:], max_chars)
    kept = [
        ln for ln in non_empty
        if ln.lstrip().startswith(("--- FAIL:", "FAIL", "panic:", "Error:"))
        or re.search(r"\.go:\d+:", ln)
    ]
    return _join_bounded(kept or non_empty[-30:], max_chars)


def _compact_cargo(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        kept = [ln for ln in non_empty if ln.lstrip().startswith(("Finished", "test result:", "warning:"))]
        return _join_bounded(kept[-8:] or non_empty[-5:], max_chars)
    kept = []
    for ln in non_empty:
        s = ln.lstrip()
        if s.startswith(("Compiling ", "Checking ", "Downloading ", "Downloaded ", "Updating ", "Fresh ")):
            continue
        if s.startswith(("error", "-->", "|", "=", "test ", "failures:", "thread ")) or re.match(r"^\d+\s*\|", s):
            kept.append(ln)
    return _join_bounded(kept or non_empty[-35:], max_chars)


def _compact_tsc_or_npm(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        kept = [ln for ln in non_empty if not ln.lstrip().startswith(("> ", "npm warn", "npm notice"))]
        return _join_bounded(kept[-8:] or non_empty[-4:], max_chars)
    kept = []
    for ln in non_empty:
        s = ln.strip()
        if s.startswith(("> ", "npm warn", "npm notice")):
            continue
        if (
            "error TS" in s
            or s.startswith(("FAIL ", "✕", "×", "AssertionError", "Expected", "Received", "Error:", "TypeError:", "ReferenceError:", "Test Files", "Tests "))
            or re.search(r"\.(ts|tsx|js|jsx|mjs|cjs)[:(]\d+", s)
        ):
            kept.append(ln)
    return _join_bounded(kept or non_empty[-35:], max_chars)


def _compact_generic(lines: list[str], exit_code: int, max_chars: int) -> str:
    non_empty = [ln for ln in lines if ln.strip()]
    if not non_empty:
        return ""
    if exit_code == 0:
        return _join_bounded(non_empty[-10:], min(max_chars, 1600))
    signal_re = re.compile(r"(error|exception|failed|traceback|assertion|fatal|denied|refused|cannot|invalid)", re.I)
    selected_idx: set[int] = set()
    for idx, ln in enumerate(non_empty):
        if signal_re.search(ln):
            for k in range(max(0, idx - 1), min(len(non_empty), idx + 2)):
                selected_idx.add(k)
    for idx in range(max(0, len(non_empty) - 10), len(non_empty)):
        selected_idx.add(idx)
    kept = [non_empty[i] for i in sorted(selected_idx)]
    return _join_bounded(kept, max_chars)


_FLASH_DISTILL_MAX_INPUT_CHARS = 14000
_FLASH_SIGNAL_RE = re.compile(
    r"(error|exception|failed|traceback|assertion|fatal|denied|refused|cannot|invalid|panic|segfault)",
    re.I,
)


def _build_flash_log_window(lines: list[str], max_chars: int = _FLASH_DISTILL_MAX_INPUT_CHARS) -> str:
    """Build a bounded 1-based numbered log window (head + error-signal + tail) for Flash distillation."""
    numbered = [f"{idx + 1}: {ln}" for idx, ln in enumerate(lines)]
    full = "\n".join(numbered)
    if len(full) <= max_chars:
        return full

    head_budget = int(max_chars * 0.25)
    mid_budget = int(max_chars * 0.50)
    tail_budget = max_chars - head_budget - mid_budget

    selected: set[int] = set()
    used = 0
    for idx, entry in enumerate(numbered):
        if used + len(entry) + 1 > head_budget:
            break
        selected.add(idx)
        used += len(entry) + 1

    tail_used = 0
    for idx in range(len(numbered) - 1, -1, -1):
        if idx in selected:
            break
        entry = numbered[idx]
        if tail_used + len(entry) + 1 > tail_budget:
            break
        selected.add(idx)
        tail_used += len(entry) + 1

    mid_used = 0
    for idx, ln in enumerate(lines):
        if not _FLASH_SIGNAL_RE.search(ln):
            continue
        for k in range(max(0, idx - 1), min(len(lines), idx + 2)):
            if k in selected:
                continue
            entry = numbered[k]
            if mid_used + len(entry) + 1 > mid_budget:
                break
            selected.add(k)
            mid_used += len(entry) + 1
        if mid_used >= mid_budget:
            break

    out_lines: list[str] = []
    prev = -1
    for idx in sorted(selected):
        if prev != -1 and idx > prev + 1:
            out_lines.append(f"... ({idx - prev - 1} lines omitted) ...")
        out_lines.append(numbered[idx])
        prev = idx
    return "\n".join(out_lines)[:max_chars]


def _verify_flash_extractions(
    parsed: dict[str, Any],
    lines: list[str],
) -> list[dict[str, Any]]:
    """Deterministically verify that every Flash failure excerpt is an exact substring of the real log."""
    raw_items = parsed.get("failures")
    if not isinstance(raw_items, list) or not lines:
        return []
    verified: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    total = len(lines)
    for item in raw_items[:12]:
        if not isinstance(item, dict):
            continue
        try:
            line_no = int(item.get("line") or 0)
        except (TypeError, ValueError):
            continue
        excerpt = str(item.get("excerpt") or "").strip()
        if line_no < 1 or line_no > total or len(excerpt) < 4:
            continue
        matched_line = 0
        for candidate in (line_no, line_no - 1, line_no + 1):
            if 1 <= candidate <= total and excerpt in lines[candidate - 1]:
                matched_line = candidate
                break
        if not matched_line:
            continue
        key = (matched_line, excerpt)
        if key in seen:
            continue
        seen.add(key)
        category = str(item.get("category") or "other").strip().lower()[:24] or "other"
        verified.append({"line": matched_line, "excerpt": excerpt[:240], "category": category})
    return verified


def _distill_failure_with_flash(
    lines: list[str],
    *,
    exit_code: int,
    framework: str,
    max_chars: int,
    state_directory: Path | None = None,
    log_path: str = "",
) -> tuple[str | None, str]:
    """Optional secondary semantic distillation for failed logs via configured BYOK/Flash LLM.

    Never overrides exit_code; requires exact substring verification against real log lines
    and silently falls back to rule-based compaction on timeout, invalid JSON, or mismatch.
    """
    from . import ai_reviewer

    directory = (state_directory if state_directory is not None else state_dir()).resolve()
    ready, cfg, reason = ai_reviewer.is_flash_model_ready(directory)
    if not ready or cfg is None:
        return None, f"unverified:{reason}"

    call_cfg = ai_reviewer.with_min_timeout(cfg)
    window = _build_flash_log_window(lines)
    system_prompt = (
        "You distill failed CLI/test logs into strict extractive JSON. "
        "Return ONLY one JSON object with keys: "
        '{"root_cause": "<1 concise sentence>", '
        '"failures": [{"line": <1-based int>, "excerpt": "<exact verbatim substring from that line>", "category": "assertion|runtime|syntax|env|other"}], '
        '"next_check": "<1 concise sentence>"}. '
        "Every excerpt MUST be copied verbatim from the numbered log line; never invent lines or alter exit_code."
    )
    user_prompt = (
        f"Framework: {framework} | Host exit_code: {exit_code}\n"
        f"Numbered failure log:\n{window}"
    )
    try:
        raw = ai_reviewer._call_llm(call_cfg, system_prompt, user_prompt, max_tokens=None)
    except Exception as exc:
        return None, f"llm_error:{type(exc).__name__}"

    parsed = ai_reviewer._extract_json_object(raw)
    if not isinstance(parsed, dict):
        return None, "invalid_json"

    verified = _verify_flash_extractions(parsed, lines)
    if not verified:
        return None, "verification_failed"

    root_cause = str(parsed.get("root_cause") or "").strip()[:300]
    next_check = str(parsed.get("next_check") or "").strip()[:240]
    out_parts = [f"[Flash-Distilled ({cfg.get('model') or 'byok'}); host exit_code={exit_code}; verify log before concluding]"]
    if root_cause:
        out_parts.append(f"Root cause: {root_cause}")
    out_parts.append("Verified failure excerpts:")
    for item in verified[:8]:
        out_parts.append(f"- L{item['line']} [{item['category']}]: {item['excerpt']}")
    if next_check:
        out_parts.append(f"Next check: {next_check}")
    if log_path:
        out_parts.append(f"Full log: {log_path}")
    distilled = "\n".join(out_parts)
    if len(distilled) > max_chars:
        distilled = _join_head_tail_bounded(out_parts, max_chars)
    return distilled, "ok"


def _run_framework_compactor(
    framework: str,
    lines: list[str],
    exit_code: int,
    bound: int,
) -> str:
    if framework == "pytest":
        return _compact_pytest(lines, exit_code, bound)
    if framework == "unittest":
        return _compact_unittest(lines, exit_code, bound)
    if framework == "go_test":
        return _compact_go_test(lines, exit_code, bound)
    if framework == "cargo":
        return _compact_cargo(lines, exit_code, bound)
    if framework in ("tsc", "npm"):
        return _compact_tsc_or_npm(lines, exit_code, bound)
    return _compact_generic(lines, exit_code, bound)


def compact_command_output(
    stdout: str,
    stderr: str,
    *,
    tool: str = "",
    exit_code: int = 0,
    max_chars: int = MAX_COMPACT_OUTPUT_CHARS,
    enable_flash_distill: bool | None = None,
    state_directory: Path | None = None,
    spill_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Distill verbose test/build output into high-signal summary text."""
    out_s = stdout or ""
    err_s = stderr or ""
    raw_chars = len(out_s) + len(err_s)
    out_lines = _clean_lines(out_s)
    err_lines = _clean_lines(err_s)
    lines = out_lines + err_lines
    cleaned_combined = "\n".join(lines).strip()
    framework = _detect_framework(tool, cleaned_combined)
    bound = max(256, min(int(max_chars or MAX_COMPACT_OUTPUT_CHARS), 16000))
    summary = _run_framework_compactor(framework, lines, exit_code, bound)

    out_non_empty = [ln for ln in out_lines if ln.strip()]
    err_non_empty = [ln for ln in err_lines if ln.strip()]
    if out_non_empty and err_non_empty:
        err_tail_probe = err_non_empty[-1].strip()
        if err_tail_probe and err_tail_probe not in summary:
            err_raw_len = len("\n".join(err_non_empty))
            err_budget = min(err_raw_len, max(120, int(bound * 0.4)))
            err_part = _join_head_tail_bounded(err_non_empty, err_budget)
            out_budget = max(80, bound - len(err_part) - 1)
            out_part = _run_framework_compactor(framework, out_lines, exit_code, out_budget)
            if out_part and err_part:
                summary = f"{out_part}\n{err_part}"
            else:
                summary = err_part or out_part
            if len(summary) > bound:
                summary = _join_head_tail_bounded(summary.splitlines(), bound)

    flash_distilled = False
    flash_status = "disabled"
    if enable_flash_distill is None:
        from .config import is_token_saving_enabled

        use_flash = is_token_saving_enabled("flashLogDistill", state_directory)
    else:
        use_flash = bool(enable_flash_distill)

    if use_flash and exit_code != 0 and lines:
        log_path = str((spill_info or {}).get("log_path") or "").strip()
        qualifies = (framework == "generic" and raw_chars > 1200) or (raw_chars > 4000 and bool(log_path))
        if qualifies:
            distilled, flash_status = _distill_failure_with_flash(
                lines,
                exit_code=exit_code,
                framework=framework,
                max_chars=bound,
                state_directory=state_directory,
                log_path=log_path,
            )
            if distilled:
                summary = distilled
                flash_distilled = True
        else:
            flash_status = "skipped_below_threshold"
    elif use_flash and exit_code == 0:
        flash_status = "skipped_success"

    if exit_code != 0:
        hint = infer_exec_failure_hint(cleaned_combined, exit_code, existing_hint=summary)
        if hint:
            if not summary:
                summary = _cap_line(hint, bound)
            elif len(summary) + 1 + len(hint) <= bound:
                summary = f"{summary}\n{hint}"
            else:
                trimmed = _join_head_tail_bounded(summary.splitlines(), max(32, bound - len(hint) - 1))
                summary = f"{trimmed}\n{hint}" if trimmed else _cap_line(hint, bound)

    return {
        "framework": framework,
        "summary": summary,
        "raw_chars": raw_chars,
        "compacted_chars": len(summary),
        "flash_distilled": flash_distilled,
        "flash_status": flash_status,
    }


_SPILL_CLEANUP_LOCK = threading.Lock()
_SPILL_CLEANUP_LAST: dict[str, tuple[float, int]] = {}
_SPILL_CLEANUP_INTERVAL_SEC = 60.0


def spill_long_output(
    stdout: str,
    stderr: str,
    *,
    log_dir: Path | None = None,
    threshold: int = 4000,
    retention_hours: int = 24,
) -> dict[str, Any] | None:
    """Persist full stdout+stderr to a 24h-retained temp file when output exceeds threshold."""
    out_s = stdout or ""
    err_s = stderr or ""
    total_chars = len(out_s) + len(err_s)
    if total_chars < max(256, int(threshold)):
        return None
    target_dir = (log_dir if log_dir is not None else state_dir() / "cmd_logs").resolve()
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        now = time.time()
        eff_retention = max(1, int(retention_hours))
        dir_key = str(target_dir)
        mono_now = time.monotonic()
        should_clean = False
        with _SPILL_CLEANUP_LOCK:
            prev = _SPILL_CLEANUP_LAST.get(dir_key)
            if prev is None or (mono_now - prev[0]) >= _SPILL_CLEANUP_INTERVAL_SEC or eff_retention < prev[1]:
                if len(_SPILL_CLEANUP_LAST) >= 64 and dir_key not in _SPILL_CLEANUP_LAST:
                    _SPILL_CLEANUP_LAST.clear()
                _SPILL_CLEANUP_LAST[dir_key] = (mono_now, eff_retention)
                should_clean = True
        if should_clean:
            cutoff = now - eff_retention * 3600
            for old in target_dir.glob("cmd_*.log"):
                try:
                    if old.stat().st_mtime < cutoff:
                        old.unlink(missing_ok=True)
                except OSError:
                    pass
        fname = f"cmd_{int(now * 1000)}_{uuid.uuid4().hex[:6]}.log"
        log_path = target_dir / fname
        parts: list[str] = []
        if out_s:
            parts.append("=== STDOUT ===\n" + out_s)
        if err_s:
            parts.append("=== STDERR ===\n" + err_s)
        combined = "\n\n".join(parts)
        log_path.write_text(combined, encoding="utf-8", errors="replace")
        return {
            "log_path": str(log_path),
            "total_chars": total_chars,
            "total_lines": combined.count("\n") + 1,
        }
    except OSError:
        return None
