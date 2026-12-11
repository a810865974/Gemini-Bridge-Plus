"""Framework-aware smart test/build log compactor ported from GemBridge v0.8.0.

Zero external dependencies (Python 3.11+ stdlib only).
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import time
from typing import Any
import uuid

from ..settings import state_dir

MAX_COMPACT_OUTPUT_CHARS = 4000
AUTO_COMPACT_THRESHOLD = 8000
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_AUTO_COMPACT_EXEMPT_RE = re.compile(r"(?:^|[;&|]\s*)git\s+(?:-\S+\s+)*(?:diff|show)\b", re.I)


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


def clean_terminal_output(raw: str) -> str:
    if not raw:
        return ""
    return _ANSI_RE.sub("", raw)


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


def _join_bounded(lines: list[str], max_chars: int) -> str:
    out: list[str] = []
    total = 0
    for ln in lines:
        add = len(ln) + (1 if out else 0)
        if total + add > max_chars:
            rem = max_chars - total - (1 if out else 0)
            if rem > 40:
                out.append(ln[: rem - 16] + "... [compacted]")
            break
        out.append(ln)
        total += add
    return "\n".join(out).strip()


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


def compact_command_output(
    stdout: str,
    stderr: str,
    *,
    tool: str = "",
    exit_code: int = 0,
    max_chars: int = MAX_COMPACT_OUTPUT_CHARS,
) -> dict[str, Any]:
    """Distill verbose test/build output into high-signal summary text."""
    out_s = stdout or ""
    err_s = stderr or ""
    raw_chars = len(out_s) + len(err_s)
    combined = (out_s + ("\n" + err_s if err_s else "")).strip()
    framework = _detect_framework(tool, combined)
    lines = _clean_lines(combined)
    bound = max(256, min(int(max_chars or MAX_COMPACT_OUTPUT_CHARS), 16000))
    if framework == "pytest":
        summary = _compact_pytest(lines, exit_code, bound)
    elif framework == "unittest":
        summary = _compact_unittest(lines, exit_code, bound)
    elif framework == "go_test":
        summary = _compact_go_test(lines, exit_code, bound)
    elif framework == "cargo":
        summary = _compact_cargo(lines, exit_code, bound)
    elif framework in ("tsc", "npm"):
        summary = _compact_tsc_or_npm(lines, exit_code, bound)
    else:
        summary = _compact_generic(lines, exit_code, bound)
    return {
        "framework": framework,
        "summary": summary,
        "raw_chars": raw_chars,
        "compacted_chars": len(summary),
    }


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
        cutoff = now - max(1, int(retention_hours)) * 3600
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
